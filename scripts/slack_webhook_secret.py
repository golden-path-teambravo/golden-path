#!/usr/bin/env python3
"""Validate Slack webhook credentials and construct a Kubernetes Secret."""

import base64
import json
import sys


REQUIRED_KEYS = (
    "platform",
    "links",
    "analytics",
    "accounts",
    "growth",
    "integrations",
    "mobile",
)


def fail(message):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def main():
    try:
        secret_string = json.load(sys.stdin)
        values = json.loads(secret_string)
    except (ValueError, TypeError):
        fail("Slack webhook secret contains invalid JSON")

    if not isinstance(values, dict):
        fail("Slack webhook secret must contain a JSON object")

    for key in REQUIRED_KEYS:
        value = values.get(key)

        if not isinstance(value, str) or not value.strip():
            fail(f"missing or invalid Slack webhook value: {key}")

        if any(character.isspace() for character in value):
            fail(f"invalid whitespace in Slack webhook value: {key}")

    if set(values) != set(REQUIRED_KEYS):
        fail("Slack webhook secret contains unexpected keys")

    try:
        data = {
            key: base64.b64encode(values[key].encode("utf-8")).decode("ascii")
            for key in REQUIRED_KEYS
        }
    except UnicodeError:
        fail("Slack webhook secret contains invalid text encoding")

    manifest = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "slack-webhooks",
            "namespace": "monitoring",
            "labels": {
                "platform.linkly.internal/managed-by": "bootstrap-argocd",
            },
        },
        "type": "Opaque",
        "data": data,
    }

    json.dump(manifest, sys.stdout)


if __name__ == "__main__":
    main()
