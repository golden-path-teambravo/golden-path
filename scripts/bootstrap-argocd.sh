#!/usr/bin/env bash
# Installs Argo CD on the Linkly EKS cluster and applies the platform's
# admin-approved configuration (TEAMBRAVO-41, TEAMBRAVO-82), in this order:
#   1. squad namespaces and RBAC   golden-path-gitops: platform/namespaces/
#   2. the default, dev and prod AppProjects   this repo: kubernetes/argocd/projects/
#   3. the GitOps repository credentials (read-only deploy key), one Secret
#      scoped to each of the dev and prod projects
#   4. ApplicationSets             golden-path-gitops: argocd/applicationsets/
# Items 1 and 4 come from the reviewed GitOps commit pinned in
# kubernetes/argocd/gitops-revision, never from a branch, and must match the
# approved file list and hashes in kubernetes/argocd/gitops-admin-manifests.
#
# Everything is downloaded and checked before AWS or the cluster is contacted.
# If any check fails, nothing is changed. Safe to run again. Nothing is ever
# deleted: removing a file from the pin only produces a warning.
#
# Environment variables:
#   AWS_ACCOUNT_ID       AWS account the cluster must belong to
#   CLUSTER_NAME         EKS cluster name, e.g. linkly-eks
#   AWS_REGION           AWS region, e.g. eu-west-2
#   GITOPS_SSH_KEY_FILE  path to the deploy key's private key file
# AWS credentials come from the environment, for example AWS_PROFILE=linkly.
# GitHub access comes from the GitHub CLI (gh auth login), with read access to
# golden-path-gitops.
set -euo pipefail

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID must be set}"
: "${CLUSTER_NAME:?CLUSTER_NAME must be set, e.g. linkly-eks}"
: "${AWS_REGION:?AWS_REGION must be set, e.g. eu-west-2}"
: "${GITOPS_SSH_KEY_FILE:?GITOPS_SSH_KEY_FILE must point to the deploy key}"

CHART_VERSION="10.20.9" # Argo CD v3.6.6
# SHA-256 of argo-cd-10.20.9.tgz, as published in the argo-helm index and release.
CHART_SHA256="4846e5bd8707a226d486056bd022e3bb771f1fbd9aebc98e34f74516f76423e8"
CHART_REPO="https://argoproj.github.io/argo-helm"
NAMESPACE="argocd"
GITOPS_REPO="golden-path-teambravo/golden-path-gitops"
GITOPS_REPO_URL="git@github.com:${GITOPS_REPO}.git"
MANAGED_LABEL="platform.linkly.internal/managed-by=bootstrap-argocd"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARGOCD_DIR="${REPO_ROOT}/kubernetes/argocd"
VALUES_FILE="${ARGOCD_DIR}/values.yaml"
PIN_FILE="${ARGOCD_DIR}/gitops-revision"
LOCK_FILE="${ARGOCD_DIR}/gitops-admin-manifests"
POLICY="${REPO_ROOT}/scripts/argocd_admin_policy.py"
PYTHON="${PYTHON:-python3}"

fail() { echo "error: $*" >&2; exit 1; }
policy() { "$PYTHON" "$POLICY" "$@"; }

for cmd in aws kubectl helm gh git "$PYTHON"; do
  command -v "$cmd" >/dev/null || fail "$cmd is not installed"
done
for f in "$VALUES_FILE" "$PIN_FILE" "$LOCK_FILE" "$POLICY" "${ARGOCD_DIR}"/projects/{default,dev,prod}.yaml; do
  [[ -r "$f" ]] || fail "cannot read $f"
done
# Check the key file looks like an OpenSSH private key without printing it.
[[ -r "$GITOPS_SSH_KEY_FILE" ]] || fail "cannot read GITOPS_SSH_KEY_FILE"
grep -q -- '-----BEGIN OPENSSH PRIVATE KEY-----' "$GITOPS_SSH_KEY_FILE" ||
  fail "GITOPS_SSH_KEY_FILE is not an OpenSSH private key"

# The files that decide what is applied must be exactly as committed.
[[ -z "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all -- kubernetes/argocd \
  scripts/bootstrap-argocd.sh scripts/argocd_admin_policy.py)" ]] ||
  fail "kubernetes/argocd or the bootstrap scripts have uncommitted changes"
