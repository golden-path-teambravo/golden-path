#!/usr/bin/env bash
# Prove the resource request pipeline cannot go outside its IAM limits.
# Uses the IAM policy simulator only: nothing is created or changed.
# Run after the foundation apply, signed in with an admin profile:
#   AWS_PROFILE=linkly tests/iam/test_resource_pipeline_guardrails.sh
set -euo pipefail

ACCOUNT="264724983119"
PREFIX="linkly"
APPLY_ROLE="arn:aws:iam::${ACCOUNT}:role/${PREFIX}-resources-apply-role"
SVC_BOUNDARY="arn:aws:iam::${ACCOUNT}:policy/${PREFIX}-svc-boundary"
OTHER_BOUNDARY="arn:aws:iam::${ACCOUNT}:policy/${PREFIX}-resources-boundary"
SVC_ROLE="arn:aws:iam::${ACCOUNT}:role/${PREFIX}-svc-test-dev"
STATE_BUCKET="${PREFIX}-tfstate-${ACCOUNT}-eu-west-2"

failures=0

report() {
  local expected="$1" description="$2" decision="$3" result

  case "$decision" in
    allowed)
      result="allowed"
      ;;
    implicitDeny | explicitDeny)
      result="denied"
      ;;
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

# check <allowed|denied> <description> <action> <resource> [context entries...]
check_pipeline() {
  local expected="$1" description="$2" action="$3" resource="$4"
  shift 4

  local args=(--policy-source-arn "$APPLY_ROLE" --action-names "$action" --resource-arns "$resource")
  if [[ $# -gt 0 ]]; then
    args+=(--context-entries "$@")
  fi

  local decision
  decision=$(aws iam simulate-principal-policy "${args[@]}" \
    --query 'EvaluationResults[0].EvalDecision' --output text)

  report "$expected" "$description" "$decision"
}

# Ask: if a service role had full admin rights, would the service boundary still allow this?
check_service_boundary() {
  local expected="$1" description="$2" action="$3" resource="$4"

  local decision
  decision=$(aws iam simulate-custom-policy \
    --policy-input-list "$ADMIN_POLICY" \
    --permissions-boundary-policy-input-list "$SVC_BOUNDARY_DOC" \
    --action-names "$action" --resource-arns "$resource" \
    --query 'EvaluationResults[0].EvalDecision' --output text)

  report "$expected" "$description" "$decision"
}

boundary() { echo "ContextKeyName=iam:PermissionsBoundary,ContextKeyValues=$1,ContextKeyType=string"; }
passed_to() { echo "ContextKeyName=iam:PassedToService,ContextKeyValues=$1,ContextKeyType=string"; }

echo "== Resource pipeline apply role =="
check_pipeline allowed "Create a linkly-svc-* role with the service boundary" \
  iam:CreateRole "$SVC_ROLE" "$(boundary "$SVC_BOUNDARY")"
check_pipeline denied  "Create a linkly-svc-* role without a boundary" \
  iam:CreateRole "$SVC_ROLE"
check_pipeline denied  "Create a linkly-svc-* role with a different boundary" \
  iam:CreateRole "$SVC_ROLE" "$(boundary "$OTHER_BOUNDARY")"
check_pipeline denied  "Create a role not named linkly-svc-*" \
  iam:CreateRole "arn:aws:iam::${ACCOUNT}:role/${PREFIX}-admin-test" "$(boundary "$SVC_BOUNDARY")"
check_pipeline denied  "Remove a service role's boundary" \
  iam:DeleteRolePermissionsBoundary "$SVC_ROLE"
check_pipeline denied  "Replace a service role's boundary" \
  iam:PutRolePermissionsBoundary "$SVC_ROLE"
check_pipeline denied  "Attach AdministratorAccess to a service role" \
  iam:AttachRolePolicy "$SVC_ROLE"
check_pipeline allowed "Pass a service role to EKS Pod Identity" \
  iam:PassRole "$SVC_ROLE" "$(passed_to pods.eks.amazonaws.com)"
check_pipeline denied  "Pass a service role to EC2" \
  iam:PassRole "$SVC_ROLE" "$(passed_to ec2.amazonaws.com)"
check_pipeline denied  "Add permissions to the pipeline's own role" \
  iam:PutRolePolicy "$APPLY_ROLE"
check_pipeline denied  "Change the platform pipeline's apply role" \
  iam:PutRolePolicy "arn:aws:iam::${ACCOUNT}:role/${PREFIX}-terraform-apply-role"
check_pipeline denied  "Edit the service boundary policy" \
  iam:CreatePolicyVersion "$SVC_BOUNDARY"

echo ""
echo "== Service role boundary (service role with full admin rights) =="
ADMIN_POLICY='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"*","Resource":"*"}]}'
SVC_BOUNDARY_DOC=$(aws iam get-policy-version --policy-arn "$SVC_BOUNDARY" \
  --version-id "$(aws iam get-policy --policy-arn "$SVC_BOUNDARY" --query 'Policy.DefaultVersionId' --output text)" \
  --query 'PolicyVersion.Document' --output json)

check_service_boundary allowed "Receive messages from a linkly- queue" \
  sqs:ReceiveMessage "arn:aws:sqs:eu-west-2:${ACCOUNT}:${PREFIX}-hello-worker"
check_service_boundary denied  "Read a file in the Terraform state bucket" \
  s3:GetObject "arn:aws:s3:::${STATE_BUCKET}/foundation/terraform.tfstate"
check_service_boundary denied  "Create an IAM user" \
  iam:CreateUser "arn:aws:iam::${ACCOUNT}:user/sneaky"

echo ""
if [[ "$failures" -gt 0 ]]; then
  echo "$failures check(s) failed."
  exit 1
fi
echo "All checks passed."