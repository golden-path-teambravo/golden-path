#!/bin/sh
# Runs inside a disposable Job created by scripts/verify_service_access.py
# (TEAMBRAVO-117). Prints one line per check:
#   RESULT <check> <pass|fail|note> <detail>
# Inputs (environment): EXPECT=service|none, ROLE, QUEUE_URL, OTHER_QUEUE_URL,
# CANARY_QUEUE_URL, BUCKET, OTHER_BUCKET, CANARY_BUCKET, PREFIX (unique per run).
#
# Safety: SQS calls are attribute reads only; nothing is sent to, received from
# or deleted from a queue, so application messages are never touched. S3 calls
# use only keys under PREFIX, a run-specific folder under _linkly-access-test/.
# Nothing else in a bucket is listed, read or written.
# cleanup runs from the EXIT trap and queue_attr through allowed/denied.
# shellcheck disable=SC2317,SC2329
set -u
result() { echo "RESULT $1 $2 $3"; }
# allowed CHECK COMMAND...: the call must succeed.
allowed() {
  name="$1"; shift
  if out=$("$@" 2>&1); then result "$name" pass "allowed"; else result "$name" fail "denied or failed: $(echo "$out" | tail -1 | cut -c1-200)"; fi
}
# denied CHECK COMMAND...: the call must be refused. Only an AWS authorization
# error code counts: a missing queue or bucket (NoSuchBucket, NonExistentQueue)
# or a connection failure is a failure, not a denial. A pod without the role may
# also have no credentials at all.
DENIED='An error occurred \((AccessDenied|AccessDeniedException)\)'
NO_CREDENTIALS='Unable to locate credentials|An error occurred \((InvalidClientTokenId|ExpiredToken|NoCredentials)\)'
if [ "$EXPECT" = service ]; then
  REFUSED="$DENIED"
else
  REFUSED="$DENIED|$NO_CREDENTIALS"
fi
denied() {
  name="$1"; shift
  if out=$("$@" 2>&1); then result "$name" fail "was allowed"
  elif echo "$out" | grep -Eq "$REFUSED"; then
    result "$name" pass "denied"
  else result "$name" fail "failed for another reason: $(echo "$out" | tail -1 | cut -c1-200)"; fi
}
# denied_put CHECK BUCKET BODY: a write under PREFIX that must be refused. If
# it is unexpectedly allowed, remove exactly the version it created (or the
# object, in a bucket without versioning) so the failed check leaves nothing.
denied_put() {
  name="$1"; target="$2"
  if out=$(aws s3api put-object --bucket "$target" --key "${PREFIX}probe" --body "$3" \
      --query VersionId --output text 2>&1); then
    case "$out" in
      ""|None|null) removed=$(aws s3api delete-object --bucket "$target" --key "${PREFIX}probe" >/dev/null 2>&1 && echo yes) ;;
      *) removed=$(aws s3api delete-object --bucket "$target" --key "${PREFIX}probe" --version-id "$out" >/dev/null 2>&1 && echo yes) ;;
    esac
    if [ "${removed:-}" = yes ]; then result "$name" fail "was allowed (the test object was removed again)"
    else result "$name" fail "was allowed, and the test object could not be removed; the bucket lifecycle rule expires it after 1 day"; fi
  elif echo "$out" | grep -Eq "$REFUSED"; then
    result "$name" pass "denied"
  else result "$name" fail "failed for another reason: $(echo "$out" | tail -1 | cut -c1-200)"; fi
}

# --- identity -------------------------------------------------------------
if [ -n "${AWS_ACCESS_KEY_ID:-}" ] || [ -n "${AWS_SECRET_ACCESS_KEY:-}" ]; then
  result static-keys fail "static AWS keys are set in the pod"
else
  result static-keys pass "no static AWS keys in the pod"
fi
if out=$(aws sts get-caller-identity --query Arn --output text 2>&1); then arn="$out"; sts_error=""
else arn=""; sts_error="$out"; fi
if [ "$EXPECT" = service ]; then
  case "$arn" in
    *":assumed-role/${ROLE}/"*) result identity pass "Pod Identity role ${ROLE}" ;;
    "") result identity fail "no AWS credentials: is the Pod Identity association for this ServiceAccount missing?" ;;
    *) result identity fail "running as another identity (node role or wrong association), not ${ROLE}" ;;
  esac
  if [ -n "${AWS_CONTAINER_CREDENTIALS_FULL_URI:-}" ]; then
    result pod-identity pass "credentials come from the EKS Pod Identity agent"
  else
    result pod-identity fail "AWS_CONTAINER_CREDENTIALS_FULL_URI is not set: Pod Identity is not in use"
  fi
