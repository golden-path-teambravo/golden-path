#!/usr/bin/env bash
set -euo pipefail

# Project settings: only the shared London platform may be destroyed.
EXPECTED_ACCOUNT="264724983119"
AWS_PROFILE="${AWS_PROFILE:-linkly}"
AWS_REGION="eu-west-2"
STATE_BUCKET="linkly-tfstate-264724983119-eu-west-2"
PLATFORM_KEY="platform/terraform.tfstate"
FOUNDATION_KEY="foundation/terraform.tfstate"
CLUSTER_NAME=""
DELETE_STORAGE=false
if [ "${1:-}" = --delete-storage ]; then
    DELETE_STORAGE=true
    shift
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLATFORM_DIR="$SCRIPT_DIR/../terraform/platform"
export AWS_PROFILE AWS_REGION AWS_DEFAULT_REGION="$AWS_REGION" AWS_PAGER=""

# Stop immediately when a safety check fails.
fail() { echo "ERROR: $*" >&2; exit 1; }
for tool in aws terraform jq; do
    command -v "$tool" >/dev/null 2>&1 || fail "$tool is not installed."
done
[ "$#" -eq 0 ] || fail "Usage: $0 [--delete-storage]"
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
terraform init -input=false -reconfigure -lockfile=readonly
jq -e --arg bucket "$STATE_BUCKET" --arg key "$PLATFORM_KEY" --arg region "$AWS_REGION" '
    .backend.type == "s3" and .backend.config.bucket == $bucket and
    .backend.config.key == $key and .backend.config.region == $region and
    .backend.config.use_lockfile == true
' "$TF_DATA_DIR/terraform.tfstate" >/dev/null || fail "Unexpected platform backend or missing S3 locking."
[ "$(terraform workspace show)" = default ] || fail "Unexpected workspace."

