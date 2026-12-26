#!/usr/bin/env bash
# Tests scripts/activate-cluster-issuers.sh offline (TEAMBRAVO-86). aws and
# kubectl are fakes that record every call; the script runs from a throwaway
# git repository holding a copy of the committed files.
# Usage: test_issuers.sh REPO_ROOT
set -uo pipefail

SRC="$(cd "$1" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
passed=0
failed=0
expect() { local name="$1"; shift
  if "$@"; then passed=$((passed + 1)); echo "PASS  ${name}"
  else failed=$((failed + 1)); echo "FAIL  ${name}"; fi; }
logged() { grep -q -- "$1" "$CALLS"; }
not_logged() { ! grep -q -- "$1" "$CALLS"; }
output_has() { grep -q -- "$1" "$OUT"; }

BIN="${TMP}/bin"
mkdir -p "$BIN"
cat >"${BIN}/aws" <<'EOF'
#!/usr/bin/env bash
echo "aws $*" >>"$CALLS"
[[ -z "${ACME_EMAIL:-}" ]] || echo "aws inherited ACME_EMAIL=${ACME_EMAIL}" >>"$CALLS"
case "$*" in
  "sts get-caller-identity"*) echo 111122223333 ;;
  *"describe-cluster"*) echo ACTIVE ;;
  *"update-kubeconfig"*)
    # The issuer file (it holds the email) must not exist yet during the checks.
    kc=""; prev=""; for a in "$@"; do [[ "$prev" == --kubeconfig ]] && kc="$a"; prev="$a"; done
    if [[ -e "$(dirname "$kc")/issuer.yaml" ]]; then echo "issuer file present during the checks" >>"$CALLS"; fi ;;
