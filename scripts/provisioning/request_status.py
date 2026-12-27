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

# Who has to act next, in plain words (TEAMBRAVO-123). Never "the platform
# team": it hands over and leaves, and squads run the golden path without it.
# Approvals come from the agreed SERVICE_REQUEST_APPROVERS list.
AUTOMATIC = "Nobody. The platform is doing this step automatically."
PLATFORM = "Whoever looks after the platform in your organisation. You do not need to change anything yet."
APPROVER = "An approver from the agreed approver list (not you)."
SQUAD = "You and your squad."
LIVE = "Nobody. Your service is running."

FAILURE_OWNERS = {
    "validation": "You, the person who requested this service. Fix the request form, then ask an approver from the agreed list to retry.",
    "verification": SQUAD,
    "url_routing": "You and your squad first: check that your service answers on /healthz. If it does, whoever looks after the platform.",
}

# Where to look first when a step fails. Never raw logs or API responses.
RUN_LOGS = "The latest workflow run, linked at the bottom of this comment. Open the step with a red cross next to it."
FAILURE_PLACES = {
    "validation": "Your answers in the request form at the top of this issue. The latest workflow run, linked at the bottom of this comment, names the field that failed.",
    "governance": "The latest workflow run, linked at the bottom of this comment. Open the step called Apply Repository Protections or Grant Squad Team Access.",
    "verification": "The failed deploy check on the GitOps release, your service's logs (`kubectl logs`) and the service health dashboard below.",
    "url_dns": "Nothing in your service. Whoever looks after the platform checks ExternalDNS and the project's DNS zone.",
    "url_certificate": "Nothing in your service. Whoever looks after the platform checks cert-manager and the Let's Encrypt issuer.",
    "url_routing": "Your service's logs (`kubectl logs`) and the service health dashboard below. If the service is healthy, whoever looks after the platform checks Traefik.",
}

# How to get to prod today (TEAMBRAVO-118 will make this one action).
PROD_RELEASE = (
    "If you asked for prod, release it from the golden-path Actions tab with the "
    "**Promote Dev Image to Prod** workflow: give your team, service name, the image digest "
    "running in dev and the link from the *Deployment verified* row. An approver from the agreed list "
    "(not you) must approve the prod PR."
)

# One extra comment that mentions the requester, posted once per state change,
# because GitHub does not notify anyone when a comment is edited. The status
# comment records a state only after its notice was delivered, so a failed
# notice is tried again on the next update.
NOTICE_MARKER = "<!-- linkly-request-notice:v1 -->"
# The status comment ends with the last delivered state and how many notices have
# been delivered. Each notice carries the number it was sent as, so a notice that
# was posted when the status update then failed is found again on retry.
NOTICE_STATE = re.compile(r"<!-- linkly-request-notice-state:([a-z_-]+):([0-9]+) -->\Z")
NOTICE_FOR = "<!-- linkly-request-notice-for:{number}:{state} -->"
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")

# Shared Linkly Service Overview dashboard (TEAMBRAVO-88).
GRAFANA_DASHBOARD = "linkly-service-overview"

# Accept only the shared dashboard's HTTPS origin or applications page.
# Never publish URL credentials, query strings, fragments or arbitrary paths.
HOST = re.compile(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def safe_origin(value, paths):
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
            or parsed.path not in paths
            or parsed.port not in (None, 443)
            or parsed.netloc not in (parsed.hostname, f"{parsed.hostname}:443")
        ):
            return None
    except ValueError:
        return None
    return f"https://{parsed.netloc}"


def dashboard_url(value):
    origin = safe_origin(value, ("", "/", "/applications", "/applications/"))
    return f"{origin}/applications" if origin else None


def grafana_url(value, team, service, environment):
    """Link straight to the service on the shared dashboard. Team and service
    come from verified progress references, so they are always plain names."""
    origin = safe_origin(value, ("", "/")) or "http://localhost:3000"
    return (f"{origin}/d/{GRAFANA_DASHBOARD}?var-team={team}&var-environment={environment}"
            f"&var-namespace={team}-{environment}&var-service={service}")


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


