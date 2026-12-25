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
  "route53 get-hosted-zone --id Z0123456789ABCDEFGHIJ"*|"route53 get-hosted-zone --id Z0252879EK2ZQHSL3BBK"*)
    printf '{"HostedZone":{"Id":"/hostedzone/%s","Name":"%s","Config":{"PrivateZone":%s}}}\n' \
      "$4" "$FAKE_ZONE_NAME" "$FAKE_ZONE_PRIVATE" ;;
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
  *"get validatingadmissionpolicybinding ingress-hostnames-squads -o json")
    printf '{"spec":{"policyName":"%s","validationActions":%s}}\n' "$FAKE_BINDING_POLICY" "$FAKE_ACTIONS" ;;
  *"get namespaces -l team,environment -o json")
    [[ "$FAKE_NO_SQUADS" == yes ]] && { echo '{"items":[]}'; exit 0; }
    echo '{"items":[{"metadata":{"name":"links-dev","labels":{"team":"links","environment":"dev"}}},
                    {"metadata":{"name":"links-prod","labels":{"team":"links","environment":"prod"}}},
                    {"metadata":{"name":"payments-dev","labels":{"team":"payments","environment":"dev"}}},
                    {"metadata":{"name":"monitoring","labels":{"team":"platform","environment":"shared"}}}'
    [[ "$FAKE_ODD_NS" == yes ]] && echo ',{"metadata":{"name":"links-staging","labels":{"team":"links","environment":"staging"}}}'
    echo ']}' ;;
  *"apply --dry-run=server"*)
    body="$(cat)"; ns="$(jq -r .metadata.namespace <<<"$body")"
    echo "dry-run ${ns} $(jq -c '{h: ([.spec.rules[]?.host] + [.spec.tls[]?.hosts[]?]), a: ((.metadata.annotations // {}) | keys), c: .spec.ingressClassName}' <<<"$body")" >>"$CALLS"
    admitted() { echo "ingress.networking.k8s.io/external-dns-gate-check created (server dry run)"; exit 0; }
    # FAKE_GAP: a namespace the policy does not cover
    [[ "$ns" == "$FAKE_GAP" ]] && admitted
    # The policy: every host is one label under the namespace's own squad and
    # environment of FAKE_DOMAIN, no external-dns annotations. FAKE_WEAK gives it one hole.
    if [[ "$FAKE_REJECT_OWN" != yes ]] && jq -e --arg ns "$ns" --arg weak "$FAKE_WEAK" --arg domain "$FAKE_DOMAIN" '
      ($ns | split("-")) as [$team, $env] |
      (if $env == "dev" then "dev.\($domain)" else $domain end) as $sfx |
      ("\\.\($team)\\.\($sfx | gsub("\\."; "\\."))$") as $own |
      ([.spec.rules[]?.host] + (if $weak == "rules-only" then [] else [.spec.tls[]?.hosts[]?] end)) as $hosts |
      if $weak == "class-name-only" and .spec.ingressClassName == null then true else
        all($hosts[];
          if $weak == "domain-only" then endswith(".\($domain)")
          elif $weak == "suffix-only" then endswith("\($team).\($sfx)")
          elif $weak == "wildcard" then test("^[a-z0-9*-]+" + $own)
          else test("^[a-z0-9-]+" + $own) end) and
        ($weak == "no-annotations" or
         all((.metadata.annotations // {}) | keys[]; startswith("external-dns.alpha.kubernetes.io/") | not))
      end' <<<"$body" >/dev/null; then admitted; fi
    if [[ "$FAKE_OTHER" == yes ]]; then echo 'admission webhook "something-else" denied the request' >&2; exit 1; fi
    echo "The ingresses \"external-dns-gate-check\" is invalid: : ValidatingAdmissionPolicy 'ingress-hostnames' with binding '${FAKE_BINDING_NAME}' denied request: host not owned by this namespace" >&2; exit 1 ;;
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
    CHART_DIR="$CHARTS" PYTHON="${PYTHON:-python3}" FAKE_DOMAIN=linkly-project.co.uk FAKE_ZONE_NAME=linkly-project.co.uk. FAKE_ZONE_PRIVATE=false FAKE_ASSOC=1 \
    FAKE_POLICY=present FAKE_FAILURE_POLICY=Fail FAKE_ACTIONS='["Deny"]' FAKE_GAP=none FAKE_OTHER=no FAKE_REJECT_OWN=no \
    FAKE_WEAK=none FAKE_NO_SQUADS=no FAKE_ODD_NS=no FAKE_BINDING_POLICY=ingress-hostnames FAKE_BINDING_NAME=ingress-hostnames-squads \
    "$@" bash "${REPO}/scripts/enable-external-dns.sh" >"$OUT" 2>&1
  RC=$?
}

echo "== committed config (project-hub.click) through the gates"
expect "committed config names the merged policy and binding" grep -qx 'HOSTNAME_POLICY_BINDING=ingress-hostnames-squads' "$CONFIG"
expect "committed config names the project domain" grep -qx 'PROJECT_DOMAIN=project-hub.click' "$CONFIG"
expect "committed config targets the approved zone" grep -qx 'ZONE_ID=Z0252879EK2ZQHSL3BBK' "$CONFIG"
run FAKE_DOMAIN=project-hub.click FAKE_ZONE_NAME=project-hub.click.
expect "committed config, every gate met: exits 0" test "$RC" -eq 0
expect "committed config: zone checked by its ID" logged "route53 get-hosted-zone --id Z0252879EK2ZQHSL3BBK"
for ns in links-dev links-prod payments-dev; do
  expect "committed config, ${ns}: 12 dry runs" test "$(grep -c "^dry-run ${ns} " "$CALLS")" -eq 12
done
expect "committed config: own host under project-hub.click" logged 'dry-run links-dev {"h":\["gate-check.links.dev.project-hub.click"\],"a":\[\],"c":"traefik"}'
expect "committed config: release limited to project-hub.click and its zone" logged "helm upgrade --install external-dns .*--set-string domainFilters\[0\]=project-hub.click --set-string extraArgs.zone-id-filter=Z0252879EK2ZQHSL3BBK"
run FAKE_DOMAIN=project-hub.click FAKE_ZONE_NAME=project-hub.click. FAKE_ASSOC=0
expect "committed config, no Pod Identity association: refused" refused "enable_external_dns = true"
expect "committed config, no association: no cluster call, nothing installed" bash -c "! grep -q '^kubectl ' '$CALLS' && ! grep -q '^helm ' '$CALLS'"
run FAKE_DOMAIN=project-hub.click FAKE_ZONE_NAME=project-hub.click. FAKE_ZONE_PRIVATE=true
expect "committed config, zone is private: refused" refused "is not the public zone for project-hub.click"
expect "committed config, zone is private: nothing installed" installed_nothing
run FAKE_DOMAIN=project-hub.click FAKE_ZONE_NAME=linkly-project.co.uk.
expect "committed config, zone for another domain: refused" refused "is not the public zone for project-hub.click"
expect "committed config, zone for another domain: nothing installed" installed_nothing
run FAKE_DOMAIN=project-hub.click FAKE_ZONE_NAME=project-hub.click. FAKE_REJECT_OWN=yes
expect "committed config, policy rejects own hosts: refused" refused "was rejected: "
expect "committed config, policy rejects own hosts: nothing installed" installed_nothing

echo "== disabled while the domain and zone are empty"
printf 'PROJECT_DOMAIN=\nZONE_ID=\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=ingress-hostnames-squads\n' >"$CONFIG"; commit empty
run
expect "domain and zone empty: refused" refused "ExternalDNS stays disabled"
expect "domain and zone empty: no AWS, cluster or helm call" test ! -s "$CALLS"
printf 'PROJECT_DOMAIN=\nZONE_ID=Z0252879EK2ZQHSL3BBK\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=ingress-hostnames-squads\n' >"$CONFIG"; commit no-domain
run
expect "domain empty, zone set: refused" refused "ExternalDNS stays disabled"
expect "domain empty, zone set: no AWS, cluster or helm call" test ! -s "$CALLS"

printf 'PROJECT_DOMAIN=linkly-project.co.uk\nZONE_ID=Z0123456789ABCDEFGHIJ\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=\n' >"$CONFIG"; commit partial
run
expect "policy binding missing from config: refused" refused "ExternalDNS stays disabled"
printf 'PROJECT_DOMAIN=linkly-project.co.uk\nZONE_ID=Z0123456789ABCDEFGHIJ\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=ingress-hostnames-squads\n' >"$CONFIG"; commit configured

echo "== configured and enforced"
run
expect "exits 0" test "$RC" -eq 0
expect "zone checked by ID" logged "route53 get-hosted-zone --id Z0123456789ABCDEFGHIJ"
expect "association checked for external-dns/external-dns" logged "list-pod-identity-associations --cluster-name linkly-eks --region eu-west-2 --namespace external-dns --service-account external-dns"
for ns in links-dev links-prod payments-dev; do
  expect "${ns}: 12 dry runs (10 bypass attempts, 2 own hosts)" test "$(grep -c "^dry-run ${ns} " "$CALLS")" -eq 12
  expect "${ns}: outside host tried" logged "dry-run ${ns} {\"h\":\[\"gate-check.outside-project.invalid\"\]"
done
expect "platform shared namespace (monitoring) not treated as a squad" not_logged "^dry-run monitoring "
expect "own host uses the naming scheme (dev)" logged 'dry-run links-dev {"h":\["gate-check.links.dev.linkly-project.co.uk"\],"a":\[\],"c":"traefik"}'
expect "own host uses the naming scheme (prod)" logged 'dry-run links-prod {"h":\["gate-check.links.linkly-project.co.uk"\],"a":\[\],"c":"traefik"}'
expect "another squad is a real squad when one exists" logged 'dry-run links-dev {"h":\["gate-check.payments.dev.linkly-project.co.uk"\]'
expect "other environment tried from prod" logged 'dry-run links-prod {"h":\["gate-check.links.dev.linkly-project.co.uk"\]'
expect "wildcards tried" logged 'dry-run links-dev {"h":\["\*.links.dev.linkly-project.co.uk"\]'
expect "target annotation tried" logged '"a":\["external-dns.alpha.kubernetes.io/target"\]'
expect "legacy class annotation tried" logged '"a":\["kubernetes.io/ingress.class"\],"c":null'
expect "own host with TLS admitted" logged 'dry-run links-dev {"h":\["gate-check.links.dev.linkly-project.co.uk","gate-check.links.dev.linkly-project.co.uk"\]'
expect "only dry runs before the install (nothing stored)" bash -c "
  first=\$(grep -n 'apply --server-side' '$CALLS' | head -1 | cut -d: -f1)
  last=\$(grep -n 'apply --dry-run=server' '$CALLS' | tail -1 | cut -d: -f1)
  [[ -n \$first && \$last -lt \$first ]]"
expect "release limited to the zone and domain" logged "helm upgrade --install external-dns .*external-dns-1.24.0.tgz .*--set-string domainFilters\[0\]=linkly-project.co.uk --set-string extraArgs.zone-id-filter=Z0123456789ABCDEFGHIJ"
expect "namespace applied server-side" logged "apply --server-side --field-manager=enable-external-dns"
"${PYTHON:-python3}" -c 'import pathlib,sys; [(lambda p: p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n")))(pathlib.Path(f)) for f in sys.argv[1:]]' "${REPO}/kubernetes/platform/external-dns/chart.lock" "$CONFIG"; commit crlf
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
run FAKE_ODD_NS=yes
expect "squad namespace with an unexpected environment: refused" refused "namespace links-staging has unexpected environment staging"
expect "squad namespace with an unexpected environment: nothing installed" installed_nothing
run FAKE_POLICY=missing
expect "policy missing: refused" refused "ValidatingAdmissionPolicy ingress-hostnames not found"
run FAKE_GAP=links-prod
expect "namespace not covered: refused, names it" refused "links-prod: a host outside linkly-project.co.uk was admitted"
expect "namespace not covered: nothing installed" installed_nothing
run FAKE_OTHER=yes
expect "rejected by something else: refused" refused "but not by ingress-hostnames"
run FAKE_REJECT_OWN=yes
expect "own host rejected: refused" refused "for its own name"
run FAKE_NO_SQUADS=yes
expect "no squad namespaces: refused" refused "no squad namespaces"
expect "no squad namespaces: nothing installed" installed_nothing
run FAKE_BINDING_POLICY=something-else
expect "binding for another policy: refused" refused "must bind ingress-hostnames"
run FAKE_BINDING_NAME=another-binding
expect "denied through another binding: refused" refused "but not by ingress-hostnames through ingress-hostnames-squads"

echo "== a policy with one hole is refused"
for case in "domain-only|another squad's host" "suffix-only|a lookalike squad host" "wildcard|a wildcard host inside its squad" \
            "no-annotations|an external-dns hostname annotation" "rules-only|a TLS host it does not own" \
            "class-name-only|another squad.s host selected by the legacy class annotation"; do
  weak="${case%%|*}"; what="${case#*|}"
  run FAKE_WEAK="$weak"
  expect "${weak}: refused (${what})" refused "links-dev: ${what}.* was admitted"
  expect "${weak}: nothing installed" installed_nothing
done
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
printf 'PROJECT_DOMAIN=linkly-project.co.uk\nZONE_ID=hostedzone/*\nHOSTNAME_POLICY=ingress-hostnames\nHOSTNAME_POLICY_BINDING=ingress-hostnames-squads\n' >"$CONFIG"; commit wildcard
run
expect "wildcard zone ID: refused" refused "ZONE_ID must be a Route 53 hosted zone ID"
printf '# edit\n' >>"$CONFIG"
run
expect "uncommitted config: refused" refused "uncommitted changes"

echo
echo "${passed} passed, ${failed} failed"
[[ "$failed" -eq 0 ]]
