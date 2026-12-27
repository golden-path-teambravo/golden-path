#!/usr/bin/env python3

"""Generate initial GitOps values from a validated service request."""

import argparse
import copy
import json
import re
from pathlib import Path

import yaml

from scripts.provisioning.resource_request import build_manifest

from scripts.provisioning.service_request import (
    NAME_PATTERN,
    SIZES,
    TEAMS,
)


# Public routing for web services (TEAMBRAVO-121). The host names follow the
# agreed scheme that the admission policy and the GitOps validator enforce:
# <service>.<squad>.dev.<domain> in dev and <service>.<squad>.<domain> in prod.
# ExternalDNS creates the DNS record from the host, Traefik routes it, and
# cert-manager issues the certificate named in the annotation.
DOMAIN = "project-hub.click"
CLUSTER_ISSUER = "letsencrypt-production"


def service_host(service, team, environment):
    """Return the public host name a squad owns for one service."""

    if environment == "dev":
        return f"{service}.{team}.dev.{DOMAIN}"
    return f"{service}.{team}.{DOMAIN}"


def ingress_values(service, team, environment):
    """Ingress for a web service: one owned host, Traefik and a TLS certificate."""

    host = service_host(service, team, environment)

    return {
        "enabled": True,
        "className": "traefik",
        "annotations": {"cert-manager.io/cluster-issuer": CLUSTER_ISSUER},
        "hosts": [{"host": host, "paths": [{"path": "/", "pathType": "Prefix"}]}],
        "tls": [{"hosts": [host], "secretName": f"{service}-tls"}],
    }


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

    # Validate the optional resource contract before generating deployment settings.
    resource_config = {**config, "aws_resources": config.get("aws_resources", [])}
    resources = resource_config["aws_resources"]
    if resources:
        build_manifest(resource_config, 1)
    account = image_repository.split(".", 1)[0]
    region = image_repository.split(".")[3]
    if resources and region != "eu-west-2":
        raise ValueError("Service resources are provisioned only in eu-west-2")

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
            # The templates add this to every log line (TEAMBRAVO-97), so logs
            # from dev and prod can be told apart.
            "env": [{"name": "ENVIRONMENT", "value": environment}],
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
            values["env"].append({"name": "PORT", "value": "8080"})
            values.update({
                "containerPort": 8080,
                "service": {
                    "enabled": True,
                    "type": "ClusterIP",
                    "port": 80,
                },
                "ingress": ingress_values(service, team, environment),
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

        if resources:
            entries = values["env"]
            entries.append({"name": "AWS_REGION", "value": region})
            if "queue" in resources:
                entries.append({"name": "QUEUE_URL", "value":
                    f"https://sqs.{region}.amazonaws.com/{account}/linkly-{service}-{environment}"})
            if "bucket" in resources:
                entries.append({"name": "BUCKET_NAME", "value":
                    f"linkly-{service}-{environment}-{account}"})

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