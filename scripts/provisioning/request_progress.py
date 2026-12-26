#!/usr/bin/env python3

"""Persist verified service provisioning progress against a GitHub issue."""

import argparse
import json
import re
import subprocess


REPOSITORY = "golden-path-teambravo/golden-path"
BOT_LOGIN = "github-actions[bot]"
MARKER = "<!-- linkly-request-progress:v1 -->"

SERVICE = r"[a-z](?:[a-z0-9]|-(?=[a-z0-9])){2,39}"
ORG_URL = re.escape("https://github.com/golden-path-teambravo")
TEAMS = r"(?:accounts|analytics|growth|integrations|links|mobile)"

REFERENCE_PATTERNS = {
    "request_validated": r"sha256:[a-f0-9]{64}",

    "repository_created":
        rf"{ORG_URL}/{SERVICE}",

    "source_published":
        rf"{ORG_URL}/{SERVICE}/commit/[a-f0-9]{{40}}",

    "team_recorded":
        r"team:(accounts|analytics|growth|integrations|links|mobile)",

    # Squad write access and main-branch protections applied (TEAMBRAVO-113).
    "governance_applied":
        rf"{ORG_URL}/{SERVICE}/settings/branches",

    "ecr_request_created":
        rf"{ORG_URL}/golden-path/(issues|pull)/[1-9][0-9]*",

    "resource_request_created":
        rf"{ORG_URL}/golden-path/pull/[1-9][0-9]*",

    # The Resources Apply run that applied the request's infrastructure (TEAMBRAVO-112).
    "infrastructure_applied":
        rf"{ORG_URL}/golden-path/actions/runs/[1-9][0-9]*",

    "image_published":
        r"[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/"
        r"linkly/[a-z0-9-]+@sha256:[a-f0-9]{64}",

    "gitops_pr_created":
        rf"{ORG_URL}/golden-path-gitops/pull/[1-9][0-9]*",

    # The first passing check runs from the in-cluster deploy verifier, on
    # the GitOps release commit (TEAMBRAVO-116, TEAMBRAVO-117).
    "deployment_verified":
        rf"{ORG_URL}/golden-path-gitops/runs/[1-9][0-9]*",

    "access_verified":
        rf"{ORG_URL}/golden-path-gitops/runs/[1-9][0-9]*",

    # The service's public URL answered over verified HTTPS from outside the
    # cluster (TEAMBRAVO-121). Only the squad-owned host of that service.
    "dev_url_ready":
        rf"https://{SERVICE}\.{TEAMS}\.dev\.project-hub\.click/",

    "prod_url_ready":
        rf"https://{SERVICE}\.{TEAMS}\.project-hub\.click/",
}


def github_api(endpoint, method="GET", payload=None):
    """Call GitHub using the workflow's existing token."""

    command = ["gh", "api", "--method", method, endpoint]

    if payload is not None:
        command.extend(["--input", "-"])

    result = subprocess.run(
        command,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
        check=True,
    )

    return json.loads(result.stdout)


def validate_reference(step, reference):
    """Accept only recognised steps and safe output references."""

    if step not in REFERENCE_PATTERNS:
        raise ValueError("Unknown provisioning step")

    if not isinstance(reference, str) or not re.fullmatch(
        REFERENCE_PATTERNS[step], reference
    ):
        raise ValueError("Invalid progress reference")


def empty_progress(issue):
    """Return the initial progress state."""

    return {
        "version": 1,
        "issue": issue,
        "steps": {},
    }


def find_progress(issue):
    """Find the authenticated automation's progress comment."""

    if issue < 1:
        raise ValueError("Invalid issue number")

    endpoint = f"repos/{REPOSITORY}/issues/{issue}/comments"

    matches = []
    page = 1

    while True:
        comments = github_api(
            f"{endpoint}?per_page=100&page={page}"
        )

        for comment in comments:
            author = comment.get("user") or {}
            body = comment.get("body") or ""

            if (
                author.get("login") == BOT_LOGIN
                and body.startswith(MARKER)
            ):
                matches.append(comment)

        if len(comments) < 100:
            break

        page += 1

    if not matches:
        return None, empty_progress(issue)

    if len(matches) != 1:
        raise ValueError("Multiple progress comments found")

    comment = matches[0]
    body = comment["body"]

    prefix = MARKER + "\n```json\n"
    suffix = "\n```"

    if not body.startswith(prefix) or not body.endswith(suffix):
        raise ValueError("Malformed progress comment")

    state = json.loads(body[len(prefix):-len(suffix)])

    if (
        not isinstance(state, dict)
        or set(state) != {"version", "issue", "steps"}
        or state.get("version") != 1
        or state.get("issue") != issue
        or not isinstance(state.get("steps"), dict)
    ):
        raise ValueError("Invalid progress state")

    for step, entry in state["steps"].items():
        if (
            not isinstance(entry, dict)
            or set(entry) != {"status", "reference"}
            or entry.get("status") != "succeeded"
        ):
            raise ValueError("Invalid recorded step status")

        validate_reference(step, entry.get("reference"))

    return comment["id"], state


def read_progress(issue):
    """Return completed and outstanding steps."""

    _, state = find_progress(issue)

    return {
        "version": state["version"],
        "issue": issue,
        "steps": {
            step: state["steps"].get(
                step,
                {"status": "pending", "reference": None},
            )
            for step in REFERENCE_PATTERNS
        },
    }


def record_success(issue, step, reference):
    """Persist a step only after it has succeeded."""

    validate_reference(step, reference)

    comment_id, state = find_progress(issue)

    entry = {
        "status": "succeeded",
        "reference": reference,
    }

    existing = state["steps"].get(step)

    if existing is not None:
        if existing != entry:
            raise ValueError(
                "Refusing to overwrite a completed step"
            )

        return state

    state["steps"][step] = entry

    body = (
        MARKER
        + "\n```json\n"
        + json.dumps(state, indent=2)
        + "\n```"
    )

    payload = {"body": body}

    if comment_id is None:
        github_api(
            f"repos/{REPOSITORY}/issues/{issue}/comments",
            method="POST",
            payload=payload,
        )
    else:
        github_api(
            f"repos/{REPOSITORY}/issues/comments/{comment_id}",
            method="PATCH",
            payload=payload,
        )

    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)

    commands = parser.add_subparsers(
        dest="command", required=True
    )

    read = commands.add_parser("read")
    read.add_argument("issue", type=int)

    record = commands.add_parser("record")
    record.add_argument("issue", type=int)
    record.add_argument("step")
    record.add_argument("reference")

    args = parser.parse_args()

    try:
        if args.command == "read":
            result = read_progress(args.issue)
        else:
            result = record_success(
                args.issue,
                args.step,
                args.reference,
            )

        print(json.dumps(result, indent=2))

    except (ValueError, KeyError, OSError):
        parser.exit(1, "Error: Invalid provisioning progress\n")

    except subprocess.CalledProcessError:
        parser.exit(1, "Error: GitHub API request failed\n")


if __name__ == "__main__":
    main()