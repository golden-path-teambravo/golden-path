#!/usr/bin/env bash
# Installs the platform controllers on the Linkly EKS cluster from pinned,
# checksum-verified Helm charts (TEAMBRAVO-83, 86), in this order:
#   1. platform namespaces          kubernetes/platform/namespaces.yaml
#   2. admission policies           kubernetes/platform/admission/ (Ingress
#      hostname ownership, no squad load balancers)
#   3. AWS Load Balancer Controller kubernetes/platform/aws-load-balancer-controller/
#   4. Traefik and its public NLB   kubernetes/platform/traefik/
#   5. cert-manager and its CRDs    kubernetes/platform/cert-manager/
#      (no issuers: scripts/activate-cluster-issuers.sh adds them later)
# Chart versions and SHA-256 hashes are in kubernetes/platform/charts.lock.
#
# Every chart is downloaded and checked before AWS or the cluster is contacted.
# If a check fails, nothing is changed. Safe to run again: helm upgrade
# --install leaves an unchanged release as it is. Nothing is deleted.
# Argo CD does not manage these controllers and gets no extra permissions.
#
# Run it after the platform Terraform apply (it creates the Pod Identity
# association the controller needs) and before scripts/bootstrap-argocd.sh
# syncs any service with an Ingress.
#
# Environment variables:
#   AWS_ACCOUNT_ID   AWS account the cluster must belong to
#   CLUSTER_NAME     EKS cluster name, e.g. linkly-eks
#   AWS_REGION       AWS region, e.g. eu-west-2
#   CHART_DIR        optional folder that already holds the chart files; they
#                    are still checked against charts.lock
# AWS credentials come from the environment, for example AWS_PROFILE=linkly.
#
# Needs Bash 4 or newer (associative arrays). macOS ships Bash 3.2, so Mac
# users run it with Homebrew Bash; see kubernetes/platform/README.md.

# Checked first, before anything else runs. Uses only syntax that Bash 3.2 and
# POSIX sh can parse, so an older shell reaches this message, not a syntax error.
if [ -z "${BASH_VERSION:-}" ] || [ "${BASH_VERSINFO:-0}" -lt 4 ]; then
  echo "error: bootstrap-platform.sh needs Bash 4 or newer; this shell is Bash ${BASH_VERSION:-(not Bash)}." >&2
  echo "On macOS, which ships Bash 3.2, install Homebrew Bash and run the script with it:" >&2
  echo "  brew install bash" >&2
  # shellcheck disable=SC2016 # the command is printed for the user, not run
  echo '  "$(brew --prefix bash)/bin/bash" scripts/bootstrap-platform.sh' >&2
  echo "Nothing was changed." >&2
  exit 1
fi

set -euo pipefail

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID must be set}"
: "${CLUSTER_NAME:?CLUSTER_NAME must be set, e.g. linkly-eks}"
: "${AWS_REGION:?AWS_REGION must be set, e.g. eu-west-2}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLATFORM_DIR="${REPO_ROOT}/kubernetes/platform"
LOCK_FILE="${PLATFORM_DIR}/charts.lock"
FIELD_MANAGER="bootstrap-platform"
LBC_NAMESPACE="aws-load-balancer-controller"
LBC_SERVICE_ACCOUNT="aws-load-balancer-controller"
PYTHON="${PYTHON:-python3}"

fail() { echo "error: $*" >&2; exit 1; }
sha256() { "$PYTHON" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }
strip_cr() { local v="$1"; echo "${v//$'\r'/}"; }

for cmd in aws kubectl helm git "$PYTHON"; do
  command -v "$cmd" >/dev/null || fail "$cmd is not installed"
done
for f in "$LOCK_FILE" "${PLATFORM_DIR}/namespaces.yaml" "${PLATFORM_DIR}/traefik/rbac.yaml" \
  "${PLATFORM_DIR}/traefik/tls-secret-access.yaml"; do
  [[ -r "$f" ]] || fail "cannot read $f"
done

# The files that decide what is installed must be exactly as committed.
[[ -z "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all -- kubernetes/platform \
  scripts/bootstrap-platform.sh)" ]] ||
  fail "kubernetes/platform or scripts/bootstrap-platform.sh have uncommitted changes"
golden_path_commit="$(git -C "$REPO_ROOT" rev-parse HEAD)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
# A private kubeconfig, empty until the cluster checks pass. The user's own
# ~/.kube/config and current context are never read or changed.
export KUBECONFIG="${WORK}/kubeconfig"

