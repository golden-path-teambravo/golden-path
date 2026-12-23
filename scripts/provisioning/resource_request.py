#!/usr/bin/env python3
"""Generate the Terraform resource manifest for an approved service request.

Reads the normalised configuration printed by service_request.py and writes
terraform/resources/services/<service>.json for every approved request. The
manifest always gives the service its ECR repository and publishing role;
queue and bucket add the optional SQS queue and S3 bucket. An existing
manifest is reused only if it is byte-for-byte identical; a manifest from
another request is never overwritten.

Usage: resource_request.py --config FILE --issue N --repository REPO --directory DIR

REPO is the service repository in the immutable OIDC format
golden-path-teambravo@<org id>/<service>@<repository id>.
"""

import argparse
import json
import re
from pathlib import Path

from scripts.provisioning.service_request import (
    NAME_PATTERN, RESERVED_NAMES, RESERVED_PREFIXES, TEAMS,
)

ENVIRONMENTS = (["dev"], ["dev", "prod"])
AWS_RESOURCES = ("queue", "bucket")

# Only repositories in the platform's organisation may publish images.
ORGANISATION = "golden-path-teambravo@363236741"

# Names owned by GitHub repositories or by identities managed outside the
# manifests: access-test in terraform/resources/main.tf and the platform
# hello-worker. Terraform checks the same list.
EXTRA_RESERVED_NAMES = {"golden-path", "golden-path-gitops", "access-test", "hello-worker"}

# Service accounts that already have Pod Identity associations.
RESERVED_SERVICE_ACCOUNTS = {
    ("links", "dev", "access-test-service"),
    ("links", "prod", "access-test-service"),
    ("links", "dev", "hello-worker-service"),
}

# linkly-<service>-<env>-<12-digit account id> must fit S3's 63 characters.
MAX_BUCKET_SERVICE_LENGTH = 38

# Templates whose generated code reads QUEUE_URL at startup. A request for one
# of them without a queue would deploy a worker that cannot start. Other or
# future worker templates are not assumed to need SQS.
QUEUE_REQUIRED_TEMPLATES = {("go", "worker")}


def service_account_name(service):
    """Return the service account the shared Helm chart renders for a release.

    The chart's fullname helper uses the release name alone when it already
    contains the chart name "service", otherwise "<release>-service".
    """
    return service if "service" in service else f"{service}-service"


def validate_service(service, bucket):
    if (
        not isinstance(service, str)
        or not NAME_PATTERN.fullmatch(service)
        or service in RESERVED_NAMES
        or service in EXTRA_RESERVED_NAMES
        or service.startswith(RESERVED_PREFIXES)
    ):
        raise ValueError("Invalid service name")
    if bucket and len(service) > MAX_BUCKET_SERVICE_LENGTH:
        raise ValueError(
            f"Services with a bucket must have names of at most "
            f"{MAX_BUCKET_SERVICE_LENGTH} characters"
        )


def validate_repository(repository, service):
    """The publishing repository must be the service's own, by immutable ID."""
    if not isinstance(repository, str) or not re.fullmatch(
        rf"{re.escape(ORGANISATION)}/{re.escape(service)}@[1-9][0-9]*", repository
    ):
        raise ValueError("Invalid service repository")


def build_manifest(config, issue, repository=None):
    """Return (service, manifest) for the request.

    Without repository the request is only validated: the manifest omits
    github_repository, so callers that check the resource contract alone
    (GitOps values, readiness) need no repository ID.
    """
    if not isinstance(config, dict):
        raise ValueError("Invalid service configuration")
    if not isinstance(issue, int) or isinstance(issue, bool) or issue < 1:
        raise ValueError("Invalid request issue")

    resources = config.get("aws_resources")
    if (
        not isinstance(resources, list)
        or any(resource not in AWS_RESOURCES for resource in resources)
        or len(set(resources)) != len(resources)
    ):
        raise ValueError("Invalid AWS resources")

    queue = "queue" in resources
    bucket = "bucket" in resources

    service = config.get("service")
    validate_service(service, bucket)

    team = config.get("team")
    if team not in TEAMS:
        raise ValueError("Invalid service team")

    environments = config.get("environments")
    if environments not in ENVIRONMENTS:
        raise ValueError("Invalid environments")

    template = (config.get("language"), config.get("type"))
    if template in QUEUE_REQUIRED_TEMPLATES and not queue:
        raise ValueError(
            "The selected worker template needs an SQS queue; request one"
        )

    for environment in environments:
        if (team, environment, service_account_name(service)) in RESERVED_SERVICE_ACCOUNTS:
            raise ValueError("Service account is already in use")

    manifest = {
        "team": team,
        "environments": list(environments),
        "queue": queue,
        "bucket": bucket,
        "request_issue": issue,
    }
    if repository is None:
        return service, manifest

    validate_repository(repository, service)
    return service, {"github_repository": repository, **manifest}


def render(manifest):
    return json.dumps(manifest, indent=2) + "\n"


def write_manifest(directory, config, issue, repository):
    """Write or reuse the service's manifest; never overwrite a conflict.

    Returns the manifest path.
    """
    if repository is None:
        raise ValueError("Invalid service repository")
    service, manifest = build_manifest(config, issue, repository)

    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Invalid manifest directory")
    directory = directory.resolve()

    path = directory / f"{service}.json"
    if path.is_symlink():
        raise ValueError("Unexpected symbolic link")

    content = render(manifest)

    # Two services in one namespace must not resolve to the same service
    # account. Terraform repeats this check across all manifests.
    account = service_account_name(service)
    for other in sorted(directory.glob("*.json")):
        if other.name == path.name:
            continue
        other_service = other.name[:-len(".json")]
        if service_account_name(other_service) != account:
            continue
        try:
            other_team = json.loads(other.read_text(encoding="utf-8")).get("team")
        except (ValueError, AttributeError) as error:
            raise ValueError(f"Unreadable manifest {other.name}") from error
        if other_team == manifest["team"]:
            raise ValueError(f"Service account {account} is already used by {other_service}")

    if path.exists():
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            raise ValueError("Existing resource manifest belongs to a different request")
        return path

    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(content)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--directory", required=True)
    args = parser.parse_args()

    try:
        with open(args.config, encoding="utf-8") as file:
            config = json.load(file)
        path = write_manifest(args.directory, config, args.issue, args.repository)
    except (ValueError, OSError) as error:
        parser.exit(1, f"Error: {error}\n")

    print(f"Verified resource manifest: {path.name}")


if __name__ == "__main__":
    main()
