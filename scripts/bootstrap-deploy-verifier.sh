#!/usr/bin/env bash
# Installs the deploy verifier (TEAMBRAVO-116, 117) on the Linkly EKS cluster:
# the deploy-verifier namespace, its two runner ServiceAccounts and RBAC, the
# admission guard for access-test Jobs, the code ConfigMap, the CronJobs, and
# the GitHub App Secret. See kubernetes/platform/deploy-verifier/README.md.
#
# Run it after scripts/bootstrap-argocd.sh (which creates the squad
# namespaces), from a clean checkout of a commit that is on origin/main: the
# code the cluster runs is read from that commit, never from the working tree.
# Safe to run again; it keeps the original installation time so no release
# is skipped. Nothing is deleted.
#
# Environment variables:
#   AWS_ACCOUNT_ID             AWS account the cluster must belong to
#   CLUSTER_NAME               EKS cluster name, e.g. linkly-eks
#   AWS_REGION                 AWS region, e.g. eu-west-2
#   DEPLOY_VERIFIER_APP_ID     the linkly-deploy-verifier GitHub App's ID
#   DEPLOY_VERIFIER_KEY_FILE   path to its private key (.pem), stored outside
#                              every Git repository and readable only by you
# AWS credentials come from the environment, for example AWS_PROFILE=linkly.
#
# The key is never printed, copied to disk or passed on a command line: kubectl
# reads it from the file and the Secret manifest goes through a pipe.
set -euo pipefail

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID must be set}"
: "${CLUSTER_NAME:?CLUSTER_NAME must be set, e.g. linkly-eks}"
: "${AWS_REGION:?AWS_REGION must be set, e.g. eu-west-2}"
: "${DEPLOY_VERIFIER_APP_ID:?DEPLOY_VERIFIER_APP_ID must be set to the GitHub App ID}"
: "${DEPLOY_VERIFIER_KEY_FILE:?DEPLOY_VERIFIER_KEY_FILE must be set to the App private key file}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FIELD_MANAGER="bootstrap-deploy-verifier"
NAMESPACE="deploy-verifier"
PYTHON="${PYTHON:-python3}"
SQUAD_NAMESPACES=(accounts-dev accounts-prod analytics-dev analytics-prod growth-dev growth-prod
  integrations-dev integrations-prod links-dev links-prod mobile-dev mobile-prod)

fail() { echo "error: $*" >&2; exit 1; }
strip_cr() { local v="$1"; echo "${v//$'\r'/}"; }

for cmd in aws kubectl git "$PYTHON"; do
  command -v "$cmd" >/dev/null || fail "$cmd is not installed"
done

# --- the key file: outside every repository, private, a valid RSA key -----------------
[[ "$DEPLOY_VERIFIER_APP_ID" =~ ^[0-9]+$ ]] || fail "DEPLOY_VERIFIER_APP_ID must be a number"
[[ -f "$DEPLOY_VERIFIER_KEY_FILE" && -r "$DEPLOY_VERIFIER_KEY_FILE" ]] ||
  fail "DEPLOY_VERIFIER_KEY_FILE is not a readable file"
key_dir="$(cd "$(dirname "$DEPLOY_VERIFIER_KEY_FILE")" && pwd -P)"
if git -C "$key_dir" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  fail "the key file is inside a Git working tree; keep it outside every repository"
fi
case "$(uname -s)" in
  Linux | Darwin)
    perms="$(stat -c '%a' "$DEPLOY_VERIFIER_KEY_FILE" 2>/dev/null || stat -f '%Lp' "$DEPLOY_VERIFIER_KEY_FILE")"
    [[ "$perms" =~ ^[4-7]00$ ]] || fail "the key file must be readable only by you (chmod 600), not mode ${perms}"
    ;;
esac
# Parsed by the same code the runner uses; errors never contain key material.
"$PYTHON" -B - "$DEPLOY_VERIFIER_KEY_FILE" "${REPO_ROOT}/scripts/deploy-verifier" <<'EOF' ||
import sys
sys.path.insert(0, sys.argv[2])
import github_app
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        github_app.load_private_key(fh.read())
except (OSError, ValueError, UnicodeDecodeError) as e:
    print(f"error: the key file is not a usable RSA private key: {type(e).__name__}", file=sys.stderr)
    sys.exit(1)
EOF
  fail "check DEPLOY_VERIFIER_KEY_FILE"

# --- the code: committed, and on origin/main --------------------------------------------
[[ -z "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all -- scripts/deploy-verifier \
  scripts/verify_deployment.py scripts/verify_service_access.py scripts/access-test \
  scripts/bootstrap-deploy-verifier.sh kubernetes/platform/deploy-verifier)" ]] ||
  fail "the deploy verifier files have uncommitted changes"
