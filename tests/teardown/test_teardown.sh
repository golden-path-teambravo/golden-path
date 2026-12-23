#!/usr/bin/env bash
# Tests scripts/teardown.sh offline. aws, terraform, kubectl and sleep are
# fakes that record every call; jq is real. Nothing reaches AWS or a cluster.
# Covers the load balancer cleanup order (TEAMBRAVO-83), confirmation before
# any pause or deletion, restoring Argo CD only when nothing was deleted, and
# the Terraform credential path added after the authentication-expiry incident.
# Usage: test_teardown.sh REPO_ROOT
set -uo pipefail

SRC="$(cd "$1" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
passed=0
failed=0
command -v jq >/dev/null || { echo "error: jq is required" >&2; exit 1; }

expect() { # NAME COMMAND...
  local name="$1"; shift
  if "$@"; then passed=$((passed + 1)); echo "PASS  ${name}"
  else failed=$((failed + 1)); echo "FAIL  ${name}"; fi
}
logged() { grep -q -- "$1" "$CALLS"; }
not_logged() { ! grep -q -- "$1" "$CALLS"; }
output_has() { grep -q -- "$1" "$OUT"; }
line_of() { grep -n -- "$1" "$CALLS" | head -1 | cut -d: -f1; }
in_order() { # PATTERN... each first appears after the previous one
  local prev=0 n
  for p in "$@"; do
    n="$(line_of "$p")"
    [[ -n "$n" && "$n" -gt "$prev" ]] || { echo "      order broken at: $p" >&2; return 1; }
    prev="$n"
  done
}

# --- fakes -----------------------------------------------------------------
BIN="${TMP}/bin"
mkdir -p "$BIN"
cat >"${BIN}/aws" <<'EOF'
#!/usr/bin/env bash
echo "aws [${AWS_PROFILE}] $*" >>"$CALLS"
case "$*" in
  "login --profile linkly") ;;
  "sts get-caller-identity --query Account"*)
    if [[ "$AWS_PROFILE" == teardown-terraform ]]; then
      [[ "$FAKE_TF_CREDENTIALS" == ok ]] || { echo "Unable to locate credentials" >&2; exit 255; }
      # Terraform's path must use the private config that defines its profile
      grep -q '^credential_process = aws configure export-credentials --profile linkly --format process$' \
        "$AWS_CONFIG_FILE" || exit 254
    fi
    echo 264724983119 ;;
  "sts get-caller-identity --query Arn"*) echo "arn:aws:iam::264724983119:user/tester" ;;
  "s3api head-bucket"*) ;;
  "s3api list-objects-v2"*) args="$*"; key="${args##*--prefix }"; key="${key%% *}"
    printf '{"Contents":[{"Key":"%s"}]}\n' "$key" ;;
  "s3api head-object"*) echo '{"ETag":"e","VersionId":"v1","LastModified":"t"}' ;;
  "eks describe-cluster --name linkly-eks --query cluster"*)
    echo '{"arn":"arn:aws:eks:eu-west-2:264724983119:cluster/linkly-eks","resourcesVpcConfig":{"vpcId":"vpc-0abc"}}' ;;
  "eks update-kubeconfig"*) ;;
  "ec2 describe-volumes --filters Name=volume-id,Values=vol-0abc"*) echo '{"Volumes":[]}' ;;
  "elbv2 describe-load-balancers"*|"elb describe-load-balancers"*|"elbv2 describe-target-groups"*) echo '[]' ;;
  "ec2 describe-security-groups --filters Name=vpc-id,Values=vpc-0abc Name=tag-key,Values=elbv2.k8s.aws/cluster"*)
    echo "${FAKE_LBC_SGS}" ;;
  *) echo "unexpected aws call: $*" >&2; exit 99 ;;
