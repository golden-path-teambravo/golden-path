#!/usr/bin/env bash
# Offline regression tests for the trusted Argo CD bootstrap (TEAMBRAVO-41,
# TEAMBRAVO-82). Nothing real is contacted: no AWS, no cluster, no GitHub API.
#
# Usage: tests/argocd/run.sh GITOPS_CHECKOUT
#   GITOPS_CHECKOUT   a local clone of golden-path-gitops that contains the
#                     commit pinned in kubernetes/argocd/gitops-revision
# Optional environment:
#   ARGOCD_CHART_TGZ  argo-cd chart file to use instead of downloading it; its
#                     SHA-256 must match the bootstrap's CHART_SHA256
#   PYTHON            Python 3 interpreter (default python3)
# See tests/argocd/README.md.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../.." && pwd)"
PYTHON="${PYTHON:-python3}"
POLICY="${REPO}/scripts/argocd_admin_policy.py"
GITOPS_CHECKOUT="${1:?usage: tests/argocd/run.sh GITOPS_CHECKOUT}"

fail() { echo "error: $*" >&2; exit 2; }
for cmd in git tar helm kubectl ssh-keygen "$PYTHON"; do
  command -v "$cmd" >/dev/null || fail "$cmd is not installed"
done
"$PYTHON" -c 'import yaml, jsonschema' 2>/dev/null || fail "Python needs PyYAML and jsonschema"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export KUBECONFIG="${WORK}/no-cluster" # kubectl is only used offline

echo "==> Inputs"
pin="$("$PYTHON" "$POLICY" read-pin "${REPO}/kubernetes/argocd/gitops-revision")"
git -C "$GITOPS_CHECKOUT" cat-file -e "${pin}^{commit}" 2>/dev/null ||
  fail "${GITOPS_CHECKOUT} does not contain the pinned commit ${pin} (git fetch it first)"
mkdir "${WORK}/gitops"
git -C "$GITOPS_CHECKOUT" archive "$pin" | tar -x -C "${WORK}/gitops"
# The admin manifests used by the tests must be exactly the approved ones.
git -C "$GITOPS_CHECKOUT" ls-tree -r "$pin" -- platform/namespaces argocd/applicationsets |
  awk '$4 ~ /\.yaml$/ { print $3, $4 }' >"${WORK}/found.txt"
"$PYTHON" "$POLICY" check-lock "${REPO}/kubernetes/argocd/gitops-admin-manifests" "${WORK}/found.txt"
echo "    golden-path-gitops at ${pin}"

monitoring_pin="$("$PYTHON" "$POLICY" read-pin \
  "${REPO}/kubernetes/argocd/monitoring/gitops-revision")"

monitoring_blob="$("$PYTHON" "$POLICY" read-monitoring-lock \
  "${REPO}/kubernetes/argocd/monitoring/gitops-manifests")"

git -C "$GITOPS_CHECKOUT" cat-file -e "${monitoring_pin}^{commit}" 2>/dev/null ||
  fail "${GITOPS_CHECKOUT} does not contain monitoring commit ${monitoring_pin}"

git -C "$GITOPS_CHECKOUT" show \
  "${monitoring_pin}:platform/monitoring/values.yaml" \
  >"${WORK}/monitoring-values.yaml"

"$PYTHON" "$POLICY" blob-sha \
  "${WORK}/monitoring-values.yaml" "$monitoring_blob" ||
  fail "monitoring values do not match the approved Git blob"

echo "    monitoring GitOps at ${monitoring_pin}"

chart_version="$(sed -n 's/^CHART_VERSION="\([^"]*\)".*/\1/p' "${REPO}/scripts/bootstrap-argocd.sh")"
chart_sha="$(sed -n 's/^CHART_SHA256="\([^"]*\)".*/\1/p' "${REPO}/scripts/bootstrap-argocd.sh")"
chart="${ARGOCD_CHART_TGZ:-}"
if [[ -z "$chart" ]]; then
  helm pull argo-cd --repo https://argoproj.github.io/argo-helm --version "$chart_version" \
    --destination "$WORK" >/dev/null || fail "could not download chart argo-cd ${chart_version}"
  chart="${WORK}/argo-cd-${chart_version}.tgz"
fi
"$PYTHON" "$POLICY" sha256 "$chart" "$chart_sha" || fail "${chart} is not the pinned chart"
echo "    argo-cd chart ${chart_version}, SHA-256 verified"

# Rendered inputs for test_render.py.
helm template argocd "$chart" --namespace argocd --kube-version 1.36 \
  --values "${REPO}/kubernetes/argocd/values.yaml" >"${WORK}/render.yaml"
helm template hello-web "${WORK}/gitops/charts/service" --namespace links-dev \
  -f "${WORK}/gitops/services/links/hello-web/values-dev.yaml" >"${WORK}/hello-web.yaml"
helm template hello-web "${WORK}/gitops/charts/service" --namespace links-prod \
  -f "${WORK}/gitops/examples/hello-web/values-prod.yaml" >"${WORK}/hello-web-prod.yaml"
# Policy outputs, converted exactly as the bootstrap converts them.
to_json() { local f; for f in "$@"; do kubectl annotate --local -f "$f" -o json platform.linkly.internal/policy-check=1; done; }
to_json "${WORK}"/gitops/argocd/applicationsets/*.yaml >"${WORK}/applicationsets.raw.json"

to_json "${REPO}"/kubernetes/argocd/projects/{default,dev,prod,monitoring}.yaml \
  >"${WORK}/projects.raw.json"

"$PYTHON" "$POLICY" check applicationsets "$pin" "${WORK}/applicationsets.raw.json" "${WORK}/applicationsets.json"
"$PYTHON" "$POLICY" check projects - "${WORK}/projects.raw.json" "${WORK}/projects.json"

status=0
echo; echo "==> Policy tests"
"$PYTHON" "${HERE}/test_policy.py" "$REPO" "${WORK}/gitops" || status=1
echo; echo "==> Mocked bootstrap tests"

PYTHON="$PYTHON" bash "${HERE}/test_bootstrap.sh" \
  "$REPO" "${WORK}/gitops" "$chart" "${WORK}/monitoring-values.yaml" ||
  status=1

echo; echo "==> Render, schema and simulation tests"
"$PYTHON" "${HERE}/test_render.py" "$REPO" "$WORK" || status=1
echo
if [[ $status == 0 ]]; then echo "All suites passed."; else echo "Some tests failed (see above)."; fi
exit "$status"
