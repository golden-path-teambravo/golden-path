#!/usr/bin/env bash
# Tests scripts/enable-external-dns.sh offline (TEAMBRAVO-85). aws, kubectl and
# helm are fakes that record every call; the fake API server answers Ingress
# dry runs the way the hostname policy would, or breaks it on purpose.
# Usage: test_external_dns.sh REPO_ROOT CHART_DIR
set -uo pipefail

SRC="$(cd "$1" && pwd)"
CHARTS="$(cd "$2" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
passed=0
failed=0
expect() { local name="$1"; shift
  if "$@"; then passed=$((passed + 1)); echo "PASS  ${name}"
  else failed=$((failed + 1)); echo "FAIL  ${name}"; fi; }
logged() { grep -q -- "$1" "$CALLS"; }
not_logged() { ! grep -q -- "$1" "$CALLS"; }
refused() { [[ "$RC" -ne 0 ]] && grep -q -- "$1" "$OUT"; }
installed_nothing() { not_logged "helm upgrade" && not_logged "apply --server-side"; }

BIN="${TMP}/bin"
mkdir -p "$BIN"
cat >"${BIN}/aws" <<'EOF'
#!/usr/bin/env bash
echo "aws $*" >>"$CALLS"
case "$*" in
  "sts get-caller-identity"*) echo 111122223333 ;;
  *"describe-cluster"*) echo ACTIVE ;;
  "route53 get-hosted-zone --id Z0123456789ABCDEFGHIJ"*)
    printf '{"HostedZone":{"Id":"/hostedzone/Z0123456789ABCDEFGHIJ","Name":"%s","Config":{"PrivateZone":%s}}}\n' \
      "$FAKE_ZONE_NAME" "$FAKE_ZONE_PRIVATE" ;;
  *"list-pod-identity-associations"*) echo "$FAKE_ASSOC" ;;
  *"update-kubeconfig"*) ;;
  *) echo "unexpected aws call: $*" >&2; exit 99 ;;
esac
EOF
cat >"${BIN}/kubectl" <<'EOF'
#!/usr/bin/env bash
echo "kubectl $*" >>"$CALLS"
case "$*" in
  *"get validatingadmissionpolicy ingress-hostnames -o json")
    [[ "$FAKE_POLICY" == missing ]] && { echo 'Error from server (NotFound)' >&2; exit 1; }
    printf '{"spec":{"failurePolicy":"%s"}}\n' "$FAKE_FAILURE_POLICY" ;;
  *"get validatingadmissionpolicybinding ingress-hostnames-binding -o json")
    printf '{"spec":{"policyName":"ingress-hostnames","validationActions":%s}}\n' "$FAKE_ACTIONS" ;;
  *"get namespaces -l team,environment -o json")
    echo '{"items":[{"metadata":{"name":"links-dev","labels":{"team":"links","environment":"dev"}}},
                    {"metadata":{"name":"links-prod","labels":{"team":"links","environment":"prod"}}}]}' ;;
  *"apply --dry-run=server"*)
    body="$(cat)"; ns="$(sed -n 's/^  namespace: //p' <<<"$body")"; host="$(sed -n 's/^    - host: //p' <<<"$body")"
    echo "dry-run ${ns} ${host}" >>"$CALLS"
    allowed="*.links.dev.linkly-project.co.uk"; [[ "$ns" == links-prod ]] && allowed="*.links.linkly-project.co.uk"
    # FAKE_GAP: a namespace the policy does not cover; FAKE_OTHER: rejected by something else
    if [[ "$ns" == "$FAKE_GAP" ]]; then echo "ingress.networking.k8s.io/external-dns-gate-check created (server dry run)"; exit 0; fi
    if [[ "$host" == $allowed && "$FAKE_REJECT_OWN" != yes ]]; then echo "ingress.networking.k8s.io/external-dns-gate-check created (server dry run)"; exit 0; fi
    if [[ "$FAKE_OTHER" == yes ]]; then echo 'admission webhook "something-else" denied the request' >&2; exit 1; fi
    echo "The ingresses \"external-dns-gate-check\" is invalid: ValidatingAdmissionPolicy 'ingress-hostnames' with binding 'ingress-hostnames-binding' denied request" >&2; exit 1 ;;
