#!/usr/bin/env bash
# Installs Argo CD on the Linkly EKS cluster and connects it to the GitOps
# repository with a read-only deploy key (TEAMBRAVO-41).
#
# Non-interactive and safe to run again. All inputs come from environment
# variables, so the same script runs locally and in a pipeline:
#   AWS_ACCOUNT_ID       AWS account the cluster must belong to
#   CLUSTER_NAME         EKS cluster name, e.g. linkly-eks
#   AWS_REGION           AWS region, e.g. eu-west-2
#   GITOPS_SSH_KEY_FILE  path to the deploy key's private key file
set -euo pipefail

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID must be set}"
: "${CLUSTER_NAME:?CLUSTER_NAME must be set, e.g. linkly-eks}"
: "${AWS_REGION:?AWS_REGION must be set, e.g. eu-west-2}"
: "${GITOPS_SSH_KEY_FILE:?GITOPS_SSH_KEY_FILE must point to the deploy key}"

CHART_VERSION="10.20.6" # Argo CD v3.6.4
NAMESPACE="argocd"
GITOPS_REPO_URL="git@github.com:golden-path-teambravo/golden-path-gitops.git"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VALUES_FILE="${REPO_ROOT}/kubernetes/argocd/values.yaml"

fail() { echo "error: $*" >&2; exit 1; }

for cmd in aws kubectl helm; do
  command -v "$cmd" >/dev/null || fail "$cmd is not installed"
done
[[ -r "$VALUES_FILE" ]] || fail "cannot read $VALUES_FILE"
# Check the key file looks like an OpenSSH private key without printing it.
[[ -r "$GITOPS_SSH_KEY_FILE" ]] || fail "cannot read GITOPS_SSH_KEY_FILE"
grep -q -- '-----BEGIN OPENSSH PRIVATE KEY-----' "$GITOPS_SSH_KEY_FILE" ||
  fail "GITOPS_SSH_KEY_FILE is not an OpenSSH private key"

echo "==> Checking AWS account and cluster"
current_account="$(aws sts get-caller-identity --query Account --output text)"
[[ "$current_account" == "$AWS_ACCOUNT_ID" ]] ||
  fail "signed in to account ${current_account}, expected ${AWS_ACCOUNT_ID}"
cluster_status="$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query cluster.status --output text)"
[[ "$cluster_status" == "ACTIVE" ]] || fail "cluster ${CLUSTER_NAME} is ${cluster_status}, not ACTIVE"

# Use a private kubeconfig that only knows this cluster. The user's own
# ~/.kube/config and current context are never read or changed.
KUBECONFIG="$(mktemp)"
export KUBECONFIG
trap 'rm -f "$KUBECONFIG"' EXIT
aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --kubeconfig "$KUBECONFIG" --alias "$CLUSTER_NAME" >/dev/null
CONTEXT="$CLUSTER_NAME"
kc() { kubectl --context "$CONTEXT" "$@"; }

echo "==> Waiting for ${CLUSTER_NAME} nodes and DNS"
kc wait --for=condition=Ready nodes --all --timeout=10m
kc -n kube-system rollout status deployment/coredns --timeout=5m

echo "==> Installing Argo CD chart ${CHART_VERSION}"
helm upgrade --install argocd argo-cd \
  --repo https://argoproj.github.io/argo-helm --version "$CHART_VERSION" \
  --kube-context "$CONTEXT" --namespace "$NAMESPACE" --create-namespace \
  --values "$VALUES_FILE" --wait --timeout 10m

echo "==> Connecting the GitOps repository (read-only deploy key)"
# The Secret is built in memory and sent with server-side apply, so the key
# is never written to disk, printed, or copied into a
# last-applied-configuration annotation. project=dev lets only the dev
# project use this repository. Conflicts are not forced: if someone else
# changed this Secret, the script stops instead of overwriting their change.
if ! kc -n "$NAMESPACE" create secret generic gitops-repo \
  --from-literal=type=git \
  --from-literal=url="$GITOPS_REPO_URL" \
  --from-literal=project=dev \
  --from-file=sshPrivateKey="$GITOPS_SSH_KEY_FILE" \
  --dry-run=client -o yaml |
  kc label --local -f - argocd.argoproj.io/secret-type=repository -o yaml |
  kc apply --server-side --field-manager=bootstrap-argocd --request-timeout=60s -f - >/dev/null; then
  fail "could not apply Secret ${NAMESPACE}/gitops-repo (see the message above)"
fi

echo "==> Done. Argo CD is installed in namespace ${NAMESPACE}."
