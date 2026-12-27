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
#   SLACK_WEBHOOK_READER_PROFILE
#       AWS CLI profile for the scoped Slack webhook reader role.
#       Defaults to linkly-slack-webhook-reader.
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
# Traefik may read TLS Secrets only in the squad namespaces (scripts/bootstrap-platform.sh).
TRAEFIK_TLS_ACCESS="${REPO_ROOT}/kubernetes/platform/traefik/tls-secret-access.yaml"
VALUES_FILE="${ARGOCD_DIR}/values.yaml"
PIN_FILE="${ARGOCD_DIR}/gitops-revision"
LOCK_FILE="${ARGOCD_DIR}/gitops-admin-manifests"
MONITORING_DIR="${ARGOCD_DIR}/monitoring"
MONITORING_PIN_FILE="${MONITORING_DIR}/gitops-revision"
MONITORING_LOCK_FILE="${MONITORING_DIR}/gitops-manifests"
MONITORING_VALUES_PATH="platform/monitoring/values.yaml"
POLICY="${REPO_ROOT}/scripts/argocd_admin_policy.py"
PYTHON="${PYTHON:-python3}"
SLACK_WEBHOOK_HELPER="${REPO_ROOT}/scripts/slack_webhook_secret.py"
SLACK_WEBHOOK_SECRET_NAME="linkly/monitoring/slack-webhooks"
SLACK_WEBHOOK_READER_PROFILE="${SLACK_WEBHOOK_READER_PROFILE:-linkly-slack-webhook-reader}"

fail() { echo "error: $*" >&2; exit 1; }
policy() { "$PYTHON" "$POLICY" "$@"; }

for cmd in aws kubectl helm gh git "$PYTHON"; do
  command -v "$cmd" >/dev/null || fail "$cmd is not installed"
done

for f in \
  "$VALUES_FILE" \
  "$PIN_FILE" \
  "$LOCK_FILE" \
  "$POLICY" \
  "$SLACK_WEBHOOK_HELPER" \
  "${ARGOCD_DIR}"/projects/{default,dev,prod,monitoring}.yaml \
  "$MONITORING_PIN_FILE" \
  "$MONITORING_LOCK_FILE" \
  "${MONITORING_DIR}/namespace.yaml" \
  "${MONITORING_DIR}/application.yaml" \
  "$TRAEFIK_TLS_ACCESS"; do
  [[ -r "$f" ]] || fail "cannot read $f"
done

# Check the key file looks like an OpenSSH private key without printing it.
[[ -r "$GITOPS_SSH_KEY_FILE" ]] || fail "cannot read GITOPS_SSH_KEY_FILE"
grep -q -- '-----BEGIN OPENSSH PRIVATE KEY-----' "$GITOPS_SSH_KEY_FILE" ||
  fail "GITOPS_SSH_KEY_FILE is not an OpenSSH private key"

# The files that decide what is applied must be exactly as committed.
[[ -z "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all -- kubernetes/argocd \
  kubernetes/platform/traefik/tls-secret-access.yaml \
  scripts/bootstrap-argocd.sh scripts/argocd_admin_policy.py \
  scripts/slack_webhook_secret.py)" ]] ||
  fail "kubernetes/argocd, the Traefik TLS Secret access or the bootstrap scripts have uncommitted changes"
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

echo "==> Verifying the pinned monitoring GitOps commit"

monitoring_rev="$(policy read-pin "$MONITORING_PIN_FILE")" ||
  fail "no reviewed monitoring GitOps commit is pinned"

monitoring_blob="$(policy read-monitoring-lock "$MONITORING_LOCK_FILE")" ||
  fail "no approved monitoring values blob is pinned"

gh_get "${WORK}/monitoring.commit.json" \
  "repos/${GITOPS_REPO}/commits/${monitoring_rev}"

gh_get "${WORK}/monitoring.compare.json" \
  "repos/${GITOPS_REPO}/compare/${monitoring_rev}...main"

gh_get "${WORK}/monitoring.pulls.json" --paginate \
  "repos/${GITOPS_REPO}/commits/${monitoring_rev}/pulls"

monitoring_pr_info="$(policy verify-commit "$monitoring_rev" \
  "${WORK}/monitoring.commit.json" \
  "${WORK}/monitoring.compare.json" \
  "${WORK}/monitoring.pulls.json")" ||
  fail "${monitoring_rev} is not a reviewed merge into main"

read -r monitoring_pr_number monitoring_pr_author monitoring_pr_head \
  <<<"$monitoring_pr_info"

gh_get "${WORK}/monitoring.reviews.json" --paginate \
  "repos/${GITOPS_REPO}/pulls/${monitoring_pr_number}/reviews"

