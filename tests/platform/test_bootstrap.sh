#!/usr/bin/env bash
# Tests scripts/bootstrap-platform.sh offline (TEAMBRAVO-83). aws, kubectl,
# helm and sleep are replaced by fakes that record every call; the script runs
# from a throwaway git repository that holds a copy of the committed files.
# Usage: test_bootstrap.sh REPO_ROOT CHART_DIR
set -uo pipefail

SRC="$(cd "$1" && pwd)"
CHARTS="$(cd "$2" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
passed=0
failed=0

expect() { # NAME CONDITION...
  local name="$1"; shift
  if "$@"; then passed=$((passed + 1)); echo "PASS  ${name}"
  else failed=$((failed + 1)); echo "FAIL  ${name}"; fi
}
logged() { grep -q -- "$1" "$CALLS"; }
not_logged() { ! grep -q -- "$1" "$CALLS"; }
output_has() { grep -q -- "$1" "$OUT"; }
# Line number of the first call that matches, for checking order
line_of() { grep -n -- "$1" "$CALLS" | head -1 | cut -d: -f1; }

# --- fakes -----------------------------------------------------------------
BIN="${TMP}/bin"
mkdir -p "$BIN"
cat >"${BIN}/aws" <<'EOF'
#!/usr/bin/env bash
echo "aws $*" >>"$CALLS"
case "$*" in
  "sts get-caller-identity"*) echo "${FAKE_ACCOUNT}" ;;
  *"describe-cluster"*"cluster.status"*) echo "${FAKE_STATUS}" ;;
  *"describe-cluster"*"vpcId"*) echo "vpc-0123456789abcdef0" ;;
  *"list-pod-identity-associations"*) echo "${FAKE_ASSOC}" ;;
  *"update-kubeconfig"*) ;;
  *) echo "unexpected aws call: $*" >&2; exit 99 ;;
esac
EOF
cat >"${BIN}/kubectl" <<'EOF'
#!/usr/bin/env bash
echo "kubectl $*" >>"$CALLS"
case "$*" in
  *"get service traefik"*) [[ "${FAKE_NLB}" == none ]] || echo "${FAKE_NLB}" ;;
esac
EOF
cat >"${BIN}/helm" <<'EOF'
#!/usr/bin/env bash
echo "helm $*" >>"$CALLS"
if [[ "$1" == pull ]]; then
  # helm pull CHART --repo URL --version V --destination DIR
  cp "${FAKE_CHART_SOURCE}/$2-$6.tgz" "$8/"
fi
EOF
cat >"${BIN}/sleep" <<'EOF'
#!/usr/bin/env bash
echo "sleep $*" >>"$CALLS"
EOF
chmod +x "${BIN}"/*

# --- a repository with the committed bootstrap files ---------------------
REPO="${TMP}/repo"
mkdir -p "${REPO}/scripts"
cp -R "${SRC}/kubernetes" "${REPO}/"
cp "${SRC}/scripts/bootstrap-platform.sh" "${REPO}/scripts/"
git -C "$REPO" init -q
git -C "$REPO" config core.autocrlf false
git -C "$REPO" -c user.name=test -c user.email=test@example.invalid add -A
git -C "$REPO" -c user.name=test -c user.email=test@example.invalid commit -qm fixture

# Runs the script with the default (passing) fake answers, overridden by VAR=value arguments.
run() {
  CALLS="${TMP}/calls"; OUT="${TMP}/out"
  : >"$CALLS"
  env PATH="${BIN}:${PATH}" CALLS="$CALLS" AWS_ACCOUNT_ID=111122223333 CLUSTER_NAME=linkly-eks \
    AWS_REGION=eu-west-2 CHART_DIR="$CHARTS" FAKE_ACCOUNT=111122223333 FAKE_STATUS=ACTIVE \
    FAKE_ASSOC=1 FAKE_NLB=k8s-traefik-traefik-0123456789.elb.eu-west-2.amazonaws.com \
    FAKE_CHART_SOURCE="$CHARTS" "$@" bash "${REPO}/scripts/bootstrap-platform.sh" >"$OUT" 2>&1
  RC=$?
}
failed_with() { [[ "$RC" -ne 0 ]] && output_has "$1"; }
changed_nothing() { not_logged "helm upgrade" && not_logged "kubectl --context linkly-eks apply"; }
no_aws() { not_logged "^aws "; }

echo "== happy path"
run
expect "exits 0" test "$RC" -eq 0
expect "both charts verified before AWS is called" bash -c "
  a=\$(grep -n 'traefik-43.3.1.tgz: SHA-256 matches' '$OUT' | cut -d: -f1)
  b=\$(grep -n 'Checking AWS account' '$OUT' | cut -d: -f1)
  grep -q 'aws-load-balancer-controller-3.7.1.tgz: SHA-256 matches' '$OUT' && [[ -n \$a && \$a -lt \$b ]]"
expect "checks the account first" test "$(line_of "aws ")" = "$(line_of "aws sts get-caller-identity")"
expect "private kubeconfig, context alias linkly-eks" logged "update-kubeconfig --name linkly-eks --region eu-west-2 --kubeconfig .*/kubeconfig --alias linkly-eks"
expect "every kubectl call names the context" bash -c "! grep '^kubectl' '$CALLS' | grep -vq -- '--context linkly-eks'"
expect "namespaces applied server-side, not forced" logged "apply --server-side --field-manager=bootstrap-platform --request-timeout=60s -f .*namespaces.yaml"
expect "no --force-conflicts" not_logged "force-conflicts"
expect "controller gets cluster, region and VPC" logged "helm upgrade --install aws-load-balancer-controller .*--set-string clusterName=linkly-eks --set-string region=eu-west-2 --set-string vpcId=vpc-0123456789abcdef0"
expect "Traefik installed without CRDs" logged "helm upgrade --install traefik .*--skip-crds"
expect "both releases wait for readiness" test "$(grep -c "helm upgrade --install .*--wait --timeout 10m" "$CALLS")" -eq 2
expect "order: namespaces, controller, Traefik" bash -c "
  a=\$(grep -n 'apply --server-side' '$CALLS' | cut -d: -f1)
  b=\$(grep -n 'upgrade --install aws-load-balancer-controller' '$CALLS' | cut -d: -f1)
  c=\$(grep -n 'upgrade --install traefik' '$CALLS' | cut -d: -f1)
  [[ \$a -lt \$b && \$b -lt \$c ]]"