esac
EOF
cat >"${BIN}/helm" <<'EOF'
#!/usr/bin/env bash
echo "helm $*" >>"$CALLS"
EOF
chmod +x "${BIN}"/*

REPO="${TMP}/repo"
mkdir -p "${REPO}/scripts" "${REPO}/kubernetes/platform"
cp -R "${SRC}/kubernetes/platform/external-dns" "${REPO}/kubernetes/platform/"
cp "${SRC}/scripts/enable-external-dns.sh" "${REPO}/scripts/"
git -C "$REPO" init -q
git -C "$REPO" config core.autocrlf false
commit() { git -C "$REPO" add -A && git -C "$REPO" -c user.name=test -c user.email=test@example.invalid commit -qm "$1"; }
commit fixture
CONFIG="${REPO}/kubernetes/platform/external-dns/config.env"

run() { # [VAR=value...]
  CALLS="${TMP}/calls"; OUT="${TMP}/out"; : >"$CALLS"
  env PATH="${BIN}:${PATH}" CALLS="$CALLS" AWS_ACCOUNT_ID=111122223333 CLUSTER_NAME=linkly-eks AWS_REGION=eu-west-2 \
    CHART_DIR="$CHARTS" PYTHON="${PYTHON:-python3}" FAKE_ZONE_NAME=linkly-project.co.uk. FAKE_ZONE_PRIVATE=false FAKE_ASSOC=1 \
    FAKE_POLICY=present FAKE_FAILURE_POLICY=Fail FAKE_ACTIONS='["Deny"]' FAKE_GAP=none FAKE_OTHER=no FAKE_REJECT_OWN=no \
    "$@" bash "${REPO}/scripts/enable-external-dns.sh" >"$OUT" 2>&1
  RC=$?
}

echo "== disabled until configured (the committed state)"
run
expect "empty config: refused" refused "ExternalDNS stays disabled"
expect "empty config: no AWS, cluster or helm call" test ! -s "$CALLS"

printf 'PROJECT_DOMAIN=linkly-project.co.uk\nZONE_ID=Z0123456789ABCDEFGHIJ\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=\n' >"$CONFIG"; commit partial
run
expect "policy binding missing from config: refused" refused "ExternalDNS stays disabled"
printf 'PROJECT_DOMAIN=linkly-project.co.uk\nZONE_ID=Z0123456789ABCDEFGHIJ\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=ingress-hostnames-binding\n' >"$CONFIG"; commit configured

echo "== configured and enforced"
run
expect "exits 0" test "$RC" -eq 0
expect "zone checked by ID" logged "route53 get-hosted-zone --id Z0123456789ABCDEFGHIJ"
expect "association checked for external-dns/external-dns" logged "list-pod-identity-associations --cluster-name linkly-eks --region eu-west-2 --namespace external-dns --service-account external-dns"
expect "outside host dry-run in every squad namespace" bash -c "grep -q 'dry-run links-dev gate-check.outside-project.invalid' '$CALLS' && grep -q 'dry-run links-prod gate-check.outside-project.invalid' '$CALLS'"
expect "own host dry-run uses the naming scheme" bash -c "grep -q 'dry-run links-dev gate-check.links.dev.linkly-project.co.uk' '$CALLS' && grep -q 'dry-run links-prod gate-check.links.linkly-project.co.uk' '$CALLS'"
expect "only dry runs before the install (nothing stored)" bash -c "
  first=\$(grep -n 'apply --server-side' '$CALLS' | head -1 | cut -d: -f1)
  last=\$(grep -n 'apply --dry-run=server' '$CALLS' | tail -1 | cut -d: -f1)
  [[ -n \$first && \$last -lt \$first ]]"
expect "release limited to the zone and domain" logged "helm upgrade --install external-dns .*external-dns-1.24.0.tgz .*--set-string domainFilters\[0\]=linkly-project.co.uk --set-string extraArgs.zone-id-filter=Z0123456789ABCDEFGHIJ"
expect "namespace applied server-side" logged "apply --server-side --field-manager=enable-external-dns"
sed -i 's/$/\r/' "${REPO}/kubernetes/platform/external-dns/chart.lock" "$CONFIG"; commit crlf
run
expect "CRLF chart.lock and config (Windows checkout) still work" test "$RC" -eq 0
git -C "$REPO" reset -q --hard HEAD~1

echo "== refused before installing"
run FAKE_ACTIONS='["Warn","Audit"]'
expect "binding only warns: refused" refused "validationActions Deny"
expect "binding only warns: nothing installed" installed_nothing
run FAKE_FAILURE_POLICY=Ignore
expect "policy fails open: refused" refused "must fail closed"
expect "policy fails open: nothing installed" installed_nothing
run FAKE_POLICY=missing
expect "policy missing: refused" refused "ValidatingAdmissionPolicy ingress-hostnames not found"
run FAKE_GAP=links-prod
expect "namespace not covered: refused, names it" refused "links-prod: an Ingress for a host outside"
expect "namespace not covered: nothing installed" installed_nothing
run FAKE_OTHER=yes
expect "rejected by something else: refused" refused "but not by ingress-hostnames"
run FAKE_REJECT_OWN=yes
expect "own host rejected: refused" refused "for its own name"
run FAKE_ZONE_PRIVATE=true
expect "private zone: refused" refused "is not the public zone"
expect "private zone: no cluster access" not_logged "^kubectl"
run FAKE_ZONE_NAME=other-domain.co.uk.
expect "zone for another domain: refused" refused "is not the public zone"
run FAKE_ASSOC=0
expect "no Pod Identity association: refused" refused "enable_external_dns = true"
expect "no Pod Identity association: nothing installed" installed_nothing
cp -R "$CHARTS" "${TMP}/tampered"; printf 'x' >>"${TMP}/tampered/external-dns-1.24.0.tgz"
run CHART_DIR="${TMP}/tampered"
expect "tampered chart: refused before AWS" bash -c "grep -q 'does not match the SHA-256' '$OUT' && ! grep -q '^aws ' '$CALLS'"
printf 'PROJECT_DOMAIN=linkly-project.co.uk\nZONE_ID=hostedzone/*\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=ingress-hostnames-binding\n' >"$CONFIG"; commit wildcard
run
expect "wildcard zone ID: refused" refused "ZONE_ID must be a Route 53 hosted zone ID"
printf '# edit\n' >>"$CONFIG"
run
expect "uncommitted config: refused" refused "uncommitted changes"

echo
echo "${passed} passed, ${failed} failed"
[[ "$failed" -eq 0 ]]
