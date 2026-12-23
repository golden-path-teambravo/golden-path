"""Verify all unapplied resource changes, including earlier refused applies."""
import json
import os
import re
import subprocess
from pathlib import Path

from scripts.provisioning.request_progress import github_api

# Must match the push paths in terraform-resources.yml: every change the workflow
# can apply needs its approval checked.
PATHS = ["terraform/resources", "terraform/modules/queue", "terraform/modules/bucket",
         "terraform/modules/ecr", "terraform/modules/service-access",
         ".github/workflows/terraform-resources.yml"]

def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def pending_commits(baseline, head):
    if not re.fullmatch(r"[a-f0-9]{40}", baseline) or not re.fullmatch(r"[a-f0-9]{40}", head):
        raise ValueError("Invalid apply commit")
    subprocess.run(["git", "merge-base", "--is-ancestor", baseline, head], check=True)
    return git("rev-list", "--first-parent", "--reverse", f"{baseline}..{head}", "--", *PATHS).splitlines()


def main():
    repo, head = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    runs = github_api(f"repos/{repo}/actions/workflows/terraform-resources.yml/runs?branch=main&status=success&per_page=100")
    baseline = None
    for run in runs["workflow_runs"]:
        if run["event"] not in ("push", "workflow_dispatch") or run["head_branch"] != "main":
            continue
        jobs = github_api(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")
        if any(job["name"] == "Resources Apply" and job["conclusion"] == "success" for job in jobs["jobs"]):
            baseline = run["head_sha"]
            break
    if baseline is None:
        raise SystemExit("No successful Resources Apply baseline found; stop for administrator review.")
    commits = pending_commits(baseline, head)
    # Preserve the existing final-head review check even on a recovery/no-change run.
    for commit in dict.fromkeys([head, *commits]):
        print(f"Checking independent approval for {commit}", flush=True)
        script = Path(__file__).resolve().parents[1] / "verify-resource-approval.sh"
        subprocess.run(["bash", str(script)], env={**os.environ, "GITHUB_SHA": commit}, check=True)


if __name__ == "__main__":
    main()
