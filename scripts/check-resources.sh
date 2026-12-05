#!/usr/bin/env bash

# Stop execution if a command fails
set -euo pipefail

# 1. Project configuration
EXPECTED_ACCOUNT="264724983119"
AWS_PROFILE="${AWS_PROFILE:-linkly}"
AWS_REGION="eu-west-2"
STATE_REGION="eu-west-2"
STATE_BUCKET="linkly-tfstate-264724983119-eu-west-2"

export AWS_PROFILE AWS_REGION
export AWS_DEFAULT_REGION="$AWS_REGION"
export AWS_PAGER=""

echo "===================================="
echo "    LINKLY AWS RESOURCE CHECK"
echo "===================================="

# 2. Check AWS CLI is installed
if ! command -v aws >/dev/null 2>&1; then
    echo "ERROR: AWS CLI is not installed."
    exit 1
fi

# 3. Verify AWS account
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
unset AWS_SESSION_TOKEN AWS_SECURITY_TOKEN

CURRENT_ACCOUNT=$(aws sts get-caller-identity \
    --query Account --output text)

if [ "$CURRENT_ACCOUNT" != "$EXPECTED_ACCOUNT" ]; then
    echo "ERROR: Incorrect AWS account."
    exit 1
fi

echo "AWS account verified."
echo "Checking resources in $AWS_REGION"

# 4. Check EKS clusters
echo ""
echo "=== EKS Clusters ==="

aws eks list-clusters \
    --query 'clusters' \
    --output json

# 5. Check EC2 instances
echo ""
echo "=== EC2 Instances ==="

aws ec2 describe-instances \
    --filters "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down" \
    --query 'Reservations[].Instances[].{ID:InstanceId,State:State.Name,Type:InstanceType}' \
    --output json

# 6. Check NAT gateways
echo ""
echo "=== NAT Gateways ==="

aws ec2 describe-nat-gateways \
    --filter "Name=state,Values=pending,available,deleting" \
    --query 'NatGateways[].{ID:NatGatewayId,State:State,VPC:VpcId}' \
    --output json

# 7. Check Application and Network Load Balancers
echo ""
echo "=== Application and Network Load Balancers ==="

aws elbv2 describe-load-balancers \
    --query 'LoadBalancers[].{Name:LoadBalancerName,Type:Type,VPC:VpcId}' \
    --output json

# 8. Check Classic Load Balancers
echo ""
echo "=== Classic Load Balancers ==="

aws elb describe-load-balancers \
    --query 'LoadBalancerDescriptions[].LoadBalancerName' \
    --output json

# 9. Check Elastic IP addresses
echo ""
echo "=== Elastic IP Addresses ==="

aws ec2 describe-addresses \
    --query 'Addresses[].{IP:PublicIp,Allocation:AllocationId}' \
    --output json

# 10. Check EBS volumes
echo ""
echo "=== EBS Volumes ==="

aws ec2 describe-volumes \
    --query 'Volumes[].{ID:VolumeId,State:State,SizeGiB:Size}' \
    --output json

# 11. Check EBS snapshots
echo ""
echo "=== EBS Snapshots ==="

aws ec2 describe-snapshots \
    --owner-ids self \
    --query 'Snapshots[].{ID:SnapshotId,SizeGiB:VolumeSize}' \
    --output json

# 12. Check VPC endpoints
echo ""
echo "=== VPC Endpoints ==="

aws ec2 describe-vpc-endpoints \
    --query 'VpcEndpoints[].{ID:VpcEndpointId,Type:VpcEndpointType,State:State}' \
    --output json

# 13. Check ECR repositories
echo ""
echo "=== ECR Repositories ==="

aws ecr describe-repositories \
    --query 'repositories[].repositoryName' \
    --output json

# 14. Check CloudWatch log groups
echo ""
echo "=== CloudWatch Log Groups ==="

aws logs describe-log-groups \
    --query 'logGroups[].{Name:logGroupName,StoredBytes:storedBytes,RetentionDays:retentionInDays}' \
    --output json

# 15. Verify retained Terraform state bucket
echo ""
echo "=== Protected Terraform State Bucket ==="

aws s3api head-bucket \
    --bucket "$STATE_BUCKET" \
    --expected-bucket-owner "$EXPECTED_ACCOUNT" \
    --region "$STATE_REGION"

echo "State bucket is accessible and preserved."

# 16. Resource check summary
echo ""
echo "===================================="
echo "       RESOURCE CHECK COMPLETE"
echo "===================================="
echo "Review the results for unwanted resources."
echo "No AWS resources have been deleted."