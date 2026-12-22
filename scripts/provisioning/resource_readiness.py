"""Keep initial GitOps deployment behind the matching successful Resources Apply."""
import argparse
import base64
import json
from pathlib import Path

from scripts.provisioning.request_progress import github_api, read_progress
from scripts.provisioning.resource_request import build_manifest

REPO = "golden-path-teambravo/golden-path"
WORKFLOW = "terraform-resources.yml"


def ready(config, issue):
    """Return False while approval/apply is pending; API errors fail closed."""
    requested = build_manifest(config, issue)
    if requested is None:
        return True
    service, expected = requested
    reference = read_progress(issue)["steps"]["resource_request_created"]["reference"]
    if reference is None:
        return False
    number = reference.rsplit("/", 1)[-1]
    pr = github_api(f"repos/{REPO}/pulls/{number}")
    if not pr.get("merged_at"):
        return False
    if pr["base"]["ref"] != "main" or pr["base"]["repo"]["full_name"] != REPO:
        raise ValueError("Resource PR targets an unexpected repository")
    path = f"terraform/resources/services/{service}.json"
    # The resource PR must contain only this request's manifest.
    files = github_api(f"repos/{REPO}/pulls/{number}/files?per_page=100")
    if [entry["filename"] for entry in files] != [path]:
        raise ValueError("Resource PR contains unexpected files")
    if not Path(path).is_file():
        return False
    current = json.loads(Path(path).read_text())
    if current != expected:
        raise ValueError("Current resource manifest does not match the approved request")
    # Only successful runs of the resource workflow are candidates, never PR plans.
    runs = github_api(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?branch=main&status=success&per_page=100")
    for run in runs["workflow_runs"]:
        if run["event"] not in ("push", "workflow_dispatch") or run["head_branch"] != "main":
            continue
        comparison = github_api(f"repos/{REPO}/compare/{pr['merge_commit_sha']}...{run['head_sha']}")
        if comparison["status"] not in ("ahead", "identical"):
            continue
        # A newer apply may include this request, but must apply exactly its manifest.
        blob = github_api(f"repos/{REPO}/contents/{path}?ref={run['head_sha']}")
        if blob.get("encoding") != "base64":
            raise ValueError("Unexpected resource manifest encoding")
        applied = json.loads(base64.b64decode(blob["content"], validate=False))
        if applied != expected:
            continue
        jobs = github_api(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100")
        if any(job["name"] == "Resources Apply" and job["conclusion"] == "success"
               for job in jobs["jobs"]):
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--issue", required=True, type=int)
    args = parser.parse_args()
    if not ready(json.loads(Path(args.request).read_text()), args.issue):
        raise SystemExit("Requested AWS resources are not ready: review/merge their PR and complete Resources Apply first.")


if __name__ == "__main__":
    main()
