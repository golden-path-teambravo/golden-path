#!/usr/bin/env bash
# Activates a Let's Encrypt ClusterIssuer for cert-manager (TEAMBRAVO-86).
# Kept separate from scripts/bootstrap-platform.sh, which installs cert-manager
# without any issuer.
#
# Usage: activate-cluster-issuers.sh staging [--dry-run]
#        activate-cluster-issuers.sh production --staging-certificate NAMESPACE/NAME [--dry-run]
#   staging      letsencrypt-staging (untrusted test certificates; use first)
#   production   letsencrypt-production; refused until the named Certificate
#                was issued by letsencrypt-staging (see below)
#   --dry-run    print the ClusterIssuer and stop; no AWS or cluster access
#
# Refuses to run until kubernetes/platform/cert-manager/issuer-config.env sets
# PROJECT_DOMAIN, committed. Creating an issuer registers an ACME account; it
# does not request a certificate.
#
# The ACME contact email is never committed. It is read from ACME_EMAIL in the
# environment or, if that is empty and the script runs in a terminal, from a
# prompt that does not echo. It is validated as before, written only into the
# temporary issuer file (never onto a command line) and never printed: --dry-run
# shows it as "<not shown>", shell tracing is switched off, and API errors have
# it replaced. The issuer file (mode 600, in a private temporary directory) is
# written just before the apply and removed straight after it and on any exit.
# An ACME_EMAIL line in issuer-config.env is refused.
#
# Before applying either issuer, server-side dry runs in every squad namespace
# check that what the HTTP-01 solver creates (an Ingress for the namespace's own
# host, a ClusterIP Service and the acmesolver Pod) is admitted by the hostname
# policy, Pod Security and any quota or LimitRange in force. Dry runs store nothing.
# Squad namespaces need a valid team label and environment dev or prod; the
# platform's shared monitoring namespace (team=platform, environment=shared) is
# skipped, and only that one. Anything else refuses before an issuer is applied.
#
# Production needs proof that staging issuance works end to end, not only that
# the staging issuer registered: the named Certificate must use the
# letsencrypt-staging ClusterIssuer, be Ready with a notAfter date, cover only
# names in the project domain, and its current CertificateRequest must be
# Approved and Ready. Secrets are never read.
#
# Environment: ACME_EMAIL (or the prompt). Not needed with --dry-run:
# AWS_ACCOUNT_ID, CLUSTER_NAME, AWS_REGION.
set -euo pipefail
# The contact email stays in this shell only: no process the script starts
# (git, sed, aws, kubectl, ...) inherits it in its environment.
export -n ACME_EMAIL
# Shell tracing (bash -x, or xtrace in an exported SHELLOPTS) would print the
# email wherever it is expanded, so it is switched off before the email is read.
case "$-" in *x*) set +x; echo "note: shell tracing is off in this script: it would print the contact email" >&2 ;; esac

fail() { echo "error: $*" >&2; exit 1; }
strip_cr() { local v="$1"; echo "${v//$'\r'/}"; }

usage() { fail "usage: $0 staging [--dry-run] | $0 production --staging-certificate NAMESPACE/NAME [--dry-run]"; }
ISSUER="${1:-}"
[[ $# -gt 0 ]] && shift
DRY_RUN=false
STAGING_CERT=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=true; shift ;;
    --staging-certificate) [[ $# -ge 2 ]] || usage; STAGING_CERT="$2"; shift 2 ;;
    *) usage ;;
  esac
done
case "$ISSUER" in
  staging) SERVER="https://acme-staging-v02.api.letsencrypt.org/directory"
    [[ -z "$STAGING_CERT" ]] || usage ;;
  production) SERVER="https://acme-v02.api.letsencrypt.org/directory"
    [[ "$DRY_RUN" == true || -n "$STAGING_CERT" ]] ||
      fail "production needs --staging-certificate NAMESPACE/NAME: a Certificate issued by letsencrypt-staging" ;;
  *) usage ;;