golden_path_commit="$(git -C "$REPO_ROOT" rev-parse HEAD)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
# A private kubeconfig, empty until the cluster checks pass. The user's own
# ~/.kube/config and current context are never read or changed.
export KUBECONFIG="${WORK}/kubeconfig"

gh_get() { # OUTPUT_FILE GH_API_ARGS...
  local out="$1"
  shift
  gh api "$@" >"$out" || fail "GitHub request failed: gh api $*"
}

# Converts manifests to JSON without contacting a cluster. kubectl parses the
# YAML; the policy check only accepts objects that carry this marker.
to_json() {
  local f
  for f in "$@"; do
    kubectl annotate --local -f "$f" -o json platform.linkly.internal/policy-check=1 ||
      fail "could not read $f"
  done
}

echo "==> Verifying the pinned GitOps commit"
rev="$(policy read-pin "$PIN_FILE")" ||
  fail "no reviewed GitOps commit is pinned in kubernetes/argocd/gitops-revision"
gh_get "${WORK}/commit.json" "repos/${GITOPS_REPO}/commits/${rev}"
gh_get "${WORK}/compare.json" "repos/${GITOPS_REPO}/compare/${rev}...main"
gh_get "${WORK}/pulls.json" --paginate "repos/${GITOPS_REPO}/commits/${rev}/pulls"
pr_info="$(policy verify-commit "$rev" "${WORK}/commit.json" "${WORK}/compare.json" "${WORK}/pulls.json")" ||
  fail "${rev} is not a reviewed merge into main"
read -r pr_number pr_author pr_head <<<"$pr_info"
gh_get "${WORK}/reviews.json" --paginate "repos/${GITOPS_REPO}/pulls/${pr_number}/reviews"
approvers="$(policy verify-reviews "$pr_author" "$pr_head" "${WORK}/reviews.json")" ||
  fail "pull request #${pr_number} is not approved by a second person on its final commit"
echo "    ${rev}: pull request #${pr_number} by ${pr_author}, approved by ${approvers}"

echo "==> Downloading platform/namespaces and argocd/applicationsets at ${rev}"
: >"${WORK}/found.txt"
for dir in platform/namespaces argocd/applicationsets; do
  key="${dir//\//-}"
  mkdir "${WORK}/${key}"
  gh_get "${WORK}/${key}.listing.json" "repos/${GITOPS_REPO}/contents/${dir}?ref=${rev}"
  listing="$(policy list-dir "$dir" "${WORK}/${key}.listing.json")" ||
    fail "${dir} at ${rev} contains files the bootstrap does not accept"
  files=()
  while read -r name blob <&3; do
    out="${WORK}/${key}/${name}"
    gh_get "$out" -H "Accept: application/vnd.github.raw+json" \
      "repos/${GITOPS_REPO}/contents/${dir}/${name}?ref=${rev}"
    policy blob-sha "$out" "$blob" || fail "download of ${dir}/${name} does not match ${rev}"
    echo "${blob} ${dir}/${name}" >>"${WORK}/found.txt"
    files+=("$out")
  done 3<<<"$listing"
  to_json "${files[@]}" >"${WORK}/${key}.raw.json"
done
policy check-lock "$LOCK_FILE" "${WORK}/found.txt" ||
  fail "the admin manifests at ${rev} are not the ones approved in kubernetes/argocd/gitops-admin-manifests"