esac
EOF
cat >"${BIN}/terraform" <<'EOF'
#!/usr/bin/env bash
echo "terraform [${AWS_PROFILE}] $*" >>"$CALLS"
case "$1" in
  init) mkdir -p "$TF_DATA_DIR"
    printf '{"backend":{"type":"s3","config":{"bucket":"linkly-tfstate-264724983119-eu-west-2","key":"platform/terraform.tfstate","region":"eu-west-2","use_lockfile":true}}}\n' \
      >"${TF_DATA_DIR}/terraform.tfstate" ;;
  workspace) echo default ;;
  state) echo '{"version":4,"lineage":"l","resources":[
    {"mode":"managed","type":"aws_eks_cluster","instances":[{"attributes":{"name":"linkly-eks","arn":"arn:aws:eks:eu-west-2:264724983119:cluster/linkly-eks"}}]},
    {"mode":"managed","type":"aws_vpc","instances":[{"attributes":{"id":"vpc-0abc"}}]}]}' ;;
  plan) args="$*"; touch "${args##*-out=}"; echo x >>"${CALLS}.plans"
    # Record whether Terraform got the approved CIDRs, never the value itself.
    if [[ "${TF_VAR_public_access_cidrs:-}" == "$FAKE_EXPECT_CIDRS" ]]; then echo "plan cidrs=approved" >>"$CALLS"
    else echo "plan cidrs=other" >>"$CALLS"; fi ;;
  show)
    extra=""
    if [[ "$FAKE_PLAN_DRIFT" == yes && "$(wc -l <"${CALLS}.plans")" -ge 2 ]]; then
      extra=',{"address":"aws_vpc.main","type":"aws_vpc","change":{"actions":["delete"],"before":{}}}'
    fi
    echo '{"format_version":"1.2","resource_changes":[{"address":"aws_eks_cluster.main","type":"aws_eks_cluster","change":{"actions":["delete"],"before":{}}}'"${extra}"']}' ;;
  apply) exit "${FAKE_APPLY_RC}" ;;
esac
EOF
cat >"${BIN}/kubectl" <<'EOF'
#!/usr/bin/env bash
echo "kubectl $*" >>"$CALLS"
case "$*" in
  "get pv -o json")
    if [[ "$FAKE_STORAGE" == one && ! -e "${CALLS}.pvc-deleted" ]]; then
      echo '{"items":[{"metadata":{"name":"pv-1"},"status":{"phase":"Bound"},"spec":{"persistentVolumeReclaimPolicy":"Delete","csi":{"driver":"ebs.csi.aws.com","volumeHandle":"vol-0abc"},"claimRef":{"uid":"u1","namespace":"links-dev","name":"data"}}}]}'
    else echo '{"items":[]}'; fi ;;
  "get pvc --all-namespaces -o json")
    if [[ "$FAKE_STORAGE" == one && ! -e "${CALLS}.pvc-deleted" ]]; then
      echo '{"items":[{"metadata":{"name":"data","namespace":"links-dev","uid":"u1"},"status":{"phase":"Bound"},"spec":{"volumeName":"pv-1"}}]}'
    else echo '{"items":[]}'; fi ;;
  "get pods --all-namespaces -o json") echo '{"items":[]}' ;;
  "delete pvc data --namespace links-dev"*) touch "${CALLS}.pvc-deleted" ;;
  "get namespace argocd --ignore-not-found -o name") [[ "$FAKE_ARGOCD" == absent ]] || echo namespace/argocd ;;
  "get statefulsets,deployments -n argocd"*)
    if [[ "$FAKE_ARGOCD" == no-controllers ]]; then echo '{"items":[]}'
    else echo '{"items":[{"kind":"StatefulSet","metadata":{"name":"argocd-application-controller"},"spec":{"replicas":1}},{"kind":"Deployment","metadata":{"name":"argocd-applicationset-controller"},"spec":{"replicas":2}}]}'; fi ;;
  "get pods -n argocd"*)
    if [[ "$FAKE_ARGO_PODS" == stuck ]]; then echo '{"items":[{}]}'; else echo '{"items":[]}'; fi ;;
  "delete service traefik --namespace traefik"*) touch "${CALLS}.service-deleted" ;;
  "get services --all-namespaces -o json")
    if [[ -e "${CALLS}.service-deleted" ]]; then echo '{"items":[]}'
    else echo '{"items":[{"metadata":{"namespace":"traefik","name":"traefik"},"spec":{"type":"LoadBalancer"}}]}'; fi ;;
  "get ingress --all-namespaces -o json") echo '{"items":[]}' ;;
