#!/usr/bin/env python3
"""Generate an immutable ECR infrastructure request for an approved service."""

import argparse
import json
import re
from pathlib import Path

from scripts.provisioning.service_request import (
    NAME_PATTERN, RESERVED_NAMES, RESERVED_PREFIXES, TEAMS,
)


def write_request(directory, service, team, issue, repository):
    """Write or reuse the service's ECR request; never overwrite a conflict."""
    if (
        not NAME_PATTERN.fullmatch(service)
        or service in RESERVED_NAMES
        or service.startswith(RESERVED_PREFIXES)
        or service in {"golden-path", "golden-path-gitops"}
    ):
        raise ValueError("Invalid service name")
    if team not in TEAMS:
        raise ValueError("Invalid service team")
    if not isinstance(issue, int) or isinstance(issue, bool) or issue < 1:
        raise ValueError("Invalid request issue")
    # Only the service's own repository may publish its images (immutable OIDC format).
    if not isinstance(repository, str) or not re.fullmatch(
        rf"golden-path-teambravo@[0-9]+/{re.escape(service)}@[0-9]+", repository
    ):
        raise ValueError("Invalid service repository")

    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Invalid ECR registry directory")
    directory = directory.resolve()

    path = directory / f"{service}.json"
    if path.is_symlink():
        raise ValueError("Unexpected symbolic link")

    expected = {
        "team": team,
        "cost_centre": team,
        "force_delete": False,
        "request_issue": issue,
        "github_repository": repository,
    }
    content = json.dumps(expected, indent=2) + "\n"

    if path.exists():
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            raise ValueError("Existing ECR request does not match this request")
        return path

    with path.open("x", encoding="utf-8") as file:
        file.write(content)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--team", required=True)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()

    try:
        path = write_request(
            args.directory, args.service, args.team, args.issue, args.repository
        )
        print(f"Verified ECR request: {path.name}")
    except (ValueError, OSError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