esac
K8S_NAME_RE='^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$'
if [[ -n "$STAGING_CERT" ]]; then
  STAGING_CERT_NS="${STAGING_CERT%%/*}"
  STAGING_CERT_NAME="${STAGING_CERT#*/}"
  [[ "$STAGING_CERT" == */* && "$STAGING_CERT_NS" =~ $K8S_NAME_RE && "$STAGING_CERT_NAME" =~ ^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$ ]] ||
    fail "--staging-certificate must be NAMESPACE/NAME"
fi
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
PROJECT_DOMAIN="" lineno=0
while IFS= read -r line || [[ -n "$line" ]]; do
  lineno=$((lineno + 1))
  line="${line%$'\r'}"
  [[ -z "$line" || "$line" == \#* ]] && continue
  case "$line" in
    PROJECT_DOMAIN=*) PROJECT_DOMAIN="${line#PROJECT_DOMAIN=}" ;;
    # Never echo this line: it may hold an address that must not be logged.
    ACME_EMAIL=*) fail "issuer-config.env must not contain ACME_EMAIL: the contact email is supplied at run time, never committed" ;;
    # Only the line number: the line itself could hold an address in another form.
    *) fail "issuer-config.env: unexpected line ${lineno} (only PROJECT_DOMAIN=... and comments are allowed)" ;;
  esac
done <"$CONFIG"

[[ -n "$PROJECT_DOMAIN" ]] ||
  fail "PROJECT_DOMAIN must be set in kubernetes/platform/cert-manager/issuer-config.env (reviewed PR) before an issuer is activated"
DOMAIN_RE='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$'
RESERVED_RE='(^|\.)(test|example|invalid|localhost|local|internal)$|(^|\.)example\.(com|net|org)$'
[[ "$PROJECT_DOMAIN" =~ $DOMAIN_RE && ${#PROJECT_DOMAIN} -le 253 ]] ||
  fail "PROJECT_DOMAIN must be a lowercase DNS name without a trailing dot"
[[ ! "$PROJECT_DOMAIN" =~ $RESERVED_RE ]] || fail "PROJECT_DOMAIN must be a real public domain, not a reserved test name"

# The contact email: from the environment, else a prompt that does not echo
# (only when standard input is a terminal). Never printed.
ACME_EMAIL="${ACME_EMAIL:-}"
if [[ -z "$ACME_EMAIL" && -t 0 ]]; then
  IFS= read -r -s -p "ACME contact email (not shown): " ACME_EMAIL || ACME_EMAIL=""
  echo >&2
fi
ACME_EMAIL="${ACME_EMAIL//$'\r'/}"
[[ -n "$ACME_EMAIL" ]] ||
  fail "no ACME contact email: run in a terminal to be asked for it, or set ACME_EMAIL in the environment (never commit it)"
[[ "$ACME_EMAIL" =~ ^[a-z0-9._%+-]+@(.+)$ ]] || fail "ACME_EMAIL must be a lowercase email address"
email_domain="${BASH_REMATCH[1]}"
[[ "$email_domain" =~ $DOMAIN_RE && ! "$email_domain" =~ $RESERVED_RE ]] ||
  fail "ACME_EMAIL must use a real, monitored address (Let's Encrypt rejects reserved domains)"

umask 077 # the issuer file holds the email: readable only by this user
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
# Values are validated above, so they contain no sed metacharacters but '.'.
# CRs are removed first: a Windows checkout (core.autocrlf) has CRLF endings.
# The email is not passed to sed: it would be visible on the process list. It
# is filled in below by the shell itself, quoted (it may start with a YAML
# indicator such as '%'; validation allows no quote or backslash).
tr -d '\r' <"$TEMPLATE" | sed -e "s|^  name: NAME$|  name: ${NAME}|" -e "s|name: NAME-account-key|name: ${NAME}-account-key|" \
  -e "s|server: SERVER$|server: ${SERVER}|" \
  -e "s|- PROJECT_DOMAIN$|- ${PROJECT_DOMAIN}|" >"${WORK}/template.yaml"
[[ "$(grep -c '^    email: ACME_EMAIL$' "${WORK}/template.yaml")" == 1 ]] ||
  fail "the template must have exactly one 'email: ACME_EMAIL' line"
! grep -Eq 'NAME|SERVER|ACME_EMAIL|PROJECT_DOMAIN' <(grep -v -e '^#' -e '^    email: ACME_EMAIL$' "${WORK}/template.yaml") ||
  fail "the template still has an unfilled placeholder"
render_issuer() { # EMAIL_TEXT -> the issuer on stdout (printf and read are builtins: no command line)
  local l
  while IFS= read -r l; do
    if [[ "$l" == "    email: ACME_EMAIL" ]]; then printf '    email: "%s"\n' "$1"; else printf '%s\n' "$l"; fi
  done <"${WORK}/template.yaml"
}

if [[ "$DRY_RUN" == true ]]; then
  render_issuer "<not shown>"
  exit 0
fi

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID must be set}"
: "${CLUSTER_NAME:?CLUSTER_NAME must be set, e.g. linkly-eks}"
: "${AWS_REGION:?AWS_REGION must be set, e.g. eu-west-2}"
for cmd in aws kubectl jq; do command -v "$cmd" >/dev/null || fail "$cmd is not installed"; done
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
# --- HTTP-01 solver admission (every squad namespace) -------------------------
# Shapes follow cert-manager v1.21.4 (pkg/issuer/acme/http): the solver Ingress
# carries an nginx allow-list annotation and the issuer's ingressClassName; the
# Service is ClusterIP (set in the issuer); the Pod uses the controller's
# default solver resources and a restricted security context.
SOLVER_IMAGE="quay.io/jetstack/cert-manager-acmesolver:v1.21.4"
SOLVER_LABELS='{"acme.cert-manager.io/http-domain":"0","acme.cert-manager.io/http-token":"0","acme.cert-manager.io/http01-solver":"true"}'
solver_objects() { # NAMESPACE HOST -> a List of the three objects, as JSON
  jq -n --arg ns "$1" --arg host "$2" --arg image "$SOLVER_IMAGE" --argjson labels "$SOLVER_LABELS" '
    {apiVersion: "v1", kind: "List", items: [
      {apiVersion: "v1", kind: "Service",
       metadata: {name: "cm-acme-http-solver-gate-check", namespace: $ns, labels: $labels},
       spec: {type: "ClusterIP", selector: $labels,
              ports: [{name: "http", port: 8089, targetPort: 8089}]}},
      {apiVersion: "v1", kind: "Pod",
       metadata: {name: "cm-acme-http-solver-gate-check", namespace: $ns, labels: $labels},
       spec: {restartPolicy: "OnFailure",
              securityContext: {runAsNonRoot: true, seccompProfile: {type: "RuntimeDefault"}},
              containers: [{name: "acmesolver", image: $image,
                args: ["--listen-port=8089", "--domain=\($host)", "--token=gate-check", "--key=gate-check"],
                ports: [{name: "http", containerPort: 8089}],
                resources: {requests: {cpu: "10m", memory: "64Mi"}, limits: {cpu: "100m", memory: "64Mi"}},
                securityContext: {readOnlyRootFilesystem: true, allowPrivilegeEscalation: false,
                                  capabilities: {drop: ["ALL"]}}}]}},
      {apiVersion: "networking.k8s.io/v1", kind: "Ingress",
       metadata: {name: "cm-acme-http-solver-gate-check", namespace: $ns, labels: $labels,
                  annotations: {"nginx.ingress.kubernetes.io/whitelist-source-range": "0.0.0.0/0,::/0"}},
       spec: {ingressClassName: "traefik", rules: [{host: $host, http: {paths: [{
         path: "/.well-known/acme-challenge/gate-check", pathType: "ImplementationSpecific",
         backend: {service: {name: "cm-acme-http-solver-gate-check", port: {number: 8089}}}}]}}]}}]}'
}
squads="$(kc get namespaces -l team,environment -o json |
  jq -r '.items[] | [.metadata.name, .metadata.labels.team, .metadata.labels.environment] | join("|")')"
[[ -n "$squads" ]] || fail "no squad namespaces (labels team and environment) found"
checked=0
# "|" cannot occur in a namespace name or label value, and unlike a tab it keeps
# empty values in place.
while IFS='|' read -r ns team env; do
  # The platform's shared monitoring namespace (team=platform,
  # environment=shared) runs no certificates: skip it by name, and only with
  # exactly those labels. Any other namespace is a squad namespace and must have
  # a valid team and environment dev or prod.
  if [[ "$ns" == monitoring ]]; then
    [[ "$team" == platform && "$env" == shared ]] ||
      fail "namespace monitoring must have team=platform and environment=shared (found team=${team} environment=${env})"
    continue
  fi
  [[ "$team" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || fail "namespace ${ns} has invalid team ${team:-<empty>}"
  case "$env" in
    dev) host="cert-check.${team}.dev.${PROJECT_DOMAIN}" ;;
    prod) host="cert-check.${team}.${PROJECT_DOMAIN}" ;;
    *) fail "namespace ${ns} has unexpected environment ${env:-<empty>}" ;;
  esac
  kc apply --dry-run=server -o name -f - <<<"$(solver_objects "$ns" "$host")" >"${WORK}/out" 2>&1 ||
    fail "${ns}: the HTTP-01 solver objects for ${host} would be rejected (hostname policy, Pod Security, quota or LimitRange): $(cat "${WORK}/out")"
  checked=$((checked + 1))
done <<<"$squads"
[[ "$checked" -gt 0 ]] || fail "no squad namespaces (labels team and environment) found"
echo "    HTTP-01 solver Ingress, Service and Pod admitted in ${checked} squad namespaces (dry run)"

if [[ "$ISSUER" == production ]]; then
  ready="$(strip_cr "$(kc get clusterissuer letsencrypt-staging --ignore-not-found \
    -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')")"
  [[ "$ready" == True ]] || fail "activate and test letsencrypt-staging first (it is not Ready)"
  cert="$(kc get certificate "$STAGING_CERT_NAME" -n "$STAGING_CERT_NS" -o json)" ||
    fail "Certificate ${STAGING_CERT} not found"
  jq -e --arg d "$PROJECT_DOMAIN" '
    .spec.issuerRef.name == "letsencrypt-staging" and .spec.issuerRef.kind == "ClusterIssuer" and
    (.spec.issuerRef.group // "cert-manager.io") == "cert-manager.io" and
    any(.status.conditions[]?; .type == "Ready" and .status == "True") and
    (.status.notAfter | type == "string") and ((.status.revision // 0) >= 1) and
    ((.spec.dnsNames // []) | length > 0 and
      all(.[]; endswith("." + $d) and (contains("*") | not))) and
    ((.spec.commonName // "") as $cn | $cn == "" or ($cn | endswith("." + $d)))
  ' <<<"$cert" >/dev/null ||
    fail "${STAGING_CERT} is not a Ready certificate issued by the letsencrypt-staging ClusterIssuer for names in ${PROJECT_DOMAIN}"
  revision="$(jq -r '.status.revision' <<<"$cert")"
  kc get certificaterequests -n "$STAGING_CERT_NS" -o json | jq -e --arg c "$STAGING_CERT_NAME" --arg r "$revision" '
    [.items[] | select(.metadata.annotations["cert-manager.io/certificate-name"] == $c and
                       .metadata.annotations["cert-manager.io/certificate-revision"] == $r)] |
    length == 1 and all(.[];
      .spec.issuerRef.name == "letsencrypt-staging" and .spec.issuerRef.kind == "ClusterIssuer" and
      any(.status.conditions[]?; .type == "Approved" and .status == "True") and
      any(.status.conditions[]?; .type == "Ready" and .status == "True"))
  ' >/dev/null ||
    fail "the current CertificateRequest for ${STAGING_CERT} (revision ${revision}) is not an approved, issued letsencrypt-staging request"
  echo "    ${STAGING_CERT} was issued by letsencrypt-staging (revision ${revision})"
fi

echo "==> Applying ClusterIssuer ${NAME} for ${PROJECT_DOMAIN}"
# Written only now, so the email is on disk for as short a time as possible.
render_issuer "$ACME_EMAIL" >"${WORK}/issuer.yaml"
# An API error can quote field values: the email is replaced before printing.
if ! applied="$(kc apply --server-side --field-manager="$FIELD_MANAGER" -f "${WORK}/issuer.yaml" 2>&1)"; then
  rm -f "${WORK}/issuer.yaml"
  fail "applying ClusterIssuer ${NAME} failed: ${applied//"$ACME_EMAIL"/<not shown>}"
fi
rm -f "${WORK}/issuer.yaml"
printf '%s\n' "${applied//"$ACME_EMAIL"/<not shown>}"
kc wait --for=condition=Ready "clusterissuer/${NAME}" --timeout=2m
echo "ClusterIssuer ${NAME} is Ready. No certificate was requested."