def next_owner(done):
    """Who acts next. Follows the same order as next_action."""
    if "request_validated" not in done:
        return "You fill in the request form, then an approver from the agreed list approves it."
    if not {"repository_created", "source_published", "team_recorded"} <= done.keys():
        return AUTOMATIC
    if "image_published" not in done:
        if {"resource_request_created", "ecr_request_created"} & done.keys() and "infrastructure_applied" not in done:
            return APPROVER
        return AUTOMATIC
    if "gitops_pr_created" not in done:
        return AUTOMATIC
    if "prod_url_ready" in done:
        return LIVE
    if {"dev_url_ready", "deployment_verified"} & done.keys():
        return "Nobody for dev. For prod, you start the release, then an approver from the agreed list (not you) approves it."
    # A new service's first GitOps PR is never approved automatically (TEAMBRAVO-115 covers
    # later dev image updates only), so a person reviews and merges it.
    return "An approver from the agreed approver list (not you) reviews and merges the first GitOps PR."


def notice_state(done, outcome, reason):
    """The state the requester is told about, or None while nothing needs them."""
    if outcome == "failure":
        return f"blocked-{reason}"
    if "prod_url_ready" in done:
        return "ready-prod"
    if "dev_url_ready" in done:
        return "ready-dev"
    return None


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
            return live + f" and in prod at {done['prod_url_ready']}."
        return live + ". " + PROD_RELEASE
    if "deployment_verified" in done:
        return "Your service is deployed in dev and passed its checks in the cluster. " + PROD_RELEASE
    return ("Your first release is waiting for review. The first GitOps PR, linked in the *Initial GitOps PR* row, "
            "must be reviewed and merged by an approver. After merge, Argo CD deploys it: open the deployment "
            "dashboard below to see if it is synced and healthy. A PR on its own does not mean your service is running. "
            "After this first release, new images for dev are merged and deployed automatically.")


def render_status(issue, progress, phase, outcome, reason, run_id, dashboard="", waiting=None, grafana="",
                  notified=None, notices=0):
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

    lines.extend(["", "### What happens next"])
    if outcome == "failure":
        failure, action = FAILURES[reason]
        lines.extend([
            f"**What went wrong:** {failure}",
            "",
            f"**What to do:** {action}",
            "",
            f"**Who needs to act:** {FAILURE_OWNERS.get(reason, PLATFORM)}",
            "",
            f"**Where to look:** {FAILURE_PLACES.get(reason, RUN_LOGS)}",
        ])
    elif outcome == "cancelled":
        lines.extend([
            "The workflow was cancelled. Review the saved steps and ask an authorised approver to use `/retry` to resume incomplete setup.",
            "",
            f"**Who needs to act:** {APPROVER}",
        ])
    elif waiting is not None:
        lines.extend([WAITING[waiting], "", f"**Who needs to act:** {AUTOMATIC}"])
    else:
        lines.extend([next_action(done), "", f"**Who needs to act:** {next_owner(done)}"])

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

    named = {"repository_created", "team_recorded"} <= done.keys()
    if named:
        service = done["repository_created"].rsplit("/", 1)[-1]
        team = done["team_recorded"].removeprefix("team:")
        lines.append(f"Look for `{team}-{service}-dev` and, if requested, `{team}-{service}-prod`.")
    lines.append("A GitOps PR is not proof of a synced or healthy application.")

    if named:
        lines.extend(["", "### Service health dashboard",
                      "Ready pods, restarts, CPU and memory for your service."])
        for environment in ("dev", "prod"):
            lines.append(f"[Grafana: {service} in {environment}]({grafana_url(grafana, team, service, environment)})")
        if not safe_origin(grafana, ("", "/")):
            lines.append(
                "Shared Grafana URL is not configured. With approved cluster access, first run "
                "`kubectl -n monitoring port-forward --address 127.0.0.1 svc/monitoring-grafana 3000:80`, "
                "then open the link and sign in with the Grafana access you were given."
            )

    lines.extend([
        "",
        f"[Latest workflow run](https://github.com/{REPOSITORY}/actions/runs/{run_id})",
    ])
    if notified or notices:
        lines.extend(["", f"<!-- linkly-request-notice-state:{notified or 'none'}:{notices} -->"])
    return "\n".join(lines)


def bot_comments(issue):
    """Every comment the platform bot wrote on the issue."""
    endpoint = f"repos/{REPOSITORY}/issues/{issue}/comments"
    found, page = [], 1
    while True:
        comments = github_api(f"{endpoint}?per_page=100&page={page}")
        found += [c for c in comments if (c.get("user") or {}).get("login") == BOT_LOGIN]
        if len(comments) < 100:
            return found
        page += 1


