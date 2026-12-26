"""Publish one safe, developer-facing status comment from verified progress."""

import argparse
import os
import re
import subprocess
from urllib.parse import urlsplit

from scripts.provisioning.request_progress import (
    BOT_LOGIN, REPOSITORY, REFERENCE_PATTERNS, github_api,
    read_progress, validate_reference,
)

MARKER = "<!-- linkly-request-status:v1 -->"
LABELS = {
    "request_validated": "Request validated",
    "repository_created": "Service repository",
    "source_published": "Starter source published",
    "team_recorded": "Team ownership",
    "governance_applied": "Squad access and repository protections",
    "resource_request_created": "AWS infrastructure request (ECR and any SQS/S3)",
    "infrastructure_applied": "AWS infrastructure applied",
    "image_published": "Initial image published",
    "gitops_pr_created": "Initial GitOps PR",
    "deployment_verified": "Deployment verified in the cluster",
    "access_verified": "AWS access verified",
    "dev_url_ready": "App URL (dev)",
    "prod_url_ready": "App URL (prod)",
}

# Shown as the next action while a web service's URL is not working yet
# (TEAMBRAVO-121). After URL_WAIT_SECONDS the same cause becomes a failure.
WAITING = {
    "url_dns": "The service is deployed. Waiting for its DNS record to be published (usually a few minutes).",
    "url_certificate": "The service is deployed and its DNS record exists. Waiting for its HTTPS certificate to be issued.",
    "url_routing": "The service is deployed with DNS and HTTPS in place. Waiting for its health check to answer through the load balancer.",
}

# Only the URL rows are hidden until recorded: workers and dev-only services
# never get some of them.
OPTIONAL_STEPS = {"resource_request_created", "dev_url_ready", "prod_url_ready"}

PHASES = {
    "setup": "Service repository setup",
    "resources": "AWS infrastructure request",
    "gitops": "Initial GitOps proposal",
    "verification": "Release verification",
}

FAILURES = {
    "resources": (
        "The AWS infrastructure request could not be proposed or verified.",
        "Check the resource workflow step. An authorised approver can use `/retry` after correction.",
    ),
    "validation": (
        "The service request did not pass validation.",
        "Check the service request form. Ask an authorised approver to retry after correction; do not change an already validated request.",
    ),
    "progress": (
        "The verified progress record could not be read or updated.",
        "Check the workflow run and original request; do not overwrite completed progress. An authorised approver can retry after the issue is resolved.",
    ),
    "repository": (
        "Repository creation, access or ownership could not be verified.",
        "Check the workflow run and repository ownership. Ask an authorised approver to use `/retry` after the problem is resolved.",
    ),
    "source": (
        "Starter source generation, publishing or verification did not complete.",
        "Check the workflow run for the failed source step. Ask an authorised approver to use `/retry` after correction.",
    ),
    "governance": (
        "Squad access or repository protections could not be applied.",
        "Check the setup run. A missing squad team, a failed first CI run or a missing App permission are the usual causes. An authorised approver can use `/retry` after correction.",
    ),
    "team": (
        "Team ownership could not be verified.",
        "Check repository team ownership before asking an authorised approver to use `/retry`.",
    ),
    "setup": (
        "Service repository setup did not complete.",
        "Check the failed workflow step, then ask an authorised approver to use `/retry`.",
    ),
    "gitops": (
        "The initial GitOps proposal could not be created or verified.",
        "Check the workflow run, published image reference and GitOps validation. Resume the GitOps proposal after correction.",
    ),
    "verification": (
        "The in-cluster release checks did not pass.",
        "Open the linked check run for the failed check and its diagnostics, fix the service or its request, and release again.",
    ),
    "url_dns": (
        "The service's public host name still does not resolve.",
        "Check that its Ingress exists in the GitOps values and that ExternalDNS is running and owns the project zone. The URL is checked again after each release.",
    ),
    "url_certificate": (
        "The service's HTTPS certificate is not valid.",
        "Check that the Let's Encrypt ClusterIssuer is active and the service's Certificate is Ready in cert-manager. The URL is checked again after each release.",
    ),
    "url_routing": (
        "The service's URL does not return a healthy answer through the load balancer.",
        "Check that Traefik routes the host and that the service answers on /healthz. The URL is checked again after each release.",
    ),
}

