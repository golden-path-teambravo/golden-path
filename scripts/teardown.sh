#!/usr/bin/env bash

# Stop execution if a command fails
set -euo pipefail

# 1. Project configuration
EXPECTED_ACCOUNT="264724983119"
AWS_PROFILE="${AWS_PROFILE:-linkly}"
AWS_REGION="eu-west-2"
STATE_REGION="eu-west-2"
STATE_BUCKET="linkly-tfstate-264724983119-eu-west-2"
CLUSTER_NAME="${1:-}"

export AWS_PROFILE AWS_REGION
export AWS_DEFAULT_REGION="$AWS_REGION"
export AWS_PAGER=""

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLATFORM_DIR="$SCRIPT_DIR/../terraform/platform"

echo "===================================="
echo "    LINKLY FOUNDATION TEARDOWN"
echo "===================================="

# 2. Check required tools
echo "[1/9] Checking required tools..."

for tool in aws terraform kubectl jq; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: $tool is not installed."
        exit 1
    fi
done

if [ -z "$CLUSTER_NAME" ]; then
    echo "Usage: $0 <eks-cluster-name>"
    exit 1
fi

# 3. Authenticate with AWS
echo "[2/9] Please authenticate with AWS in your browser."

unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
unset AWS_SESSION_TOKEN AWS_SECURITY_TOKEN

aws login --profile "$AWS_PROFILE"

# 4. Verify AWS identity
echo "[3/9] Verifying AWS account..."

CURRENT_ACCOUNT=$(aws sts get-caller-identity \
    --query Account --output text)

if [ "$CURRENT_ACCOUNT" != "$EXPECTED_ACCOUNT" ]; then
    echo "ERROR: Incorrect AWS account."
    exit 1
fi

CALLER_ARN=$(aws sts get-caller-identity \
    --query Arn --output text)

echo "AWS account verified."

# 5. Verify Terraform state protection
echo "[4/9] Checking Terraform state bucket..."

aws s3api head-bucket \
    --bucket "$STATE_BUCKET" \
    --expected-bucket-owner "$EXPECTED_ACCOUNT" \
    --region "$STATE_REGION"

cd "$PLATFORM_DIR"

terraform init -input=false

if [ "$(terraform workspace show)" != "default" ]; then
    echo "ERROR: Unexpected Terraform workspace."
    exit 1
fi

# Verify the cluster belongs to the platform state
CLUSTER_ARN="arn:aws:eks:${AWS_REGION}:${EXPECTED_ACCOUNT}:cluster/${CLUSTER_NAME}"

if ! terraform show -json | jq -e --arg arn "$CLUSTER_ARN" '
    [.values.root_module
    | recurse(.child_modules[]?)
    | .resources[]?
    | select(.type == "aws_eks_cluster")
    | .values.arn] == [$arn]
' >/dev/null; then
    echo "ERROR: Expected EKS cluster not found in platform state."
    exit 1
fi

# 6. Confirm teardown target
echo "[5/9] Confirming teardown target..."

echo ""
echo "Identity: $CALLER_ARN"
echo "AWS account: $CURRENT_ACCOUNT"
echo "Region: $AWS_REGION"
echo "EKS cluster: $CLUSTER_NAME"
echo "Terraform directory: $PLATFORM_DIR"
echo "Protected bucket: $STATE_BUCKET"
echo ""
echo "WARNING: This operation removes the running foundation."
echo "Kubernetes workloads and associated data may be lost."

read -r -p "Type DESTROY-LINKLY to continue: " CONFIRMATION

if [ "$CONFIRMATION" != "DESTROY-LINKLY" ]; then
    echo "Teardown cancelled."
    exit 0
fi

# Create temporary files and remove them when the script exits
umask 077
TEMP_DIR=$(mktemp -d)
trap 'rm -rf "$TEMP_DIR"' EXIT

export KUBECONFIG="$TEMP_DIR/kubeconfig"
PLAN_FILE="$TEMP_DIR/destroy.tfplan"

# 7. Clean up Kubernetes resources
echo "[6/9] Removing cluster-created resources..."