# Every admin file must be exactly what an independently approved pull request
# merged into main contained, and its last change must come from that pull
# request. A direct push, an unreviewed change or a merge that altered the
# approved content stops the bootstrap. Branch protection is not relied on.
echo "==> Checking where each admin manifest came from"
verify_origin() { # PATH BLOB
  local path="$1" blob="$2" commit prs number author head merge
  gh_get "${WORK}/origin.commits.json" "repos/${GITOPS_REPO}/commits?sha=${rev}&path=${path}&per_page=1"
  commit="$(policy last-commit "${WORK}/origin.commits.json")" || return 1
  gh_get "${WORK}/origin.pulls.json" --paginate "repos/${GITOPS_REPO}/commits/${commit}/pulls"
  prs="$(policy merged-prs "${WORK}/origin.pulls.json")" || return 1
  while read -r number author head merge <&3; do
    if [[ "$merge" != "$commit" ]]; then
      gh_get "${WORK}/origin.prcommits.json" --paginate "repos/${GITOPS_REPO}/pulls/${number}/commits"
      policy has-commit "$commit" "${WORK}/origin.prcommits.json" 2>/dev/null || continue
    fi
    gh_get "${WORK}/origin.reviews.json" --paginate "repos/${GITOPS_REPO}/pulls/${number}/reviews"
    policy verify-reviews "$author" "$head" "${WORK}/origin.reviews.json" >/dev/null || continue
    gh_get "${WORK}/origin.contents.json" "repos/${GITOPS_REPO}/contents/${path}?ref=${head}"
    policy blob-of "${WORK}/origin.contents.json" "$blob" || continue
    echo "    ${path}: pull request #${number}"
    return 0
  done 3<<<"$prs"
  return 1
}
while read -r blob path <&4; do
  verify_origin "$path" "$blob" || fail "${path} at ${rev} is not the content of an approved pull request"
done 4<"${WORK}/found.txt"
to_json "${ARGOCD_DIR}"/projects/{default,dev,prod}.yaml >"${WORK}/projects.raw.json"

echo "==> Checking the admin manifests against the platform policy"
policy check namespaces "$rev" "${WORK}/platform-namespaces.raw.json" "${WORK}/namespaces.json" ||
  fail "platform/namespaces at ${rev} breaks the platform policy"
policy check applicationsets "$rev" "${WORK}/argocd-applicationsets.raw.json" "${WORK}/applicationsets.json" ||
  fail "argocd/applicationsets at ${rev} breaks the platform policy"
policy check projects - "${WORK}/projects.raw.json" "${WORK}/projects.json" ||
  fail "kubernetes/argocd/projects breaks the platform policy"

echo "==> Downloading and verifying Argo CD chart ${CHART_VERSION}"
helm pull argo-cd --repo "$CHART_REPO" --version "$CHART_VERSION" --destination "$WORK" >/dev/null ||
  fail "could not download chart argo-cd ${CHART_VERSION}"
CHART="${WORK}/argo-cd-${CHART_VERSION}.tgz"
policy sha256 "$CHART" "$CHART_SHA256" || fail "chart argo-cd ${CHART_VERSION} is not the pinned file"

echo "==> Checking AWS account and cluster"
current_account="$(aws sts get-caller-identity --query Account --output text)"
current_account="${current_account//$'\r'/}"
[[ "$current_account" == "$AWS_ACCOUNT_ID" ]] ||
  fail "signed in to account ${current_account}, expected ${AWS_ACCOUNT_ID}"
cluster_status="$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query cluster.status --output text)"
cluster_status="${cluster_status//$'\r'/}"
[[ "$cluster_status" == "ACTIVE" ]] || fail "cluster ${CLUSTER_NAME} is ${cluster_status}, not ACTIVE"

aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --kubeconfig "$KUBECONFIG" --alias "$CLUSTER_NAME" >/dev/null
CONTEXT="$CLUSTER_NAME"
kc() { kubectl --context "$CONTEXT" "$@"; }
ssa() { kc apply --server-side --field-manager=bootstrap-argocd --request-timeout=60s "$@" >/dev/null; }

# Checks the Argo CD repository Secrets and credential templates. kubectl's
# JSON goes straight to the policy through a pipe, never to disk or the
# screen; the policy reads only each Secret's name, labels, url and project.
# (jsonpath is not used: when a template fails, kubectl prints the whole
# object, key included.) The policy stops if any Secret would let a project
# other than dev or prod, or no project at all, use the GitOps repository
# credentials. Nothing is deleted.
REPO_SECRET_TYPES="repository,repository-write,repo-creds,repo-write-creds"
check_repo_secrets() { # before|after
  kc -n "$NAMESPACE" get secrets --request-timeout=60s \
    -l "argocd.argoproj.io/secret-type in (${REPO_SECRET_TYPES})" -o json |
    policy check-repo-secrets "$1" - ||
    fail "the repository credentials in ${NAMESPACE} are not as expected (see the message above)"
}

echo "==> Waiting for ${CLUSTER_NAME} nodes and DNS"
kc wait --for=condition=Ready nodes --all --timeout=10m
kc -n kube-system rollout status deployment/coredns --timeout=5m

