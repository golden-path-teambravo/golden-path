#!/usr/bin/env python3
"""Decide which GitOps PR each newly published service image needs (TEAMBRAVO-108).

A service's first image gets its initial values PR. Once its values are on
GitOps main, each newer image gets an image update PR. Anything else is
skipped and reported, never forced.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from scripts.provisioning.request_progress import read_progress, record_success
from scripts.provisioning.resource_readiness import ready as resources_ready
from scripts.provisioning.service_request import NAME_PATTERN, TEAMS, validate

PLATFORM_REPO = "golden-path-teambravo/golden-path"
GITOPS_REPO = "golden-path-teambravo/golden-path-gitops"
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
IMAGE_REPOSITORY = re.compile(
    r"[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/linkly/([a-z0-9-]+)"
)


def check_image(item):
    """Reject anything that is not a well-formed image for a requested service."""
    service = item.get("service")
    repository = IMAGE_REPOSITORY.fullmatch(str(item.get("repository", "")))
    issue = item.get("issue")
    if (
        not isinstance(service, str)
        or not NAME_PATTERN.fullmatch(service)
        or item.get("team") not in TEAMS
        or not isinstance(issue, int)
        or isinstance(issue, bool)
        or issue < 1
        or not DIGEST.fullmatch(str(item.get("digest", "")))
        or repository is None
        or repository.group(1) != service
    ):
        raise ValueError(f"Invalid image record: {item!r}")


def decide(values_on_main, initial_pr_state):
    """Return initial, update or skip for one service."""
    if values_on_main:
        return "update"
    if initial_pr_state is None:
        return "initial"
    # OPEN: the first image is already waiting for review.
    # MERGED without values, or CLOSED: a person must look at it.
    return "skip"


def request_hash(config):
    """Match the hash service-repository.yml records (jq -cS . | sha256sum)."""
    text = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256((text + "\n").encode("utf-8")).hexdigest()


def gh(args, token):
    return subprocess.run(
        ["gh", *args],
        env={**os.environ, "GH_TOKEN": token},
        capture_output=True,
        text=True,
    )


def values_on_main(item, token):
    path = f"services/{item['team']}/{item['service']}/values-dev.yaml"
    result = gh(["api", f"repos/{GITOPS_REPO}/contents/{path}?ref=main", "--silent"], token)
    if result.returncode == 0:
        return True
    if "HTTP 404" in result.stderr:
        return False
    raise RuntimeError(f"Could not check GitOps values for {item['service']}")


def initial_pr_state(item, token):
    branch = f"feat/initial-values-{item['team']}-{item['service']}"
    result = gh([
        "pr", "list", "--repo", GITOPS_REPO, "--head", branch, "--base", "main",
        "--state", "all", "--json", "state", "--jq", ".[0].state // empty",
    ], token)
    if result.returncode != 0:
        raise RuntimeError(f"Could not check the initial GitOps PR for {item['service']}")
    return result.stdout.strip() or None


def approved_request(item, token):
    """Revalidate the request and confirm it is the one that was approved."""
    result = gh([
        "issue", "view", str(item["issue"]), "--repo", PLATFORM_REPO,
        "--json", "body,author",
    ], token)
    if result.returncode != 0:
        raise RuntimeError(f"Could not read request #{item['issue']}")
    issue = json.loads(result.stdout)
    config, errors = validate(issue["body"], issue["author"]["login"])
    if errors or config["service"] != item["service"] or config["team"] != item["team"]:
        raise ValueError(f"Request #{item['issue']} no longer matches {item['service']}")
    recorded = read_progress(item["issue"])["steps"]["request_validated"]["reference"]
    if recorded != request_hash(config):
        raise ValueError(f"Request #{item['issue']} changed after it was approved")
    return config


def record_image(item):
    """Save the verified image as image_published before the initial GitOps PR.

    If an image is already saved for this request, propose that one, so the
    initial PR always matches the recorded image.
    """
    published = f"{item['repository']}@{item['digest']}"
    recorded = read_progress(item["issue"])["steps"]["image_published"]["reference"]
    if recorded is None:
        record_success(item["issue"], "image_published", published)
        return item
    repository, digest = recorded.rsplit("@", 1)
    if repository != item["repository"]:
        raise ValueError(f"Request #{item['issue']} recorded an image for another repository")
    return {**item, "digest": digest}


def plan(images, gitops_token, platform_token):
    initial, updates, skipped = [], [], []
    for item in images:
        check_image(item)
        state = None
        has_values = values_on_main(item, gitops_token)
        if not has_values:
            state = initial_pr_state(item, gitops_token)
        action = decide(has_values, state)
        if action == "update":
            updates.append(item)
        elif action == "initial":
            config = approved_request(item, platform_token)
            if config.get("aws_resources") and not resources_ready(config, item["issue"]):
                skipped.append({"service": item["service"], "initial_pr": "waiting for Resources Apply"})
                continue
            image = record_image(item)
            initial.append({**image, "request_json": json.dumps(config)})
        else:
            skipped.append({"service": item["service"], "initial_pr": state})
    return initial, updates, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", help="JSON file of the newest image per service")
    args = parser.parse_args()

    images = json.loads(Path(args.images).read_text(encoding="utf-8"))
    initial, updates, skipped = plan(
        images, os.environ["GITOPS_TOKEN"], os.environ["GH_TOKEN"]
    )
    for item in skipped:
        print(f"Skipped {item['service']}: initial GitOps PR is {item['initial_pr']}.")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"initial={json.dumps(initial)}\n")
        output.write(f"updates={json.dumps(updates)}\n")
    print(f"Initial values: {len(initial)}. Image updates: {len(updates)}.")


if __name__ == "__main__":
    main()
