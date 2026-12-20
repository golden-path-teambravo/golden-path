#!/usr/bin/env bash
# Installs ExternalDNS for the project hosted zone (TEAMBRAVO-85). Separate from
# scripts/bootstrap-platform.sh, which never installs it.
#
# Refuses to change anything until all of these hold:
#   - kubernetes/platform/external-dns/config.env sets PROJECT_DOMAIN, ZONE_ID,
#     HOSTNAME_POLICY and HOSTNAME_POLICY_BINDING, committed;
#   - the chart matches the SHA-256 in external-dns/chart.lock;
#   - the zone exists, is public and is for PROJECT_DOMAIN, and the ExternalDNS
#     Pod Identity association exists (terraform/platform enable_external_dns);
#   - the Ingress hostname-ownership policy is in force: the binding denies, the
#     policy fails closed, and in EVERY squad namespace a server-side dry run of
#     an Ingress for a host outside the project domain is denied by that policy,
#     while one for the namespace's own name (service.squad.dev.domain in dev,
#     service.squad.domain in prod) is admitted. Dry runs store nothing.
#
# Environment: AWS_ACCOUNT_ID, CLUSTER_NAME, AWS_REGION; optional CHART_DIR.
set -euo pipefail

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID must be set}"
: "${CLUSTER_NAME:?CLUSTER_NAME must be set, e.g. linkly-eks}"
: "${AWS_REGION:?AWS_REGION must be set, e.g. eu-west-2}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIR="${REPO_ROOT}/kubernetes/platform/external-dns"
PYTHON="${PYTHON:-python3}"
FIELD_MANAGER="enable-external-dns"

fail() { echo "error: $*" >&2; exit 1; }
strip_cr() { local v="$1"; echo "${v//$'\r'/}"; }
sha256() { "$PYTHON" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }

for cmd in aws kubectl helm git jq "$PYTHON"; do command -v "$cmd" >/dev/null || fail "$cmd is not installed"; done
[[ -z "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all -- kubernetes/platform/external-dns \
  scripts/enable-external-dns.sh)" ]] ||
  fail "kubernetes/platform/external-dns or this script have uncommitted changes"
golden_path_commit="$(git -C "$REPO_ROOT" rev-parse HEAD)"

# --- configuration (read, never sourced) ------------------------------------
PROJECT_DOMAIN="" ZONE_ID="" HOSTNAME_POLICY="" HOSTNAME_POLICY_BINDING=""
while IFS= read -r line || [[ -n "$line" ]]; do
  line="${line%$'\r'}"
  [[ -z "$line" || "$line" == \#* ]] && continue
  case "$line" in
    PROJECT_DOMAIN=*) PROJECT_DOMAIN="${line#*=}" ;;
    ZONE_ID=*) ZONE_ID="${line#*=}" ;;
    HOSTNAME_POLICY=*) HOSTNAME_POLICY="${line#*=}" ;;
    HOSTNAME_POLICY_BINDING=*) HOSTNAME_POLICY_BINDING="${line#*=}" ;;
    *) fail "config.env: unexpected line: ${line}" ;;
  esac
done <"${DIR}/config.env"
[[ -n "$PROJECT_DOMAIN" && -n "$ZONE_ID" && -n "$HOSTNAME_POLICY" && -n "$HOSTNAME_POLICY_BINDING" ]] ||
  fail "ExternalDNS stays disabled: set PROJECT_DOMAIN, ZONE_ID, HOSTNAME_POLICY and HOSTNAME_POLICY_BINDING in kubernetes/platform/external-dns/config.env (reviewed PR) once the zone exists and the hostname policy is enforced"
DOMAIN_RE='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
RESERVED_RE='(^|\.)(test|example|invalid|localhost|local|internal)$|(^|\.)example\.(com|net|org)$'
[[ "$PROJECT_DOMAIN" =~ $DOMAIN_RE && ! "$PROJECT_DOMAIN" =~ $RESERVED_RE ]] ||
  fail "PROJECT_DOMAIN must be a real public domain in lowercase, without a trailing dot"
[[ "$ZONE_ID" =~ ^Z[A-Z0-9]{1,32}$ ]] || fail "ZONE_ID must be a Route 53 hosted zone ID (Z...)"
NAME_RE='^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$'
[[ "$HOSTNAME_POLICY" =~ $NAME_RE && "$HOSTNAME_POLICY_BINDING" =~ $NAME_RE ]] ||
  fail "HOSTNAME_POLICY and HOSTNAME_POLICY_BINDING must be Kubernetes object names"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export KUBECONFIG="${WORK}/kubeconfig"

