#!/usr/bin/env bash
# Check the AWS Load Balancer Controller role and its PassRole guardrails
# (TEAMBRAVO-83) with the IAM policy simulator. Nothing is created or changed.
# Run after the foundation apply, signed in with an admin profile:
#   AWS_PROFILE=linkly tests/iam/test_platform_controller_roles.sh
# The offline checks are in terraform/modules/iam/tests/.
set -euo pipefail

ACCOUNT="264724983119"
PREFIX="linkly"
REGION="eu-west-2"
CLUSTER="${PREFIX}-eks"
LBC_ROLE="arn:aws:iam::${ACCOUNT}:role/${PREFIX}-aws-load-balancer-controller-role"
APPLY_ROLE="arn:aws:iam::${ACCOUNT}:role/${PREFIX}-terraform-apply-role"
ELB="arn:aws:elasticloadbalancing:${REGION}:${ACCOUNT}"
NLB="${ELB}:loadbalancer/net/k8s-traefik-traefik-0123456789/0123456789abcdef"
ALB="${ELB}:loadbalancer/app/k8s-other-0123456789/0123456789abcdef"
TG="${ELB}:targetgroup/k8s-traefik-traefik-0123456789/0123456789abcdef"
SG="arn:aws:ec2:${REGION}:${ACCOUNT}:security-group/sg-0123456789abcdef0"
VPC="arn:aws:ec2:${REGION}:${ACCOUNT}:vpc/vpc-0123456789abcdef0"

failures=0

report() {
  local expected="$1" description="$2" decision="$3" result
  case "$decision" in
    allowed) result="allowed" ;;
    implicitDeny | explicitDeny) result="denied" ;;
    *)
      echo "FAIL  $description: unexpected result from AWS: '${decision:-empty}'"
      failures=$((failures + 1))
      return
      ;;
  esac
  if [[ "$result" == "$expected" ]]; then
    echo "PASS  $description ($decision)"
  else
    echo "FAIL  $description: expected $expected, got $decision"
    failures=$((failures + 1))
  fi
}

# check ROLE <allowed|denied> <description> <action> <resource> [context entries...]
# Every real request carries aws:RequestedRegion, and the organisation denies
# requests outside the approved regions. Without it the simulator reports that
# denial for every check, so allowed checks fail and denied checks pass for the
# wrong reason.
check() {
  local role="$1" expected="$2" description="$3" action="$4" resource="$5"
  shift 5
  local args=(--policy-source-arn "$role" --action-names "$action" --resource-arns "$resource"
    --context-entries "ContextKeyName=aws:RequestedRegion,ContextKeyValues=${REGION},ContextKeyType=string" "$@")
  report "$expected" "$description" "$(aws iam simulate-principal-policy "${args[@]}" \
    --query 'EvaluationResults[0].EvalDecision' --output text)"
}

tag() { echo "ContextKeyName=aws:$1/$2,ContextKeyValues=$3,ContextKeyType=string"; }
passed_to() { echo "ContextKeyName=iam:PassedToService,ContextKeyValues=$1,ContextKeyType=string"; }

echo "== AWS Load Balancer Controller role =="
check "$LBC_ROLE" allowed "Create an NLB tagged for ${CLUSTER}" \
  elasticloadbalancing:CreateLoadBalancer "$NLB" "$(tag RequestTag elbv2.k8s.aws/cluster "$CLUSTER")"
check "$LBC_ROLE" denied "Create an NLB without the cluster tag" \
  elasticloadbalancing:CreateLoadBalancer "$NLB"
check "$LBC_ROLE" denied "Create an NLB tagged for another cluster" \
  elasticloadbalancing:CreateLoadBalancer "$NLB" "$(tag RequestTag elbv2.k8s.aws/cluster other-eks)"
check "$LBC_ROLE" denied "Create an ALB" \
  elasticloadbalancing:CreateLoadBalancer "$ALB" "$(tag RequestTag elbv2.k8s.aws/cluster "$CLUSTER")"
check "$LBC_ROLE" allowed "Delete this cluster's NLB" \
  elasticloadbalancing:DeleteLoadBalancer "$NLB" "$(tag ResourceTag elbv2.k8s.aws/cluster "$CLUSTER")"
check "$LBC_ROLE" denied "Delete an NLB it does not own" \
  elasticloadbalancing:DeleteLoadBalancer "$NLB"
check "$LBC_ROLE" denied "Register targets in another cluster's target group" \
  elasticloadbalancing:RegisterTargets "$TG" "$(tag ResourceTag elbv2.k8s.aws/cluster other-eks)"
check "$LBC_ROLE" allowed "Add an ingress rule to the cluster security group" \
  ec2:AuthorizeSecurityGroupIngress "$SG" "$(tag ResourceTag "kubernetes.io/cluster/${CLUSTER}" owned)"
check "$LBC_ROLE" denied "Add an ingress rule to an unrelated security group" \
  ec2:AuthorizeSecurityGroupIngress "$SG"
check "$LBC_ROLE" denied "Delete a security group it does not own" \
  ec2:DeleteSecurityGroup "$SG"
# CreateSecurityGroup is authorised against the VPC and against the new group.
# EC2 sends request tags only for the group, so the VPC is checked without them.
check "$LBC_ROLE" allowed "Create a security group in a VPC (checked without request tags)" \
  ec2:CreateSecurityGroup "$VPC"
check "$LBC_ROLE" allowed "Create a security group tagged for ${CLUSTER}" \
  ec2:CreateSecurityGroup "$SG" "$(tag RequestTag elbv2.k8s.aws/cluster "$CLUSTER")"
check "$LBC_ROLE" denied "Create a security group without the cluster tag" \
  ec2:CreateSecurityGroup "$SG"
check "$LBC_ROLE" denied "Create a security group tagged for another cluster" \
  ec2:CreateSecurityGroup "$SG" "$(tag RequestTag elbv2.k8s.aws/cluster other-eks)"
check "$LBC_ROLE" denied "Attach a web ACL (ALB only)" \
  wafv2:AssociateWebACL "$ALB"
check "$LBC_ROLE" denied "Create an IAM user" \
  iam:CreateUser "arn:aws:iam::${ACCOUNT}:user/sneaky"

echo ""
echo "== Platform apply role: passing the controller role =="
check "$APPLY_ROLE" allowed "Pass the controller role to EKS Pod Identity" \
  iam:PassRole "$LBC_ROLE" "$(passed_to pods.eks.amazonaws.com)"
check "$APPLY_ROLE" denied "Pass the controller role to EC2" \
  iam:PassRole "$LBC_ROLE" "$(passed_to ec2.amazonaws.com)"
check "$APPLY_ROLE" denied "Pass the controller role to EKS" \
  iam:PassRole "$LBC_ROLE" "$(passed_to eks.amazonaws.com)"

echo ""
if [[ "$failures" -gt 0 ]]; then
  echo "$failures check(s) failed."
  exit 1
fi
echo "All checks passed."
