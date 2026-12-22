#!/usr/bin/env bash
# Check that the service accounts Terraform associates with service roles are
# the names the shared Helm chart actually renders.
#
# Renders golden-path-gitops/charts/service with the release names and
# namespaces the ApplicationSets use, and the values gitops_values.py
# generates, for every case in
# terraform/resources/tests/fixtures/service-account-names.json. The Terraform
# tests and resource_request.py are checked against the same file.
#
# Needs helm, python3 with PyYAML, and a golden-path-gitops checkout at
# $GITOPS_CHECKOUT (default ~/golden-path-gitops). Makes no network calls.

set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
GITOPS="${GITOPS_CHECKOUT:-$HOME/golden-path-gitops}"
CHART="$GITOPS/charts/service"
CASES="$ROOT/terraform/resources/tests/fixtures/service-account-names.json"

[[ -d "$CHART" ]] || { echo "FAIL: chart not found at $CHART" >&2; exit 1; }
command -v helm > /dev/null || { echo "FAIL: helm is required" >&2; exit 1; }

# The ApplicationSets must still name each release after the service directory.
for appset in dev-services prod-services; do
  file="$GITOPS/argocd/applicationsets/$appset.yaml"
  grep -qF 'releaseName: "{{ .path.basename }}"' "$file" ||
    { echo "FAIL: $appset no longer uses the service name as release name" >&2; exit 1; }
done

cd "$ROOT"
CHART="$CHART" CASES="$CASES" python3 - <<'PY'
import json
import os
import subprocess
import sys
import tempfile

import yaml

from scripts.provisioning import gitops_values, resource_request

chart = os.environ["CHART"]
cases = json.load(open(os.environ["CASES"], encoding="utf-8"))
digest = "sha256:" + "a" * 64
failures = []
checked = 0

for service, expected in cases.items():
    for service_type in ("web", "worker"):
        config = {
            "service": service, "team": "links", "type": service_type,
            "environments": ["dev", "prod"], "size": "small",
        }
        repository = f"123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/{service}"
        generated = gitops_values.generate_values(config, repository, digest)

        for environment, values in generated.items():
            label = f"{service} {service_type} {environment}"

            # Generated values must leave naming to the chart.
            for key in ("nameOverride", "fullnameOverride", "serviceAccount"):
                if key in values:
                    failures.append(f"{label}: generated values set {key}")

            with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as file:
                yaml.safe_dump(values, file)
                values_file = file.name
            try:
                rendered = subprocess.run(
                    ["helm", "template", service, chart,
                     "--namespace", f"links-{environment}", "-f", values_file],
                    capture_output=True, text=True, check=True,
                ).stdout
            finally:
                os.unlink(values_file)

            documents = [d for d in yaml.safe_load_all(rendered) if d]
            accounts = [d for d in documents if d["kind"] == "ServiceAccount"]
            deployments = [d for d in documents if d["kind"] == "Deployment"]

            if len(accounts) != 1 or len(deployments) != 1:
                failures.append(f"{label}: expected one ServiceAccount and one Deployment")
                continue

            account = accounts[0]
            pod_account = deployments[0]["spec"]["template"]["spec"].get("serviceAccountName")
            names = {
                "expected": expected,
                "rendered ServiceAccount": account["metadata"]["name"],
                "Deployment serviceAccountName": pod_account,
                "resource_request.py": resource_request.service_account_name(service),
            }
            if len(set(names.values())) != 1:
                failures.append(f"{label}: {names}")

            # Pod Identity only: no IRSA annotation and no static credentials.
            annotations = account["metadata"].get("annotations") or {}
            if any("eks.amazonaws.com" in key for key in annotations):
                failures.append(f"{label}: ServiceAccount has an IRSA annotation")
            if "AWS_ACCESS_KEY_ID" in rendered or "AWS_SECRET_ACCESS_KEY" in rendered:
                failures.append(f"{label}: static AWS credentials rendered")
            checked += 1

for failure in failures:
    print(f"FAIL: {failure}", file=sys.stderr)
if failures:
    sys.exit(1)
print(f"PASS: {checked} renders across {len(cases)} service names match the Terraform service accounts")
PY