esac
EOF
cat >"${BIN}/kubectl" <<'EOF'
#!/usr/bin/env bash
echo "kubectl $*" >>"$CALLS"
[[ -z "${ACME_EMAIL:-}" ]] || echo "kubectl inherited ACME_EMAIL=${ACME_EMAIL}" >>"$CALLS"
case "$*" in
  *"apply --server-side"*)
    cp "${@: -1}" "${CALLS}.applied"; stat -c %a "${@: -1}" >"${CALLS}.applied.mode"
    if [[ "${FAKE_APPLY_FAIL:-no}" == yes ]]; then
      # Like an API validation error, which quotes the rejected value.
      em=""; while IFS= read -r l; do [[ "$l" == "    email: "* ]] && em="${l#    email: }"; done <"${@: -1}"
      echo "The ClusterIssuer \"letsencrypt-staging\" is invalid: spec.acme.email: Invalid value: ${em}: rejected" >&2; exit 1
    fi
    echo "clusterissuer.cert-manager.io/letsencrypt-staging serverside-applied" ;;
  *"apply --dry-run=server"*)
    body="$(cat)"; ns="$(jq -r '.items[0].metadata.namespace' <<<"$body")"
    echo "solver-dry-run ${ns} $(jq -c '[.items[] | .kind + ":" + (.spec.type // .spec.rules[0].host // .spec.containers[0].resources.limits.memory)]' <<<"$body")" >>"$CALLS"
    if [[ "$ns" == "$FAKE_SOLVER_REJECT" ]]; then
      echo 'Error from server (Forbidden): pods "cm-acme-http-solver-gate-check" is forbidden: exceeded quota: squad-quota' >&2; exit 1
    fi
    echo "pod/cm-acme-http-solver-gate-check created (server dry run)" ;;
  *"get namespaces -l team,environment -o json")
    [[ "$FAKE_NO_SQUADS" == yes ]] && { echo '{"items":[]}'; exit 0; }
    squads='{"metadata":{"name":"links-dev","labels":{"team":"links","environment":"dev"}}},
            {"metadata":{"name":"links-prod","labels":{"team":"links","environment":"prod"}}}'
    [[ "$FAKE_ONLY_EXTRA" == yes ]] && squads=""
    echo "{\"items\":[${squads}${squads:+${FAKE_EXTRA_NS:+,}}${FAKE_EXTRA_NS}]}" ;;
  *"get clusterissuer letsencrypt-staging"*) [[ "$FAKE_STAGING_READY" == yes ]] && echo True ;;
  *"get certificate hello-web-tls -n links-dev -o json")
    [[ "$FAKE_CERT" == missing ]] && { echo 'Error from server (NotFound)' >&2; exit 1; }
    good='{"spec":{"issuerRef":{"name":"letsencrypt-staging","kind":"ClusterIssuer","group":"cert-manager.io"},
           "dnsNames":["hello-web.links.dev.linkly-project.co.uk"],"secretName":"hello-web-tls"},
           "status":{"conditions":[{"type":"Ready","status":"True"}],"notAfter":"2027-03-20T00:00:00Z","revision":1}}'
    case "$FAKE_CERT" in
      good) jq -c . <<<"$good" ;;
      production-issuer) jq -c '.spec.issuerRef.name = "letsencrypt-production"' <<<"$good" ;;
      namespaced-issuer) jq -c '.spec.issuerRef.kind = "Issuer"' <<<"$good" ;;
      not-ready) jq -c '.status.conditions[0].status = "False"' <<<"$good" ;;
      never-issued) jq -c 'del(.status.notAfter, .status.revision)' <<<"$good" ;;
      outside-domain) jq -c '.spec.dnsNames += ["hello-web.other-domain.co.uk"]' <<<"$good" ;;
      wildcard) jq -c '.spec.dnsNames = ["*.links.dev.linkly-project.co.uk"]' <<<"$good" ;;
    esac ;;
  *"get certificaterequests -n links-dev -o json")
    good='{"metadata":{"annotations":{"cert-manager.io/certificate-name":"hello-web-tls","cert-manager.io/certificate-revision":"1"}},
           "spec":{"issuerRef":{"name":"letsencrypt-staging","kind":"ClusterIssuer"}},
           "status":{"conditions":[{"type":"Approved","status":"True"},{"type":"Ready","status":"True"}]}}'
    case "$FAKE_CR" in
      good) jq -c '{items: [.]}' <<<"$good" ;;
      not-approved) jq -c '.status.conditions[0].status = "False" | {items: [.]}' <<<"$good" ;;
      failed) jq -c '.status.conditions[1].status = "False" | {items: [.]}' <<<"$good" ;;
      old-revision-only) jq -c '.metadata.annotations["cert-manager.io/certificate-revision"] = "0" | {items: [.]}' <<<"$good" ;;
      production-issuer) jq -c '.spec.issuerRef.name = "letsencrypt-production" | {items: [.]}' <<<"$good" ;;
    esac ;;
esac
EOF
# sed, grep, tr and git log their arguments, and any ACME_EMAIL they inherit:
# the contact email must never be on a command line (visible on the process
# list) or in a child process's environment.
for tool in sed grep tr git; do
  real="$(command -v "$tool")"
  # shellcheck disable=SC2016 # $* and $CALLS expand when the shim runs, not here
  printf '#!/usr/bin/env bash\necho "%s $*" >>"$CALLS"\n[[ -z "${ACME_EMAIL:-}" ]] || echo "%s inherited ACME_EMAIL=${ACME_EMAIL}" >>"$CALLS"\nexec %s "$@"\n' \
    "$tool" "$tool" "$real" >"${BIN}/${tool}"
