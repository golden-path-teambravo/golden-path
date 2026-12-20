#!/usr/bin/env bash
# Activates a Let's Encrypt ClusterIssuer for cert-manager (TEAMBRAVO-86).
# Kept separate from scripts/bootstrap-platform.sh, which installs cert-manager
# without any issuer.
#
# Usage: activate-cluster-issuers.sh staging|production [--dry-run]
#   staging      letsencrypt-staging (untrusted test certificates; use first)
#   production   letsencrypt-production; refused until letsencrypt-staging is Ready
#   --dry-run    print the ClusterIssuer and stop; no AWS or cluster access
#
# Refuses to run until kubernetes/platform/cert-manager/issuer-config.env sets
# both PROJECT_DOMAIN and ACME_EMAIL, committed. Creating an issuer registers
# an ACME account; it does not request a certificate.
#
# Environment (not needed with --dry-run): AWS_ACCOUNT_ID, CLUSTER_NAME, AWS_REGION.
set -euo pipefail

fail() { echo "error: $*" >&2; exit 1; }
strip_cr() { local v="$1"; echo "${v//$'\r'/}"; }

ISSUER="${1:-}"
DRY_RUN=false
[[ "${2:-}" == "--dry-run" ]] && DRY_RUN=true
[[ $# -le 2 && ( $# -lt 2 || "$DRY_RUN" == true ) ]] || fail "usage: $0 staging|production [--dry-run]"
case "$ISSUER" in
  staging) SERVER="https://acme-staging-v02.api.letsencrypt.org/directory" ;;
  production) SERVER="https://acme-v02.api.letsencrypt.org/directory" ;;
  *) fail "usage: $0 staging|production [--dry-run]" ;;
esac
NAME="letsencrypt-${ISSUER}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CM_DIR="${REPO_ROOT}/kubernetes/platform/cert-manager"
CONFIG="${CM_DIR}/issuer-config.env"
TEMPLATE="${CM_DIR}/cluster-issuer.yaml"
FIELD_MANAGER="activate-cluster-issuers"

for cmd in git sed; do command -v "$cmd" >/dev/null || fail "$cmd is not installed"; done
[[ -z "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all -- kubernetes/platform/cert-manager \
  scripts/activate-cluster-issuers.sh)" ]] ||
  fail "kubernetes/platform/cert-manager or this script have uncommitted changes"

# Reads KEY=value lines; the file is never sourced.
PROJECT_DOMAIN="" ACME_EMAIL=""
while IFS= read -r line || [[ -n "$line" ]]; do
  line="${line%$'\r'}"
  [[ -z "$line" || "$line" == \#* ]] && continue
  case "$line" in
    PROJECT_DOMAIN=*) PROJECT_DOMAIN="${line#PROJECT_DOMAIN=}" ;;
    ACME_EMAIL=*) ACME_EMAIL="${line#ACME_EMAIL=}" ;;
    *) fail "issuer-config.env: unexpected line: ${line}" ;;
  esac
done <"$CONFIG"

[[ -n "$PROJECT_DOMAIN" && -n "$ACME_EMAIL" ]] ||
  fail "PROJECT_DOMAIN and ACME_EMAIL must both be set in kubernetes/platform/cert-manager/issuer-config.env (reviewed PR) before an issuer is activated"
DOMAIN_RE='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
RESERVED_RE='(^|\.)(test|example|invalid|localhost|local|internal)$|(^|\.)example\.(com|net|org)$'
[[ "$PROJECT_DOMAIN" =~ $DOMAIN_RE && ${#PROJECT_DOMAIN} -le 253 ]] ||
  fail "PROJECT_DOMAIN must be a lowercase DNS name without a trailing dot"
[[ ! "$PROJECT_DOMAIN" =~ $RESERVED_RE ]] || fail "PROJECT_DOMAIN must be a real public domain, not a reserved test name"
[[ "$ACME_EMAIL" =~ ^[a-z0-9._%+-]+@(.+)$ ]] || fail "ACME_EMAIL must be a lowercase email address"
email_domain="${BASH_REMATCH[1]}"
[[ "$email_domain" =~ $DOMAIN_RE && ! "$email_domain" =~ $RESERVED_RE ]] ||
  fail "ACME_EMAIL must use a real, monitored address (Let's Encrypt rejects reserved domains)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
# Values are validated above, so they contain no sed metacharacters but '.'.
# CRs are removed first: a Windows checkout (core.autocrlf) has CRLF endings.
tr -d '\r' <"$TEMPLATE" | sed -e "s|^  name: NAME$|  name: ${NAME}|" -e "s|name: NAME-account-key|name: ${NAME}-account-key|" \
  -e "s|server: SERVER$|server: ${SERVER}|" -e "s|email: ACME_EMAIL$|email: ${ACME_EMAIL}|" \
  -e "s|- PROJECT_DOMAIN$|- ${PROJECT_DOMAIN}|" >"${WORK}/issuer.yaml"
! grep -Eq 'NAME|SERVER|ACME_EMAIL|PROJECT_DOMAIN' <(grep -v '^#' "${WORK}/issuer.yaml") ||
  fail "the template still has an unfilled placeholder"

if [[ "$DRY_RUN" == true ]]; then
  cat "${WORK}/issuer.yaml"
  exit 0
fi

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID must be set}"
: "${CLUSTER_NAME:?CLUSTER_NAME must be set, e.g. linkly-eks}"
: "${AWS_REGION:?AWS_REGION must be set, e.g. eu-west-2}"
for cmd in aws kubectl; do command -v "$cmd" >/dev/null || fail "$cmd is not installed"; done
account="$(strip_cr "$(aws sts get-caller-identity --query Account --output text)")"
[[ "$account" == "$AWS_ACCOUNT_ID" ]] || fail "signed in to account ${account}, expected ${AWS_ACCOUNT_ID}"
status="$(strip_cr "$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query cluster.status --output text)")"
[[ "$status" == ACTIVE ]] || fail "cluster ${CLUSTER_NAME} is ${status}, not ACTIVE"
export KUBECONFIG="${WORK}/kubeconfig"
aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --kubeconfig "$KUBECONFIG" --alias "$CLUSTER_NAME" >/dev/null
kc() { kubectl --context "$CLUSTER_NAME" "$@"; }

kc -n cert-manager rollout status deployment/cert-manager deployment/cert-manager-webhook \
  deployment/cert-manager-cainjector --timeout=2m >/dev/null ||
  fail "cert-manager is not running; run scripts/bootstrap-platform.sh first"
if [[ "$ISSUER" == production ]]; then
  ready="$(strip_cr "$(kc get clusterissuer letsencrypt-staging --ignore-not-found \
    -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')")"
  [[ "$ready" == True ]] || fail "activate and test letsencrypt-staging first (it is not Ready)"
fi

echo "==> Applying ClusterIssuer ${NAME} for ${PROJECT_DOMAIN}"
kc apply --server-side --field-manager="$FIELD_MANAGER" -f "${WORK}/issuer.yaml"
kc wait --for=condition=Ready "clusterissuer/${NAME}" --timeout=2m
echo "ClusterIssuer ${NAME} is Ready. No certificate was requested."
