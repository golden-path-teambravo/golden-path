#!/usr/bin/env python3
"""Validate a Golden Path service request.

Reads the body of a "Request a service" issue, checks every answer and
prints one normalised service configuration as JSON. If anything is
wrong it prints the problems and exits 1. It never creates anything.

Usage: service_request.py <issue-body-file> <requested-by>
"""
import json
import re
import sys

TEAMS = ["accounts", "analytics", "growth", "integrations", "links", "mobile"]
LANGUAGES = {"Go": "go", "Python": "python"}
SERVICE_TYPES = {"Web service": "web", "Worker": "worker"}
ENVIRONMENTS = {"dev": ["dev"], "dev and prod": ["dev", "prod"]}
AWS_RESOURCES = {
    "SQS queue (with a dead-letter queue)": "queue",
    "Private S3 bucket": "bucket",
}

# CPU and memory for each size. "small" matches the shared chart's defaults.
SIZES = {
    "small": {
        "requests": {"cpu": "50m", "memory": "64Mi"},
        "limits": {"cpu": "200m", "memory": "128Mi"},
    },
    "medium": {
        "requests": {"cpu": "100m", "memory": "128Mi"},
        "limits": {"cpu": "500m", "memory": "256Mi"},
    },
    "large": {
        "requests": {"cpu": "250m", "memory": "256Mi"},
        "limits": {"cpu": "1", "memory": "512Mi"},
    },
}

# 3-40 characters: starts with a letter, then lowercase letters, numbers and
# single hyphens, never ending with a hyphen.
NAME_PATTERN = re.compile(r"^[a-z](?:[a-z0-9]|-(?=[a-z0-9])){2,39}$")
RESERVED_NAMES = {"argocd", "default", "platform", "linkly"}
RESERVED_PREFIXES = ("kube-", "aws-", "linkly-")
CHECKBOX = re.compile(r"^- \[([ xX])\] (.+)$")
NO_RESPONSE = "_No response_"


def parse_form(body):
    """Split the issue body into {question: answer} using its ### headings."""
    answers = {}
    question = None
    for line in body.splitlines():
        if line.startswith("### "):
            question = line[4:].strip()
            answers[question] = []
        elif question is not None:
            answers[question].append(line)
    return {q: "\n".join(lines).strip() for q, lines in answers.items()}


def validate(body, requested_by):
    """Return (config, errors). config is None when there are errors."""
    answers = parse_form(body)
    errors = []

    def answer(question):
        value = answers.get(question, "").strip()
        return "" if value == NO_RESPONSE else value

    def choice(question, allowed):
        value = answer(question)
        if value not in allowed:
            errors.append(f"{question} must be one of: {', '.join(allowed)}.")
        return value

    name = answer("Service name")
    if not name:
        errors.append("Service name is missing.")
    elif not NAME_PATTERN.match(name):
        errors.append(
            "Service name must be 3-40 characters: lowercase letters, numbers "
            "and single hyphens, starting with a letter and not ending with a hyphen."
        )
    elif name in RESERVED_NAMES or name.startswith(RESERVED_PREFIXES):
        errors.append("Service name is reserved for the platform. Choose another name.")

    team = choice("Team", TEAMS)
    language = choice("Language", list(LANGUAGES))
    service_type = choice("Service type", list(SERVICE_TYPES))
    environment = choice("Environment", list(ENVIRONMENTS))
    size = choice("Size", list(SIZES))

    aws_resources = []
    for line in answer("AWS resources (optional)").splitlines():
        line = line.strip()
        if not line:
            continue
        match = CHECKBOX.match(line)
        if not match:
            errors.append(
                "AWS resources must only contain the form's checkboxes. "
                "Tick the boxes instead of typing your answer."
            )
            break
        ticked, option = match.groups()
        if option not in AWS_RESOURCES:
            errors.append("AWS resources contains an option that is not supported.")
        elif ticked.lower() == "x":
            aws_resources.append(AWS_RESOURCES[option])

    if errors:
        return None, errors

    environments = ENVIRONMENTS[environment]
    config = {
        "service": name,
        "team": team,
        "language": LANGUAGES[language],
        "type": SERVICE_TYPES[service_type],
        "public": SERVICE_TYPES[service_type] == "web",
        "environments": environments,
        "namespaces": [f"{team}-{env}" for env in environments],
        "size": size,
        "resources": SIZES[size],
        "aws_resources": aws_resources,
        "requested_by": requested_by,
    }
    return config, []


def main():
    if len(sys.argv) != 3:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2

    with open(sys.argv[1], encoding="utf-8") as f:
        body = f.read()

    config, errors = validate(body, sys.argv[2])
    if errors:
        print("\n".join(f"- {error}" for error in errors))
        return 1

    print(json.dumps(config, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())