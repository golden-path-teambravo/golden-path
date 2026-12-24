"""Prepare service publishing evidence for the image-sync workflow."""

import argparse
import json
import re
from pathlib import Path

from scripts.provisioning.collect_publish_source import (
    collect_publish_source,
    positive_integer,
)
from scripts.provisioning.service_request import TEAMS
from scripts.provisioning.verify_service_image import REPOSITORY, require

POSITIVE_ID = re.compile(r"[1-9][0-9]*")


def parse_notification(repository, run_id, attempt):
    """Accept either a complete notification or empty reconciliation inputs."""
    supplied = (repository, run_id, attempt)

    if not any(supplied):
        return None, None

    require(
        all(supplied),
        "Notification requires repository, run ID and attempt",
    )
    require(
        POSITIVE_ID.fullmatch(run_id) is not None
        and POSITIVE_ID.fullmatch(attempt) is not None,
        "Notification run ID and attempt must be positive integers",
    )
    return int(run_id), int(attempt)


def select_sources(manifests, source_repository=""):
    """Select only repositories represented by valid service manifests."""
    selected = []

    for service, manifest in sorted(manifests.items()):
        require(isinstance(manifest, dict), "Invalid service manifest")

        # Preserve the existing exclusion of services without a request.
        if manifest.get("request_issue") is None:
            continue

        require(
            positive_integer(manifest["request_issue"]),
            "Invalid service request issue",
        )
        require(manifest.get("team") in TEAMS, "Invalid service team")

        repository_identity = manifest.get("github_repository")
        require(
            isinstance(repository_identity, str),
            "Invalid repository identity",
        )
        identity = REPOSITORY.fullmatch(repository_identity)
        require(identity is not None, "Invalid repository identity")
        require(
            identity.group(2) == service,
            "Manifest filename does not match repository",
        )

        repository = f"golden-path-teambravo/{service}"
        if not source_repository or source_repository == repository:
            selected.append((service, manifest))

    if source_repository:
        require(
            len(selected) == 1,
            "Notification repository is not a registered service",
        )

    return selected


def prepare(
    manifests,
    *,
    source_repository="",
    source_run_id="",
    source_run_attempt="",
):
    """Reconcile all services while verifying any notifying source explicitly."""
    run_id, attempt = parse_notification(
        source_repository,
        source_run_id,
        source_run_attempt,
    )

    # Reject an unknown notifying repository before performing any lookup.
    select_sources(manifests, source_repository)
    selected = select_sources(manifests)
    evidence = []

    for service, manifest in selected:
        notified = (
            source_repository == f"golden-path-teambravo/{service}"
        )
        item = collect_publish_source(
            service=service,
            manifest=manifest,
            source_run_id=run_id if notified else None,
            source_run_attempt=attempt if notified else None,
        )
        if item is None:
            continue

        run = item["run"]
        succeeded = (
            run.get("status") == "completed"
            and run.get("conclusion") == "success"
        )
        published = any(
            job.get("name") == "publish / Publish Accepted Image"
            and job.get("status") == "completed"
            and job.get("conclusion") == "success"
            for job in item["jobs"]
        )

        if notified:
            require(
                succeeded and published,
                "Notified publishing run did not succeed",
            )
        elif not (succeeded and published):
            continue

        evidence.append(item)

    return evidence


def load_manifests(directory):
    """Read the platform's registered service manifests."""
    require(directory.is_dir(), "Service manifest directory does not exist")
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(directory.glob("*.json"))
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest-dir",
        type=Path,
        default=Path("terraform/resources/services"),
    )
    parser.add_argument("--source-repository", default="")
    parser.add_argument("--source-run-id", default="")
    parser.add_argument("--source-run-attempt", default="")
    args = parser.parse_args()

    try:
        evidence = prepare(
            load_manifests(args.manifest_dir),
            source_repository=args.source_repository,
            source_run_id=args.source_run_id,
            source_run_attempt=args.source_run_attempt,
        )
    except (ValueError, RuntimeError, OSError) as error:
        parser.exit(1, f"Image source lookup failed: {error}\n")

    print(json.dumps(evidence, separators=(",", ":")))


if __name__ == "__main__":
    main()