monitoring_approvers="$(policy verify-reviews \
  "$monitoring_pr_author" \
  "$monitoring_pr_head" \
  "${WORK}/monitoring.reviews.json")" ||
  fail "monitoring pull request #${monitoring_pr_number} lacks independent approval"

echo "    ${monitoring_rev}: pull request #${monitoring_pr_number} by ${monitoring_pr_author}, approved by ${monitoring_approvers}"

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
verify_origin() { # PATH BLOB REVISION
  local path="$1" blob="$2" revision="$3" commit prs number author head merge
  gh_get "${WORK}/origin.commits.json" "repos/${GITOPS_REPO}/commits?sha=${revision}&path=${path}&per_page=1"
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
  verify_origin "$path" "$blob" "$rev" ||
    fail "${path} at ${rev} is not the content of an approved pull request"
done 4<"${WORK}/found.txt"

to_json "${ARGOCD_DIR}"/projects/{default,dev,prod,monitoring}.yaml \
  >"${WORK}/projects.raw.json"

to_json "${MONITORING_DIR}/namespace.yaml" \
  >"${WORK}/monitoring-namespace.raw.json"

to_json "${MONITORING_DIR}/application.yaml" \
  >"${WORK}/monitoring-application.raw.json"

echo "==> Verifying the approved monitoring values"

gh_get "${WORK}/monitoring.values.metadata.json" \
  "repos/${GITOPS_REPO}/contents/${MONITORING_VALUES_PATH}?ref=${monitoring_rev}"

policy blob-of "${WORK}/monitoring.values.metadata.json" "$monitoring_blob" ||
  fail "monitoring values do not match the approved blob"

gh_get "${WORK}/monitoring.values.yaml" \
  -H "Accept: application/vnd.github.raw+json" \
  "repos/${GITOPS_REPO}/contents/${MONITORING_VALUES_PATH}?ref=${monitoring_rev}"

policy blob-sha "${WORK}/monitoring.values.yaml" "$monitoring_blob" ||
  fail "downloaded monitoring values do not match the approved blob"

verify_origin "$MONITORING_VALUES_PATH" "$monitoring_blob" "$monitoring_rev" ||
  fail "monitoring values are not the content of an approved pull request"

echo "==> Checking the admin manifests against the platform policy"
policy check namespaces "$rev" "${WORK}/platform-namespaces.raw.json" "${WORK}/namespaces.json" ||
  fail "platform/namespaces at ${rev} breaks the platform policy"
policy check applicationsets "$rev" "${WORK}/argocd-applicationsets.raw.json" "${WORK}/applicationsets.json" ||
  fail "argocd/applicationsets at ${rev} breaks the platform policy"
policy check projects - "${WORK}/projects.raw.json" "${WORK}/projects.json" ||
  fail "kubernetes/argocd/projects breaks the platform policy"

policy check monitoring-namespace "$monitoring_rev" \
  "${WORK}/monitoring-namespace.raw.json" \
  "${WORK}/monitoring-namespace.json" ||
  fail "monitoring namespace breaks the platform policy"

policy check monitoring-application "$monitoring_rev" \
  "${WORK}/monitoring-application.raw.json" \
  "${WORK}/monitoring-application.json" ||
  fail "monitoring Application breaks the platform policy"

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

echo "==> Retrieving Slack webhook credentials"

# Disable shell tracing before handling sensitive values.
set +x

reader_arn="$(aws sts get-caller-identity \
  --profile "$SLACK_WEBHOOK_READER_PROFILE" \
  --region "$AWS_REGION" \
  --query Arn \
  --output text \
  --no-cli-pager 2>/dev/null)" ||
  fail "could not authenticate using the Slack webhook reader profile"

reader_arn="${reader_arn//$'\r'/}"

[[ "$reader_arn" == "arn:aws:sts::${AWS_ACCOUNT_ID}:assumed-role/linkly-slack-webhook-reader-role/"* ]] ||
  fail "Slack webhook reader profile is not using the expected IAM role"

slack_secret_string="$(aws secretsmanager get-secret-value \
  --profile "$SLACK_WEBHOOK_READER_PROFILE" \
  --region "$AWS_REGION" \
  --secret-id "$SLACK_WEBHOOK_SECRET_NAME" \
  --query SecretString \
  --output json \
  --no-cli-pager 2>/dev/null)" ||
  fail "could not retrieve Slack webhook credentials from Secrets Manager"

slack_webhook_manifest="$(printf '%s' "$slack_secret_string" |
  "$PYTHON" "$SLACK_WEBHOOK_HELPER")" ||
  fail "Slack webhook credentials failed validation"