aws eks update-kubeconfig \
    --name "$CLUSTER_NAME" \
    --region "$AWS_REGION" \
    --kubeconfig "$KUBECONFIG"

kubectl get nodes

# Display existing ingress and service resources
kubectl get ingress,services --all-namespaces

# Remove ingress resources before deleting EKS
kubectl delete ingress --all --all-namespaces \
    --wait=true --timeout=10m

# Find services of type LoadBalancer
LOAD_BALANCERS=$(kubectl get services \
    --all-namespaces -o json | jq -r '
    .items[]
    | select(.spec.type == "LoadBalancer")
    | [.metadata.namespace, .metadata.name]
    | @tsv
')

# Delete only LoadBalancer services
while read -r NAMESPACE SERVICE; do
    if [ -n "$SERVICE" ]; then
        kubectl delete service "$SERVICE" \
            --namespace "$NAMESPACE" \
            --wait=true --timeout=10m
    fi
done <<< "$LOAD_BALANCERS"

# Find load balancers still present in the cluster VPC
VPC_ID=$(aws eks describe-cluster \
    --name "$CLUSTER_NAME" \
    --query cluster.resourcesVpcConfig.vpcId \
    --output text)

REMAINING_LBS=$(aws elbv2 describe-load-balancers \
    --query "LoadBalancers[?VpcId=='$VPC_ID'].LoadBalancerArn" \
    --output json)

REMAINING_CLASSIC_LBS=$(aws elb describe-load-balancers \
    --query "LoadBalancerDescriptions[?VPCId=='$VPC_ID'].LoadBalancerName" \
    --output json)

if [ "$(echo "$REMAINING_LBS" | jq length)" -ne 0 ] || \
   [ "$(echo "$REMAINING_CLASSIC_LBS" | jq length)" -ne 0 ]; then
    echo "ERROR: Load balancers remain in the platform VPC."
    echo "$REMAINING_LBS"
    echo "$REMAINING_CLASSIC_LBS"
    echo "Check their ownership and wait for cleanup before continuing."
    exit 1
fi

echo "No load balancers remain in the platform VPC."

# Check for persistent storage before destroying the cluster
kubectl get pvc --all-namespaces
kubectl get pv

if [ "$(kubectl get pv -o json | jq '.items | length')" -ne 0 ]; then
    echo "ERROR: Persistent volumes still exist."
    echo "Review storage retention and clean up unwanted volumes first."
    exit 1
fi

# 8. Generate and review Terraform destroy plan
echo "[7/9] Generating Terraform destroy plan..."

terraform plan -destroy \
    -input=false \
    -lock-timeout=5m \
    -out="$PLAN_FILE"

# Additional safeguard against deleting the state bucket
if ! terraform show -json "$PLAN_FILE" | jq -e \
    --arg bucket "$STATE_BUCKET" '
    [.resource_changes[]?
    | select(.type | startswith("aws_s3_bucket"))
    | select(
        .change.before.bucket == $bucket or
        .change.before.id == $bucket
      )
    | select(.change.actions | index("delete"))]
    | length == 0
' >/dev/null; then
    echo "ERROR: Destroy plan contains protected state bucket resources."
    exit 1
fi

echo ""
echo "Review the Terraform destroy plan above."

read -r -p "Type CONFIRM-DESTROY to apply: " APPROVAL

if [ "$APPROVAL" != "CONFIRM-DESTROY" ]; then
    echo "Terraform destruction cancelled."
    echo "Kubernetes cleanup has already been performed."
    exit 0
fi

# 9. Destroy platform infrastructure
echo "[8/9] Destroying platform infrastructure..."

terraform apply -input=false \
    -lock-timeout=5m \
    "$PLAN_FILE"

# 10. Verify retained state
echo "[9/9] Verifying protected state bucket..."

aws s3api head-bucket \
    --bucket "$STATE_BUCKET" \
    --expected-bucket-owner "$EXPECTED_ACCOUNT" \
    --region "$STATE_REGION"

echo ""
echo "===================================="
echo "    FOUNDATION TEARDOWN COMPLETE"
echo "===================================="
echo "Terraform state bucket preserved."
echo "Run scripts/check-resources.sh to verify remaining resources."