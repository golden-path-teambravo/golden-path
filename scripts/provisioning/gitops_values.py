#!/usr/bin/env python3

"""Generate initial GitOps values from a validated service request."""

import argparse
import copy
import json
import re
from pathlib import Path

import yaml

from scripts.provisioning.service_request import (
    NAME_PATTERN,
    SIZES,
    TEAMS,
)


def generate_values(config, image_repository, image_digest):
    """Generate values for the requested environments."""

    service = config["service"]
    team = config["team"]
    service_type = config["type"]
    environments = config["environments"]
    size = config["size"]

    if not NAME_PATTERN.fullmatch(service):
        raise ValueError("Invalid service name")

    if team not in TEAMS:
        raise ValueError("Invalid team")

    if service_type not in ("web", "worker"):
        raise ValueError("Invalid service type")

    if environments not in (["dev"], ["dev", "prod"]):
        raise ValueError("Invalid environments")

    if size not in SIZES:
        raise ValueError("Invalid service size")

    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_digest):
        raise ValueError("Invalid image digest")

    if not re.fullmatch(
        r"[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/"
        r"[a-z0-9][a-z0-9._/-]*",
        image_repository,
    ) or image_repository.rsplit("/", 1)[-1] != service:
        raise ValueError("Invalid service image repository")

    generated = {}

    for environment in environments:
        values = {
            "replicaCount": 1,
            "image": {
                "repository": image_repository,
                "digest": image_digest,
            },
            "podLabels": {
                "service": service,
                "team": team,
                "environment": environment,
            },
            "resources": copy.deepcopy(SIZES[size]),
        }

        if service_type == "worker":
            values.update({
                "ingress": {"enabled": False},
                "service": {"enabled": False},
                "containerPort": None,
                "livenessProbe": None,
                "readinessProbe": None,
            })

        else:
            values.update({
                "containerPort": 8080,
                "service": {
                    "enabled": True,
                    "type": "ClusterIP",
                    "port": 80,
                },
                "env": [
                    {"name": "PORT", "value": "8080"},
                ],
                "livenessProbe": {
                    "httpGet": {
                        "path": "/healthz",
                        "port": "http",
                    },
                },
                "readinessProbe": {
                    "httpGet": {
                        "path": "/healthz",
                        "port": "http",
                    },
                },
            })

        generated[environment] = values

    return generated


def write_values(config, gitops_dir, image_repository, image_digest):
    """Write initial values without overwriting existing configurations."""

    generated = generate_values(
        config,
        image_repository,
        image_digest,
    )

    root = Path(gitops_dir).resolve()

    directory = (
        root / "services" / config["team"] / config["service"]
    )

    if directory.resolve() != directory:
        raise ValueError("Unexpected service directory")

    pending = []

    for environment, values in generated.items():
        path = directory / f"values-{environment}.yaml"

        if path.is_symlink():
            raise ValueError(f"Unexpected symbolic link: {path}")

        if path.exists():
            existing = yaml.safe_load(
                path.read_text(encoding="utf-8")
            )

            if existing != values:
                raise ValueError(
                    f"Refusing to overwrite existing values: {path}"
                )

            print(f"Already exists: {path.relative_to(root)}")
            continue

        pending.append((path, values))

    directory.mkdir(parents=True, exist_ok=True)

    for path, values in pending:
        with path.open("x", encoding="utf-8") as file:
            yaml.safe_dump(values, file, sort_keys=False)

        print(f"Created: {path.relative_to(root)}")


def main():
    """Command-line interface for GitOps values generation."""

    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--request", required=True)
    parser.add_argument("--gitops-dir", required=True)
    parser.add_argument("--image-repository", required=True)
    parser.add_argument("--image-digest", required=True)

    args = parser.parse_args()

    try:
        with open(args.request, encoding="utf-8") as file:
            config = json.load(file)

        write_values(
            config,
            args.gitops_dir,
            args.image_repository,
            args.image_digest,
        )

    except (ValueError, KeyError, OSError, yaml.YAMLError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()