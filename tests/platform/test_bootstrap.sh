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
  # FAKE_SQUAD_NAMESPACES: all (default, a re-run), none (a fresh cluster,
  # before bootstrap-argocd.sh), partial (the first one missing), error
  *"get namespace "*)
    case "${FAKE_SQUAD_NAMESPACES:-all}" in
      error) echo "error: the server is currently unable to handle the request" >&2; exit 1 ;;
      none) ;;
      *) skip="${FAKE_SQUAD_NAMESPACES:-all}"; shift 4   # --context C get namespace
         for a in "$@"; do
           [[ "$a" == -* ]] && break
           # The API has no such name (a trailing \r, for example): NotFound,
           # which --ignore-not-found turns into no output.
           [[ "$a" =~ ^[a-z0-9-]+$ ]] || continue
           if [[ "$skip" == partial ]]; then skip=; continue; fi
           echo "namespace/$a"
         done ;;
    esac ;;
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
# Bash sets BASH_VERSION and BASH_VERSINFO read-only, so this copy reads
# SIMULATED_* instead; nothing else in it changes. It is committed with the
# fixture so the uncommitted-changes check passes when it runs to the end.
sed -e 's/BASH_VERSINFO/SIMULATED_BASH_VERSINFO/g' -e 's/BASH_VERSION/SIMULATED_BASH_VERSION/g' \
  "${SRC}/scripts/bootstrap-platform.sh" >"${REPO}/scripts/bootstrap-platform-simulated.sh"
git -C "$REPO" init -q
git -C "$REPO" config core.autocrlf false
git -C "$REPO" -c user.name=test -c user.email=test@example.invalid add -A
git -C "$REPO" -c user.name=test -c user.email=test@example.invalid commit -qm fixture

# Runs TARGET with the default (passing) fake answers, overridden by VAR=value arguments.
TARGET="${REPO}/scripts/bootstrap-platform.sh"
run() {
  CALLS="${TMP}/calls"; OUT="${TMP}/out"
  : >"$CALLS"
  env PATH="${BIN}:${PATH}" CALLS="$CALLS" AWS_ACCOUNT_ID=111122223333 CLUSTER_NAME=linkly-eks \
    AWS_REGION=eu-west-2 CHART_DIR="$CHARTS" FAKE_ACCOUNT=111122223333 FAKE_STATUS=ACTIVE \
    FAKE_ASSOC=1 FAKE_NLB=k8s-traefik-traefik-0123456789.elb.eu-west-2.amazonaws.com \
    FAKE_CHART_SOURCE="$CHARTS" "$@" bash "$TARGET" >"$OUT" 2>&1
  RC=$?
}
failed_with() { [[ "$RC" -ne 0 ]] && output_has "$1"; }
changed_nothing() { not_logged "helm upgrade" && not_logged "kubectl --context linkly-eks apply"; }
no_aws() { not_logged "^aws "; }

echo "== unsupported Bash: stops before any other command"
# git and python3 are also replaced here, so every external command the script
# could start is recorded. None may run.
GUARD_BIN="${TMP}/guard-bin"
mkdir -p "$GUARD_BIN"
for cmd in git python3 mktemp; do
  # shellcheck disable=SC2016 # $* and $CALLS belong to the generated fake
  printf '#!/usr/bin/env bash\necho "%s $*" >>"$CALLS"\nexit 97\n' "$cmd" >"${GUARD_BIN}/${cmd}"
