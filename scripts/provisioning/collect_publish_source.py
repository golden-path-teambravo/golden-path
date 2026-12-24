"""Collect GitHub evidence for service image verification."""

import json
import subprocess

from scripts.provisioning.verify_service_image import (
    REPOSITORY,
    SHA,
    require,
)


def github_api(endpoint, *, paginate=False):
    """Read GitHub JSON using the caller's configured gh authentication."""
    command = ["gh", "api", endpoint]
    if paginate:
        command.extend(["--paginate", "--slurp"])

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"GitHub lookup failed: {endpoint}")

    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ValueError("GitHub returned invalid JSON") from error


def github_items(endpoint, field):
    """Read every page and reject malformed collection responses."""
    pages = github_api(endpoint, paginate=True)
    require(isinstance(pages, list) and bool(pages), "Invalid GitHub pages")

    items = []
    for page in pages:
        require(isinstance(page, dict), "Invalid GitHub page")
        values = page.get(field)
        require(isinstance(values, list), f"Missing GitHub {field}")
        require(
            all(isinstance(item, dict) for item in values),
            f"Invalid GitHub {field}",
        )
        items.extend(values)

    return items


def positive_integer(value):
    """Accept positive integer IDs, excluding booleans."""
    return type(value) is int and value > 0


def collect_publish_source(
    *,
    service,
    manifest,
    source_run_id=None,
    source_run_attempt=None,
):
    """Return verifier inputs, or None when reconciliation finds no runs.

    Explicit notifications must identify both a run and an attempt.
    Returned evidence still requires verify_service_image(), including
    ECR verification, before any GitOps update.
    """
    identity = REPOSITORY.fullmatch(
        manifest.get("github_repository", "")
    )
    require(identity is not None, "Invalid repository identity")

    _, repository_name, _ = identity.groups()
    require(repository_name == service, "Repository does not match service")

    explicit = source_run_id is not None or source_run_attempt is not None
    if explicit:
        require(
            positive_integer(source_run_id)
            and positive_integer(source_run_attempt),
            "Notification requires a positive run ID and attempt",
        )

    repository = f"golden-path-teambravo/{repository_name}"
    prefix = f"repos/{repository}"

    reference = github_api(f"{prefix}/git/ref/heads/main")
    require(isinstance(reference, dict), "Invalid main reference")
    main_sha = (reference.get("object") or {}).get("sha")
    require(
        isinstance(main_sha, str) and SHA.fullmatch(main_sha) is not None,
        "Invalid main commit",
    )

    workflow = github_api(f"{prefix}/actions/workflows/ci.yml")
    require(isinstance(workflow, dict), "Invalid CI workflow")
    workflow_id = workflow.get("id")
    require(positive_integer(workflow_id), "Invalid CI workflow ID")

    # Include pending and failed runs. Never fall back to an older success.
    runs = github_items(
        f"{prefix}/actions/workflows/{workflow_id}/runs"
        f"?branch=main&head_sha={main_sha}&per_page=100",
        "workflow_runs",
    )

    if not runs:
        require(not explicit, "Source run cannot be verified")
        return None

    for run in runs:
        require(
            positive_integer(run.get("id"))
            and positive_integer(run.get("run_number"))
            and positive_integer(run.get("run_attempt"))
            and run.get("workflow_id") == workflow_id
            and run.get("head_sha") == main_sha
            and run.get("head_branch") == "main",
            "Invalid workflow run listing",
        )

    latest_run = max(runs, key=lambda run: run["run_number"])
    run_id = source_run_id if explicit else latest_run["id"]

    run = github_api(f"{prefix}/actions/runs/{run_id}")
    require(
        isinstance(run, dict)
        and run.get("id") == run_id
        and positive_integer(run.get("run_attempt")),
        "Invalid source run",
    )

    attempt = run["run_attempt"]
    if explicit:
        require(
            attempt == source_run_attempt,
            "Source run attempt has been superseded",
        )

    jobs = github_items(
        f"{prefix}/actions/runs/{run_id}/attempts/{attempt}/jobs"
        "?per_page=100",
        "jobs",
    )

    return {
        "service": service,
        "manifest": manifest,
        "main_sha": main_sha,
        "workflow_id": workflow_id,
        "run": run,
        "latest_run": latest_run,
        "jobs": jobs,
    }
