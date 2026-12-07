#!/usr/bin/env bash
set -euo pipefail

# Project settings: only the shared London platform may be destroyed.
EXPECTED_ACCOUNT="264724983119"
AWS_PROFILE="${AWS_PROFILE:-linkly}"
AWS_REGION="eu-west-2"
STATE_BUCKET="linkly-tfstate-264724983119-eu-west-2"
PLATFORM_KEY="platform/terraform.tfstate"
FOUNDATION_KEY="foundation/terraform.tfstate"
CLUSTER_NAME="${1:-}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLATFORM_DIR="$SCRIPT_DIR/../terraform/platform"
export AWS_PROFILE AWS_REGION AWS_DEFAULT_REGION="$AWS_REGION" AWS_PAGER=""

fail() { echo "ERROR: $*" >&2; exit 1; }
for tool in aws terraform kubectl jq; do
    command -v "$tool" >/dev/null 2>&1 || fail "$tool is not installed."
done
[ "$#" -eq 1 ] && [ -n "$CLUSTER_NAME" ] || fail "Usage: $0 <eks-cluster-name>"
[ -d "$PLATFORM_DIR" ] || fail "Platform directory not found."

# Reject Terraform overrides which could change the backend, workspace or plan.
if env | grep -E '^TF_(CLI_ARGS[^=]*|WORKSPACE|DATA_DIR|REATTACH_PROVIDERS)=' >/dev/null; then
    fail "Unset Terraform CLI, workspace and data directory overrides before teardown."
fi
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN
aws login --profile "$AWS_PROFILE"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
[ "$ACCOUNT" = "$EXPECTED_ACCOUNT" ] || fail "Incorrect AWS account."
CALLER=$(aws sts get-caller-identity --query Arn --output text)

# Isolate Terraform backend metadata, plan and Kubernetes context.
umask 077
TEMP_DIR=$(mktemp -d)
trap 'rm -rf "$TEMP_DIR"' EXIT
export TF_DATA_DIR="$TEMP_DIR/terraform-data"
export TF_WORKSPACE=default
export KUBECONFIG="$TEMP_DIR/kubeconfig"
PLAN_FILE="$TEMP_DIR/destroy.tfplan"

# Check the actual initialized backend, not just the presence of the bucket.
aws s3api head-bucket --bucket "$STATE_BUCKET" --expected-bucket-owner "$EXPECTED_ACCOUNT" --region "$AWS_REGION"
cd "$PLATFORM_DIR"
terraform init -input=false -reconfigure
jq -e --arg bucket "$STATE_BUCKET" --arg key "$PLATFORM_KEY" --arg region "$AWS_REGION" '
    .backend.type == "s3" and .backend.config.bucket == $bucket and
    .backend.config.key == $key and .backend.config.region == $region and
    .backend.config.use_lockfile == true
' "$TF_DATA_DIR/terraform.tfstate" >/dev/null || fail "Unexpected platform backend or missing S3 locking."
[ "$(terraform workspace show)" = default ] || fail "Unexpected workspace."

# Require both state objects and record the foundation object's fingerprint.
state_head() {
    aws s3api head-object --bucket "$STATE_BUCKET" --key "$1" \
        --expected-bucket-owner "$EXPECTED_ACCOUNT" --region "$AWS_REGION" \
        --query '{ETag:ETag,VersionId:VersionId,LastModified:LastModified}' --output json
}
state_head "$PLATFORM_KEY" >/dev/null
FOUNDATION_BEFORE=$(state_head "$FOUNDATION_KEY")

# Only operate on the EKS cluster recorded in platform state.
CLUSTER_ARN="arn:aws:eks:${AWS_REGION}:${EXPECTED_ACCOUNT}:cluster/${CLUSTER_NAME}"
terraform show -json | jq -e --arg arn "$CLUSTER_ARN" '
    [.values.root_module | recurse(.child_modules[]?) | .resources[]?
    | select(.type == "aws_eks_cluster") | .values.arn] == [$arn]
' >/dev/null || fail "Expected EKS cluster not found in platform state."
LIVE_ARN=$(aws eks describe-cluster --name "$CLUSTER_NAME" --query cluster.arn --output text)
[ "$LIVE_ARN" = "$CLUSTER_ARN" ] || fail "Unexpected live cluster."
VPC_ID=$(aws eks describe-cluster --name "$CLUSTER_NAME" --query cluster.resourcesVpcConfig.vpcId --output text)
terraform show -json | jq -e --arg vpc "$VPC_ID" '
    [.values.root_module | recurse(.child_modules[]?) | .resources[]?
    | select(.type == "aws_vpc") | .values.id] | index($vpc) != null
' >/dev/null || fail "Cluster VPC is not in platform state."