git -C "$REPO_ROOT" fetch --quiet origin main || fail "could not fetch origin main"
commit="$(git -C "$REPO_ROOT" rev-parse HEAD)"
git -C "$REPO_ROOT" merge-base --is-ancestor "$commit" origin/main ||
  fail "HEAD ${commit} is not on origin/main; install only reviewed code"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
# A private kubeconfig; the user's own ~/.kube/config is never read or changed.
export KUBECONFIG="${WORK}/kubeconfig"

echo "==> Checking AWS account and cluster"
current_account="$(strip_cr "$(aws sts get-caller-identity --query Account --output text)")"
[[ "$current_account" == "$AWS_ACCOUNT_ID" ]] ||
  fail "signed in to account ${current_account}, expected ${AWS_ACCOUNT_ID}"
cluster_status="$(strip_cr "$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query cluster.status --output text)")"
[[ "$cluster_status" == "ACTIVE" ]] || fail "cluster ${CLUSTER_NAME} is ${cluster_status}, not ACTIVE"
aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --kubeconfig "$KUBECONFIG" --alias "$CLUSTER_NAME" >/dev/null
kc() { kubectl --context "$CLUSTER_NAME" "$@"; }

for ns in argocd traefik "${SQUAD_NAMESPACES[@]}"; do
  kc get namespace "$ns" -o name >/dev/null 2>&1 ||
    fail "namespace ${ns} does not exist; run scripts/bootstrap-platform.sh and scripts/bootstrap-argocd.sh first"
done

# Keep the first installation time: releases since then are all reported.
installed_at="$(strip_cr "$(kc -n "$NAMESPACE" get configmap deploy-verifier-settings \
  -o jsonpath='{.data.INSTALLED_AT}' 2>/dev/null || true)")"
[[ "$installed_at" =~ ^[0-9]+$ ]] || installed_at="$(date -u +%s)"

echo "==> Rendering manifests from golden-path ${commit}"
"$PYTHON" -B "${REPO_ROOT}/scripts/deploy-verifier/render.py" --commit "$commit" \
  --installed-at "$installed_at" >"${WORK}/manifests.json"

echo "==> Applying the namespace, RBAC, admission guard, code and CronJobs"
# Not forced: if someone else changed these fields, stop instead of overwriting.
kc apply --server-side --field-manager="$FIELD_MANAGER" --request-timeout=60s \
  -f "${WORK}/manifests.json" >/dev/null

echo "==> Storing the GitHub App key in Secret ${NAMESPACE}/github-app"
# Built client-side and sent through a pipe; server-side apply keeps no copy in
# an annotation. Running this again with a new key file replaces the key.
kc -n "$NAMESPACE" create secret generic github-app \
  --from-literal=app-id="$DEPLOY_VERIFIER_APP_ID" \
  --from-file=private-key.pem="$DEPLOY_VERIFIER_KEY_FILE" \
  --dry-run=client -o json |
  kc apply --server-side --force-conflicts --field-manager="$FIELD_MANAGER" --request-timeout=60s -f - >/dev/null

echo "==> Checking the runners' access"
DEPLOY_SA="system:serviceaccount:${NAMESPACE}:deploy-verifier"
ACCESS_SA="system:serviceaccount:${NAMESPACE}:access-verifier"
expect() { # yes|no USER VERB RESOURCE [kubectl args...]
  local want="$1" user="$2"; shift 2
  local got
  got="$(strip_cr "$(kc auth can-i --as="$user" "$@" 2>/dev/null || true)")"
  [[ "$got" == "$want" ]] || fail "expected '${want}' for ${user##*:} can-i $*, got '${got}'"
}
expect yes "$DEPLOY_SA" list applications.argoproj.io -n argocd
expect yes "$DEPLOY_SA" get pods -n links-dev
expect no "$DEPLOY_SA" get secrets -n "$NAMESPACE"
expect no "$DEPLOY_SA" create jobs.batch -n links-dev
expect yes "$ACCESS_SA" create jobs.batch -n links-dev
expect no "$ACCESS_SA" create jobs.batch -n kube-system
expect no "$ACCESS_SA" get secrets -n "$NAMESPACE"
expect no "$ACCESS_SA" create pods -n links-dev
kc get validatingadmissionpolicybinding access-verifier-jobs access-verifier-job-deletes -o name >/dev/null ||
  fail "the admission guard is missing"

echo
echo "Deploy verifier installed from golden-path ${commit} (installed at ${installed_at})."
echo "First runs: deploy-check every 2 minutes, access-check every 5. To run one now:"
echo "  kubectl -n ${NAMESPACE} create job --from=cronjob/deploy-check deploy-check-manual-\$(date +%s)"
