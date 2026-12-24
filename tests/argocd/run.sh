#!/usr/bin/env bash
# Offline regression tests for the trusted Argo CD bootstrap (TEAMBRAVO-41,
# TEAMBRAVO-82, TEAMBRAVO-81). Nothing real is contacted: no AWS, no cluster,
# no GitHub API.
#
# Usage: tests/argocd/run.sh GITOPS_CHECKOUT
#   GITOPS_CHECKOUT   a local clone of golden-path-gitops that contains the
#                     commit pinned in kubernetes/argocd/gitops-revision
# Optional environment:
#   ARGOCD_CHART_TGZ  argo-cd chart file to use instead of downloading it; its
#                     SHA-256 must match the bootstrap's CHART_SHA256
#   PYTHON            Python 3 interpreter (default python3)
#   GITOPS_CANDIDATE_TREE
#                     a golden-path-gitops working tree with changes that are not
#                     merged and pinned yet. The suites then test that tree
#                     instead of the pinned commit, and the output says the pin is
#                     PENDING. The bootstrap itself never accepts such a tree.
#   GITOPS_BASELINE   the golden-path-gitops commit that the cluster's existing
#                     dev Applications track today (default: the pinned commit);
#                     used to check that existing dev workloads render unchanged
# The last pin before TEAMBRAVO-81 (PRE81_PIN below) must also be in
# GITOPS_CHECKOUT: its dev ApplicationSet is what a cluster bootstrapped before
# TEAMBRAVO-81 runs, and the tests compare it with the current one.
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
# Extracts a commit with LF line endings, as Argo CD and the bootstrap see it.
extract() { # COMMIT DIR
  mkdir "$2"
  git -C "$GITOPS_CHECKOUT" -c core.autocrlf=false archive "$1" | tar -x -C "$2"
}
# The approved list must match the pinned commit in both modes.
git -C "$GITOPS_CHECKOUT" ls-tree -r "$pin" -- platform/namespaces argocd/applicationsets |
  awk '$4 ~ /\.yaml$/ { print $3, $4 }' >"${WORK}/found.txt"
"$PYTHON" "$POLICY" check-lock "${REPO}/kubernetes/argocd/gitops-admin-manifests" "${WORK}/found.txt"
extract "$pin" "${WORK}/pinned"
# The last pin before TEAMBRAVO-81 (GitOps PR #3), whose dev ApplicationSet the
# new policy refuses and whose Applications the new one must reproduce.
PRE81_PIN=245146048369454d9e0fb39436baa58a3691fbd5
git -C "$GITOPS_CHECKOUT" cat-file -e "${PRE81_PIN}^{commit}" 2>/dev/null ||
  fail "${GITOPS_CHECKOUT} does not contain the pre-TEAMBRAVO-81 pin ${PRE81_PIN} (git fetch it first)"
extract "$PRE81_PIN" "${WORK}/pre81"
baseline="${GITOPS_BASELINE:-$pin}"
git -C "$GITOPS_CHECKOUT" cat-file -e "${baseline}^{commit}" 2>/dev/null ||
  fail "${GITOPS_CHECKOUT} does not contain the baseline commit ${baseline}"
extract "$baseline" "${WORK}/baseline"
if [[ -n "${GITOPS_CANDIDATE_TREE:-}" ]]; then
  # Tracked and new files of the working tree, with LF line endings.
  mkdir "${WORK}/gitops"
  git -C "$GITOPS_CANDIDATE_TREE" ls-files -z -co --exclude-standard |
    "$PYTHON" -c '
import os, sys
src, dst = sys.argv[1:3]
for rel in sys.stdin.buffer.read().split(b"\0"):
    if not rel:
        continue
    rel = rel.decode()
    data = open(os.path.join(src, rel), "rb").read()
    if b"\0" not in data:
        data = data.replace(b"\r\n", b"\n")
    os.makedirs(os.path.dirname(os.path.join(dst, rel)) or dst, exist_ok=True)
    open(os.path.join(dst, rel), "wb").write(data)
' "$GITOPS_CANDIDATE_TREE" "${WORK}/gitops"
  echo "    PENDING: testing the candidate tree ${GITOPS_CANDIDATE_TREE}, not the pinned commit."
  echo "    The pin (${pin}) and its approved list are unchanged and only checked against each other;"
  echo "    the bootstrap will refuse to run until both are updated to a reviewed, merged commit."
else
  cp -R "${WORK}/pinned" "${WORK}/gitops"
  echo "    golden-path-gitops at ${pin}"
fi
echo "    existing dev workloads compared against ${baseline}"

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
prod_values="${WORK}/gitops/services/links/hello-web/values-prod.yaml"
[[ -f "$prod_values" ]] || prod_values="${WORK}/gitops/examples/hello-web/values-prod.yaml"
helm template hello-web "${WORK}/gitops/charts/service" --namespace links-prod \
  -f "$prod_values" >"${WORK}/hello-web-prod.yaml"
# Every existing dev service, rendered before (baseline) and after (tested tree).
mkdir "${WORK}/compat"
for values in "${WORK}"/baseline/services/*/*/values-dev.yaml; do
  [[ -f "$values" ]] || continue
  dir="${values%/values-dev.yaml}"; svc="${dir##*/}"; squad="${dir%/*}"; squad="${squad##*/}"
  helm template "$svc" "${WORK}/baseline/charts/service" --namespace "${squad}-dev" -f "$values" \
    >"${WORK}/compat/${squad}-${svc}.before.yaml"
  after="${WORK}/gitops/services/${squad}/${svc}/values-dev.yaml"
  if [[ -f "$after" ]]; then
    helm template "$svc" "${WORK}/gitops/charts/service" --namespace "${squad}-dev" -f "$after" \
      >"${WORK}/compat/${squad}-${svc}.after.yaml"
  fi
done
# Policy outputs, converted exactly as the bootstrap converts them.
to_json() { local f; for f in "$@"; do kubectl annotate --local -f "$f" -o json platform.linkly.internal/policy-check=1; done; }
to_json "${WORK}"/gitops/argocd/applicationsets/*.yaml >"${WORK}/applicationsets.raw.json"

to_json "${REPO}"/kubernetes/argocd/projects/{default,dev,prod,monitoring}.yaml \
  >"${WORK}/projects.raw.json"

"$PYTHON" "$POLICY" check applicationsets "$pin" "${WORK}/applicationsets.raw.json" "${WORK}/applicationsets.json"
"$PYTHON" "$POLICY" check projects - "${WORK}/projects.raw.json" "${WORK}/projects.json"

status=0
echo; echo "==> Policy tests"
"$PYTHON" "${HERE}/test_policy.py" "$REPO" "${WORK}/gitops" "${WORK}/pre81" || status=1
echo; echo "==> Mocked bootstrap tests"

PYTHON="$PYTHON" bash "${HERE}/test_bootstrap.sh" \
  "$REPO" "${WORK}/gitops" "$chart" "${WORK}/monitoring-values.yaml" ||
  status=1

echo; echo "==> Render, schema and simulation tests"
"$PYTHON" "${HERE}/test_render.py" "$REPO" "$WORK" || status=1
validator="${WORK}/gitops/tools/service-validator/validate_services.py"
if [[ -f "$validator" ]]; then
  echo; echo "==> GitOps service validator on the tested tree (validation only, not enforcement)"
  "$PYTHON" "$validator" "${WORK}/gitops" || status=1
fi
echo
if [[ $status == 0 ]]; then echo "All suites passed."; else echo "Some tests failed (see above)."; fi
exit "$status"