# Accept only the shared dashboard's HTTPS origin or applications page.
# Never publish URL credentials, query strings, fragments or arbitrary paths.
HOST = re.compile(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def dashboard_url(value):
    if not value or any(character.isspace() for character in value):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or not HOST.fullmatch(parsed.hostname)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/", "/applications", "/applications/")
            or parsed.port not in (None, 443)
            or parsed.netloc not in (parsed.hostname, f"{parsed.hostname}:443")
        ):
            return None
    except ValueError:
        return None
    return f"https://{parsed.netloc}/applications"


def verified_steps(progress):
    """Use only known steps with validated references."""
    entries = progress.get("steps")
    if not isinstance(entries, dict) or set(entries) - set(REFERENCE_PATTERNS):
        raise ValueError("Invalid request status")
    completed = {}
    for step, entry in entries.items():
        if not isinstance(entry, dict) or set(entry) != {"status", "reference"}:
            raise ValueError("Invalid request status")
        if entry["status"] == "pending" and entry["reference"] is None:
            continue
        if entry["status"] != "succeeded":
            raise ValueError("Invalid request status")
        validate_reference(step, entry["reference"])
        completed[step] = entry["reference"]
    return completed


def next_action(done):
    if "request_validated" not in done:
        return "Complete and approve the service request."
    # governance_applied (TEAMBRAVO-113) is not required here: setup stops
    # before the infrastructure request when it fails, and older requests
    # created before it was added must still show their next step.
    if not {"repository_created", "source_published", "team_recorded"} <= done.keys():
        return "Wait for repository setup to finish. If it fails, an authorised approver can use `/retry`."
    if "image_published" not in done:
        # Requests from before TEAMBRAVO-109 recorded a separate ECR request step.
        if not {"resource_request_created", "ecr_request_created"} & done.keys():
            return "Wait for the AWS infrastructure request to be proposed."
        if "infrastructure_applied" not in done:
            return "Review and merge the AWS infrastructure PR. Once Resources Apply succeeds, the platform starts the first image publish automatically. PR creation alone does not create ECR."
        return "Infrastructure is applied and the service repository's CI was started to publish the first image. If it fails, check the CI run in the service repository."
    if "gitops_pr_created" not in done:
        return "Propose initial GitOps values using the verified image digest."
    if "dev_url_ready" in done:
        live = f"Your service is live in dev at {done['dev_url_ready']}"
        if "prod_url_ready" in done:
            live += f" and in prod at {done['prod_url_ready']}"
        return live + "."
    return "Review the initial GitOps PR if still open. After merge, use Argo CD to check sync and health. PR creation alone does not confirm deployment."