# Fail closed if the plan includes IAM or any state bucket deletion.
check_plan() {
    terraform show -json "$PLAN_FILE" | jq -e --arg bucket "$STATE_BUCKET" '
        [.resource_changes[]? | select(.change.actions | index("delete"))
        | select((.type | startswith("aws_iam_")) or
          ((.type | startswith("aws_s3_bucket")) and
          (.change.before.bucket == $bucket or .change.before.id == $bucket)))]
        | length == 0
    ' >/dev/null || fail "Destroy plan includes protected IAM or state bucket resources."
}
make_plan() {
    terraform plan -destroy -input=false -lock-timeout=5m -out="$PLAN_FILE"
    check_plan
}

# Inspect storage and the proposed destruction before deleting Kubernetes objects.
aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" --kubeconfig "$KUBECONFIG"
kubectl get nodes
kubectl get ingress,services --all-namespaces
kubectl get pvc --all-namespaces
kubectl get pv
check_storage() {
    local pv_count pvc_count
    pv_count=$(kubectl get pv -o json | jq '.items | length')
    pvc_count=$(kubectl get pvc --all-namespaces -o json | jq '.items | length')
    [ "$pv_count" -eq 0 ] && [ "$pvc_count" -eq 0 ] || fail "Persistent storage exists. Agree on backups and retention before teardown."
}
check_storage
make_plan
printf '\nIdentity: %s\nAccount: %s\nRegion: %s\nCluster: %s\nPlatform state: %s\nRetained IAM state: %s\n' \
    "$CALLER" "$ACCOUNT" "$AWS_REGION" "$CLUSTER_NAME" "$PLATFORM_KEY" "$FOUNDATION_KEY"
echo "WARNING: Kubernetes ingress and LoadBalancer services will be deleted."
echo "Confirm the team has approved teardown, paused deployment/reconciliation and reviewed application data."
read -r -p "Type DESTROY-LINKLY to continue: " CONFIRMATION
[ "$CONFIRMATION" = DESTROY-LINKLY ] || { echo "Teardown cancelled."; exit 0; }

# Keep controllers running until their AWS load balancers have been removed.
kubectl delete ingress --all --all-namespaces --wait=true --timeout=10m
LOAD_BALANCERS=$(kubectl get services --all-namespaces -o json | jq -r '
    .items[] | select(.spec.type == "LoadBalancer") | [.metadata.namespace, .metadata.name] | @tsv
')
while IFS=$'\t' read -r NAMESPACE SERVICE; do
    if [ -n "$SERVICE" ]; then
        kubectl delete service "$SERVICE" --namespace "$NAMESPACE" --wait=true --timeout=10m
    fi
done <<< "$LOAD_BALANCERS"

# Do not destroy EKS while load balancers remain in its VPC.
REMAINING_LBS=$(aws elbv2 describe-load-balancers --query "LoadBalancers[?VpcId=='$VPC_ID'].LoadBalancerArn" --output json)
REMAINING_CLASSIC_LBS=$(aws elb describe-load-balancers --query "LoadBalancerDescriptions[?VPCId=='$VPC_ID'].LoadBalancerName" --output json)
if [ "$(jq length <<< "$REMAINING_LBS")" -ne 0 ] || [ "$(jq length <<< "$REMAINING_CLASSIC_LBS")" -ne 0 ]; then
    printf '%s\n%s\n' "$REMAINING_LBS" "$REMAINING_CLASSIC_LBS"
    fail "Load balancers remain. Check ownership and wait for controller cleanup."
fi
check_storage

# Generate a fresh plan after Kubernetes cleanup and review it again.
make_plan
[ "$(state_head "$FOUNDATION_KEY")" = "$FOUNDATION_BEFORE" ] || fail "Foundation state changed during teardown preparation."
read -r -p "Type CONFIRM-DESTROY to apply the reviewed plan: " APPROVAL
if [ "$APPROVAL" != CONFIRM-DESTROY ]; then
    echo "Terraform destruction cancelled. Kubernetes cleanup has already occurred."
    exit 0
fi
[ "$(state_head "$FOUNDATION_KEY")" = "$FOUNDATION_BEFORE" ] || fail "Foundation state changed before apply."
terraform apply -input=false -lock-timeout=5m "$PLAN_FILE"

# Verify both state objects remain and IAM state has not changed.
aws s3api head-bucket --bucket "$STATE_BUCKET" --expected-bucket-owner "$EXPECTED_ACCOUNT" --region "$AWS_REGION"
state_head "$PLATFORM_KEY" >/dev/null
[ "$(state_head "$FOUNDATION_KEY")" = "$FOUNDATION_BEFORE" ] || fail "Foundation state fingerprint changed. Investigate before redeploying."
echo "Platform teardown complete. State bucket and foundation state verified."
echo "Run scripts/check-resources.sh to review remaining infrastructure and IAM."
