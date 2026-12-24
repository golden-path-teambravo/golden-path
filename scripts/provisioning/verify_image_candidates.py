"""Resolve exact ECR images and verify candidates before GitOps planning."""

import argparse
import json
import re
import subprocess
from pathlib import Path

from scripts.provisioning.collect_publish_source import positive_integer
from scripts.provisioning.image_sync import check_image
from scripts.provisioning.verify_service_image import (
    AWS_ACCOUNT_ID,
    SHA,
    require,
    verify_service_image,
)

AWS_REGION = "eu-west-2"
SERVICE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# Approved publisher releases: annotated tag objects and their target commits.
APPROVED_PUBLISH_SHAS = frozenset({
    # workflows-v0.2.0
    "8a02fe13b224d4f3e15e7dca412d36ec44935fb3",
    "f266bb04ff7b9d594bca5f4208a02342b2228c1d",
    # workflows-v0.2.1
    "3c01a57e4bd7358f19551984de86cdc7f67a8718",
    "4f0720835895fa10eb468e8b4aea9b1c262f51b7",
})


def describe_image(service, tag):
    """Read exactly one image by its run-specific ECR tag."""
    result = subprocess.run(
        [
            "aws",
            "ecr",
            "describe-images",
            "--registry-id",
            AWS_ACCOUNT_ID,
            "--repository-name",
            f"linkly/{service}",
            "--image-ids",
            f"imageTag={tag}",
            "--region",
            AWS_REGION,
            "--output",
            "json",
            "--no-cli-pager",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(f"Could not resolve the ECR image for {service}")

    try:
        response = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ValueError("ECR returned invalid JSON") from error

    require(isinstance(response, dict), "Invalid ECR response")
    images = response.get("imageDetails")
    require(
        isinstance(images, list)
        and len(images) == 1
        and isinstance(images[0], dict),
        "ECR did not return exactly one image",
    )
    return images[0]


def verify_candidate(item):
    """Return the existing planner's image record after verification."""
    required = {
        "service",
        "manifest",
        "main_sha",
        "workflow_id",
        "run",
        "latest_run",
        "jobs",
    }
    require(
        isinstance(item, dict) and required.issubset(item),
        "Incomplete publishing evidence",
    )

    service = item["service"]
    main_sha = item["main_sha"]
    run = item["run"]
    manifest = item["manifest"]

    require(
        isinstance(service, str) and SERVICE.fullmatch(service) is not None,
        "Invalid service name",
    )
    require(
        isinstance(main_sha, str) and SHA.fullmatch(main_sha) is not None,
        "Invalid source commit",
    )
    require(
        isinstance(run, dict)
        and positive_integer(run.get("id"))
        and positive_integer(run.get("run_attempt")),
        "Invalid source run identity",
    )
    require(isinstance(manifest, dict), "Invalid service manifest")

    tag = f"{main_sha}-{run['id']}-{run['run_attempt']}"
    image = describe_image(service, tag)

    digest = verify_service_image(
        service=service,
        manifest=manifest,
        main_sha=main_sha,
        workflow_id=item["workflow_id"],
        run=run,
        latest_run=item["latest_run"],
        jobs=item["jobs"],
        image=image,
        approved_publish_shas=APPROVED_PUBLISH_SHAS,
    )

    candidate = {
        "service": service,
        "team": manifest.get("team"),
        "issue": manifest.get("request_issue"),
        "repository": (
            f"{AWS_ACCOUNT_ID}.dkr.ecr.{AWS_REGION}.amazonaws.com"
            f"/linkly/{service}"
        ),
        "digest": digest,
    }
    check_image(candidate)
    return candidate


def verify_candidates(evidence):
    """Verify the complete batch before emitting any planner input."""
    require(isinstance(evidence, list), "Publishing evidence must be a list")

    services = []
    for item in evidence:
        require(isinstance(item, dict), "Invalid publishing evidence")
        service = item.get("service")
        require(
            isinstance(service, str)
            and SERVICE.fullmatch(service) is not None,
            "Invalid service name",
        )
        services.append(service)

    require(
        len(services) == len(set(services)),
        "Duplicate services in publishing evidence",
    )
    return [verify_candidate(item) for item in evidence]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()

    try:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        images = verify_candidates(evidence)
    except (ValueError, RuntimeError, OSError) as error:
        parser.exit(1, f"Image verification failed: {error}\n")

    print(json.dumps(images, separators=(",", ":")))


if __name__ == "__main__":
    main()
