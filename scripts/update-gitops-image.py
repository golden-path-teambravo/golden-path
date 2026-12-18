#!/usr/bin/env python3

import argparse
import copy
import re
from pathlib import Path

import yaml


def get_field(mapping, name):
    if not isinstance(mapping, yaml.MappingNode):
        raise ValueError(f"Expected a mapping for {name}")

    matches = [
        value
        for key, value in mapping.value
        if isinstance(key, yaml.ScalarNode) and key.value == name
    ]

    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {name} field")

    return matches[0]


def update_image(gitops_dir, team, service, digest, repository):
    for name in (team, service):
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
            raise ValueError("Invalid team or service name")

    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("Invalid image digest")

    root = Path(gitops_dir).resolve()
    path = root / "services" / team / service / "values-dev.yaml"

    if not path.is_file() or path.resolve() != path:
        raise ValueError("Expected service values file not found")

    if not re.fullmatch(
        r"[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/[a-z0-9][a-z0-9._/-]*",
        repository,
    ) or repository.rsplit("/", 1)[-1] != service:
        raise ValueError("Invalid published ECR repository")

    original = path.read_bytes().decode("utf-8")
    values = yaml.safe_load(original)

    document = yaml.compose(original, Loader=yaml.SafeLoader)
    image = get_field(document, "image")
    get_field(image, "repository")
    digest_node = get_field(image, "digest")

    if values["image"]["repository"] != repository:
        raise ValueError("Image repository does not match the service")

    if not isinstance(digest_node, yaml.ScalarNode):
        raise ValueError("Image digest must be a scalar value")

    if values["image"]["digest"] == digest:
        print("Digest already up to date")
        return

    # Replace only the digest value, preserving the surrounding YAML.
    updated = (
        original[:digest_node.start_mark.index]
        + f'"{digest}"'
        + original[digest_node.end_mark.index:]
    )

    expected = copy.deepcopy(values)
    expected["image"]["digest"] = digest

    if yaml.safe_load(updated) != expected:
        raise ValueError("Unexpected changes to service configuration")

    path.write_bytes(updated.encode("utf-8"))
    print(f"Updated {path.relative_to(root)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--gitops-dir", required=True)
    parser.add_argument("--team", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()

    try:
        update_image(
            args.gitops_dir,
            args.team,
            args.service,
            args.digest,
            args.repository,
        )
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.exit(1, f"Error: {error}\n")