echo "==> Checking existing repository credentials"
# Before anything is installed or applied, so a bad state changes nothing.
check_repo_secrets before

echo "==> Installing Argo CD chart ${CHART_VERSION}"
helm upgrade --install argocd "$CHART" \
  --kube-context "$CONTEXT" --namespace "$NAMESPACE" --create-namespace \
  --values "$VALUES_FILE" --wait --timeout 10m

echo "==> Applying squad namespaces and RBAC from ${rev}"
# Conflicts are not forced: if someone else changed one of these fields, the
# script stops instead of overwriting their change.
ssa -f "${WORK}/namespaces.json" || fail "could not apply platform/namespaces (see the message above)"

echo "==> Applying the AppProjects"
# Argo CD creates the default project with everything allowed, so conflicts
# are forced to take it over and lock it. All three projects belong to the
# bootstrap alone; any other change to them is reverted here.
ssa --force-conflicts -f "${WORK}/projects.json" || fail "could not apply the AppProjects"

echo "==> Connecting the GitOps repository (read-only deploy key)"
# One Secret per project, both with the same read-only deploy key. Argo CD
# only gives a project-scoped Secret to Applications and ApplicationSets of
# that exact project, so dev cannot use prod's and the locked default project
# can use neither. The key is not revoked separately per project: removing it
# in GitHub disconnects both.
# Each Secret is built in memory and sent with server-side apply, so the key
# is never written to disk, printed, passed as an argument (only its file
# path is), or copied into a last-applied-configuration annotation. The fixed
# names make a repeated run update the same two Secrets.
apply_repo_secret() { # NAME PROJECT
  if ! kc -n "$NAMESPACE" create secret generic "$1" \
    --from-literal=type=git \
    --from-literal=url="$GITOPS_REPO_URL" \
    --from-literal=project="$2" \
    --from-file=sshPrivateKey="$GITOPS_SSH_KEY_FILE" \
    --dry-run=client -o yaml |
    kc label --local -f - argocd.argoproj.io/secret-type=repository "$MANAGED_LABEL" -o yaml |
    kc apply --server-side --field-manager=bootstrap-argocd --request-timeout=60s -f - >/dev/null; then
    fail "could not apply Secret ${NAMESPACE}/$1 (see the message above)"
  fi
}
apply_repo_secret gitops-repo dev
apply_repo_secret gitops-repo-prod prod
check_repo_secrets after

echo "==> Applying ApplicationSets from ${rev}"
ssa -f "${WORK}/applicationsets.json" || fail "could not apply argocd/applicationsets (see the message above)"

echo "==> Recording what was applied"
kc -n "$NAMESPACE" create configmap platform-bootstrap \
  --from-literal=gitopsRevision="$rev" \
  --from-literal=gitopsPullRequest="$pr_number" \
  --from-literal=chartVersion="$CHART_VERSION" \
  --from-literal=goldenPathCommit="$golden_path_commit" \
  --dry-run=client -o yaml |
  kc label --local -f - "$MANAGED_LABEL" -o yaml |
  kc apply --server-side --field-manager=bootstrap-argocd --force-conflicts --request-timeout=60s -f - >/dev/null ||
  fail "could not record ConfigMap ${NAMESPACE}/platform-bootstrap"

# Objects applied earlier but no longer in the pinned commit are left in place.
# Removing them is a separate, manual admin step (see kubernetes/argocd/README.md).
revision_path='{range .items[*]}{.kind}/{.metadata.name}{" "}{.metadata.annotations.platform\.linkly\.internal/gitops-revision}{"\n"}{end}'
stale="$({
  kc -n "$NAMESPACE" get applicationsets.argoproj.io -l "$MANAGED_LABEL" -o jsonpath="$revision_path"
  kc get namespaces -l "$MANAGED_LABEL" -o jsonpath="$revision_path"
} | awk -v rev="$rev" '$2 != rev { print $1 }')" || fail "could not list objects applied earlier"
if [[ -n "$stale" ]]; then
  echo "warning: not in ${rev}, left in place:" >&2
  while read -r item; do echo "    ${item}"; done <<<"$stale" >&2
fi

echo "==> Done. Argo CD is installed in namespace ${NAMESPACE} with GitOps commit ${rev}."