esac
EOF
cat >"${BIN}/sleep" <<'EOF'
#!/usr/bin/env bash
echo "sleep $*" >>"$CALLS"
EOF
chmod +x "${BIN}"/*

REPO="${TMP}/repo"
mkdir -p "${REPO}/scripts" "${REPO}/terraform/platform"
cp "${SRC}/scripts/teardown.sh" "${REPO}/scripts/"
mkdir -p "${TMP}/home/.aws"
printf '[profile linkly]\nlogin_session = arn:aws:iam::264724983119:user/tester\nregion = eu-west-2\n' >"${TMP}/home/.aws/config"
cp "${TMP}/home/.aws/config" "${TMP}/config.orig"

# A documentation-range address: it must never appear in any output.
CANARY_IP="198.51.100.77"
APPROVED_CIDRS='["'"${CANARY_IP}"'/32","203.0.113.10/32"]'
# Runs teardown with the given answers on stdin and VAR=value overrides.
# NO_CIDRS=yes runs it without TF_VAR_public_access_cidrs at all.
run() { # ANSWERS [VAR=value...]
  local answers="$1"; shift
  local cidrs=(TF_VAR_public_access_cidrs="$APPROVED_CIDRS")
  [[ "${NO_CIDRS:-}" == yes ]] && cidrs=()
  CALLS="${TMP}/calls"; OUT="${TMP}/out"
  : >"$CALLS"; : >"${CALLS}.plans"; rm -f "${CALLS}.service-deleted" "${CALLS}.pvc-deleted"
  printf '%b' "$answers" | env -u AWS_CONFIG_FILE -u AWS_PROFILE -u TF_VAR_public_access_cidrs \
    PATH="${BIN}:${PATH}" HOME="${TMP}/home" "${cidrs[@]}" FAKE_EXPECT_CIDRS="$APPROVED_CIDRS" \
    CALLS="$CALLS" FAKE_TF_CREDENTIALS=ok FAKE_ARGOCD=present FAKE_ARGO_PODS=gone FAKE_LBC_SGS='[]' \
    FAKE_APPLY_RC=0 FAKE_PLAN_DRIFT=no FAKE_STORAGE=none "$@" \
    bash "${REPO}/scripts/teardown.sh" ${RUN_ARGS:+"$RUN_ARGS"} >"$OUT" 2>&1
  RC=$?
}
APPROVE='DESTROY-LINKLY\nCONFIRM-DESTROY\n'

echo "== happy path"
run "$APPROVE"
expect "exits 0" test "$RC" -eq 0
expect "Terraform credentials checked before Terraform runs" \
  in_order "aws \[linkly\] login --profile linkly" "aws \[teardown-terraform\] sts get-caller-identity" "terraform \[teardown-terraform\] init"
expect "every Terraform call uses the credential_process profile" bash -c "! grep '^terraform' '$CALLS' | grep -vq '^terraform \[teardown-terraform\]'"
expect "the user's AWS config is unchanged" cmp -s "${TMP}/home/.aws/config" "${TMP}/config.orig"
expect "Argo CD paused before anything is deleted" \
  in_order "scale statefulsets,deployments -n argocd -l app.kubernetes.io/part-of=argocd,app.kubernetes.io/component in (application-controller,applicationset-controller) --replicas=0" \
  "get pods -n argocd" "delete ingress --all" "delete service traefik --namespace traefik"
expect "only the Argo CD controllers are scaled, once" test "$(grep -c '^kubectl scale' "$CALLS")" -eq 1
expect "original replica counts recorded" output_has "statefulset/argocd-application-controller	1"
expect "a fresh plan is made after cleanup" test "$(grep -c 'terraform .* plan -destroy' "$CALLS")" -eq 2
expect "controllers and their namespaces are not touched" bash -c "! grep -Eq 'aws-load-balancer-controller|delete (deployment|namespace|pod)|uninstall' '$CALLS'"
expect "load balancers, target groups and controller SGs checked before apply" \
  in_order "delete service traefik" "elbv2 describe-load-balancers" "elbv2 describe-target-groups" \
  "ec2 describe-security-groups --filters Name=vpc-id,Values=vpc-0abc Name=tag-key,Values=elbv2.k8s.aws/cluster" "terraform \[teardown-terraform\] apply"
expect "AWS checks only read (no AWS delete calls)" bash -c "! grep -Eq '^aws .*(delete|terminate|revoke)' '$CALLS'"
expect "reports the empty VPC" output_has "No load balancers, target groups or controller security groups remain in vpc-0abc"
expect "both plans receive the approved CIDRs" test "$(grep -c 'plan cidrs=approved' "$CALLS")" -eq 2
expect "CIDR value never printed or logged" bash -c "! grep -q '${CANARY_IP}' '$OUT' '$CALLS'"

echo "== public_access_cidrs input"
NO_CIDRS=yes run "$APPROVE"
expect "missing: refused" output_has "Set TF_VAR_public_access_cidrs to the value used for deployment"
expect "missing: refused before aws login" test ! -s "$CALLS"
bad_cidrs=(
  '' '[]' 'not json' '"198.51.100.77/32"' '{"a":"198.51.100.77/32"}' '[198]'
  '["198.51.100.77/24"]' '["198.51.100.77"]' '["2001:db8::1/128"]' '["198.51.100.256/32"]'
  '["198.51.100.077/32"]' '["198.51.100.77/32","198.51.100.77/32"]' '["198.51.100.77/32",""]'
  '["198.51.100.77/32 "]' '["x198.51.100.77/32"]'
)
for bad in "${bad_cidrs[@]}"; do
  run "$APPROVE" TF_VAR_public_access_cidrs="$bad"
  if [[ -z "$bad" ]]; then want="Set TF_VAR_public_access_cidrs"; else want="must be a JSON list of unique IPv4 /32 CIDRs"; fi
  expect "malformed ${bad:-<empty>}: refused before aws login, value not shown" \
    bash -c "[ $RC -ne 0 ] && grep -q '$want' '$OUT' && [ ! -s '$CALLS' ] && ! grep -q '${CANARY_IP}' '$OUT'"
done
# Every platform variable without a default must be checked by the script.
no_default="$(awk '/^variable "/ { if (name != "" && !d) print name; name = $2; gsub(/"/, "", name); d = 0 }
  /^[[:space:]]*default[[:space:]]*=/ { d = 1 }
  END { if (name != "" && !d) print name }' "${SRC}/terraform/platform/variables.tf" | sort)"
listed="$(sed -n 's/^REQUIRED_PLATFORM_VARS=(\(.*\))$/\1/p' "${SRC}/scripts/teardown.sh" | tr ' ' '\n' | sort)"
expect "required platform variables match variables.tf (${no_default//$'\n'/ })" test -n "$no_default" -a "$no_default" = "$listed"

echo "== controller security group never goes away"
run "$APPROVE" FAKE_LBC_SGS='["sg-0123"]'
expect "fails after 60 checks" test "$RC" -ne 0 -a "$(grep -c 'describe-security-groups' "$CALLS")" -eq 60
expect "lists what remains" output_has "sg-0123"
expect "Terraform apply not run" not_logged "terraform .* apply"
expect "deletion had started: reconciliation not restarted" test "$(grep -c '^kubectl scale' "$CALLS")" -eq 1
expect "deletion had started: recorded counts printed" output_has "kubectl scale deployment/argocd-applicationset-controller -n argocd --replicas=2"

echo "== Argo CD"
run "$APPROVE" FAKE_ARGOCD=no-controllers
expect "namespace without controllers: refused" output_has "controllers not found"
expect "namespace without controllers: nothing deleted" not_logged "kubectl delete"
run "$APPROVE" FAKE_ARGOCD=absent
expect "no argocd namespace: continues" test "$RC" -eq 0
expect "no argocd namespace: nothing scaled" not_logged "kubectl scale"

echo "== confirmations come before anything is paused or deleted"
run 'no\n'
expect "cancelled at DESTROY-LINKLY: Argo CD not paused" not_logged "kubectl scale"
expect "cancelled at DESTROY-LINKLY: nothing deleted" not_logged "kubectl delete"
run 'DESTROY-LINKLY\nno\n'
expect "cancelled at CONFIRM-DESTROY: exits 0" test "$RC" -eq 0
expect "cancelled at CONFIRM-DESTROY: Argo CD not paused" not_logged "kubectl scale"
expect "cancelled at CONFIRM-DESTROY: nothing deleted" not_logged "kubectl delete"
expect "cancelled at CONFIRM-DESTROY: no apply" not_logged "terraform .* apply"
expect "cancelled at CONFIRM-DESTROY: says nothing changed" output_has "Nothing was paused or deleted"
RUN_ARGS=--delete-storage run 'DESTROY-LINKLY\nno\n' FAKE_STORAGE=one
expect "cancelled at DELETE-STORAGE: Argo CD not paused" not_logged "kubectl scale"
expect "cancelled at DELETE-STORAGE: no PVC deleted" not_logged "kubectl delete"
RUN_ARGS=--delete-storage run 'DESTROY-LINKLY\nDELETE-STORAGE\nno\n' FAKE_STORAGE=one
expect "storage approved, cancelled at CONFIRM-DESTROY: nothing paused or deleted" \
  bash -c "! grep -Eq '^kubectl (scale|delete)' '$CALLS'"
RUN_ARGS=--delete-storage run 'DESTROY-LINKLY\nDELETE-STORAGE\nCONFIRM-DESTROY\n' FAKE_STORAGE=one
expect "all approved with storage: exits 0" test "$RC" -eq 0
expect "all approved with storage: pause, then PVC, then ingress, then apply" \
  in_order "kubectl scale statefulsets,deployments" "delete pvc data --namespace links-dev" "delete ingress --all" "terraform \[teardown-terraform\] apply"

echo "== restoring Argo CD"
run "$APPROVE" FAKE_ARGO_PODS=stuck
expect "controllers never stop: fails" test "$RC" -ne 0
expect "controllers never stop: nothing deleted" not_logged "kubectl delete"
expect "controllers never stop: application controller restored to 1" logged "scale statefulset/argocd-application-controller -n argocd --replicas=1"
expect "controllers never stop: ApplicationSet controller restored to 2" logged "scale deployment/argocd-applicationset-controller -n argocd --replicas=2"
expect "controllers never stop: restore happens after the pause" \
  in_order "--replicas=0" "scale statefulset/argocd-application-controller -n argocd --replicas=1"
run "$APPROVE" FAKE_PLAN_DRIFT=yes
expect "fresh plan differs: refused" output_has "fresh destroy plan differs from the approved plan"
expect "fresh plan differs: no apply" not_logged "terraform .* apply"
expect "fresh plan differs after cleanup: reconciliation stays paused" test "$(grep -c '^kubectl scale' "$CALLS")" -eq 1
expect "fresh plan differs: explains why it stays paused" output_has "Cleanup had already started"

echo "== credentials"
run "$APPROVE" FAKE_TF_CREDENTIALS=expired
expect "Terraform cannot get credentials: stops" output_has "Terraform cannot get credentials through the AWS CLI. Run: aws login --profile linkly"
expect "...before terraform init" not_logged "^terraform"
run "$APPROVE" FAKE_APPLY_RC=1
expect "apply fails part-way: exits non-zero" test "$RC" -ne 0
expect "apply fails part-way: recovery steps shown" output_has "docs/runbooks/terraform-state-recovery.md"
expect "apply fails part-way: never force-unlocks" not_logged "force-unlock"
printf '[profile teardown-terraform]\nregion = eu-west-2\n' >>"${TMP}/home/.aws/config"
run "$APPROVE"
expect "existing teardown-terraform profile: refused" output_has "Remove the \[profile teardown-terraform\] section"
cp "${TMP}/config.orig" "${TMP}/home/.aws/config"

echo
echo "${passed} passed, ${failed} failed"
[[ "$failed" -eq 0 ]]
