#!/usr/bin/env bash
set -euo pipefail

# Define the expected AWS account, region and remote state configuration.
EXPECTED_ACCOUNT="264724983119"
AWS_PROFILE="${AWS_PROFILE:-linkly}"
AWS_REGION="eu-west-2"
STATE_BUCKET="linkly-tfstate-264724983119-eu-west-2"
FOUNDATION_KEY="foundation/terraform.tfstate"

# Use the selected AWS profile and remove conflicting credential overrides.
export AWS_PROFILE AWS_REGION AWS_DEFAULT_REGION="$AWS_REGION" AWS_PAGER=""
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN

# Display an error and terminate the script.
fail() {
    echo "ERROR: $*" >&2
    exit 1
}

# Verify that the required command-line tools are installed.
for tool in aws jq; do
    command -v "$tool" >/dev/null 2>&1 || fail "$tool is required."
done

# Prevent resource checks against the wrong AWS account.
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
[ "$ACCOUNT" = "$EXPECTED_ACCOUNT" ] || fail "Incorrect AWS account."

# Store sensitive state securely and remove temporary files on exit.
umask 077
TEMP_DIR=$(mktemp -d)
trap 'rm -rf "$TEMP_DIR"' EXIT
FAILURES=0

# Record failed checks without interrupting the remaining inventory.
record_failure() {
    echo "CHECK FAILED: $*" >&2
    FAILURES=$((FAILURES + 1))
}

# Run a read-only AWS resource check and record any failure.
check() {
    local label="$1"
    shift
    printf '\n=== %s ===\n' "$label"
    "$@" || record_failure "$label"
}