done
chmod +x "${GUARD_BIN}"/*
SIMULATED="${REPO}/scripts/bootstrap-platform-simulated.sh"
nothing_called() { [[ ! -s "$CALLS" ]]; }
expect "(sanity) the copy reads only the simulated version" bash -c "
  [[ \$(grep -c 'SIMULATED_BASH_VERS' '$SIMULATED') -eq \$(grep -c 'BASH_VERS' '${SRC}/scripts/bootstrap-platform.sh') ]] &&
  ! grep -v 'SIMULATED_BASH_VERS' '$SIMULATED' | grep -q 'BASH_VERS'"
expect "version check comes before set -euo pipefail and declare -A" bash -c "
  g=\$(grep -n 'BASH_VERSINFO' '${SRC}/scripts/bootstrap-platform.sh' | head -1 | cut -d: -f1)
  s=\$(grep -n '^set -euo pipefail' '${SRC}/scripts/bootstrap-platform.sh' | head -1 | cut -d: -f1)
  d=\$(grep -n 'declare -A' '${SRC}/scripts/bootstrap-platform.sh' | head -1 | cut -d: -f1)
  [[ -n \$g && \$g -lt \$s && \$g -lt \$d ]]"

TARGET="$SIMULATED"
run PATH="${GUARD_BIN}:${BIN}:${PATH}" SIMULATED_BASH_VERSINFO=3 SIMULATED_BASH_VERSION='3.2.57(1)-release'
expect "Bash 3.2: exits non-zero" test "$RC" -ne 0
expect "Bash 3.2: names the version found" output_has "needs Bash 4 or newer; this shell is Bash 3.2.57(1)-release"
expect "Bash 3.2: tells Mac users to install Homebrew Bash" output_has "  brew install bash"
# shellcheck disable=SC2016 # the literal text the script prints
expect "Bash 3.2: shows the Homebrew Bash command" output_has '  "$(brew --prefix bash)/bin/bash" scripts/bootstrap-platform.sh'
expect "Bash 3.2: no AWS, Helm, kubectl, git, python3 or mktemp call" nothing_called
expect "Bash 3.2: no syntax error from later lines" bash -c "! grep -Eqi 'syntax error|invalid option|declare' '$OUT'"
run PATH="${GUARD_BIN}:${BIN}:${PATH}" SIMULATED_BASH_VERSINFO=3 SIMULATED_BASH_VERSION='3.2.57(1)-release' AWS_ACCOUNT_ID=
expect "Bash 3.2: version checked before the variables" output_has "needs Bash 4 or newer"
expect "Bash 3.2 with a variable unset: still no command run" nothing_called
run PATH="${GUARD_BIN}:${BIN}:${PATH}" SIMULATED_BASH_VERSINFO= SIMULATED_BASH_VERSION=
expect "not Bash: exits non-zero" test "$RC" -ne 0
expect "not Bash: says so" output_has "this shell is Bash (not Bash)"
expect "not Bash: no command run" nothing_called
run SIMULATED_BASH_VERSINFO=4 SIMULATED_BASH_VERSION='4.0.0(1)-release'
expect "Bash 4.0 (control): passes the check and completes" test "$RC" -eq 0
expect "Bash 4.0 (control): reaches Traefik" logged "helm upgrade --install traefik"
TARGET="${REPO}/scripts/bootstrap-platform.sh"

# A real non-Bash shell (dash on Debian and Ubuntu). Where sh is Bash itself,
# as in Git Bash, there is no such shell to run.
if sh -c '[ -z "${BASH_VERSION:-}" ]'; then
  CALLS="${TMP}/calls"; OUT="${TMP}/out"; : >"$CALLS"
  env PATH="${GUARD_BIN}:${BIN}:${PATH}" CALLS="$CALLS" AWS_ACCOUNT_ID=111122223333 CLUSTER_NAME=linkly-eks \
    AWS_REGION=eu-west-2 sh "${REPO}/scripts/bootstrap-platform.sh" >"$OUT" 2>&1
  RC=$?
  expect "run with sh: exits non-zero" test "$RC" -ne 0
  expect "run with sh: Homebrew Bash message" output_has "  brew install bash"
  expect "run with sh: no command run" nothing_called
else
  echo "NOTE  sh is Bash here; the real non-Bash shell run needs dash (Debian/Ubuntu)"
fi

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
expect "admission policies applied server-side, not forced" logged "apply --server-side --field-manager=bootstrap-platform --request-timeout=60s -f .*kubernetes/platform/admission/"
expect "no --force-conflicts" not_logged "force-conflicts"
expect "controller gets cluster, region and VPC" logged "helm upgrade --install aws-load-balancer-controller .*--set-string clusterName=linkly-eks --set-string region=eu-west-2 --set-string vpcId=vpc-0123456789abcdef0"
expect "Traefik installed without CRDs" logged "helm upgrade --install traefik .*--skip-crds"
expect "all three releases wait for readiness" test "$(grep -c "helm upgrade --install .*--wait --timeout 10m" "$CALLS")" -eq 3
expect "order: namespaces, admission policies, controller, Traefik, cert-manager" bash -c "
  n=\$(grep -n 'apply --server-side .*namespaces.yaml' '$CALLS' | cut -d: -f1)
  a=\$(grep -n 'apply --server-side .*admission/' '$CALLS' | cut -d: -f1)
  [[ -n \$n && \$n -lt \$a ]] || exit 1
  b=\$(grep -n 'upgrade --install aws-load-balancer-controller' '$CALLS' | cut -d: -f1)
  c=\$(grep -n 'upgrade --install traefik' '$CALLS' | cut -d: -f1)
  d=\$(grep -n 'upgrade --install cert-manager' '$CALLS' | cut -d: -f1)
  [[ \$a -lt \$b && \$b -lt \$c && \$c -lt \$d ]]"
expect "Traefik RBAC applied server-side after the controller and before Traefik" bash -c "
  b=\$(grep -n 'upgrade --install aws-load-balancer-controller' '$CALLS' | cut -d: -f1)
  r=\$(grep -n 'apply --server-side --field-manager=bootstrap-platform --request-timeout=60s -f .*kubernetes/platform/traefik/rbac.yaml' '$CALLS' | cut -d: -f1)
  c=\$(grep -n 'upgrade --install traefik' '$CALLS' | cut -d: -f1)
  [[ -n \$r && \$b -lt \$r && \$r -lt \$c ]]"
expect "squad namespaces present (a re-run): TLS Secret access applied before Traefik" bash -c "
  g=\$(grep -n 'get namespace accounts-dev accounts-prod .* mobile-prod' '$CALLS' | cut -d: -f1)
  t=\$(grep -n 'apply --server-side .*-f .*kubernetes/platform/traefik/tls-secret-access.yaml' '$CALLS' | cut -d: -f1)
  c=\$(grep -n 'upgrade --install traefik' '$CALLS' | cut -d: -f1)
  [[ -n \$g && -n \$t && \$g -lt \$t && \$t -lt \$c ]]"
expect "reports TLS Secret access in 12 squad namespaces" output_has "TLS Secret access in 12 squad namespaces"
expect "cert-manager installed from its checked chart, no extra flags" logged "helm upgrade --install cert-manager .*/cert-manager-v1.21.4.tgz .*--values .*/kubernetes/platform/cert-manager/values.yaml --wait --timeout 10m$"
expect "the bootstrap creates no issuer or certificate" bash -c "! grep -Eiq 'clusterissuer|certificate' '$CALLS'"
expect "uses the checked chart files, not the repository" not_logged "helm pull"
expect "values from kubernetes/platform" logged "upgrade --install traefik .*--values .*/kubernetes/platform/traefik/values.yaml"
expect "nothing deleted or uninstalled" bash -c "! grep -Eq 'delete|uninstall' '$CALLS'"
expect "prints the NLB address" output_has "NLB: k8s-traefik-traefik-0123456789.elb.eu-west-2.amazonaws.com"