def find_status(issue, comments=None):
    if comments is None:
        comments = bot_comments(issue)
    matches = [c for c in comments if (c.get("body") or "").startswith(MARKER + "\n")]
    if len(matches) > 1:
        raise ValueError("Multiple status comments")
    return matches[0] if matches else None


def stored_state(body):
    """(last delivered state or None, number of notices delivered) from a status comment."""
    match = NOTICE_STATE.search(body or "")
    if not match:
        return None, 0
    state = match.group(1)
    return (None if state == "none" else state), int(match.group(2))


def notice_already_posted(comments, number, state):
    """True if an earlier try posted this notice but could not save the status."""
    marker = NOTICE_FOR.format(number=number, state=state)
    return any((c.get("body") or "").startswith(NOTICE_MARKER + "\n" + marker + "\n") for c in comments)


def notice_body(login, state, done, reason, number=1):
    # Early failures (an invalid request form) happen before the service has a repository.
    service = done["repository_created"].rsplit("/", 1)[-1] if "repository_created" in done else None
    named = f"your service `{service}`" if service else "your service"
    if state == "ready-dev":
        text = f"{named} is live in dev: {done['dev_url_ready']}"
    elif state == "ready-prod":
        text = f"{named} is live in prod: {done['prod_url_ready']}"
    else:
        failure = FAILURES[reason][0]
        request = f"your service request for `{service}`" if service else "your service request"
        text = (f"{request} needs attention.\n\n"
                f"**What went wrong:** {failure}\n\n"
                f"**Who needs to act:** {FAILURE_OWNERS.get(reason, PLATFORM)}")
    return (f"{NOTICE_MARKER}\n{NOTICE_FOR.format(number=number, state=state)}\n@{login} {text}\n\n"
            "The status comment on this issue says what to do next and where to look.")


def notify_requester(issue, state, done, reason, number=1):
    """Mention the person who opened the request. Skip bots and odd logins."""
    user = github_api(f"repos/{REPOSITORY}/issues/{issue}").get("user") or {}
    login = user.get("login")
    if user.get("type") != "User" or not isinstance(login, str) or not LOGIN.fullmatch(login):
        return False
    github_api(f"repos/{REPOSITORY}/issues/{issue}/comments", method="POST",
               payload={"body": notice_body(login, state, done, reason, number)})
    return True


def update_status(issue, phase, outcome, reason, run_id, dashboard=None, waiting=None, grafana=None):
    if not isinstance(issue, int) or isinstance(issue, bool) or issue < 1:
        raise ValueError("Invalid issue")
    # Every workflow that rebuilds the status keeps the shared dashboards (Imad, #153).
    if dashboard is None:
        dashboard = os.environ.get("ARGOCD_DASHBOARD_URL", "")
    if grafana is None:
        grafana = os.environ.get("GRAFANA_DASHBOARD_URL", "")
    comments = bot_comments(issue)
    comment = find_status(issue, comments)
    # Fetch the machine-readable progress immediately before rendering.
    progress = read_progress(issue)
    if phase == "gitops" and not {"request_validated", "repository_created"} <= verified_steps(progress).keys():
        raise ValueError("GitOps status requires an existing verified service request")
    done = verified_steps(progress)
    # Tell the requester once each time they become blocked or their service goes live.
    previous, notices = stored_state(comment["body"]) if comment else (None, 0)
    state = notice_state(done, outcome, reason)
    notified = state if state and state == previous else None
    if state and state != previous:
        number = notices + 1
        if notice_already_posted(comments, number, state):
            # Posted on an earlier try whose status update failed: do not mention twice.
            notified, notices = state, number
        else:
            try:
                notify_requester(issue, state, done, reason, number)
                notified, notices = state, number
            except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
                # Not recorded as delivered, so the next update tries again. The status is still saved.
                print(f"::warning::requester notice not sent ({type(error).__name__}); retrying on the next update")
    body = render_status(issue, progress, phase, outcome, reason, run_id, dashboard, waiting, grafana,
                         notified, notices)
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
                      os.environ["GITHUB_RUN_ID"], os.environ.get("ARGOCD_DASHBOARD_URL", ""),
                      grafana=os.environ.get("GRAFANA_DASHBOARD_URL", ""))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.CalledProcessError):
        parser.exit(1, "Error: Could not update service request status. Check the workflow run.\n")
    print("Service request status updated.")


if __name__ == "__main__":
    main()