# --- chart -----------------------------------------------------------------
# tr: a Windows checkout (core.autocrlf) has CRLF line endings
read -r release namespace chart version repo sha < <(tr -d '\r' <"${DIR}/chart.lock" | grep -v '^#' | grep -v '^[[:space:]]*$')
[[ "$release" == external-dns && "$namespace" == external-dns && "$repo" == https://* && "$sha" =~ ^[0-9a-f]{64}$ ]] ||
  fail "external-dns/chart.lock: bad entry"
file="${chart}-${version}.tgz"
if [[ -n "${CHART_DIR:-}" ]]; then
  cp "${CHART_DIR}/${file}" "${WORK}/${file}" 2>/dev/null || fail "${CHART_DIR}/${file} not found"
else
  helm pull "$chart" --repo "$repo" --version "$version" --destination "$WORK" >/dev/null || fail "could not download ${file}"
fi
[[ "$(sha256 "${WORK}/${file}")" == "$sha" ]] || fail "${file} does not match the SHA-256 in chart.lock"
echo "==> ${file}: SHA-256 matches"

# --- AWS -------------------------------------------------------------------
echo "==> Checking AWS account, cluster, zone and Pod Identity"
account="$(strip_cr "$(aws sts get-caller-identity --query Account --output text)")"
[[ "$account" == "$AWS_ACCOUNT_ID" ]] || fail "signed in to account ${account}, expected ${AWS_ACCOUNT_ID}"
status="$(strip_cr "$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" --query cluster.status --output text)")"
[[ "$status" == ACTIVE ]] || fail "cluster ${CLUSTER_NAME} is ${status}, not ACTIVE"
zone="$(aws route53 get-hosted-zone --id "$ZONE_ID" --output json)" || fail "cannot read hosted zone ${ZONE_ID}"
jq -e --arg name "${PROJECT_DOMAIN}." '.HostedZone.Name == $name and .HostedZone.Config.PrivateZone == false' \
  <<<"$zone" >/dev/null || fail "zone ${ZONE_ID} is not the public zone for ${PROJECT_DOMAIN}"
associations="$(strip_cr "$(aws eks list-pod-identity-associations --cluster-name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --namespace external-dns --service-account external-dns --query 'length(associations)' --output text)")"
[[ "$associations" == "1" ]] ||
  fail "expected 1 Pod Identity association for external-dns/external-dns, found ${associations} (apply terraform/platform with enable_external_dns = true)"
aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" --kubeconfig "$KUBECONFIG" --alias "$CLUSTER_NAME" >/dev/null
kc() { kubectl --context "$CLUSTER_NAME" "$@"; }

# --- hostname-ownership policy gate ---------------------------------------------
echo "==> Checking the Ingress hostname policy ${HOSTNAME_POLICY} is enforced"
policy="$(kc get validatingadmissionpolicy "$HOSTNAME_POLICY" -o json)" || fail "ValidatingAdmissionPolicy ${HOSTNAME_POLICY} not found"
jq -e '(.spec.failurePolicy // "Fail") == "Fail"' <<<"$policy" >/dev/null || fail "${HOSTNAME_POLICY} must fail closed (failurePolicy Fail)"
binding="$(kc get validatingadmissionpolicybinding "$HOSTNAME_POLICY_BINDING" -o json)" ||
  fail "ValidatingAdmissionPolicyBinding ${HOSTNAME_POLICY_BINDING} not found"
jq -e --arg p "$HOSTNAME_POLICY" '.spec.policyName == $p and ((.spec.validationActions // []) | index("Deny") != null)' \
  <<<"$binding" >/dev/null || fail "${HOSTNAME_POLICY_BINDING} must bind ${HOSTNAME_POLICY} with validationActions Deny"

squads="$(kc get namespaces -l team,environment -o json |
  jq -r '.items[] | [.metadata.name, .metadata.labels.team, .metadata.labels.environment] | @tsv')"
[[ -n "$squads" ]] || fail "no squad namespaces (labels team and environment) found"
dry_run_ingress() { # NAMESPACE HOST
  kc apply --dry-run=server -o name -f - <<EOF
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: external-dns-gate-check
  namespace: $1
spec:
  ingressClassName: traefik
  rules:
    - host: $2
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: gate-check
                port:
                  number: 80
EOF
}
checked=0
while IFS=$'\t' read -r ns team env; do
  case "$env" in
    dev) own="gate-check.${team}.dev.${PROJECT_DOMAIN}" ;;
    prod) own="gate-check.${team}.${PROJECT_DOMAIN}" ;;
    *) fail "namespace ${ns} has unexpected environment ${env}" ;;
  esac
  if dry_run_ingress "$ns" "gate-check.outside-project.invalid" >"${WORK}/out" 2>&1; then
    fail "${ns}: an Ingress for a host outside ${PROJECT_DOMAIN} was admitted; the hostname policy does not cover this namespace"
  fi
  grep -q "$HOSTNAME_POLICY" "${WORK}/out" ||
    fail "${ns}: the outside host was rejected, but not by ${HOSTNAME_POLICY}: $(cat "${WORK}/out")"
  dry_run_ingress "$ns" "$own" >"${WORK}/out" 2>&1 ||
    fail "${ns}: an Ingress for its own name ${own} was rejected: $(cat "${WORK}/out")"
  checked=$((checked + 1))
done <<<"$squads"
echo "    denied outside hosts and admitted own hosts in ${checked} squad namespaces (dry run)"

# --- install -----------------------------------------------------------------
echo "==> Installing ExternalDNS ${version} for zone ${ZONE_ID} (${PROJECT_DOMAIN})"
kc apply --server-side --field-manager="$FIELD_MANAGER" --request-timeout=60s -f "${DIR}/namespace.yaml" >/dev/null
helm upgrade --install external-dns "${WORK}/${file}" --kube-context "$CLUSTER_NAME" --namespace external-dns \
  --values "${DIR}/values.yaml" --set-string "domainFilters[0]=${PROJECT_DOMAIN}" \
  --set-string "extraArgs.zone-id-filter=${ZONE_ID}" --wait --timeout 5m
echo
echo "ExternalDNS installed from golden-path ${golden_path_commit}."
echo "Check its log for 'All records are already up to date' or the changes it made."