done
chmod +x "${BIN}"/*
# A test contact address. Like the real one, it must never appear in output or
# on a command line; only in the ClusterIssuer that is applied.
TEST_EMAIL="certs.tb86-canary@linkly-project.co.uk"
LEAKS=0

REPO="${TMP}/repo"
mkdir -p "${REPO}/scripts" "${REPO}/kubernetes/platform"
cp -R "${SRC}/kubernetes/platform/cert-manager" "${REPO}/kubernetes/platform/"
cp "${SRC}/scripts/activate-cluster-issuers.sh" "${REPO}/scripts/"
git -C "$REPO" init -q
git -C "$REPO" config core.autocrlf false
commit() { git -C "$REPO" add -A && git -C "$REPO" -c user.name=test -c user.email=test@example.invalid commit -qm "$1"; }
commit fixture
CONFIG="${REPO}/kubernetes/platform/cert-manager/issuer-config.env"
set_config() { # DOMAIN
  printf '# test\nPROJECT_DOMAIN=%s\n' "$1" >"$CONFIG"; commit "config $1"; }

run() { # ARGS... (VAR=value before -- overrides the fakes; ACME_EMAIL= runs without an address)
  CALLS="${TMP}/calls"; OUT="${TMP}/out"
  : >"$CALLS"; rm -f "${CALLS}.applied"
  local envs=()
  while [[ $# -gt 0 && "$1" != -- ]]; do envs+=("$1"); shift; done
  shift
  # Standard input is not a terminal here, so the script never prompts.
  env PATH="${BIN}:${PATH}" CALLS="$CALLS" AWS_ACCOUNT_ID=111122223333 CLUSTER_NAME=linkly-eks \
    AWS_REGION=eu-west-2 FAKE_STAGING_READY=no FAKE_SOLVER_REJECT=none FAKE_NO_SQUADS=no FAKE_EXTRA_NS= FAKE_ONLY_EXTRA=no FAKE_CERT=good FAKE_CR=good \
    ACME_EMAIL="$TEST_EMAIL" ${envs[@]+"${envs[@]}"} \
    bash ${BASH_OPT:+"$BASH_OPT"} "${REPO}/scripts/activate-cluster-issuers.sh" "$@" >"$OUT" 2>&1 </dev/null
  RC=$?
  # Checked after every run: the address is never printed or passed as an argument.
  if grep -qF -- "$TEST_EMAIL" "$OUT" || grep -qF -- "$TEST_EMAIL" "$CALLS"; then
    LEAKS=$((LEAKS + 1)); echo "LEAK  the contact email appeared in output or arguments (run: $*)"
  fi
}
applied_email() { python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["spec"]["acme"]["email"])' "${CALLS}.applied"; }
refused() { [[ "$RC" -ne 0 ]] && output_has "$1"; }
nothing_applied() { [[ ! -e "${CALLS}.applied" ]] && not_logged "^aws "; }

echo "== the committed configuration"
expect "committed config: the project domain only" bash -c "[[ \"\$(grep -v '^#' '$CONFIG')\" == 'PROJECT_DOMAIN=project-hub.click' ]]"
run ACME_EMAIL= -- staging
expect "no contact email: refused" refused "no ACME contact email"
expect "no contact email: no AWS or cluster call" nothing_applied
run ACME_EMAIL= -- staging --dry-run
expect "no contact email: even --dry-run refuses" refused "no ACME contact email"
run -- staging --dry-run
expect "committed config with a contact email: dry run renders project-hub.click" bash -c "
  [[ $RC -eq 0 ]] && grep -q '^            - project-hub.click$' '$OUT'"

echo "== refused configurations"
set_config ""
run -- staging
expect "empty domain: refused" refused "PROJECT_DOMAIN must be set"
expect "empty domain: no AWS or cluster call" nothing_applied
set_config linkly.test
run -- staging
expect "reserved .test domain: refused" refused "not a reserved test name"
set_config Linkly-Project.co.uk
run -- staging
expect "uppercase domain: refused" refused "lowercase DNS name"
set_config linkly-project.co.uk
for bad in "platform@example.com" "certs@linkly.test" "Certs@linkly-project.co.uk" "not-an-address" "a\"b@linkly-project.co.uk"; do
  run "ACME_EMAIL=${bad}" -- staging
  expect "contact email ${bad}: refused" bash -c "[[ $RC -ne 0 ]] && grep -Eq 'real, monitored address|lowercase email address' '$OUT'"
  expect "contact email ${bad}: not printed" bash -c "! grep -qF -- '${bad//\'/}' '$OUT'"
  expect "contact email ${bad}: no AWS or cluster call" nothing_applied
done
for line in "ACME_EMAIL=${TEST_EMAIL}" "ACME_EMAIL="; do
  printf 'PROJECT_DOMAIN=linkly-project.co.uk\n%s\n' "$line" >"$CONFIG"; commit "committed email"
  run -- staging
  expect "committed '${line%%=*}=...' line: refused" refused "must not contain ACME_EMAIL"
  expect "committed '${line%%=*}=...' line: nothing applied" nothing_applied
done
cat >"$CONFIG" <<'EOF'
PROJECT_DOMAIN=linkly-project.co.uk
EXTRA=$(touch /tmp/sourced)
EOF
commit extra
run -- staging
expect "unexpected config line: refused" refused "unexpected line 2"
for line in "export ACME_EMAIL=${TEST_EMAIL}" "acme_email=${TEST_EMAIL}" " ACME_EMAIL=${TEST_EMAIL}" "${TEST_EMAIL}"; do
  printf 'PROJECT_DOMAIN=linkly-project.co.uk\n%s\n' "$line" >"$CONFIG"; commit "near-miss email line"
  run -- staging
  expect "address in a near-miss config line: refused by line number, not printed" refused "unexpected line 2"
done
expect "the config file is never sourced" test ! -e /tmp/sourced

echo "== configured"
set_config linkly-project.co.uk
run -- staging --dry-run
expect "dry run: exits 0" test "$RC" -eq 0
expect "dry run: no AWS or cluster call" not_logged "^\(aws\|kubectl\) "
expect "dry run: staging issuer" python3 - "$OUT" <<'PY'
import sys, yaml
d = yaml.safe_load(open(sys.argv[1]))
s = d["spec"]["acme"]
assert d["kind"] == "ClusterIssuer" and d["metadata"]["name"] == "letsencrypt-staging"
assert s["server"] == "https://acme-staging-v02.api.letsencrypt.org/directory"
assert s["email"] == "<not shown>"
assert s["privateKeySecretRef"]["name"] == "letsencrypt-staging-account-key"
assert s["solvers"] == [{"selector": {"dnsZones": ["linkly-project.co.uk"]},
                         "http01": {"ingress": {"ingressClassName": "traefik", "serviceType": "ClusterIP"}}}]
PY
run -- production --dry-run
expect "dry run: production server" output_has "server: https://acme-v02.api.letsencrypt.org/directory"
sed -i 's/$/\r/' "${REPO}/kubernetes/platform/cert-manager/cluster-issuer.yaml" "$CONFIG"; commit crlf
run -- staging --dry-run
expect "CRLF template and config (Windows checkout) still render" bash -c "[[ $RC -eq 0 ]] && grep -q 'name: letsencrypt-staging$' '$OUT' && ! grep -q \$'\\r' '$OUT'"
git -C "$REPO" reset -q --hard HEAD~1

run -- staging
expect "staging: exits 0" test "$RC" -eq 0
expect "staging: checks account and cluster first" logged "aws eks describe-cluster --name linkly-eks"
expect "staging: waits for cert-manager" logged "rollout status deployment/cert-manager deployment/cert-manager-webhook deployment/cert-manager-cainjector"
expect "staging: applied server-side by its own field manager" logged "apply --server-side --field-manager=activate-cluster-issuers -f"
expect "staging: only the one ClusterIssuer applied" bash -c "[[ \$(grep -c '^kind:' '${CALLS}.applied') -eq 1 ]] && grep -q 'name: letsencrypt-staging$' '${CALLS}.applied'"
expect "staging: waits for Ready" logged "wait --for=condition=Ready clusterissuer/letsencrypt-staging"
expect "staging: the applied issuer has the contact email" test "$(applied_email)" == "$TEST_EMAIL"
run "ACME_EMAIL=%ops@linkly-project.co.uk" -- staging
expect "an address starting with a YAML indicator is applied quoted and intact" \
  bash -c "[[ $RC -eq 0 && \"\$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))[\"spec\"][\"acme\"][\"email\"])' '${CALLS}.applied')\" == '%ops@linkly-project.co.uk' ]]"
expect "CR in the supplied address (pasted on Windows) is removed" bash -c "
  env PATH='${BIN}:${PATH}' CALLS='$CALLS' AWS_ACCOUNT_ID=111122223333 CLUSTER_NAME=linkly-eks AWS_REGION=eu-west-2 \
    FAKE_STAGING_READY=no FAKE_SOLVER_REJECT=none FAKE_NO_SQUADS=no FAKE_EXTRA_NS= FAKE_ONLY_EXTRA=no \
    ACME_EMAIL=\$'${TEST_EMAIL}\\r' bash '${REPO}/scripts/activate-cluster-issuers.sh' staging --dry-run </dev/null >/dev/null 2>&1"
run -- staging
expect "no Certificate is ever created" bash -c "! grep -qi 'kind: Certificate' '${CALLS}.applied' && ! grep -qi 'certificate ' '$CALLS'"
expect "staging: solver objects dry-run in every squad namespace" bash -c "
  grep -q 'solver-dry-run links-dev \[\"Service:ClusterIP\",\"Pod:64Mi\",\"Ingress:cert-check.links.dev.linkly-project.co.uk\"\]' '$CALLS' &&
  grep -q 'solver-dry-run links-prod \[\"Service:ClusterIP\",\"Pod:64Mi\",\"Ingress:cert-check.links.linkly-project.co.uk\"\]' '$CALLS'"
expect "staging: solver dry runs before the issuer is applied" bash -c "
  last=\$(grep -n 'solver-dry-run' '$CALLS' | tail -1 | cut -d: -f1); first=\$(grep -n 'apply --server-side' '$CALLS' | head -1 | cut -d: -f1)
  [[ -n \$last && -n \$first && \$last -lt \$first ]]"

echo "== HTTP-01 solver admission"
run FAKE_SOLVER_REJECT=links-prod -- staging
expect "solver rejected in one namespace: refused, names it" refused "links-prod: the HTTP-01 solver objects for cert-check.links.linkly-project.co.uk would be rejected"
expect "solver rejected: shows the reason" output_has "exceeded quota"
expect "solver rejected: nothing applied" test ! -e "${CALLS}.applied"
run FAKE_NO_SQUADS=yes -- staging
expect "no squad namespaces: refused" refused "no squad namespaces"

echo "== platform shared namespace (monitoring) and namespace labels"
ns_json() { printf '{"metadata":{"name":"%s","labels":{"team":"%s","environment":"%s"}}}' "$1" "$2" "$3"; }
MONITORING="$(ns_json monitoring platform shared)"
run "FAKE_EXTRA_NS=${MONITORING}" -- staging
expect "monitoring (team=platform, environment=shared) present: staging exits 0" test "$RC" -eq 0
expect "monitoring: no solver dry run there (it runs no certificates)" not_logged "solver-dry-run monitoring "
expect "monitoring present: dev and prod squads still dry-run" bash -c "
  grep -q 'solver-dry-run links-dev \[\"Service:ClusterIP\",\"Pod:64Mi\",\"Ingress:cert-check.links.dev.linkly-project.co.uk\"\]' '$CALLS' &&
  grep -q 'solver-dry-run links-prod \[\"Service:ClusterIP\",\"Pod:64Mi\",\"Ingress:cert-check.links.linkly-project.co.uk\"\]' '$CALLS'"
expect "monitoring present: the issuer is applied" test -e "${CALLS}.applied"
run "FAKE_EXTRA_NS=${MONITORING}" FAKE_STAGING_READY=yes -- production --staging-certificate links-dev/hello-web-tls
expect "monitoring present: production exits 0" test "$RC" -eq 0
run "FAKE_EXTRA_NS=${MONITORING}" FAKE_ONLY_EXTRA=yes -- staging
expect "only the monitoring namespace (no squads): refused" refused "no squad namespaces"
expect "only the monitoring namespace: nothing applied" test ! -e "${CALLS}.applied"
# name|team|environment: app namespaces with environment shared or another
# unexpected value, a platform/shared namespace that is not monitoring (no
# exemption by labels), the monitoring namespace with any other labels, and
# team values that are not a DNS label.
for bad in "links-shared|links|shared" "platform-tools|platform|shared" "links-staging|links|staging" "links-blank|links|" \
           "monitoring|platform|prod" "monitoring|platform|dev" "monitoring|links|shared" "monitoring||shared" "monitoring|platform|" \
           "Links-dev|Links|dev" "bad-dev|bad_team|dev" "noteam-dev||dev"; do
  IFS='|' read -r name team env <<<"$bad"
  run "FAKE_EXTRA_NS=$(ns_json "$name" "$team" "$env")" -- staging
  expect "namespace ${name} (team=${team:-<empty>}, environment=${env:-<empty>}): refused" refused "namespace ${name} "
  expect "namespace ${name} (team=${team:-<empty>}, environment=${env:-<empty>}): nothing applied" test ! -e "${CALLS}.applied"
done

echo "== production needs a certificate issued by staging"
run FAKE_STAGING_READY=yes -- production
expect "production without --staging-certificate: refused" refused "production needs --staging-certificate"
expect "production without --staging-certificate: no AWS or cluster call" test ! -s "$CALLS"
run -- production --staging-certificate links-dev/hello-web-tls
expect "staging issuer not Ready: refused" refused "activate and test letsencrypt-staging first"
expect "staging issuer not Ready: nothing applied" test ! -e "${CALLS}.applied"
run FAKE_STAGING_READY=yes FAKE_CERT=missing -- production --staging-certificate links-dev/hello-web-tls
expect "certificate missing: refused" refused "Certificate links-dev/hello-web-tls not found"
for mode in production-issuer namespaced-issuer not-ready never-issued outside-domain wildcard; do
  run FAKE_STAGING_READY=yes FAKE_CERT="$mode" -- production --staging-certificate links-dev/hello-web-tls
  expect "certificate ${mode}: refused" refused "is not a Ready certificate issued by the letsencrypt-staging ClusterIssuer"
  expect "certificate ${mode}: nothing applied" test ! -e "${CALLS}.applied"
done
for mode in not-approved failed old-revision-only production-issuer; do
  run FAKE_STAGING_READY=yes FAKE_CR="$mode" -- production --staging-certificate links-dev/hello-web-tls
  expect "certificate request ${mode}: refused" refused "current CertificateRequest for links-dev/hello-web-tls (revision 1)"
  expect "certificate request ${mode}: nothing applied" test ! -e "${CALLS}.applied"
done
run FAKE_STAGING_READY=yes -- production --staging-certificate links-dev/hello-web-tls
expect "staging certificate proven: production applied" bash -c "grep -q 'name: letsencrypt-production$' '${CALLS}.applied'"
expect "staging certificate proven: says which certificate" output_has "links-dev/hello-web-tls was issued by letsencrypt-staging (revision 1)"
expect "Secrets are never read" not_logged "secret"
expect "certificates are only read, never applied" bash -c "! grep -E '^kubectl .*(apply|create|delete).*certificate' '$CALLS' && ! grep -qi 'kind: Certificate' '${CALLS}.applied'"
run -- production --staging-certificate hello-web-tls
expect "--staging-certificate without a namespace: refused" refused "must be NAMESPACE/NAME"
run -- staging --staging-certificate links-dev/hello-web-tls
expect "--staging-certificate with staging: refused" refused "usage:"

printf '\n# local edit\n' >>"$CONFIG"
run -- staging
expect "uncommitted config: refused" refused "uncommitted changes"
git -C "$REPO" checkout -q -- kubernetes
run -- both
expect "unknown issuer name: refused" refused "usage:"

echo "== the contact email from a prompt"
# Standard input is a terminal (a pseudo-terminal): the script asks without echo.
expect "prompt: asks without echo, applies the typed address, never shows it" python3 - "$REPO" "$BIN" "$TEST_EMAIL" "$TMP" <<'PY'
import os, pty, select, subprocess, sys, time, yaml
repo, bindir, email, tmp = sys.argv[1:]
calls = os.path.join(tmp, "calls-prompt")
open(calls, "w").close()
env = {k: v for k, v in os.environ.items() if k != "ACME_EMAIL"}
env.update(PATH=bindir + ":" + env["PATH"], CALLS=calls, AWS_ACCOUNT_ID="111122223333", CLUSTER_NAME="linkly-eks",
           AWS_REGION="eu-west-2", FAKE_STAGING_READY="no", FAKE_SOLVER_REJECT="none", FAKE_NO_SQUADS="no",
           FAKE_EXTRA_NS="", FAKE_ONLY_EXTRA="no", FAKE_CERT="good", FAKE_CR="good")
master, slave = pty.openpty()
p = subprocess.Popen(["bash", os.path.join(repo, "scripts", "activate-cluster-issuers.sh"), "staging"],
                     stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
os.close(slave)
out, sent, deadline = b"", False, time.time() + 60
while time.time() < deadline:
    r, _, _ = select.select([master], [], [], 0.2)
    if r:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    if not sent and b"ACME contact email (not shown): " in out:
        os.write(master, (email + "\n").encode()); sent = True
    if p.poll() is not None and not r:
        break
p.wait(timeout=30)
text = out.decode(errors="replace")
applied = yaml.safe_load(open(calls + ".applied"))
assert sent, text
assert p.returncode == 0, text
assert email not in text, "the typed address was echoed"
assert email not in open(calls).read(), "the typed address reached a command line"
assert applied["spec"]["acme"]["email"] == email
PY
echo "== tracing, temporary file and failure paths"
set_config project-hub.click
BASH_OPT=-x run -- staging --dry-run
expect "bash -x --dry-run: tracing switched off, email not shown" bash -c "[[ $RC -eq 0 ]] && grep -q 'shell tracing is off' '$OUT'"
BASH_OPT=-x run -- staging
expect "bash -x: applies, email only in the issuer" bash -c "[[ $RC -eq 0 ]] && [[ \"\$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))[\"spec\"][\"acme\"][\"email\"])' '${CALLS}.applied')\" == '$TEST_EMAIL' ]]"
run SHELLOPTS=xtrace -- staging
expect "xtrace in an exported SHELLOPTS: tracing switched off" bash -c "[[ $RC -eq 0 ]] && grep -q 'shell tracing is off' '$OUT'"
run -- staging
expect "issuer file is mode 600" test "$(cat "${CALLS}.applied.mode")" = 600
expect "issuer file is written only after the cluster checks" not_logged "issuer file present during the checks"
expect "a successful apply is reported" output_has "serverside-applied"
run FAKE_APPLY_FAIL=yes -- staging
expect "apply error quoting the email: refused, email replaced" bash -c "[[ $RC -ne 0 ]] && grep -q 'applying ClusterIssuer letsencrypt-staging failed: .*Invalid value: \"<not shown>\"' '$OUT'"

expect "the contact email never appeared in output or arguments (${LEAKS} runs leaked)" test "$LEAKS" -eq 0

echo
echo "${passed} passed, ${failed} failed"
[[ "$failed" -eq 0 ]]