# Reads charts.lock: release namespace chart version repository sha256
declare -a RELEASES=()
declare -A NAMESPACE_OF CHART_OF VERSION_OF REPO_OF SHA_OF FILE_OF
while read -r release namespace chart version repo sha; do
  sha="${sha%$'\r'}" # a Windows checkout (core.autocrlf) has CRLF line endings
  [[ -z "$release" || "$release" == \#* ]] && continue
  [[ -n "$sha" && "$sha" =~ ^[0-9a-f]{64}$ ]] || fail "charts.lock: bad entry for ${release}"
  [[ "$repo" == https://* ]] || fail "charts.lock: ${release} repository must use https"
  [[ -r "${PLATFORM_DIR}/${release}/values.yaml" ]] || fail "missing ${PLATFORM_DIR}/${release}/values.yaml"
  RELEASES+=("$release")
  NAMESPACE_OF[$release]="$namespace" CHART_OF[$release]="$chart" VERSION_OF[$release]="$version"
  REPO_OF[$release]="$repo" SHA_OF[$release]="$sha"
done <"$LOCK_FILE"
[[ "${RELEASES[*]}" == "aws-load-balancer-controller traefik cert-manager" ]] ||
  fail "charts.lock must list aws-load-balancer-controller, traefik, then cert-manager"

echo "==> Downloading and verifying charts"
for release in "${RELEASES[@]}"; do
  name="${CHART_OF[$release]}-${VERSION_OF[$release]}.tgz"
  if [[ -n "${CHART_DIR:-}" ]]; then
    cp "${CHART_DIR}/${name}" "${WORK}/${name}" 2>/dev/null || fail "${CHART_DIR}/${name} not found"
  else
    helm pull "${CHART_OF[$release]}" --repo "${REPO_OF[$release]}" --version "${VERSION_OF[$release]}" \
      --destination "$WORK" >/dev/null || fail "could not download ${name}"
  fi
  [[ "$(sha256 "${WORK}/${name}")" == "${SHA_OF[$release]}" ]] ||
    fail "${name} does not match the SHA-256 in charts.lock"
  FILE_OF[$release]="${WORK}/${name}"
  echo "    ${name}: SHA-256 matches"
done

echo "==> Checking AWS account and cluster"
current_account="$(strip_cr "$(aws sts get-caller-identity --query Account --output text)")"
[[ "$current_account" == "$AWS_ACCOUNT_ID" ]] ||
  fail "signed in to account ${current_account}, expected ${AWS_ACCOUNT_ID}"
cluster_status="$(strip_cr "$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query cluster.status --output text)")"
[[ "$cluster_status" == "ACTIVE" ]] || fail "cluster ${CLUSTER_NAME} is ${cluster_status}, not ACTIVE"
vpc_id="$(strip_cr "$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query cluster.resourcesVpcConfig.vpcId --output text)")"
[[ "$vpc_id" =~ ^vpc-[0-9a-f]+$ ]] || fail "could not read the cluster's VPC ID"
# The controller has no AWS access without its Pod Identity association
# (terraform/platform). Stop before installing anything if it is missing.
associations="$(strip_cr "$(aws eks list-pod-identity-associations --cluster-name "$CLUSTER_NAME" \
  --region "$AWS_REGION" --namespace "$LBC_NAMESPACE" --service-account "$LBC_SERVICE_ACCOUNT" \
  --query 'length(associations)' --output text)")"
[[ "$associations" == "1" ]] ||
  fail "expected 1 Pod Identity association for ${LBC_NAMESPACE}/${LBC_SERVICE_ACCOUNT}, found ${associations} (apply terraform/platform first)"

aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --kubeconfig "$KUBECONFIG" --alias "$CLUSTER_NAME" >/dev/null
CONTEXT="$CLUSTER_NAME"
kc() { kubectl --context "$CONTEXT" "$@"; }

echo "==> Waiting for ${CLUSTER_NAME} nodes and DNS"
kc wait --for=condition=Ready nodes --all --timeout=10m
kc -n kube-system rollout status deployment/coredns --timeout=5m

echo "==> Applying platform namespaces"
# Not forced: if someone else changed these fields, stop instead of overwriting.
kc apply --server-side --field-manager="$FIELD_MANAGER" --request-timeout=60s \
  -f "${PLATFORM_DIR}/namespaces.yaml" >/dev/null

# Before anything can be exposed: squads may only route the hosts they own and
# may not create load balancers. Argo CD cannot change these policies.
echo "==> Applying admission policies"
kc apply --server-side --field-manager="$FIELD_MANAGER" --request-timeout=60s \
  -f "${PLATFORM_DIR}/admission/" >/dev/null

install_release() { # RELEASE [helm arguments...]
  local release="$1"; shift
  echo "==> Installing ${release} (chart ${CHART_OF[$release]} ${VERSION_OF[$release]})"
  helm upgrade --install "$release" "${FILE_OF[$release]}" \
    --kube-context "$CONTEXT" --namespace "${NAMESPACE_OF[$release]}" \
    --values "${PLATFORM_DIR}/${release}/values.yaml" \
    --wait --timeout 10m "$@"
}

# The controller must be running before the Traefik Service is created, or the
# Service would wait without a load balancer.
install_release aws-load-balancer-controller \
  --set-string "clusterName=${CLUSTER_NAME}" --set-string "region=${AWS_REGION}" \
  --set-string "vpcId=${vpc_id}"
# Traefik's RBAC is ours, not the chart's: no Secret access outside the
# namespaces it watches (kubernetes/platform/traefik/rbac.yaml). Applied before
# the chart, so a re-run that removes the chart's ClusterRole leaves no gap.
echo "==> Applying Traefik's RBAC"
# The squad namespaces are created by scripts/bootstrap-argocd.sh, which then
# grants TLS Secret access in them. On a re-run they already exist: grant it
# here too, before the Traefik upgrade removes the chart's cluster-wide Secret
# access. Stop, before changing anything, on an API error or when only some of
# them exist, so Traefik never loses access to an active squad's certificates.
# tr: a Windows checkout (core.autocrlf) has CRLF line endings, and a name
# ending in \r would be NotFound, so every grant would look unnecessary.
tls_namespaces="$(sed -n 's/^  namespace: //p' "${PLATFORM_DIR}/traefik/tls-secret-access.yaml" | tr -d '\r' | sort -u)"
for ns in $tls_namespaces; do
  [[ "$ns" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || fail "tls-secret-access.yaml: bad namespace name"
done
[[ -n "$tls_namespaces" ]] || fail "tls-secret-access.yaml lists no namespaces"
tls_total="$(wc -w <<<"$tls_namespaces")"
# shellcheck disable=SC2086 # one argument per namespace
tls_found="$(kc get namespace $tls_namespaces --ignore-not-found -o name --request-timeout=60s)" \
  || fail "could not read the squad namespaces; Traefik not changed"
tls_count="$(grep -c . <<<"$tls_found" || true)"
if (( tls_count > 0 && tls_count < tls_total )); then
  missing="$(for ns in $tls_namespaces; do grep -qx "namespace/${ns}" <<<"$tls_found" || printf '%s ' "$ns"; done)"
  fail "only ${tls_count} of ${tls_total} squad namespaces exist (missing: ${missing% }); run scripts/bootstrap-argocd.sh first. Traefik not changed"
fi
kc apply --server-side --field-manager="$FIELD_MANAGER" --request-timeout=60s \
  -f "${PLATFORM_DIR}/traefik/rbac.yaml" >/dev/null
if (( tls_count == tls_total )); then
  kc apply --server-side --field-manager="$FIELD_MANAGER" --request-timeout=60s \
    -f "${PLATFORM_DIR}/traefik/tls-secret-access.yaml" >/dev/null
  echo "    TLS Secret access in ${tls_total} squad namespaces"
else
  echo "    squad namespaces not created yet: scripts/bootstrap-argocd.sh grants TLS Secret access"
fi
# Traefik's CRDs are not installed: only the Kubernetes Ingress provider is on.
install_release traefik --skip-crds
# cert-manager installs its CRDs from the chart (crds.enabled, kept on uninstall).
install_release cert-manager

echo "==> Waiting for the NLB address"
nlb=""
for _ in $(seq 1 60); do
  nlb="$(strip_cr "$(kc -n traefik get service traefik \
    -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')")"
  [[ -n "$nlb" ]] && break
  sleep 10
done
[[ -n "$nlb" ]] || fail "the traefik Service has no load balancer address after 10 minutes (check the controller logs)"

echo
echo "Platform controllers installed from golden-path ${golden_path_commit}."
echo "NLB: ${nlb}"
echo "Test (no DNS needed): curl -H 'Host: <test hostname>' http://${nlb}/"
