#!/usr/bin/env python3
"""Check that a GitOps pull request only changes one service's dev image digest (TEAMBRAVO-115).

The dev image update workflow runs this after it opens or updates the pull
request. Only when every check passes does the separate approver App approve
the exact head commit and turn on auto-merge. Anything else (a new service, a
prod file, another field, another file, a different author or branch) stops
the job and leaves the pull request for a person to review.

Prints `pr_number=` and `head_sha=` lines for $GITHUB_OUTPUT.
"""

import argparse
import base64
import copy
import json
import re
import subprocess
import sys

import yaml

GITOPS_REPO = "golden-path-teambravo/golden-path-gitops"
GITOPS_BOT = "teambravo-gitops[bot]"
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
SHA = re.compile(r"[a-f0-9]{40}")


def github_api(endpoint):
    """Run an authenticated GitHub API GET request."""

    result = subprocess.run(
        ["gh", "api", endpoint],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def values_path(team, service):
    return f"services/{team}/{service}/values-dev.yaml"


def check_pull_request(pr, team, service):
    """The pull request is the automation's own open dev update for this service."""

    problems = []

    if pr.get("state") != "open":
        problems.append("it is not open")
    if pr.get("draft"):
        problems.append("it is a draft")
    if (pr.get("user") or {}).get("login") != GITOPS_BOT:
        problems.append(f"it was not opened by {GITOPS_BOT}")
    if (pr.get("base") or {}).get("ref") != "main":
        problems.append("it does not target main")

    head = pr.get("head") or {}
    if head.get("ref") != f"ci/image-{team}-{service}":
        problems.append(f"its branch is not ci/image-{team}-{service}")
    if (head.get("repo") or {}).get("full_name") != GITOPS_REPO:
        problems.append("its branch is not in the GitOps repository")
    if not SHA.fullmatch(str(head.get("sha", ""))):
        problems.append("its head commit is missing")

    if problems:
        raise ValueError(f"Not an automatic dev image update: {'; '.join(problems)}.")


def check_files(files, team, service):
    """Exactly one file changes: this service's existing dev values file."""

    path = values_path(team, service)
    changed = [(f.get("filename"), f.get("status")) for f in files]

    if changed != [(path, "modified")]:
        raise ValueError(
            f"Expected only a change to the existing {path}; found {changed}."
        )


def check_values(base_text, head_text, digest):
    """The only difference is image.digest, set to the published digest."""

    base = yaml.safe_load(base_text)
    head = yaml.safe_load(head_text)

    for name, values in (("main", base), ("pull request", head)):
        if not isinstance(values, dict) or not isinstance(values.get("image"), dict):
            raise ValueError(f"The {name} values file has no image section.")

    if head["image"].get("digest") != digest:
        raise ValueError("The pull request does not set the published digest.")

    if base["image"].get("digest") == digest:
        raise ValueError("main already has this digest; nothing to approve.")

    expected = copy.deepcopy(base)
    expected["image"]["digest"] = digest

    if head != expected:
        raise ValueError("The pull request changes more than image.digest.")


def verify(pr_number, team, service, digest, api=None):
    """Run every check and return the head commit that was checked."""

    api = api or github_api

    for name in (team, service):
        if not NAME.fullmatch(name):
            raise ValueError("Invalid team or service name.")
    if not DIGEST.fullmatch(digest):
        raise ValueError("Invalid image digest.")
    if not re.fullmatch(r"[0-9]+", str(pr_number)):
        raise ValueError("Invalid pull request number.")

    pr = api(f"repos/{GITOPS_REPO}/pulls/{pr_number}")
    check_pull_request(pr, team, service)

    head_sha = pr["head"]["sha"]
    base_sha = pr["base"]["sha"]

    files = api(f"repos/{GITOPS_REPO}/pulls/{pr_number}/files?per_page=100")
    check_files(files, team, service)

    path = values_path(team, service)

    def read(ref):
        result = api(f"repos/{GITOPS_REPO}/contents/{path}?ref={ref}")
        return base64.b64decode(result["content"]).decode("utf-8")

    check_values(read(base_sha), read(head_sha), digest)

    # The approval is for this commit only. If the branch moved while we
    # checked, stop: the next run checks the new commit.
    if api(f"repos/{GITOPS_REPO}/pulls/{pr_number}")["head"]["sha"] != head_sha:
        raise ValueError("The pull request changed while it was being checked.")

    return head_sha


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pr", required=True)
    parser.add_argument("--team", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--digest", required=True)
    args = parser.parse_args(argv)

    try:
        head_sha = verify(args.pr, args.team, args.service, args.digest)
    except (ValueError, KeyError, subprocess.CalledProcessError, yaml.YAMLError) as error:
        print(f"Error: {error} The pull request is left for human review.", file=sys.stderr)
        return 1

    print(f"pr_number={args.pr}")
    print(f"head_sha={head_sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