expect "uses the checked chart files, not the repository" not_logged "helm pull"
expect "values from kubernetes/platform" logged "upgrade --install traefik .*--values .*/kubernetes/platform/traefik/values.yaml"
expect "nothing deleted or uninstalled" bash -c "! grep -Eq 'delete|uninstall' '$CALLS'"
expect "prints the NLB address" output_has "NLB: k8s-traefik-traefik-0123456789.elb.eu-west-2.amazonaws.com"

echo "== downloads with helm pull when CHART_DIR is not set"
run CHART_DIR=
expect "exits 0" test "$RC" -eq 0
expect "pulls the pinned version over https" logged "helm pull traefik --repo https://traefik.github.io/charts --version 43.3.1"

echo "== refuses before contacting AWS"
cp -R "$CHARTS" "${TMP}/tampered"
printf 'x' >>"${TMP}/tampered/traefik-43.3.1.tgz"
run CHART_DIR="${TMP}/tampered"
expect "tampered chart: fails on the checksum" failed_with "traefik-43.3.1.tgz does not match the SHA-256"
expect "tampered chart: no AWS call" no_aws
run CHART_DIR=
expect "(control) pull works" test "$RC" -eq 0
run FAKE_CHART_SOURCE="${TMP}/tampered" CHART_DIR=
expect "tampered download: fails on the checksum" failed_with "does not match the SHA-256"
expect "tampered download: no AWS call" no_aws

printf '\n# local edit\n' >>"${REPO}/kubernetes/platform/traefik/values.yaml"
run
expect "uncommitted values change: refused" failed_with "uncommitted changes"
expect "uncommitted values change: no AWS call" no_aws
git -C "$REPO" checkout -q -- kubernetes
touch "${REPO}/kubernetes/platform/extra.yaml"
run
expect "untracked file: refused" failed_with "uncommitted changes"
rm "${REPO}/kubernetes/platform/extra.yaml"

commit_lock() { git -C "$REPO" -c user.name=test -c user.email=test@example.invalid commit -qam "$1"; }
reset_lock() { git -C "$REPO" reset -q --hard HEAD~1; }
sed -i 's#https://traefik.github.io#http://traefik.github.io#' "${REPO}/kubernetes/platform/charts.lock"
commit_lock "http repo"
run
expect "http repository: refused" failed_with "repository must use https"
expect "http repository: no AWS call" no_aws
reset_lock
sed -i '/^traefik /s/[0-9a-f]\{64\}$/not-a-hash/' "${REPO}/kubernetes/platform/charts.lock"
commit_lock "bad hash"
run
expect "malformed hash: refused" failed_with "bad entry for traefik"
reset_lock
awk '!/^#/ && NF {l[++n]=$0; next} {print} END {print l[2]; print l[1]}' \
  "${REPO}/kubernetes/platform/charts.lock" >"${TMP}/lock" && cp "${TMP}/lock" "${REPO}/kubernetes/platform/charts.lock"
commit_lock "wrong order"
run
expect "Traefik listed before the controller: refused" failed_with "must list aws-load-balancer-controller, then traefik"
reset_lock
sed -i 's/$/\r/' "${REPO}/kubernetes/platform/charts.lock"
commit_lock "CRLF line endings, as in a Windows checkout"
run
expect "charts.lock with CRLF line endings still works" test "$RC" -eq 0
reset_lock
run
expect "(control) fixture restored" test "$RC" -eq 0

echo "== refuses before changing the cluster"
run FAKE_ACCOUNT=999999999999
expect "wrong account: refused" failed_with "signed in to account 999999999999, expected 111122223333"
expect "wrong account: cluster untouched" changed_nothing
expect "wrong account: no kubeconfig written" not_logged "update-kubeconfig"
run FAKE_STATUS=CREATING
expect "cluster not ACTIVE: refused" failed_with "is CREATING, not ACTIVE"
expect "cluster not ACTIVE: cluster untouched" changed_nothing
run FAKE_ASSOC=0
expect "no Pod Identity association: refused" failed_with "found 0 (apply terraform/platform first)"
expect "no Pod Identity association: cluster untouched" changed_nothing
expect "association looked up for the controller's service account" logged "list-pod-identity-associations --cluster-name linkly-eks --region eu-west-2 --namespace aws-load-balancer-controller --service-account aws-load-balancer-controller"
run AWS_ACCOUNT_ID=
expect "AWS_ACCOUNT_ID unset: refused" failed_with "AWS_ACCOUNT_ID must be set"

echo "== NLB never gets an address"
run FAKE_NLB=none
expect "fails with a pointer to the controller logs" failed_with "no load balancer address after 10 minutes"
expect "polls 60 times, 10 s apart" test "$(grep -c '^sleep 10$' "$CALLS")" -eq 60

echo
echo "${passed} passed, ${failed} failed"
[[ "$failed" -eq 0 ]]