else
  case "$arn" in
    *":assumed-role/${ROLE}/"*) result identity fail "a pod without the service's ServiceAccount got ${ROLE}" ;;
    "") if echo "$sts_error" | grep -Eq "$NO_CREDENTIALS"; then
          result identity pass "a pod without the service's ServiceAccount has no AWS credentials"
        else
          result identity fail "could not tell which identity the pod has: $(echo "$sts_error" | tail -1 | cut -c1-200)"
        fi ;;
    *) result identity pass "a pod without the service's ServiceAccount does not get ${ROLE}" ;;
  esac
fi

# --- SQS: attribute reads only ---------------------------------------------
queue_attr() { aws sqs get-queue-attributes --queue-url "$1" --attribute-names QueueArn; }
if [ -n "${QUEUE_URL:-}" ]; then
  if [ "$EXPECT" = service ]; then allowed sqs-own queue_attr "$QUEUE_URL"
  else denied sqs-own queue_attr "$QUEUE_URL"; fi
fi
[ -z "${OTHER_QUEUE_URL:-}" ] || denied sqs-other-environment queue_attr "$OTHER_QUEUE_URL"
[ -z "${CANARY_QUEUE_URL:-}" ] || denied sqs-other-service queue_attr "$CANARY_QUEUE_URL"

# --- S3: only under PREFIX ---------------------------------------------------
cleanup() {
  [ -n "${BUCKET:-}" ] && [ "$EXPECT" = service ] || return 0
  # Only if the probe is still current: deleting a missing key would add another delete marker.
  if aws s3api head-object --bucket "$BUCKET" --key "${PREFIX}probe" >/dev/null 2>&1; then
    aws s3api delete-object --bucket "$BUCKET" --key "${PREFIX}probe" >/dev/null 2>&1 || true
  fi
  # Remove every version and delete marker this run left. Needs
  # s3:ListBucketVersions and s3:DeleteObjectVersion on the test prefix
  # (TEAMBRAVO-117). The bucket lifecycle rule is only a backstop, so a
  # leftover fails the check.
  if versions=$(aws s3api list-object-versions --bucket "$BUCKET" --prefix "$PREFIX" \
      --query '[Versions,DeleteMarkers][][].[Key,VersionId]' --output text 2>/dev/null); then
    if echo "$versions" | while read -r key version; do
      [ -n "$key" ] && [ "$key" != None ] || continue
      case "$key" in "$PREFIX"*) ;; *) continue ;; esac
      aws s3api delete-object --bucket "$BUCKET" --key "$key" --version-id "$version" >/dev/null 2>&1 || exit 1
    done; then
      result s3-cleanup pass "all versions and delete markers under the test prefix removed"
    else
      result s3-cleanup fail "some versions under the test prefix could not be removed; the bucket lifecycle rule expires them after 1 day"
    fi
  else
    result s3-cleanup fail "cannot list versions under the test prefix (s3:ListBucketVersions); the bucket lifecycle rule expires the leftovers after 1 day"
  fi
}
# Clean up on every exit, also when the Job is stopped (SIGTERM at its
# deadline or when it is deleted) or interrupted.
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
empty="/tmp/empty.$$"
: >"$empty"
if [ -n "${BUCKET:-}" ]; then
  body="/tmp/probe.$$"
  head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' >"$body"
  if [ "$EXPECT" = service ]; then
    allowed s3-write aws s3api put-object --bucket "$BUCKET" --key "${PREFIX}probe" --body "$body"
    if aws s3api get-object --bucket "$BUCKET" --key "${PREFIX}probe" /tmp/read.$$ >/dev/null 2>&1 &&
        [ "$(cat "$body")" = "$(cat /tmp/read.$$)" ]; then
      result s3-read pass "read back the same content"
    else result s3-read fail "could not read back the probe object"; fi
    allowed s3-delete aws s3api delete-object --bucket "$BUCKET" --key "${PREFIX}probe"
  else
    denied_put s3-write "$BUCKET" "$body"
  fi
fi
[ -z "${OTHER_BUCKET:-}" ] || denied_put s3-other-environment "$OTHER_BUCKET" "$empty"
[ -z "${CANARY_BUCKET:-}" ] || denied_put s3-other-service "$CANARY_BUCKET" "$empty"
exit 0