# Return metadata for an existing state object, or absent only after a successful listing.
state_fingerprint() {
    local key="$1" objects present
    objects=$(aws s3api list-objects-v2 --bucket "$STATE_BUCKET" --prefix "$key" \
        --expected-bucket-owner "$EXPECTED_ACCOUNT" --output json) || return 1
    present=$(jq -er --arg key "$key" '
        if type == "object" and ((.Contents // []) | type == "array") then
            [(.Contents // [])[] | select(.Key == $key)] | length
        else error("Invalid S3 response") end
    ' <<< "$objects") || return 1
    if [ "$present" -eq 0 ]; then
        echo absent
    else
        aws s3api head-object --bucket "$STATE_BUCKET" --key "$key" \
            --expected-bucket-owner "$EXPECTED_ACCOUNT" \
            --query '{ETag:ETag,VersionId:VersionId,LastModified:LastModified}' --output json
    fi
}

FOUNDATION_BEFORE=$(state_fingerprint "$FOUNDATION_KEY")
PLATFORM_BEFORE=$(state_fingerprint "$PLATFORM_KEY")
if [ "$PLATFORM_BEFORE" = absent ]; then
    echo "No current platform state. No destruction attempted."
    echo "Run scripts/check-resources.sh and investigate any untracked resources or missing state."
    exit 0
fi

# Read state successfully before deciding whether Kubernetes is required.
STATE_FILE="$TEMP_DIR/platform-state.json"
terraform state pull > "$STATE_FILE"
jq -e '.version == 4 and (.resources | type == "array") and (.lineage | type == "string") and all(.resources[]; (.instances | type == "array"))' "$STATE_FILE" >/dev/null || fail "Invalid or missing platform state."
# Reject ambiguous replacement instances instead of skipping cleanup.
jq -e '[.resources[] | select(.mode == "managed" and .type == "aws_eks_cluster") | .instances[] | select(.deposed != null)] | length == 0' "$STATE_FILE" >/dev/null || fail "Deposed EKS cluster in state; investigate first."
CLUSTERS=$(jq -c '[.resources[] | select(.mode == "managed" and .type == "aws_eks_cluster") | .instances[].attributes]' "$STATE_FILE")
CLUSTER_COUNT=$(jq length <<< "$CLUSTERS")
VPCS=$(jq -c '[.resources[] | select(.mode == "managed" and .type == "aws_vpc") | .instances[].attributes.id]' "$STATE_FILE")
jq -e 'all(.[]; type == "string" and test("^vpc-[0-9a-f]+$"))' <<< "$VPCS" >/dev/null || fail "Invalid VPC IDs in state."
case "$CLUSTER_COUNT" in
    0) echo "No EKS cluster in platform state. Skipping Kubernetes cleanup." ;;
    1)
        command -v kubectl >/dev/null 2>&1 || fail "kubectl is required for EKS cleanup."
        CLUSTER_NAME=$(jq -er '.[0].name | strings | select(length > 0)' <<< "$CLUSTERS")
        CLUSTER_ARN="arn:aws:eks:${AWS_REGION}:${EXPECTED_ACCOUNT}:cluster/${CLUSTER_NAME}"
        [ "$(jq -r '.[0].arn' <<< "$CLUSTERS")" = "$CLUSTER_ARN" ] || fail "Unexpected cluster ARN in state."
        LIVE_CLUSTER=$(aws eks describe-cluster --name "$CLUSTER_NAME" --query cluster --output json)
        [ "$(jq -er '.arn' <<< "$LIVE_CLUSTER")" = "$CLUSTER_ARN" ] || fail "Unexpected live cluster."
        VPC_ID=$(jq -er '.resourcesVpcConfig.vpcId' <<< "$LIVE_CLUSTER")
        jq -e --arg vpc "$VPC_ID" 'index($vpc) != null' <<< "$VPCS" >/dev/null || fail "Cluster VPC is not in platform state."
        ;;
    *) fail "Multiple EKS clusters in platform state; investigate first." ;;
esac

# Allow only destroy/no-op/read actions and reject changes to protected resources.
check_plan() {
    terraform show -json "$PLAN_FILE" | jq -e --arg bucket "$STATE_BUCKET" '
        type == "object" and (.format_version | type == "string") and
        ((.resource_changes // []) | type == "array") and
        all((.resource_changes // [])[];
            (.change.actions == ["no-op"] or .change.actions == ["read"]) or
            (.change.actions == ["delete"] and
             (.type | startswith("aws_iam_") | not) and
             (((.type | startswith("aws_s3_")) and
              (.change.before.bucket == $bucket or .change.before.id == $bucket)) | not)))
    ' >/dev/null || fail "Unexpected destroy plan or protected IAM/state bucket change."
}
make_plan() {
    terraform plan -destroy -input=false -lock-timeout=5m -out="$PLAN_FILE"
    check_plan
}

# Storage cleanup is opt-in and only supports bound EBS CSI volumes with Delete policy.
inspect_storage() {
    kubectl get pv -o json > "$TEMP_DIR/pvs.json"
    kubectl get pvc --all-namespaces -o json > "$TEMP_DIR/pvcs.json"
    jq -es 'all(.[]; .items | type == "array") and length == 2' "$TEMP_DIR/pvs.json" "$TEMP_DIR/pvcs.json" >/dev/null
}
check_storage_empty() {
    inspect_storage
    jq -es 'all(.[]; .items | length == 0)' "$TEMP_DIR/pvs.json" "$TEMP_DIR/pvcs.json" >/dev/null || fail "Persistent storage remains; investigate before destroying EKS."
}
prepare_storage() {
    inspect_storage
    STORAGE_COUNT=$(jq '.items | length' "$TEMP_DIR/pvs.json")
    PVC_COUNT=$(jq '.items | length' "$TEMP_DIR/pvcs.json")
    if [ "$STORAGE_COUNT" -eq 0 ] && [ "$PVC_COUNT" -eq 0 ]; then return; fi
    kubectl get pv
    kubectl get pvc --all-namespaces
    [ "$DELETE_STORAGE" = true ] || fail "Storage exists. Agree on backups and rerun with --delete-storage."
    # Require an exact one-to-one binding and refuse Retain, unbound or unsupported storage.
    jq -e --slurpfile claims "$TEMP_DIR/pvcs.json" '
        .items as $pvs | $claims[0].items as $cs |
        ($pvs | length) == ($cs | length) and
        all($pvs[]; . as $pv |
            .status.phase == "Bound" and .metadata.deletionTimestamp == null and
            .spec.persistentVolumeReclaimPolicy == "Delete" and
            .spec.csi.driver == "ebs.csi.aws.com" and
            (.spec.csi.volumeHandle | test("^vol-[0-9a-f]+$")) and
            ([ $cs[] | select(.status.phase == "Bound" and .metadata.deletionTimestamp == null and
                .spec.volumeName == $pv.metadata.name and
                .metadata.uid == $pv.spec.claimRef.uid and
                .metadata.namespace == $pv.spec.claimRef.namespace and
                .metadata.name == $pv.spec.claimRef.name) ] | length == 1)) and
        ([$pvs[].spec.csi.volumeHandle] | length == (unique | length))
    ' "$TEMP_DIR/pvs.json" >/dev/null || fail "Storage requires manual review: only bound EBS CSI volumes with Delete policy are supported."
    # Workload owners must stop consumers and reconciliation, while keeping CSI running.
    kubectl get pods --all-namespaces -o json | jq -e --slurpfile claims "$TEMP_DIR/pvcs.json" '
        .items | type == "array" and
        all(.[]; . as $pod | all(.spec.volumes[]?; . as $vol |
            if .persistentVolumeClaim then
                all($claims[0].items[]; .metadata.namespace != $pod.metadata.namespace or .metadata.name != $vol.persistentVolumeClaim.claimName)
            else true end))
    ' >/dev/null || fail "Pods still reference PVCs. Stop their workloads and reconciliation, keeping CSI running."
    jq -r '.items[] | [.metadata.namespace,.metadata.name] | @tsv' "$TEMP_DIR/pvcs.json" > "$TEMP_DIR/claims.tsv"
    jq -r '.items[].spec.csi.volumeHandle' "$TEMP_DIR/pvs.json" > "$TEMP_DIR/volumes.txt"
    echo "EBS volumes approved for cleanup must be reviewed:"
    cat "$TEMP_DIR/volumes.txt"
}
# Compare stable storage identities and specifications, excluding changing status fields.
storage_snapshot() {
    jq -cS '[.items[] | {uid:.metadata.uid,spec:.spec}] | sort_by(.uid)' "$TEMP_DIR/pvs.json" || return 1
    jq -cS '[.items[] | {uid:.metadata.uid,spec:.spec}] | sort_by(.uid)' "$TEMP_DIR/pvcs.json"
}

# Recheck approved storage, delete only approved claims and wait for AWS cleanup.
cleanup_storage() {
    local approved current attempt remaining volume count
    approved=$(storage_snapshot)
    prepare_storage
    current=$(storage_snapshot)
    [ "$approved" = "$current" ] || fail "Storage changed after approval. Rerun teardown."
    while IFS=$'\t' read -r namespace claim; do
        kubectl delete pvc "$claim" --namespace "$namespace" --wait=true --timeout=10m
    done < "$TEMP_DIR/claims.tsv"
    # Wait for the CSI controller to remove PVs and the corresponding AWS volumes.
    for attempt in $(seq 1 60); do
        echo "Checking storage cleanup (attempt $attempt/60)..."
        inspect_storage
        remaining=0
        while IFS= read -r volume; do
            count=$(aws ec2 describe-volumes --filters "Name=volume-id,Values=$volume" --output json | jq -er '.Volumes | if type == "array" then length else error("Invalid volume response") end')
            remaining=$((remaining + count))
        done < "$TEMP_DIR/volumes.txt"
        if [ "$remaining" -eq 0 ] && [ "$(jq '.items | length' "$TEMP_DIR/pvs.json")" -eq 0 ] && [ "$(jq '.items | length' "$TEMP_DIR/pvcs.json")" -eq 0 ]; then
            echo "PVCs, PVs and recorded EBS volumes removed."
            return
        fi
        if [ "$attempt" -lt 60 ]; then sleep 10; fi
    done
    fail "Storage cleanup timed out; investigate remaining volumes before destroying EKS."
}

# Inspect the cluster and proposed destroy plan before any destructive action.
if [ "$CLUSTER_COUNT" -eq 1 ]; then
    aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION" --kubeconfig "$KUBECONFIG"
    kubectl get nodes
    kubectl get ingress,services --all-namespaces
    prepare_storage
fi
make_plan
printf '\nIdentity: %s\nAccount: %s\nRegion: %s\nCluster: %s\nPlatform state: %s\nRetained IAM state: %s\n' \
    "$CALLER" "$ACCOUNT" "$AWS_REGION" "${CLUSTER_NAME:-none}" "$PLATFORM_KEY" "$FOUNDATION_KEY"
echo "Confirm the team has approved teardown, paused deployment/reconciliation and reviewed application data."
if [ "$CLUSTER_COUNT" -eq 1 ]; then
    echo "WARNING: Kubernetes ingress and LoadBalancer services will be deleted."
    read -r -p "Type DESTROY-LINKLY to continue: " CONFIRMATION
    [ "$CONFIRMATION" = DESTROY-LINKLY ] || { echo "Teardown cancelled."; exit 0; }
    if [ "$STORAGE_COUNT" -gt 0 ]; then
        read -r -p "Type DELETE-STORAGE to permanently delete the listed PVCs and EBS data: " APPROVAL
        [ "$APPROVAL" = DELETE-STORAGE ] || { echo "Teardown cancelled."; exit 0; }
        cleanup_storage
    fi
    check_storage_empty
    # Keep controllers running until their AWS resources have been removed.
    kubectl delete ingress --all --all-namespaces --wait=true --timeout=10m
    LOAD_BALANCERS=$(kubectl get services --all-namespaces -o json | jq -r '
        if (.items | type) != "array" then error("Invalid services response") else
            .items[] | select(.spec.type == "LoadBalancer") | [.metadata.namespace, .metadata.name] | @tsv
        end
    ')
    while IFS=$'\t' read -r NAMESPACE SERVICE; do
        if [ -n "$SERVICE" ]; then
            kubectl delete service "$SERVICE" --namespace "$NAMESPACE" --wait=true --timeout=10m
        fi
    done <<< "$LOAD_BALANCERS"
    kubectl get ingress --all-namespaces -o json | jq -e '.items | type == "array" and length == 0' >/dev/null || fail "Ingress resources remain."
    kubectl get services --all-namespaces -o json | jq -e '.items | type == "array" and all(.[]; .spec.type != "LoadBalancer")' >/dev/null || fail "LoadBalancer services remain."
    check_storage_empty
    # Generate a fresh plan after Kubernetes cleanup.
    make_plan
fi
# Check for load balancers in every state-managed VPC, including VPC-only deployments.
while IFS= read -r VPC_ID; do
    [ -n "$VPC_ID" ] || continue
    for attempt in $(seq 1 60); do
        echo "Checking load balancers in $VPC_ID (attempt $attempt/60)..."
        REMAINING_LBS=$(aws elbv2 describe-load-balancers --query "LoadBalancers[?VpcId=='$VPC_ID'].LoadBalancerArn" --output json)
        REMAINING_CLASSIC_LBS=$(aws elb describe-load-balancers --query "LoadBalancerDescriptions[?VPCId=='$VPC_ID'].LoadBalancerName" --output json)
        LB_COUNT=$(jq -er 'if type == "array" then length else error("Invalid response") end' <<< "$REMAINING_LBS")
        CLASSIC_LB_COUNT=$(jq -er 'if type == "array" then length else error("Invalid response") end' <<< "$REMAINING_CLASSIC_LBS")
        if [ "$LB_COUNT" -eq 0 ] && [ "$CLASSIC_LB_COUNT" -eq 0 ]; then
            echo "No load balancers remain in $VPC_ID."
            break
        fi
        if [ "$attempt" -eq 60 ]; then
            printf '%s\n%s\n' "$REMAINING_LBS" "$REMAINING_CLASSIC_LBS"
            fail "Load balancer cleanup timed out. Check ownership and controller cleanup."
        fi
        sleep 10
    done
done <<< "$(jq -r '.[]' <<< "$VPCS")"
# Stop if another operation changes foundation state.
check_foundation() {
    local current
    current=$(state_fingerprint "$FOUNDATION_KEY") || fail "Unable to verify foundation state."
    [ "$current" = "$FOUNDATION_BEFORE" ] || fail "Foundation state changed; investigate before continuing."
}
check_foundation
read -r -p "Type CONFIRM-DESTROY to apply the reviewed plan: " APPROVAL
if [ "$APPROVAL" != CONFIRM-DESTROY ]; then
    echo "Terraform destruction cancelled. Any completed Kubernetes cleanup is not reversed."
    exit 0
fi
check_foundation
terraform apply -input=false -lock-timeout=5m "$PLAN_FILE"

# Verify the backend is preserved and foundation state remains unchanged.
aws s3api head-bucket --bucket "$STATE_BUCKET" --expected-bucket-owner "$EXPECTED_ACCOUNT" --region "$AWS_REGION"
PLATFORM_AFTER=$(state_fingerprint "$PLATFORM_KEY")
[ "$PLATFORM_AFTER" != absent ] || fail "Platform state missing after apply."
check_foundation
echo "Platform teardown complete. State bucket preserved and foundation state unchanged."
echo "Run scripts/check-resources.sh to review remaining infrastructure and IAM."
