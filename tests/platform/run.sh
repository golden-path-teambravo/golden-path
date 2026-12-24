#!/usr/bin/env bash
# Offline tests for the platform controllers (TEAMBRAVO-83, 86). Needs bash, git,
# GNU sed, helm, python3 with PyYAML, and the pinned chart files in CHART_DIR
# (default: downloaded with helm pull and checked against charts.lock).
# Optional: kubeconform validates the rendered manifests when installed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../.." && pwd)"
PYTHON="${PYTHON:-python3}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

sed --version 2>/dev/null | grep -q GNU || { echo "error: GNU sed is required" >&2; exit 1; }

if [[ -z "${CHART_DIR:-}" ]]; then
  CHART_DIR="${WORK}/charts"
  mkdir -p "$CHART_DIR"
  while read -r release _ chart version repo sha; do
    [[ -z "$release" || "$release" == \#* ]] && continue
    helm pull "$chart" --repo "$repo" --version "$version" --destination "$CHART_DIR" >/dev/null
    actual="$("$PYTHON" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' \
      "${CHART_DIR}/${chart}-${version}.tgz")"
    [[ "$actual" == "$sha" ]] || { echo "error: ${chart}-${version}.tgz does not match charts.lock" >&2; exit 1; }
  done < <(cat "${REPO}/kubernetes/platform/charts.lock" "${REPO}/kubernetes/platform/external-dns/chart.lock")
fi

rc=0
echo "### render"
"$PYTHON" -I "${HERE}/test_render.py" "$REPO" "$CHART_DIR" || rc=1
echo
echo "### bootstrap"
bash "${HERE}/test_bootstrap.sh" "$REPO" "$CHART_DIR" || rc=1
echo
echo "### ExternalDNS enable gate"
bash "${HERE}/test_external_dns.sh" "$REPO" "$CHART_DIR" || rc=1
echo
echo "### ClusterIssuer activation"
bash "${HERE}/test_issuers.sh" "$REPO" || rc=1

if command -v kubeconform >/dev/null; then
  echo
  echo "### kubeconform (Kubernetes ${KUBE_VERSION:-1.36.0})"
  {
    cat "${REPO}/kubernetes/platform/namespaces.yaml"; echo "---"
    helm template traefik "${CHART_DIR}"/traefik-*.tgz -n traefik \
      -f "${REPO}/kubernetes/platform/traefik/values.yaml"; echo "---"
    helm template aws-load-balancer-controller "${CHART_DIR}"/aws-load-balancer-controller-*.tgz \
      -n aws-load-balancer-controller -f "${REPO}/kubernetes/platform/aws-load-balancer-controller/values.yaml" \
      --set-string clusterName=linkly-eks,region=eu-west-2,vpcId=vpc-0123456789abcdef0; echo "---"
    helm template external-dns "${CHART_DIR}"/external-dns-*.tgz -n external-dns \
      -f "${REPO}/kubernetes/platform/external-dns/values.yaml" \
      --set-string 'domainFilters[0]=linkly.test,extraArgs.zone-id-filter=Z0123456789ABCDEFGHIJ'; echo "---"
    helm template cert-manager "${CHART_DIR}"/cert-manager-*.tgz -n cert-manager \
      -f "${REPO}/kubernetes/platform/cert-manager/values.yaml"
  } >"${WORK}/all.yaml"
  # The schema set has no CustomResourceDefinition schema for 1.36; the
  # cert-manager CRDs are upstream files, checked by test_render.py instead.
  kubeconform -strict -summary -skip CustomResourceDefinition \
    -kubernetes-version "${KUBE_VERSION:-1.36.0}" "${WORK}/all.yaml" || rc=1
else
  echo "kubeconform not installed: schema validation skipped"
fi
exit "$rc"
