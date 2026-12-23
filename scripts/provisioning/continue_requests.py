#!/usr/bin/env python3
"""Continue service requests whose AWS infrastructure was just applied (TEAMBRAVO-112).

Runs after a successful Resources Apply of GITHUB_SHA. That apply applied every
manifest in terraform/resources/services/ at this commit, so each one's ECR
repository and publishing role now exist. For each request not yet continued:

1. check the service repository is still the one its manifest trusts,
2. mark the repository ready to publish (repository variable PUBLISH_READY),
3. start the repository's CI on main, which publishes the first image, unless
   an earlier attempt already started it,
4. record infrastructure_applied in the request's progress and status.

Recorded requests, and requests whose image is already published, are skipped,
so a rerun or a manual recovery run of Terraform Resources repeats nothing. If
an earlier attempt started CI but failed before recording progress, the retry
finds that run and only records progress: publishing never starts twice.
One failing request does not stop the others; the run fails at the end.

Tokens: GH_TOKEN is the workflow token, used only for progress and status,
which trust github-actions[bot]. REPO_TOKEN is the linkly-repo-publisher App
token, scoped to the services listed by --list, with Actions and Variables
write: it is used only on the service repositories.

Usage:
  continue_requests.py --list      print the applied services, comma separated
  continue_requests.py             continue every applied request
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts.provisioning.request_progress import read_progress, record_success
from scripts.provisioning.request_status import update_status
from scripts.provisioning.resource_request import validate_repository
from scripts.provisioning.service_request import NAME_PATTERN

ORG = "golden-path-teambravo"
MANIFEST_DIR = Path("terraform/resources/services")
RUN_URL = re.compile(r"https://github\.com/golden-path-teambravo/golden-path/actions/runs/[1-9][0-9]*")
WORKFLOW = "ci.yml"


def manifests(directory=MANIFEST_DIR):
    """Return {service: manifest} for every applied manifest, validating each."""
    found = {}
    for path in sorted(Path(directory).glob("*.json")):
        service = path.stem
        manifest = json.loads(path.read_text(encoding="utf-8"))
        issue = manifest.get("request_issue") if isinstance(manifest, dict) else None
        if (
            not NAME_PATTERN.fullmatch(service)
            or not isinstance(issue, int)
            or isinstance(issue, bool)
            or issue < 1
        ):
            raise ValueError(f"Invalid manifest {path.name}")
        validate_repository(manifest.get("github_repository"), service)
        found[service] = manifest
    return found


def repo_api(endpoint, method="GET", payload=None):
    """Call GitHub with the App token. Only service repository calls use this."""
    token = os.environ.get("REPO_TOKEN")
    if not token:
        raise ValueError("REPO_TOKEN must hold the repository App token")
    command = ["gh", "api", "--method", method, endpoint]
    if payload is not None:
        command.extend(["--input", "-"])
    result = subprocess.run(
        command,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True, text=True, check=True,
        env={**os.environ, "GH_TOKEN": token},
    )
    return json.loads(result.stdout) if result.stdout.strip() else {}


def immutable_name(repository):
    return (f"{repository['owner']['login']}@{repository['owner']['id']}"
            f"/{repository['name']}@{repository['id']}")


def mark_ready(service):
    """Set PUBLISH_READY=true, creating the variable if needed (safe to repeat)."""
    endpoint = f"repos/{ORG}/{service}/actions/variables"
    payload = {"name": "PUBLISH_READY", "value": "true"}
    try:
        current = repo_api(f"{endpoint}/PUBLISH_READY")
    except subprocess.CalledProcessError as error:
        if "404" not in (error.stderr or ""):
            raise
        repo_api(endpoint, method="POST", payload=payload)
        return
    if current.get("value") != "true":
        repo_api(f"{endpoint}/PUBLISH_READY", method="PATCH", payload=payload)


def publish_already_started(service):
    """True if a platform-started CI run on main is running, queued or passed.

    Only workflow_dispatch runs are counted: the platform is what starts them.
    A run that failed or was cancelled does not count, so a retry starts a new
    one. Fails closed: if the runs cannot be listed, the API error stops this
    request before anything is started.
    """
    runs = repo_api(f"repos/{ORG}/{service}/actions/workflows/{WORKFLOW}/runs"
                    "?event=workflow_dispatch&branch=main&per_page=100")
    return any(
        run.get("status") != "completed" or run.get("conclusion") == "success"
        for run in runs.get("workflow_runs", [])
    )


def continue_request(service, manifest, run_url, run_id):
    """Continue one request. Returns what happened, for the log."""
    issue = manifest["request_issue"]
    steps = read_progress(issue)["steps"]
    done = {step for step, entry in steps.items() if entry["status"] == "succeeded"}
    if "infrastructure_applied" in done:
        return "already continued"
    if "image_published" in done:
        return "image already published"

    # Never act on a renamed, recreated or transferred repository.
    repository = repo_api(f"repos/{ORG}/{service}")
    if immutable_name(repository) != manifest["github_repository"]:
        raise ValueError("Service repository does not match its manifest")
    if repository.get("archived"):
        raise ValueError("Service repository is archived")

    mark_ready(service)
    # Progress is recorded after CI starts. If recording failed last time, CI is
    # already running or done: record progress now without starting it again.
    if publish_already_started(service):
        outcome = "publish already started"
    else:
        repo_api(f"repos/{ORG}/{service}/actions/workflows/{WORKFLOW}/dispatches",
                 method="POST", payload={"ref": "main"})
        outcome = "publish started"
    record_success(issue, "infrastructure_applied", run_url)

    # The status comment is for people; a failure here must not undo the above.
    try:
        update_status(issue, "resources", "success", "resources", run_id)
    except (ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f"::warning::{service}: status comment not updated ({type(error).__name__}).")
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list", action="store_true",
                        help="print the applied services, comma separated")
    args = parser.parse_args()

    applied = manifests()
    if args.list:
        print(",".join(applied))
        return

    run_id = os.environ.get("GITHUB_RUN_ID", "")
    run_url = os.environ.get("RUN_URL", "")
    if not RUN_URL.fullmatch(run_url) or not run_url.endswith(f"/{run_id}"):
        parser.exit(1, "Error: RUN_URL must be this Terraform Resources run.\n")

    failed = []
    for service, manifest in applied.items():
        try:
            print(f"{service}: {continue_request(service, manifest, run_url, run_id)}", flush=True)
        except (ValueError, KeyError, subprocess.CalledProcessError) as error:
            # Never print API output: it can echo request details.
            print(f"::error::{service}: could not continue its request ({type(error).__name__}: {error})"
                  if isinstance(error, ValueError) else
                  f"::error::{service}: could not continue its request ({type(error).__name__}).",
                  flush=True)
            failed.append(service)

    if failed:
        sys.exit(f"Requests not continued: {', '.join(failed)}. Fix the cause, then run Terraform Resources manually from main to retry.")


if __name__ == "__main__":
    main()