echo "== fresh cluster: squad namespaces not created yet"
run FAKE_SQUAD_NAMESPACES=none
expect "fresh cluster: exits 0" test "$RC" -eq 0
expect "fresh cluster: namespaces looked up without failing on missing ones" logged "get namespace accounts-dev .* mobile-prod --ignore-not-found -o name"
expect "fresh cluster: Traefik RBAC still applied" logged "apply --server-side .*-f .*kubernetes/platform/traefik/rbac.yaml"
expect "fresh cluster: TLS Secret access left to bootstrap-argocd.sh" bash -c "! grep -q 'tls-secret-access.yaml' '$CALLS'"
expect "fresh cluster: says who grants it" output_has "squad namespaces not created yet: scripts/bootstrap-argocd.sh grants TLS Secret access"
expect "fresh cluster: Traefik installed" logged "helm upgrade --install traefik"

echo "== some squad namespaces missing"
run FAKE_SQUAD_NAMESPACES=partial
expect "partial: refused" test "$RC" -ne 0
expect "partial: names the missing namespace" output_has "only 11 of 12 squad namespaces exist (missing: accounts-dev)"
expect "partial: Traefik not upgraded" not_logged "upgrade --install traefik"
expect "partial: no RBAC applied" bash -c "! grep -Eq 'traefik/(rbac|tls-secret-access).yaml' '$CALLS'"

echo "== API error reading the squad namespaces"
run FAKE_SQUAD_NAMESPACES=error
expect "API error: refused" test "$RC" -ne 0
expect "API error: says Traefik was not changed" output_has "could not read the squad namespaces; Traefik not changed"
expect "API error: Traefik not upgraded" not_logged "upgrade --install traefik"
expect "API error: no RBAC applied" bash -c "! grep -Eq 'traefik/(rbac|tls-secret-access).yaml' '$CALLS'"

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
awk '!/^#/ && NF {l[++n]=$0; next} {print} END {print l[2]; print l[1]; print l[3]}' \
  "${REPO}/kubernetes/platform/charts.lock" >"${TMP}/lock" && cp "${TMP}/lock" "${REPO}/kubernetes/platform/charts.lock"
commit_lock "wrong order"
run
expect "Traefik listed before the controller: refused" failed_with "must list aws-load-balancer-controller, traefik, then cert-manager"
reset_lock
sed -i 's/$/\r/' "${REPO}/kubernetes/platform/charts.lock"
commit_lock "CRLF line endings, as in a Windows checkout"
run
expect "charts.lock with CRLF line endings still works" test "$RC" -eq 0
reset_lock
sed -i 's/$/\r/' "${REPO}/kubernetes/platform/traefik/tls-secret-access.yaml"
commit_lock "CRLF line endings in the TLS Secret access file, as in a Windows checkout"
run
expect "TLS file with CRLF line endings: exits 0" test "$RC" -eq 0
expect "TLS file with CRLF line endings: exact namespace names looked up" logged "get namespace accounts-dev accounts-prod analytics-dev analytics-prod growth-dev growth-prod integrations-dev integrations-prod links-dev links-prod mobile-dev mobile-prod --ignore-not-found -o name --request-timeout=60s$"
expect "TLS file with CRLF line endings: no carriage return reaches kubectl" bash -c "! grep -q \$'\\r' '$CALLS'"
expect "TLS file with CRLF line endings: TLS Secret access still applied" output_has "TLS Secret access in 12 squad namespaces"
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