# Compare live IAM resources against Terraform state to identify unexpected differences.
check_iam() {
    local label="$1" type="$2" name="$3"
    local expected result
    shift 3

    printf '\n=== %s ===\n' "$label"

    # Determine whether Terraform expects this IAM resource to exist.
    if ! expected=$(jq -er --arg type "$type" --arg name "$name" '
        [.resources[] | select(
            .mode == "managed" and .type == $type and .name == $name
        ) | .instances[]] | length
    ' "$TEMP_DIR/foundation.json"); then
        record_failure "Unable to inspect state: $label"
        return
    fi

    # Distinguish existing resources, expected absence and AWS API failures.
    if result=$("$@" 2>"$TEMP_DIR/aws-error"); then
        echo "$result"
        if [ "$expected" -gt 0 ]; then
            echo "PRESENT"
        else
            record_failure "Resource exists without matching state: $label"
        fi
    elif grep -q 'An error occurred (NoSuchEntity)' "$TEMP_DIR/aws-error"; then
        if [ "$expected" -gt 0 ]; then
            record_failure "Unexpectedly missing: $label"
        else
            echo "NOT DEPLOYED"
        fi
    else
        cat "$TEMP_DIR/aws-error" >&2
        record_failure "AWS API error: $label"
    fi
}

echo "Linkly resource inventory: account $ACCOUNT, region $AWS_REGION"
echo "Read-only, account-wide inventory. Resources may belong to other projects."

# Check compute and Kubernetes resources.
check "EKS clusters" aws eks list-clusters --query clusters --output json
check "EC2 instances" aws ec2 describe-instances --filters 'Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down' --query 'Reservations[].Instances[].{ID:InstanceId,State:State.Name,Type:InstanceType}' --output json

# Check networking resources that may continue to incur charges.
check "NAT gateways" aws ec2 describe-nat-gateways --filter 'Name=state,Values=pending,available,deleting' --query 'NatGateways[].{ID:NatGatewayId,State:State,VPC:VpcId}' --output json
check "Application and network load balancers" aws elbv2 describe-load-balancers --query 'LoadBalancers[].{Name:LoadBalancerName,Type:Type,VPC:VpcId}' --output json
check "Classic load balancers" aws elb describe-load-balancers --query 'LoadBalancerDescriptions[].{Name:LoadBalancerName,VPC:VPCId}' --output json
check "Target groups" aws elbv2 describe-target-groups --query 'TargetGroups[].{Name:TargetGroupName,VPC:VpcId}' --output json
check "AWS Load Balancer Controller security groups" aws ec2 describe-security-groups --filters 'Name=tag-key,Values=elbv2.k8s.aws/cluster' --query 'SecurityGroups[].{ID:GroupId,Name:GroupName,VPC:VpcId}' --output json
check "Elastic IP addresses" aws ec2 describe-addresses --query 'Addresses[].{IP:PublicIp,Allocation:AllocationId}' --output json
check "VPC endpoints" aws ec2 describe-vpc-endpoints --query 'VpcEndpoints[].{ID:VpcEndpointId,Type:VpcEndpointType,State:State}' --output json
check "VPCs" aws ec2 describe-vpcs --query 'Vpcs[].{ID:VpcId,Default:IsDefault}' --output json
check "Route 53 hosted zones (retained)" aws route53 list-hosted-zones --query 'HostedZones[].{ID:Id,Name:Name,Private:Config.PrivateZone}' --output json

# Check persistent storage, container repositories and logs.
check "EBS volumes" aws ec2 describe-volumes --query 'Volumes[].{ID:VolumeId,State:State,SizeGiB:Size}' --output json
check "EBS snapshots" aws ec2 describe-snapshots --owner-ids self --query 'Snapshots[].{ID:SnapshotId,SizeGiB:VolumeSize}' --output json
check "ECR repositories" aws ecr describe-repositories --query 'repositories[].repositoryName' --output json
check "CloudWatch log groups" aws logs describe-log-groups --query 'logGroups[].{Name:logGroupName,StoredBytes:storedBytes,RetentionDays:retentionInDays}' --output json

# Verify that the protected Terraform state bucket remains accessible.
aws s3api head-bucket --bucket "$STATE_BUCKET" --expected-bucket-owner "$EXPECTED_ACCOUNT" || fail "Unable to verify protected state bucket."

# List existing state objects without confusing missing objects with API failures.
STATE_KEYS=$(aws s3api list-objects-v2 --bucket "$STATE_BUCKET" --expected-bucket-owner "$EXPECTED_ACCOUNT" --output json)

jq -e 'type == "object" and ((.Contents // []) | type == "array")' <<< "$STATE_KEYS" >/dev/null || fail "Invalid S3 response."

# Verify state metadata while allowing undeployed foundation and platform configurations.
for key in bootstrap/terraform.tfstate foundation/terraform.tfstate platform/terraform.tfstate; do
    printf '\n=== State object: %s ===\n' "$key"

    if jq -e --arg key "$key" 'any(.Contents[]?; .Key == $key)' <<< "$STATE_KEYS" >/dev/null; then
        check "State metadata" aws s3api head-object --bucket "$STATE_BUCKET" --key "$key" --expected-bucket-owner "$EXPECTED_ACCOUNT" --query '{VersionId:VersionId,LastModified:LastModified}' --output json
    elif [ "$key" = bootstrap/terraform.tfstate ]; then
        record_failure "Bootstrap state missing"
    else
        echo "NOT PRESENT: No current state object."
    fi
done

# Read foundation state securely or use empty state when its absence is confirmed.
if jq -e --arg key "$FOUNDATION_KEY" 'any(.Contents[]?; .Key == $key)' <<< "$STATE_KEYS" >/dev/null; then
    aws s3api get-object --bucket "$STATE_BUCKET" --key "$FOUNDATION_KEY" --expected-bucket-owner "$EXPECTED_ACCOUNT" "$TEMP_DIR/foundation.json" >/dev/null
    jq -e '.version == 4 and (.resources | type == "array") and all(.resources[]; (.instances | type == "array"))' "$TEMP_DIR/foundation.json" >/dev/null || fail "Invalid foundation state."
else
    echo '{"resources":[]}' > "$TEMP_DIR/foundation.json"
fi

# Verify the five expected IAM roles against foundation state.
for role in eks_cluster eks_node vpc_cni terraform_plan terraform_apply; do
    ROLE_NAME="linkly-${role//_/-}-role"
    check_iam "IAM role: $ROLE_NAME" aws_iam_role "$role" \
        aws iam get-role --role-name "$ROLE_NAME" --query 'Role.{ARN:Arn,Boundary:PermissionsBoundary.PermissionsBoundaryArn}' --output json
done

# Platform controller roles use different resource and role names.
check_iam "IAM role: linkly-aws-load-balancer-controller-role" aws_iam_role load_balancer_controller \
    aws iam get-role --role-name linkly-aws-load-balancer-controller-role --query 'Role.{ARN:Arn,Boundary:PermissionsBoundary.PermissionsBoundaryArn}' --output json

# Verify the Terraform automation permissions boundaries.
for boundary in plan_boundary foundation_boundary; do
    POLICY_NAME="linkly-${boundary//_/-}"
    check_iam "IAM boundary: $POLICY_NAME" aws_iam_policy "$boundary" \
        aws iam get-policy --policy-arn "arn:aws:iam::$EXPECTED_ACCOUNT:policy/$POLICY_NAME" --query 'Policy.{ARN:Arn,Version:DefaultVersionId}' --output json
done

# Verify the inline policies attached to the Terraform automation roles.
for mode in plan apply; do
    check_iam "IAM inline policy: linkly-terraform-$mode-policy" aws_iam_role_policy "terraform_$mode" \
        aws iam get-role-policy --role-name "linkly-terraform-$mode-role" --policy-name "linkly-terraform-$mode-policy" --query '{Role:RoleName,Policy:PolicyName}' --output json
done

# Verify the GitHub OIDC provider used for temporary AWS authentication.
check_iam "GitHub OIDC provider" aws_iam_openid_connect_provider github \
    aws iam get-open-id-connect-provider --open-id-connect-provider-arn "arn:aws:iam::$EXPECTED_ACCOUNT:oidc-provider/token.actions.githubusercontent.com" --query '{URL:Url,Audiences:ClientIDList}' --output json

# Summarise the inventory results without modifying any AWS resources.
printf '\nResource checks finished. Failed checks: %s\n' "$FAILURES"
echo "No AWS resources were deleted. Review retained resources and actual billing separately."

# Return a non-zero exit code when unexpected resources or failed checks exist.
if [ "$FAILURES" -ne 0 ]; then
    fail "Inventory incomplete or unexpected resources detected."
fi