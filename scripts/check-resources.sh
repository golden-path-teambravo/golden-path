#!/usr/bin/env bash
set -euo pipefail

EXPECTED_ACCOUNT="264724983119"
AWS_PROFILE="${AWS_PROFILE:-linkly}"
AWS_REGION="eu-west-2"
STATE_BUCKET="linkly-tfstate-264724983119-eu-west-2"
export AWS_PROFILE AWS_REGION AWS_DEFAULT_REGION="$AWS_REGION" AWS_PAGER=""
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN
command -v aws >/dev/null 2>&1 || { echo "ERROR: AWS CLI is required." >&2; exit 1; }
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
[ "$ACCOUNT" = "$EXPECTED_ACCOUNT" ] || { echo "ERROR: Incorrect AWS account." >&2; exit 1; }

# Continue collecting results if an individual API fails, but report incomplete checks.
FAILURES=0
check() {
    local label="$1"
    shift
    printf '\n=== %s ===\n' "$label"
    if ! "$@"; then
        echo "CHECK FAILED: $label" >&2
        FAILURES=$((FAILURES + 1))
    fi
}
echo "Linkly resource inventory: account $ACCOUNT, region $AWS_REGION"
echo "Read-only, account-wide regional inventory; resources may belong to other projects."
check "EKS clusters" aws eks list-clusters --query clusters --output json
check "EC2 instances" aws ec2 describe-instances --filters 'Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down' --query 'Reservations[].Instances[].{ID:InstanceId,State:State.Name,Type:InstanceType}' --output json
check "NAT gateways" aws ec2 describe-nat-gateways --filter 'Name=state,Values=pending,available,deleting' --query 'NatGateways[].{ID:NatGatewayId,State:State,VPC:VpcId}' --output json
check "Application and network load balancers" aws elbv2 describe-load-balancers --query 'LoadBalancers[].{Name:LoadBalancerName,Type:Type,VPC:VpcId}' --output json
check "Classic load balancers" aws elb describe-load-balancers --query 'LoadBalancerDescriptions[].{Name:LoadBalancerName,VPC:VPCId}' --output json
check "Elastic IP addresses" aws ec2 describe-addresses --query 'Addresses[].{IP:PublicIp,Allocation:AllocationId}' --output json
check "EBS volumes" aws ec2 describe-volumes --query 'Volumes[].{ID:VolumeId,State:State,SizeGiB:Size}' --output json
check "EBS snapshots" aws ec2 describe-snapshots --owner-ids self --query 'Snapshots[].{ID:SnapshotId,SizeGiB:VolumeSize}' --output json
check "VPC endpoints" aws ec2 describe-vpc-endpoints --query 'VpcEndpoints[].{ID:VpcEndpointId,Type:VpcEndpointType,State:State}' --output json
check "VPCs" aws ec2 describe-vpcs --query 'Vpcs[].{ID:VpcId,Default:IsDefault}' --output json
check "ECR repositories" aws ecr describe-repositories --query 'repositories[].repositoryName' --output json
check "CloudWatch log groups" aws logs describe-log-groups --query 'logGroups[].{Name:logGroupName,StoredBytes:storedBytes,RetentionDays:retentionInDays}' --output json

# The state bucket and both state objects should survive platform teardown.
check "Protected state bucket" aws s3api head-bucket --bucket "$STATE_BUCKET" --expected-bucket-owner "$EXPECTED_ACCOUNT" --region "$AWS_REGION"
for key in foundation/terraform.tfstate platform/terraform.tfstate; do
    check "State object: $key" aws s3api head-object --bucket "$STATE_BUCKET" --key "$key" --expected-bucket-owner "$EXPECTED_ACCOUNT" --region "$AWS_REGION" --query '{VersionId:VersionId,LastModified:LastModified}' --output json
done

# IAM is global. Check the expected foundation resources without changing them.
for role in eks-cluster eks-node vpc-cni terraform-plan terraform-apply; do
    check "IAM role: linkly-$role-role" aws iam get-role --role-name "linkly-$role-role" --query 'Role.{ARN:Arn,Boundary:PermissionsBoundary.PermissionsBoundaryArn}' --output json
done
for policy in linkly-plan-boundary linkly-foundation-boundary; do
    check "IAM boundary: $policy" aws iam get-policy --policy-arn "arn:aws:iam::$EXPECTED_ACCOUNT:policy/$policy" --query 'Policy.{ARN:Arn,Version:DefaultVersionId}' --output json
done
for mode in plan apply; do
    check "IAM inline policy: linkly-terraform-$mode-policy" aws iam get-role-policy --role-name "linkly-terraform-$mode-role" --policy-name "linkly-terraform-$mode-policy" --query '{Role:RoleName,Policy:PolicyName}' --output json
done
check "GitHub OIDC provider" aws iam get-open-id-connect-provider --open-id-connect-provider-arn "arn:aws:iam::$EXPECTED_ACCOUNT:oidc-provider/token.actions.githubusercontent.com" --query '{URL:Url,Audiences:ClientIDList}' --output json

printf '\nResource checks finished. Failed checks: %s\n' "$FAILURES"
echo "No AWS resources were deleted. Review retained resources and actual billing separately."
if [ "$FAILURES" -ne 0 ]; then
    echo "Inventory incomplete or expected resources missing. Investigate failed checks." >&2
    exit 1
fi