def render_status(issue, progress, phase, outcome, reason, run_id, dashboard="", waiting=None):
    if (
        waiting is not None and waiting not in WAITING
    ) or (
        not isinstance(issue, int) or isinstance(issue, bool) or issue < 1
        or progress.get("issue") != issue
        or phase not in PHASES
        or outcome not in {"in_progress", "success", "failure", "cancelled"}
        or reason not in FAILURES
        or not re.fullmatch(r"[1-9][0-9]*", str(run_id))
    ):
        raise ValueError("Invalid request status")

    done = verified_steps(progress)
    status = {
        "in_progress": "In progress",
        "success": "Step finished — see next action",
        "failure": "Action required",
        "cancelled": "Workflow cancelled",
    }[outcome]

    lines = [
        MARKER,
        "## Service request status",
        f"**Status:** {status}",
        f"**Latest stage:** {PHASES[phase]}",
        "",
        "| Step | Progress | Reference |",
        "| --- | --- | --- |",
    ]
    for step, label in LABELS.items():
        if step in OPTIONAL_STEPS and step not in done:
            continue
        reference = done.get(step)
        if reference is None:
            lines.append(f"| {label} | Pending | — |")
            continue
        if step == "request_validated":
            display = "Verified"
        elif step == "team_recorded":
            display = f"`{reference.removeprefix('team:')}`"
        elif step == "image_published":
            display = "Verified image digest"
        elif step in ("dev_url_ready", "prod_url_ready"):
            display = f"[{reference}]({reference})"
        else:
            display = f"[Open]({reference})"
        lines.append(f"| {label} | Recorded | {display} |")

    lines.extend(["", "### Next action"])
    if outcome == "failure":
        failure, action = FAILURES[reason]
        lines.extend([f"**Reason:** {failure}", "", action])
    elif outcome == "cancelled":
        lines.append("The workflow was cancelled. Review the saved steps and ask an authorised approver to use `/retry` to resume incomplete setup.")
    elif waiting is not None:
        lines.append(WAITING[waiting])
    else:
        lines.append(next_action(done))

    lines.extend(["", "### Deployment dashboard"])
    dashboard = dashboard_url(dashboard)
    if dashboard:
        lines.append(f"[Argo CD applications]({dashboard})")
    else:
        lines.extend([
            "[Open Argo CD locally](https://localhost:8080)",
            f"With approved cluster access, follow the [Argo CD access instructions](https://github.com/{REPOSITORY}/blob/main/kubernetes/argocd/README.md) and start the documented loopback-only port forward first. The cluster must be running.",
            "Shared Argo CD URL is not configured; the local dashboard requires your approved access and port forward.",
        ])

    if {"repository_created", "team_recorded"} <= done.keys():
        service = done["repository_created"].rsplit("/", 1)[-1]
        team = done["team_recorded"].removeprefix("team:")
        lines.append(f"Look for `{team}-{service}-dev` and, if requested, `{team}-{service}-prod`.")
    lines.extend([
        "A GitOps PR is not proof of a synced or healthy application.",
        "",
        f"[Latest workflow run](https://github.com/{REPOSITORY}/actions/runs/{run_id})",
    ])
    return "\n".join(lines)


def find_status(issue):
    endpoint = f"repos/{REPOSITORY}/issues/{issue}/comments"
    matches = []
    page = 1
    while True:
        comments = github_api(f"{endpoint}?per_page=100&page={page}")
        for comment in comments:
            if (
                (comment.get("user") or {}).get("login") == BOT_LOGIN
                and (comment.get("body") or "").startswith(MARKER + "\n")
            ):
                matches.append(comment)
        if len(comments) < 100:
            break
        page += 1
    if len(matches) > 1:
        raise ValueError("Multiple status comments")
    return matches[0] if matches else None


def update_status(issue, phase, outcome, reason, run_id, dashboard="", waiting=None):
    if not isinstance(issue, int) or isinstance(issue, bool) or issue < 1:
        raise ValueError("Invalid issue")
    comment = find_status(issue)
    # Fetch the machine-readable progress immediately before rendering.
    progress = read_progress(issue)
    if phase == "gitops" and not {"request_validated", "repository_created"} <= verified_steps(progress).keys():
        raise ValueError("GitOps status requires an existing verified service request")
    body = render_status(issue, progress, phase, outcome, reason, run_id, dashboard, waiting)
    if comment is None:
        github_api(f"repos/{REPOSITORY}/issues/{issue}/comments", method="POST", payload={"body": body})
    elif comment["body"] != body:
        comment_id = comment["id"]
        if not isinstance(comment_id, int) or isinstance(comment_id, bool) or comment_id < 1:
            raise ValueError("Invalid status comment")
        github_api(f"repos/{REPOSITORY}/issues/comments/{comment_id}", method="PATCH", payload={"body": body})
    return body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issue", type=int)
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("outcome", choices=("in_progress", "success", "failure", "cancelled"))
    parser.add_argument("reason", choices=FAILURES)
    args = parser.parse_args()
    try:
        if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY:
            raise ValueError("Wrong repository")
        update_status(args.issue, args.phase, args.outcome, args.reason,
                      os.environ["GITHUB_RUN_ID"], os.environ.get("ARGOCD_DASHBOARD_URL", ""))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.CalledProcessError):
        parser.exit(1, "Error: Could not update service request status. Check the workflow run.\n")
    print("Service request status updated.")


if __name__ == "__main__":
    main()