unset slack_secret_string

echo "    All seven Slack webhook credentials validated"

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

echo "==> Letting Traefik read TLS Secrets in the squad namespaces"
ssa -f "$TRAEFIK_TLS_ACCESS" || fail "could not apply ${TRAEFIK_TLS_ACCESS}"

echo "==> Applying the monitoring namespace"

ssa -f "${WORK}/monitoring-namespace.json" ||
  fail "could not apply the monitoring namespace"

echo "==> Restoring Slack webhook Secret"

printf '%s\n' "$slack_webhook_manifest" |
  ssa --force-conflicts -f - 2>/dev/null ||
  fail "could not restore monitoring/slack-webhooks Secret"

unset slack_webhook_manifest

echo "    monitoring/slack-webhooks reconciled"

echo "==> Applying the AppProjects"
# Argo CD creates the default project with everything allowed, so conflicts
# are forced to take it over and lock it. All four projects belong to the
# bootstrap alone; any other change to them is reverted here.
ssa --force-conflicts -f "${WORK}/projects.json" || fail "could not apply the AppProjects"

echo "==> Checking Grafana administrator credentials"

grafana_secret="$(kc -n monitoring get secret grafana-admin \
  --ignore-not-found -o name)" ||
  fail "could not check the Grafana administrator Secret"

if [[ -z "$grafana_secret" ]]; then
  echo "    Creating Grafana administrator Secret"

  (
    umask 077
    "$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(32), end="")' \
      >"${WORK}/grafana-admin-password"
  )

  kc -n monitoring create secret generic grafana-admin \
    --from-literal=admin-user=admin \
    --from-file=admin-password="${WORK}/grafana-admin-password" \
    >/dev/null ||
    fail "could not create the Grafana administrator Secret"

  rm -f "${WORK}/grafana-admin-password"
else
  echo "    Existing Grafana administrator Secret retained"
fi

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
apply_repo_secret gitops-repo-monitoring monitoring

check_repo_secrets after

echo "==> Applying ApplicationSets from ${rev}"
ssa -f "${WORK}/applicationsets.json" || fail "could not apply argocd/applicationsets (see the message above)"

echo "==> Applying the monitoring Application from ${monitoring_rev}"

ssa -f "${WORK}/monitoring-application.json" ||
  fail "could not apply the monitoring Application"

echo "==> Recording what was applied"
kc -n "$NAMESPACE" create configmap platform-bootstrap \
  --from-literal=gitopsRevision="$rev" \
  --from-literal=gitopsPullRequest="$pr_number" \
  --from-literal=chartVersion="$CHART_VERSION" \
  --from-literal=goldenPathCommit="$golden_path_commit" \
  --from-literal=monitoringGitopsRevision="$monitoring_rev" \
  --from-literal=monitoringGitopsPullRequest="$monitoring_pr_number" \
  --from-literal=monitoringValuesBlob="$monitoring_blob" \
  --dry-run=client -o yaml |
  kc label --local -f - "$MANAGED_LABEL" -o yaml |
  kc apply --server-side --field-manager=bootstrap-argocd --force-conflicts --request-timeout=60s -f - >/dev/null ||
  fail "could not record ConfigMap ${NAMESPACE}/platform-bootstrap"

# Objects applied earlier but no longer in the pinned commit are left in place.
# Removing them is a separate, manual admin step (see kubernetes/argocd/README.md).
revision_path='{range .items[*]}{.kind}/{.metadata.name}{" "}{.metadata.annotations.platform\.linkly\.internal/gitops-revision}{"\n"}{end}'

stale="$({
  kc -n "$NAMESPACE" get applicationsets.argoproj.io -l "$MANAGED_LABEL" -o jsonpath="$revision_path" || exit 1
  kc -n "$NAMESPACE" get applications.argoproj.io -l "$MANAGED_LABEL" -o jsonpath="$revision_path" || exit 1
  kc get namespaces -l "$MANAGED_LABEL" -o jsonpath="$revision_path" || exit 1
} | awk -v rev="$rev" -v monitoring_rev="$monitoring_rev" '
  $1 == "Namespace/monitoring" || $1 == "Application/monitoring" {
    if ($2 != monitoring_rev) print $1
    next
  }
  $2 != rev { print $1 }
')" || fail "could not list objects applied earlier"

if [[ -n "$stale" ]]; then
  echo "warning: objects not at their expected GitOps revision, left in place:" >&2
  while read -r item; do echo "    ${item}"; done <<<"$stale" >&2
fi

echo "==> Done. Argo CD bootstrap completed."
echo "    Services GitOps commit: ${rev}"
echo "    Monitoring GitOps commit: ${monitoring_rev}"
