#!/usr/bin/env bash
# Prove service roles only reach their own environment's resources.
# Uses the IAM policy simulator only: nothing is created or changed.
# Run after the resource pipeline has applied the access-test request:
#   AWS_PROFILE=linkly tests/iam/test_service_access_separation.sh
set -euo pipefail

ACCOUNT="264724983119"
PREFIX="linkly"
REGION="eu-west-2"
DEV_ROLE="arn:aws:iam::${ACCOUNT}:role/${PREFIX}-svc-access-test-dev"
PROD_ROLE="arn:aws:iam::${ACCOUNT}:role/${PREFIX}-svc-access-test-prod"
DEV_QUEUE="arn:aws:sqs:${REGION}:${ACCOUNT}:${PREFIX}-access-test-dev"
PROD_QUEUE="arn:aws:sqs:${REGION}:${ACCOUNT}:${PREFIX}-access-test-prod"
OTHER_QUEUE="arn:aws:sqs:${REGION}:${ACCOUNT}:${PREFIX}-hello-worker"
STATE_BUCKET="${PREFIX}-tfstate-${ACCOUNT}-${REGION}"
SVC_BOUNDARY="arn:aws:iam::${ACCOUNT}:policy/${PREFIX}-svc-boundary"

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

# check <allowed|denied> <description> <role ARN> <action> <resource>
check() {
  local expected="$1" description="$2" role="$3" action="$4" resource="$5"

  local decision
  decision=$(aws iam simulate-principal-policy \
    --policy-source-arn "$role" --action-names "$action" --resource-arns "$resource" \
    --context-entries "ContextKeyName=aws:RequestedRegion,ContextKeyValues=${REGION},ContextKeyType=string" \
    --query 'EvaluationResults[0].EvalDecision' --output text)

  report "$expected" "$description" "$decision"
}

echo "== Environment separation =="
check allowed "Dev role reads the dev queue"   "$DEV_ROLE"  sqs:ReceiveMessage "$DEV_QUEUE"
check denied  "Dev role reads the prod queue"  "$DEV_ROLE"  sqs:ReceiveMessage "$PROD_QUEUE"
check allowed "Prod role reads the prod queue" "$PROD_ROLE" sqs:ReceiveMessage "$PROD_QUEUE"
check denied  "Prod role reads the dev queue"  "$PROD_ROLE" sqs:ReceiveMessage "$DEV_QUEUE"

echo ""
echo "== Service separation and limits =="
check denied  "Dev role reads another service's queue" "$DEV_ROLE" sqs:ReceiveMessage "$OTHER_QUEUE"
check denied  "Dev role reads the Terraform state"     "$DEV_ROLE" s3:GetObject "arn:aws:s3:::${STATE_BUCKET}/platform/terraform.tfstate"
check denied  "Dev role creates an IAM role"           "$DEV_ROLE" iam:CreateRole "arn:aws:iam::${ACCOUNT}:role/${PREFIX}-sneaky"

echo ""
echo "== Boundary attached =="
ATTACHED=$(aws iam get-role --role-name "${PREFIX}-svc-access-test-dev" \
  --query 'Role.PermissionsBoundary.PermissionsBoundaryArn' --output text)
if [[ "$ATTACHED" == "$SVC_BOUNDARY" ]]; then
  echo "PASS  Dev role carries the service boundary"
else
  echo "FAIL  Dev role boundary is $ATTACHED, expected $SVC_BOUNDARY"
  failures=$((failures + 1))
fi

echo ""
if [[ "$failures" -gt 0 ]]; then
  echo "$failures check(s) failed."
  exit 1
fi
echo "All checks passed."