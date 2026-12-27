#!/usr/bin/env bash
# Mocked end-to-end tests of scripts/bootstrap-argocd.sh. Nothing real is contacted:
# gh, aws, helm and cluster kubectl calls are fakes; only kubectl --local and
# client-side dry runs reach the real kubectl, which works offline.
# Run through tests/argocd/run.sh, or directly:
#   bash test_bootstrap.sh REPO_ROOT GITOPS_TREE ARGO_CD_CHART_TGZ
# GITOPS_TREE is golden-path-gitops at the pinned commit. PYTHON (default
# python3) must have PyYAML.
# Assertions are strings run by ok() with eval, so ShellCheck cannot see the
# variables they use (SC2034). The fixed, test-generated file names make
# ls | grep and cp -r safe here (SC2010, SC2336).
# shellcheck disable=SC2034,SC2010,SC2336
set -uo pipefail

[[ $# == 4 ]] || {
  echo "usage: $0 REPO_ROOT GITOPS_TREE ARGO_CD_CHART_TGZ MONITORING_VALUES" >&2
  exit 2
}

T="$(cd "$(dirname "$0")" && pwd)"
WT="$1"; GITOPS="$2"; NSDIR="$GITOPS/platform/namespaces"
export PYTHON="${PYTHON:-python3}"
export REAL_KUBECTL; REAL_KUBECTL="$(command -v kubectl)"

CHART_ORIG="$3"; export CHART_TGZ="$CHART_ORIG"

MON_VALUES="$4"

MON_REV="$("$PYTHON" "$WT/scripts/argocd_admin_policy.py" read-pin \
  "$WT/kubernetes/argocd/monitoring/gitops-revision")"

MON_HEAD=4444444444444444444444444444444444444444

EXPECTED_SECRETS="gitops-repo ZGV2 gitops-repo-monitoring bW9uaXRvcmluZw== gitops-repo-prod cHJvZA== "

export REV=1111111111111111111111111111111111111111
R=repos/golden-path-teambravo/golden-path-gitops
H2=2222222222222222222222222222222222222222 BR=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb H3=3333333333333333333333333333333333333333
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
ssh-keygen -q -t ed25519 -N "" -C test-only -f "$W/testkey"
KEYLINE="$(sed -n 2p "$W/testkey")"
pass=0; failn=0

new_case() { # name
  C="$W/$1"; mkdir -p "$C/repo/scripts" "$C/repo/kubernetes" "$C/applied" "$C/fix/tree/platform" "$C/fix/tree/argocd"
  cp "$WT/scripts/bootstrap-argocd.sh" \
    "$WT/scripts/argocd_admin_policy.py" \
    "$WT/scripts/slack_webhook_secret.py" \
    "$C/repo/scripts/"
  cp -r "$WT/kubernetes/argocd" "$C/repo/kubernetes/"
  mkdir -p "$C/repo/kubernetes/platform/traefik"
  cp "$WT/kubernetes/platform/traefik/tls-secret-access.yaml" "$C/repo/kubernetes/platform/traefik/"
  printf '# test pin\n%s\n' "$REV" >"$C/repo/kubernetes/argocd/gitops-revision"
  cp -r "$NSDIR" "$C/fix/tree/platform/namespaces"
  cp -r "$GITOPS/argocd/applicationsets" "$C/fix/tree/argocd/applicationsets"

  mkdir -p "$C/fix/tree/platform/monitoring"

  cp "$MON_VALUES" "$C/fix/tree/platform/monitoring/values.yaml"
}

build() {
  [[ -f "$C/fix/routes" ]] ||
    "$PYTHON" "$T/make_fixtures.py" \
      "$C/fix" \
      "$REV" \
      "$C/repo/kubernetes/argocd/gitops-admin-manifests" \
      "$MON_REV" \
      "$C/repo/kubernetes/argocd/monitoring/gitops-manifests"
}

commit_repo() {
  [[ -d "$C/repo/.git" ]] && return
  git -C "$C/repo" init -q && git -C "$C/repo" -c core.autocrlf=false add -A &&
    git -C "$C/repo" -c user.name=test -c user.email=test@example.invalid -c commit.gpgsign=false commit -qm test
}
run_case() {
  build; commit_repo
  : >"$C/log"
  env PATH="$T/fakes:$PATH" LOG="$C/log" FIX="$C/fix" APPLIED="$C/applied" PYTHON="$PYTHON" \
    AWS_ACCOUNT_ID=111122223333 CLUSTER_NAME=linkly-eks AWS_REGION=eu-west-2 \
    SLACK_WEBHOOK_READER_PROFILE=linkly-slack-webhook-reader \
    GITOPS_SSH_KEY_FILE="$W/testkey" \
    bash ${TRACE:+-x} "$C/repo/scripts/bootstrap-argocd.sh" >"$C/out" 2>&1
  echo $? >"$C/rc"
}
ok() { if eval "$2"; then pass=$((pass+1)); echo "PASS  $1"; else failn=$((failn+1)); echo "FAIL  $1"; sed 's/^/      | /' "$C/out" | tail -8; fi; }
rc() { cat "$C/rc"; }
no_cluster() { ! grep -qE '^(aws|helm upgrade|kubectl)' "$C/log"; }
no_key_printed() { ! grep -qF -- "$KEYLINE" "$C/out" && ! grep -q 'PRIVATE KEY' "$C/out"; }
# Nowhere but the fake cluster's own copy of the applied Secrets: not in the
# output, the command log or any command's arguments.
key_only_in_cluster() { no_key_printed && ! grep -qF -- "$KEYLINE" "$C/log" &&
  ! grep -qF -- "$KEYLINE" "$C"/applied/*.args 2>/dev/null && ! grep -q 'PRIVATE KEY' "$C/log"; }
# Applied stdin files in apply order (by number, not by path).
stdin_n() { (cd "$C/applied" && ls -- *.stdin | sort -n | sed -n "${1}p" | sed "s|^|$C/applied/|"); }
# Secrets as the fake cluster holds them, keyed by name: "name project-b64".
secret_projects() { for f in "$C"/applied/*.stdin; do grep -q '^kind: Secret' "$f" &&
  echo "$(sed -n 's/^  name: //p' "$f" | head -1) $(sed -n 's/^  project: //p' "$f")"; done | LC_ALL=C sort -u | tr '\n' ' '; }
fx() { "$PYTHON" - "$C/fix/$1" "$2" <<'PY'
import json, sys
path, expr = sys.argv[1:3]
d = json.load(open(path)); exec(expr); json.dump(d, open(path, "w"))
PY
}

# 1. happy path
new_case happy; run_case
ok "happy path exits 0" '[[ $(rc) == 0 ]]'
ok "pinned commit, PR and approver reported" 'grep -q "pull request #3 by author-alice, approved by reviewer-carol" "$C/out"'
ok "lock matched (9 manifests)" 'grep -q "9 admin manifest(s) match the approved list" "$C/out"'

ok "origin of every manifest reported (7 from #2, 2 from #3)" '[[ $(grep -c "platform/namespaces/.*: pull request #2" "$C/out") == 7 && $(grep -c "argocd/applicationsets/dev-services.yaml: pull request #3" "$C/out") == 1 && $(grep -c "argocd/applicationsets/prod-services.yaml: pull request #3" "$C/out") == 1 ]]'

ok "monitoring commit and independent approval reported" '
  grep -q "pull request #14 by author-monitoring, approved by reviewer-monitoring" "$C/out"'

ok "monitoring values origin reported" '
  grep -q "platform/monitoring/values.yaml: pull request #14" "$C/out"'

ok "README.md in an admin folder is skipped, not applied" '! grep -q "README.md: pull request" "$C/out"'

ok "every pinned-content read uses an approved revision" '
  ! grep "^gh.*contents" "$C/log" |
    grep -v -e "ref=$REV" -e "ref=$H2" -e "ref=$H3" \
      -e "ref=$MON_REV" -e "ref=$MON_HEAD" |
    grep -q .'

ok "GitHub and chart checks happen before AWS" 'awk "/^aws/{if(!a)a=NR} /^gh/{g=NR} /^helm pull/{h=NR} END{exit !(g<a && h<a)}" "$C/log"'
ok "helm installs the verified local chart file" 'grep -q "^helm upgrade --install argocd .*argo-cd-10.20.9.tgz" "$C/log"'

order="$(for f in $(ls "$C/applied" | grep -v '\.args$' | sort -n); do
  case "$f" in
    *monitoring-namespace.json) echo mon-ns;;
    *monitoring-application.json) echo mon-app;;
    *tls-secret-access.yaml) echo tls;;
    *namespaces.json) echo ns;;
    *projects.json) echo proj;;
    *applicationsets.json) echo sets;;
    *.stdin)
      if grep -q '"name": "slack-webhooks"' "$C/applied/$f"; then
        echo slack-secret
      elif grep -q '^kind: Secret' "$C/applied/$f"; then
        echo secret
      else
        echo cm
      fi
      ;;
  esac
done | tr '\n' ' ')"

ok "resources applied in the expected order ($order)" '
  [[ "$order" == "ns tls mon-ns slack-secret proj secret secret secret sets mon-app cm " ]]'

ok "Traefik TLS Secret access applied as committed, right after the squad namespaces" '
  t=$(ls "$C"/applied/*.tls-secret-access.yaml) && cmp -s "$t" "$WT/kubernetes/platform/traefik/tls-secret-access.yaml" &&
  ! grep -q -- --force-conflicts "${t%.tls-secret-access.yaml}.args"'
ok "helm install before the first apply" 'awk "/^helm upgrade/{h=NR} /apply/{if(!a)a=NR} END{exit !(h && h<a)}" "$C/log"'
forced() { local f; f="$(basename "$(ls "$C"/applied/*."$1" | head -1)")"; grep -q -- --force-conflicts "$C/applied/${f%%.*}.args"; }
ok "projects forced, namespaces and applicationsets not" 'forced projects.json && ! forced namespaces.json && ! forced applicationsets.json'
ok "all applies use server-side apply as bootstrap-argocd" '[[ $(grep -l -- "--server-side --field-manager=bootstrap-argocd" "$C"/applied/*.args | wc -l) == 11 ]]'
sec="$(stdin_n 2)"
sec2="$(stdin_n 3)"
sec3="$(stdin_n 4)"

ok "repo Secret is scoped to project dev and labelled" 'grep -q "^  name: gitops-repo$" "$sec" && grep -q "project: ZGV2" "$sec" && grep -q "argocd.argoproj.io/secret-type: repository" "$sec" && grep -q "managed-by: bootstrap-argocd" "$sec"'
ok "prod repo Secret is scoped to project prod and labelled" 'grep -q "^  name: gitops-repo-prod$" "$sec2" && grep -q "project: cHJvZA==" "$sec2" && grep -q "argocd.argoproj.io/secret-type: repository" "$sec2" && grep -q "managed-by: bootstrap-argocd" "$sec2"'

ok "monitoring repository Secret is scoped and labelled" '
  grep -q "^  name: gitops-repo-monitoring$" "$sec3" &&
  grep -q "project: bW9uaXRvcmluZw==" "$sec3" &&
  grep -q "argocd.argoproj.io/secret-type: repository" "$sec3" &&
  grep -q "managed-by: bootstrap-argocd" "$sec3"'

ok "all three repository Secrets have the expected project scopes" '
  [[ "$(secret_projects)" == "$EXPECTED_SECRETS" ]]'

ok "monitoring repository Secret uses the same URL and deploy key" '
  [[ $(sed -n "s/^  url: //p" "$sec") == $(sed -n "s/^  url: //p" "$sec3") ]] &&
  [[ $(sed -n "s/^  sshPrivateKey: //p" "$sec") == $(sed -n "s/^  sshPrivateKey: //p" "$sec3") ]]'

ok "both Secrets for the GitOps repository, same key file" 'u=$(sed -n "s/^  url: //p" "$sec"); [[ -n $u && $u == $(sed -n "s/^  url: //p" "$sec2") ]] && [[ $(sed -n "s/^  sshPrivateKey: //p" "$sec") == $(sed -n "s/^  sshPrivateKey: //p" "$sec2") ]]'
ok "no last-applied annotation holding the key" '! grep -q last-applied-configuration "$sec" "$sec2" "$sec3"'
ok "four AppProjects approved" 'grep -q "projects: 4 object(s) approved" "$C/out" && grep -q " prod$" <("$PYTHON" -c "import json,sys;[print(o[\"kind\"],o[\"metadata\"][\"name\"]) for o in json.load(open(sys.argv[1]))[\"items\"]]" "$(ls "$C"/applied/*projects.json)")'
ok "credentials checked before Helm, and again before the ApplicationSets" 'awk "/get secrets/{g[++n]=NR} /^helm upgrade/{h=NR} / apply .*applicationsets.json/{s=NR} / apply .*-f -/{if(++k==4)p=NR} END{exit !(n==2 && g[1]<h && p<g[2] && g[2]<s)}" "$C/log"'

ok "credential check output (0 managed before, 3 after)" '
  grep -q "repository Secrets: 0 managed, 0 other" "$C/out" &&
  grep -q "repository Secrets: 3 managed, 0 other" "$C/out"'

ok "private key never printed" 'no_key_printed'
ok "private key not in any command argument or the command log" 'key_only_in_cluster'
ok "applied ApplicationSet carries revision annotation, no marker" '"$PYTHON" -c "import json,sys;o=json.load(open(sys.argv[1]))[\"items\"][0][\"metadata\"];a=o[\"annotations\"];sys.exit(not(a[\"platform.linkly.internal/gitops-revision\"]==sys.argv[2] and \"platform.linkly.internal/policy-check\" not in a))" "$(ls "$C"/applied/*applicationsets.json)" "$REV"'
# TEAMBRAVO-81: both ApplicationSets, each with its environment's sync policy.
sets_check() { "$PYTHON" - "$(ls "$C"/applied/*applicationsets.json)" "$1" <<'PY'
import json, sys
items = {o["metadata"]["name"]: o for o in json.load(open(sys.argv[1]))["items"]}
sp = lambda n: items[n]["spec"]["template"]["spec"]["syncPolicy"]
opts = ["CreateNamespace=false", "FailOnSharedResource=true"]
checks = {
    "names": sorted(items) == ["dev-services", "prod-services"],
    "sync": sp("dev-services").get("automated") == {"enabled": True, "selfHeal": True, "prune": False}
            and sp("prod-services").get("automated") == {"enabled": True, "selfHeal": False, "prune": False}
            and sp("dev-services")["syncOptions"] == opts and sp("prod-services")["syncOptions"] == opts,
    "projects": [items[n]["spec"]["template"]["spec"]["project"] for n in ("dev-services", "prod-services")] == ["dev", "prod"],
}
sys.exit(not checks[sys.argv[2]])
PY
}
ok "both ApplicationSets applied: dev-services and prod-services" 'sets_check names'
ok "dev syncs automatically with self-heal, prod automatically without self-heal (TEAMBRAVO-119), both FailOnSharedResource" 'sets_check sync'
ok "fixed projects: dev-services uses dev, prod-services uses prod" 'sets_check projects'
ok "Argo CD installed with the values file that turns on stricter Git file matching" 'grep -q "^helm upgrade --install argocd .* --values .*kubernetes/argocd/values.yaml" "$C/log" && grep -q "^    applicationsetcontroller.enable.new.git.file.globbing: true$" "$C/repo/kubernetes/argocd/values.yaml"'
ok "record ConfigMap holds revision, PR, chart and golden-path commit" 'cm=$(stdin_n \$); grep -q "gitopsRevision: \"\\?$REV" "$cm" && grep -q "gitopsPullRequest: \"3\"" "$cm" && grep -q "chartVersion: 10.20.9" "$cm" && grep -q "goldenPathCommit: " "$cm"'
ok "no delete calls" '! grep -q " delete " "$C/log"'
ok "no stale warning on a fresh cluster" '! grep -q "warning:" "$C/out"'

# 1b. Repeated run on the same cluster (TEAMBRAVO-82): same objects, same three Secrets.
new_case rerun; run_case; cp "$C/out" "$C/out1"; first=$(rc)

cp "$C/fix/grafana-admin.yaml" "$C/grafana-admin-before.yaml"

n1=$(ls "$C/applied" | wc -l)
run_case

ok "repeated run: both runs exit 0" '[[ $first == 0 && $(rc) == 0 ]]'
ok "repeated run: second run finds the three bootstrap Secrets and accepts them" 'grep -q "repository Secrets: 3 managed, 0 other" "$C/out" && [[ $(grep -c "repository Secrets: 3 managed" "$C/out") == 2 ]]'
ok "repeated run: same number of applies, each byte-identical to the first run" '
  [[ $(ls "$C/applied" | wc -l) == $((n1 * 2)) ]] &&
  for f in $(ls "$C/applied" | sort -n | head -"$n1"); do
    i=${f%%.*}; ext=${f#*.}; [[ $ext == args ]] && continue
    cmp -s "$C/applied/$f" "$C/applied/$((i + n1)).$ext" || exit 1
  done'
ok "repeated run: still exactly three project-scoped repository Secrets" '[[ "$(secret_projects)" == "$EXPECTED_SECRETS" ]]'
ok "repeated run: nothing deleted, no stale warning, key not printed" '! grep -q " delete " "$C/log" && ! grep -q "warning:" "$C/out" "$C/out1" && key_only_in_cluster'

ok "Grafana administrator Secret created" '
  [[ -s "$C/fix/grafana-admin.yaml" ]]'

ok "Grafana administrator Secret has both required keys" '
  "$PYTHON" -c "import yaml,sys; d=yaml.safe_load(open(sys.argv[1]))[\"data\"]; sys.exit(not(d.get(\"admin-user\") and d.get(\"admin-password\")))" \
    "$C/fix/grafana-admin.yaml"'

ok "monitoring Application approved" '
  grep -q "monitoring-application: 1 object(s) approved" "$C/out"'

ok "monitoring namespace approved" '
  grep -q "monitoring-namespace: 1 object(s) approved" "$C/out"'

ok "audit record contains monitoring revision and PR" '
  cm=$(stdin_n \$)
  grep -q "monitoringGitopsRevision: $MON_REV" "$cm" &&
  grep -q "monitoringGitopsPullRequest: \"14\"" "$cm" &&
  grep -q "monitoringValuesBlob:" "$cm"'

ok "repeated run retains the Grafana password" '
  cmp -s "$C/grafana-admin-before.yaml" "$C/fix/grafana-admin.yaml"'

ok "Grafana Secret is not recreated during bootstrap rerun" '
  ! grep -q "create secret generic grafana-admin" "$C/log" &&
  grep -q "Existing Grafana administrator Secret retained" "$C/out"'

# 1b'. Shell tracing (bash -x) shows commands, never the key.
new_case traced; TRACE=1 run_case
ok "traced run (bash -x): exits 0 and the trace is present" '[[ $(rc) == 0 ]] && grep -q "^+ " "$C/out"'
# The trace shows the bootstrap's own header check (its pattern and the key
# file's path); nothing else may mention the key, and no line of its body may
# appear anywhere.
traced_key_safe() { local l; while read -r l; do
    ! grep -qF -- "$l" "$C/out" "$C/log" "$C"/applied/*.args || return 1
  done < <(sed '1d;$d' "$W/testkey")
  [[ -z "$(grep 'PRIVATE KEY' "$C/out" "$C/log" | grep -vxF -- "$C/out:+ grep -q -- '-----BEGIN OPENSSH PRIVATE KEY-----' $W/testkey")" ]]; }
ok "traced run (bash -x): no key line in the trace, the log or any argument" 'traced_key_safe'

# 1b''. Partial failure: the dev Secret is applied, the prod Secret fails. The
# run stops before the ApplicationSets; a plain rerun completes it.
new_case partial; export FAKE_FAIL_SECRET=gitops-repo-prod; run_case; unset FAKE_FAIL_SECRET
ok "partial failure: stops with the prod Secret error" '[[ $(rc) != 0 ]] && grep -q "could not apply Secret argocd/gitops-repo-prod" "$C/out"'
ok "partial failure: dev Secret applied, prod absent, no ApplicationSets or record" '[[ "$(secret_projects)" == "gitops-repo ZGV2 " ]] && [[ -z "$(ls "$C"/applied/*applicationsets.json 2>/dev/null)" ]] && ! grep -q "kind: ConfigMap" "$C"/applied/*.stdin'
ok "partial failure: nothing deleted, key not printed" '! grep -q " delete " "$C/log" && key_only_in_cluster'
run_case
ok "partial failure: rerun accepts the leftover dev Secret and completes" '[[ $(rc) == 0 ]] && grep -q "repository Secrets: 1 managed, 0 other" "$C/out" && grep -q "repository Secrets: 3 managed, 0 other" "$C/out"'
ok "partial failure: after the rerun, exactly three scoped Secrets and the ApplicationSets" '[[ "$(secret_projects)" == "$EXPECTED_SECRETS" ]] && [[ -n "$(ls "$C"/applied/*applicationsets.json)" ]] && ! grep -q " delete " "$C/log"'

# 1c. Upgrade from TEAMBRAVO-41: only the dev Secret exists. The prod one is added.
new_case upgrade
"$PYTHON" - "$W/existing-dev.json" <<'PY'
import base64, json, sys
b = lambda v: base64.b64encode(v.encode()).decode()
s = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "gitops-repo", "namespace": "argocd",
     "labels": {"argocd.argoproj.io/secret-type": "repository", "platform.linkly.internal/managed-by": "bootstrap-argocd"}},
     "data": {"type": b("git"), "url": b("git@github.com:golden-path-teambravo/golden-path-gitops.git"), "project": b("dev"), "sshPrivateKey": b("TEST-ONLY")}}
json.dump({"kind": "List", "items": [s]}, open(sys.argv[1], "w"))
PY
export FAKE_EXTRA_SECRETS="$W/existing-dev.json"; run_case; unset FAKE_EXTRA_SECRETS
ok "upgrade from the dev-only Secret: accepted, prod Secret added, dev Secret re-applied" '[[ $(rc) == 0 ]] && grep -q "repository Secrets: 1 managed, 0 other" "$C/out" && [[ "$(secret_projects)" == "$EXPECTED_SECRETS" ]]'

# 2. A second candidate PR is tried when the first does not qualify.
new_case second_candidate; build
fx pulls-br.json 'd.insert(0, {"number": 9, "merged_at": "2026-12-01T00:00:00Z", "base": {"ref": "main"}, "merge_commit_sha": "9"*40, "user": {"login": "reviewer-dan"}, "head": {"sha": "8"*40}})'
printf '%s\tpr9-commits.json\n' "$R/pulls/9/commits" >>"$C/fix/routes"; echo "[{\"sha\": \"$BR\"}]" >"$C/fix/pr9-commits.json"
printf '%s\tpr9-reviews.json\n' "$R/pulls/9/reviews" >>"$C/fix/routes"; echo '[]' >"$C/fix/pr9-reviews.json"
run_case
ok "unapproved first candidate skipped, approved PR #2 accepted" '[[ $(rc) == 0 ]] && [[ $(grep -c ": pull request #2" "$C/out") == 7 ]]'

# 3. Restoring an earlier approved revision: applied, nothing deleted, newer objects reported.
new_case rollback; build
fx compare.json 'd["status"] = "ahead"'
export FAKE_LIVE_SETS="ApplicationSet/dev-services 4444444444444444444444444444444444444444
ApplicationSet/added-later 4444444444444444444444444444444444444444
" FAKE_LIVE_NS="Namespace/links-dev 4444444444444444444444444444444444444444
"
run_case; unset FAKE_LIVE_SETS FAKE_LIVE_NS
ok "rollback to an earlier pin succeeds" '[[ $(rc) == 0 ]] && [[ -n "$(ls "$C"/applied/*applicationsets.json)" ]]'
ok "rollback deletes nothing" '! grep -q " delete " "$C/log"'
ok "rollback reports the ApplicationSet that only the newer pin had" 'grep -q "    ApplicationSet/added-later" "$C/out"'
ok "re-applied objects are not reported as stale" 'cnt=$(grep -c "ApplicationSet/dev-services\|Namespace/links-dev" "$C/out"); [[ $cnt == 2 ]]'

# Failures that must stop before AWS, Helm or the cluster.
fail_case() { # name expected-message setup...
  local name="$1" msg="$2"; shift 2
  new_case "${name// /_}"; "$@"; run_case
  ok "$name: refused before AWS/cluster" '[[ $(rc) != 0 ]] && no_cluster && [[ -z "$(ls "$C/applied")" ]]'
  ok "$name: message" 'grep -qF -- "$msg" "$C/out"'
}
pin() { printf '%s\n' "$@" >"$C/repo/kubernetes/argocd/gitops-revision"; }
committed_pin() { cp "$T/fixtures/placeholder-gitops-revision" "$C/repo/kubernetes/argocd/gitops-revision"; }
committed_lock() { build; cp "$T/fixtures/placeholder-gitops-admin-manifests" "$C/repo/kubernetes/argocd/gitops-admin-manifests"; }
lock_edit() { build; "$PYTHON" - "$C/repo/kubernetes/argocd/gitops-admin-manifests" "$1" <<'PY'
import sys
p, mode = sys.argv[1:3]
lines = open(p).read().splitlines()
body = [l for l in lines if l and not l.startswith("#")]
if mode == "drop": body = body[1:]
if mode == "hash": body[0] = "f" * 40 + body[0][40:]
if mode == "extra": body.append("a" * 40 + " argocd/applicationsets/extra.yaml")
if mode == "dup": body.append(body[0])
if mode == "bad": body[0] = body[0].replace(" ", "  ")
if mode == "outside": body.append("a" * 40 + " argocd/other.yaml")
open(p, "w", newline="\n").write("\n".join(body) + "\n")
PY
}
offmain() { build; fx compare.json 'd["status"] = "diverged"'; }
behind() { build; fx compare.json 'd["status"] = "behind"'; }
nopr() { build; fx pulls-rev.json 'd.clear()'; }
openpr() { build; fx pulls-rev.json 'd[0]["merged_at"] = None'; }
otherbase() { build; fx pulls-rev.json 'd[0]["base"]["ref"] = "dev"'; }
selfapp() { build; fx reviews.json 'd[0]["user"]["login"] = "author-alice"'; }
staleapp() { build; fx reviews.json 'd[0]["commit_id"] = "4"*40'; }
changesreq() { build; fx reviews.json 'd.append({"user": {"login": "reviewer-dan"}, "state": "CHANGES_REQUESTED", "commit_id": d[0]["commit_id"]})'; }
dismissed() { build; fx reviews.json 'd.append({"user": {"login": "reviewer-carol"}, "state": "DISMISSED", "commit_id": d[0]["commit_id"]})'; }
tamper() { build; echo "# changed after review" >>"$C/fix/raw-argocd-applicationsets-dev-services.yaml"; }
subdir() { mkdir "$C/fix/tree/argocd/applicationsets/nested"; }
badname() { cp "$C/fix/tree/argocd/applicationsets/dev-services.yaml" "$C/fix/tree/argocd/applicationsets/Extra.yml"; }
pathtrick() { build; fx listing-argocd-applicationsets.json '[e.update(path="argocd/other/"+e["name"]) for e in d]'; }
emptydir() { rm "$C/fix/tree/argocd/applicationsets/"*.yaml; }
# The added file is approved in the lock, but its last change came from nowhere.
unlocked_extra() { cp "$C/fix/tree/argocd/applicationsets/dev-services.yaml" "$C/fix/tree/argocd/applicationsets/copy.yaml"; build; sed -i '/applicationsets\/copy.yaml/d' "$C/repo/kubernetes/argocd/gitops-admin-manifests"; }
directpush() { build; fx pulls-br.json 'd.clear()'; }
pr2_selfapproved() { build; fx pr2-reviews.json 'd[0]["user"]["login"] = "author-bob"'; }
pr2_changes() { build; fx pr2-reviews.json 'd.append({"user": {"login": "reviewer-carol"}, "state": "CHANGES_REQUESTED", "commit_id": d[0]["commit_id"]})'; }
pr2_stale() { build; fx pr2-reviews.json 'd[0]["commit_id"] = "5"*40'; }
notinpr() { build; fx pr2-commits.json 'd[:] = [x for x in d if x["sha"] != "'"$BR"'"]'; }
evilmerge() { build; fx athead-platform-namespaces-links.yaml.json 'd["sha"] = "e"*40'; }
nolast() { build; fx last-platform-namespaces-links.yaml.json 'd.clear()'; }
pr_other_branch() { build; fx pulls-br.json 'd[0]["base"]["ref"] = "release"'; }
pr_unmerged() { build; fx pulls-br.json 'd[0]["merged_at"] = None'; }
prune() { sed -i 's/prune: false/prune: true/' "$C/fix/tree/argocd/applicationsets/dev-services.yaml"; }
AS="fix/tree/argocd/applicationsets"
pre81() { sed -i '/- FailOnSharedResource=true/d' "$C/$AS/dev-services.yaml"; }
permissive() { sed -i -e '/- path: "services\/\(analytics\|accounts\|growth\|integrations\|mobile\)\//d' -e 's#services/links/\*/values-dev.yaml#services/*/*/values-dev.yaml#' "$C/$AS/dev-services.yaml"; }
prodheal() { sed -i 's/selfHeal: false/selfHeal: true/' "$C/$AS/prod-services.yaml"; }
prodmanual() { sed -i '/^        automated:$/,/^          prune: false$/d' "$C/$AS/prod-services.yaml"; }
prodprune() { sed -i 's/prune: false/prune: true/' "$C/$AS/prod-services.yaml"; }
prodkube() { sed -i 's/kubeVersion: "1.36.0"/kubeVersion: "1.30.0"/' "$C/$AS/prod-services.yaml"; }
prodnoapis() { sed -i '/^            apiVersions:$/,/^              - networking.k8s.io\/v1\/Ingress$/d' "$C/$AS/prod-services.yaml"; }
prodgone() { rm "$C/$AS/prod-services.yaml"; }
prodasdev() { sed -i 's/^      project: prod$/      project: dev/' "$C/$AS/prod-services.yaml"; }
prodreadsdev() { sed -i '/\$values/s/values-prod.yaml/values-dev.yaml/' "$C/$AS/prod-services.yaml"; }
renamed() { sed -i 's/^  name: prod-services$/  name: prod-apps/' "$C/$AS/prod-services.yaml"; }
scm() { cat >"$C/fix/tree/argocd/applicationsets/scm.yaml" <<'Y'
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata: {name: scm, namespace: argocd}
spec:
  goTemplate: true
  goTemplateOptions: ["missingkey=error"]
  syncPolicy: {applicationsSync: create-update, preserveResourcesOnDeletion: true}
  generators:
    - scmProvider: {github: {organization: golden-path-teambravo, tokenRef: {secretName: argocd-secret, key: server.secretkey}}, cloneProtocol: https}
  template: {metadata: {name: x}, spec: {project: dev, source: {repoURL: x}, destination: {server: https://kubernetes.default.svc, namespace: links-dev}}}
Y
}
rootapp() { cat >"$C/fix/tree/argocd/applicationsets/root.yaml" <<'Y'
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata: {name: gitops-root, namespace: argocd}
spec: {project: default, source: {repoURL: x, path: argocd}, destination: {server: https://kubernetes.default.svc, namespace: argocd}}
Y
}
privileged() { sed -i 's/enforce: baseline/enforce: privileged/' "$C/fix/tree/platform/namespaces/links.yaml"; }
secrets_rule() { printf '\n  - apiGroups: [""]\n    resources: ["secrets"]\n    verbs: ["get"]\n' >>"$C/fix/tree/platform/namespaces/squad-developer-clusterrole.yaml"; }
crb() { printf -- '---\napiVersion: rbac.authorization.k8s.io/v1\nkind: ClusterRoleBinding\nmetadata: {name: x}\nroleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: cluster-admin}\nsubjects: [{kind: Group, name: links-developers, apiGroup: rbac.authorization.k8s.io}]\n' >>"$C/fix/tree/platform/namespaces/links.yaml"; }
badyaml() { printf 'metadata: [unclosed\n' >>"$C/fix/tree/platform/namespaces/links.yaml"; }
projopen() { sed -i 's/clusterResourceWhitelist: \[\]/clusterResourceWhitelist: [{group: "*", kind: "*"}]/' "$C/repo/kubernetes/argocd/projects/dev.yaml"; }
P="kubernetes/argocd/projects/prod.yaml"
prodmissing() { rm "$C/repo/$P"; }
prodopen() { sed -i 's/clusterResourceWhitelist: \[\]/clusterResourceWhitelist: [{group: "*", kind: "*"}]/' "$C/repo/$P"; }
prodtodev() { sed -i 's/namespace: links-prod/namespace: links-dev/' "$C/repo/$P"; }
prodrepo() { sed -i 's#^    - git@github.com:golden-path-teambravo/golden-path-gitops.git#&\n    - https://github.com/argoproj/argocd-example-apps.git#' "$C/repo/$P"; }
prodsecret() { sed -i 's/{ group: "", kind: ServiceAccount }/&\n    - { group: "", kind: Secret }/' "$C/repo/$P"; }
devtoprod() { sed -i 's/namespace: links-dev/namespace: links-prod/' "$C/repo/kubernetes/argocd/projects/dev.yaml"; }
dirty() { build; commit_repo; echo "# local edit" >>"$C/repo/kubernetes/argocd/projects/dev.yaml"; }
dirtyscript() { build; commit_repo; echo "# local edit" >>"$C/repo/scripts/argocd_admin_policy.py"; }
untracked() { build; commit_repo; echo "x" >"$C/repo/kubernetes/argocd/projects/extra.yaml"; }
dirtytls() { build; commit_repo; echo "# local edit" >>"$C/repo/kubernetes/platform/traefik/tls-secret-access.yaml"; }
badchart() { export CHART_TGZ="$W/fake.tgz"; echo junk >"$CHART_TGZ"; }

# Pin placeholders and invalid SHAs
fail_case "placeholder pin (as committed before the pin)" "no reviewed GitOps commit is pinned" committed_pin
fail_case "empty pin file" "no reviewed GitOps commit is pinned" pin ""
fail_case "placeholder text" "no reviewed GitOps commit is pinned" pin "REPLACE_WITH_REVIEWED_SHA"
fail_case "short SHA" "no reviewed GitOps commit is pinned" pin "${REV:0:7}"
fail_case "uppercase SHA" "no reviewed GitOps commit is pinned" pin "ABCDEF0123456789ABCDEF0123456789ABCDEF01"
fail_case "41-character SHA" "no reviewed GitOps commit is pinned" pin "${REV}1"
fail_case "SHA with trailing text" "no reviewed GitOps commit is pinned" pin "$REV main"
fail_case "branch name" "no reviewed GitOps commit is pinned" pin "main"
fail_case "two SHAs" "no reviewed GitOps commit is pinned" pin "$REV" "$H2"
fail_case "unknown commit" "GitHub request failed" pin "0000000000000000000000000000000000000000"
# Approved list (lock)
fail_case "empty lock (as committed before the pin)" "no approved admin manifests are listed" committed_lock
fail_case "lock missing a file" "not approved: " lock_edit drop
fail_case "lock hash differs" "content differs: " lock_edit hash
fail_case "lock lists an absent file" "missing: argocd/applicationsets/extra.yaml" lock_edit extra
fail_case "lock duplicate line" "is listed twice" lock_edit dup
fail_case "lock malformed line" "malformed line" lock_edit bad
fail_case "lock path outside admin folders" "malformed line" lock_edit outside
# Pinned commit review
fail_case "commit not on main" "is not a reviewed merge into main" offmain
fail_case "main behind commit" "is not a reviewed merge into main" behind
fail_case "not a PR merge commit" "is not a reviewed merge into main" nopr
fail_case "PR not merged" "is not a reviewed merge into main" openpr
fail_case "PR merged into another branch" "is not a reviewed merge into main" otherbase
fail_case "self-approval only" "is not approved by a second person" selfapp
fail_case "approval of an older commit" "is not approved by a second person" staleapp
fail_case "changes still requested" "changes are still requested by: reviewer-dan" changesreq
fail_case "approval later dismissed" "is not approved by a second person" dismissed
# Per-file origin (complete history of the admin files, not just the last PR)
fail_case "admin file last changed by a direct push" "platform/namespaces/accounts.yaml at $REV is not the content of an approved pull request" directpush
fail_case "admin file from a self-approved PR" "is not the content of an approved pull request" pr2_selfapproved
fail_case "admin file from a PR with changes requested" "is not the content of an approved pull request" pr2_changes
fail_case "admin file approved on an older head" "is not the content of an approved pull request" pr2_stale
fail_case "commit not part of the PR" "is not the content of an approved pull request" notinpr
fail_case "merge changed the approved content" "platform/namespaces/links.yaml at $REV is not the content of an approved pull request" evilmerge
fail_case "no history for an admin file" "is not the content of an approved pull request" nolast
fail_case "PR merged into another branch only" "is not the content of an approved pull request" pr_other_branch
fail_case "PR containing the commit not merged" "is not the content of an approved pull request" pr_unmerged
# Downloads
fail_case "download differs from blob" "does not match" tamper
fail_case "subdirectory in admin folder" "only plain files are allowed" subdir
fail_case "unexpected file name" "only lowercase *.yaml files" badname
fail_case "listing path mismatch" "unexpected path" pathtrick
fail_case "empty applicationsets folder" "no manifests found" emptydir
fail_case "file not in the approved list" "not approved: argocd/applicationsets/copy.yaml" unlocked_extra
# Content policy
fail_case "ApplicationSet with prune" "automatic pruning must stay disabled" prune
fail_case "scmProvider ApplicationSet" "only the Git generator is allowed" scm
fail_case "root Application smuggled in" "only ApplicationSets are allowed" rootapp
fail_case "pre-81 dev ApplicationSet (no FailOnSharedResource)" "sync options must be exactly" pre81
fail_case "dev generator reading every squad folder" "differs from the approved dev ApplicationSet" permissive
fail_case "prod with self-heal" "self-healing must stay off in prod" prodheal
fail_case "manual prod sync (TEAMBRAVO-119 requires automatic)" "automatic sync is required" prodmanual
fail_case "prod with prune" "automatic pruning must stay disabled" prodprune
fail_case "prod with another kubeVersion" "differs from the approved prod ApplicationSet at spec.template.spec.sources[0].helm.kubeVersion" prodkube
fail_case "prod without pinned apiVersions" "differs from the approved prod ApplicationSet at spec.template.spec.sources[0].helm.apiVersions" prodnoapis
fail_case "prod ApplicationSet missing" "are both required" prodgone
fail_case "prod ApplicationSet with project dev" "template project must be the fixed name prod" prodasdev
fail_case "prod ApplicationSet reading dev values" "differs from the approved prod ApplicationSet" prodreadsdev
fail_case "ApplicationSet with another name" "only the ApplicationSets dev-services, prod-services are allowed" renamed
fail_case "privileged namespace" "must be baseline or restricted" privileged
fail_case "role grants secrets" "'secrets' in group '' is not allowed" secrets_rule
fail_case "ClusterRoleBinding in namespaces" "only Namespaces, the squad-developer ClusterRole" crb
fail_case "malformed YAML" "could not read" badyaml
fail_case "dev project opened" "clusterResourceWhitelist differs" projopen
fail_case "prod project file missing" "cannot read" prodmissing
fail_case "prod project opened" "AppProject prod: clusterResourceWhitelist differs" prodopen
fail_case "prod project deploys to links-dev" "AppProject prod: destinations differs" prodtodev
fail_case "prod project with a second repository" "AppProject prod: sourceRepos differs" prodrepo
fail_case "prod project allows Secrets" "AppProject prod: namespaceResourceWhitelist differs" prodsecret
fail_case "dev project deploys to links-prod" "AppProject dev: destinations differs" devtoprod

# Monitoring preflight failures.

monitor_bad_pin() {
  printf 'main\n' >"$C/repo/kubernetes/argocd/monitoring/gitops-revision"
}

monitor_bad_lock() {
  build
  printf 'invalid\n' >"$C/repo/kubernetes/argocd/monitoring/gitops-manifests"
}

monitor_unreviewed() {
  build
  fx monitoring-reviews.json 'd.clear()'
}

monitor_tampered() {
  build
  echo "# unapproved modification" >>"$C/fix/monitoring-values.yaml"
}

monitor_origin_changed() {
  build
  fx monitoring-athead.json 'd["sha"] = "e"*40'
}

fail_case "monitoring branch instead of commit" \
  "no reviewed monitoring GitOps commit is pinned" monitor_bad_pin

fail_case "monitoring invalid blob lock" \
  "no approved monitoring values blob is pinned" monitor_bad_lock

fail_case "monitoring PR not independently approved" \
  "lacks independent approval" monitor_unreviewed

fail_case "monitoring values tampered after download" \
  "downloaded monitoring values do not match the approved blob" monitor_tampered

fail_case "monitoring values differ from approved PR" \
  "monitoring values are not the content of an approved pull request" monitor_origin_changed

# Local checkout
fail_case "uncommitted project change" "uncommitted changes" dirty
fail_case "uncommitted policy change" "uncommitted changes" dirtyscript
fail_case "untracked file in kubernetes/argocd" "uncommitted changes" untracked
fail_case "uncommitted Traefik TLS Secret access change" "uncommitted changes" dirtytls
fail_case "chart hash mismatch" "is not the pinned file" badchart
export CHART_TGZ="$CHART_ORIG"

# Repository credentials that would undermine project scoping (TEAMBRAVO-82).
# AWS and the cluster are reached, but the check runs before Helm, so nothing
# is installed, applied or deleted.
stray() { # file name secret-type url project(or "")
  "$PYTHON" - "$@" <<'PY'
import base64, json, sys
path, name, kind, url, project = sys.argv[1:6]
b = lambda v: base64.b64encode(v.encode()).decode()
data = {"type": b("git"), "url": b(url), "sshPrivateKey": b("TEST-ONLY")}
if project:
    data["project"] = b(project)
s = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "argocd",
     "labels": {"argocd.argoproj.io/secret-type": kind}}, "data": data}
json.dump({"kind": "List", "items": [s]}, open(path, "w"))
PY
}
cred_case() { # name expected-message secret-name secret-type url project
  local name="$1" msg="$2"; shift 2
  new_case "${name// /_}"; stray "$W/${name// /_}.json" "$@"
  export FAKE_EXTRA_SECRETS="$W/${name// /_}.json"; run_case; unset FAKE_EXTRA_SECRETS
  ok "$name: refused before Helm, nothing applied or deleted" '[[ $(rc) != 0 ]] && grep -q "get secrets" "$C/log" && ! grep -qE "^helm upgrade| delete " "$C/log" && [[ -z "$(ls "$C/applied")" ]]'
  ok "$name: message" 'grep -qF -- "$msg" "$C/out" && grep -q "repository credentials in argocd are not as expected" "$C/out"'
  ok "$name: key not printed" 'key_only_in_cluster'
}
G=git@github.com:golden-path-teambravo/golden-path-gitops.git
cred_case "unscoped Secret for the GitOps repository" "also holds credentials for the GitOps repository (no project)" old-repo repository "$G" ""
cred_case "GitOps Secret scoped to default" "(project default); remove it first" stray repository "$G" default
cred_case "GitOps Secret in https form" "also holds credentials for the GitOps repository" stray repository https://github.com/golden-path-teambravo/golden-path-gitops ""
cred_case "write credentials for the GitOps repository" "also holds credentials for the GitOps repository" w repository-write "$G" ""
cred_case "credential template for the organisation" "is a credential template that matches the GitOps repository" org-creds repo-creds git@github.com:golden-path-teambravo ""
cred_case "hand-made gitops-repo-prod" "gitops-repo-prod exists but was not created by the bootstrap" gitops-repo-prod repository "$G" prod
cred_case "gitops-repo scoped to prod" "exists but was not created by the bootstrap" gitops-repo repository "$G" prod

new_case secrets_unreadable; export FAKE_SECRETS_ERROR=1; run_case; unset FAKE_SECRETS_ERROR
ok "repository Secrets cannot be listed: refused before Helm" '[[ $(rc) != 0 ]] && ! grep -q "^helm upgrade" "$C/log" && [[ -z "$(ls "$C/applied")" ]] && grep -q "repository credentials in argocd are not as expected" "$C/out"'

new_case secret_lost; export FAKE_DROP_SECRET=gitops-repo-prod; run_case; unset FAKE_DROP_SECRET
ok "prod Secret absent after apply: stops before the ApplicationSets" '[[ $(rc) != 0 ]] && grep -q "missing after apply: gitops-repo-prod" "$C/out" && [[ -z "$(ls "$C"/applied/*applicationsets.json 2>/dev/null)" ]] && [[ $(ls "$C"/applied/*.stdin | wc -l) == 4 ]]'

# Wrong account: AWS is asked, but nothing is installed or applied.
new_case wrongacct; export FAKE_ACCOUNT=999999999999; run_case; unset FAKE_ACCOUNT
ok "wrong AWS account: refused, nothing installed or applied" '[[ $(rc) != 0 ]] && grep -q "expected 111122223333" "$C/out" && ! grep -qE "^(helm upgrade|kubectl)" "$C/log" && [[ -z "$(ls "$C/applied")" ]]'

slack_secret_check() {
  "$PYTHON" - "$C/applied" "$1" <<'PY'
import base64
import json
import sys
from pathlib import Path

directory = Path(sys.argv[1])
version = sys.argv[2]

files = sorted(
    directory.glob("*.stdin"),
    key=lambda path: int(path.name.split(".")[0]),
)

secret = None

for path in files:
    try:
        obj = json.loads(path.read_text())
    except ValueError:
        continue

    if obj.get("metadata", {}).get("name") == "slack-webhooks":
        secret = obj

assert secret is not None
assert secret["kind"] == "Secret"
assert secret["metadata"]["namespace"] == "monitoring"
assert secret["type"] == "Opaque"

keys = {
    "platform", "links", "analytics", "accounts",
    "growth", "integrations", "mobile",
}

assert set(secret["data"]) == keys

for key in keys:
    expected = f"https://example.invalid/slack-test-{version}-{key}"
    actual = base64.b64decode(secret["data"][key]).decode()
    assert actual == expected
PY
}

new_case slack_recovery
run_case

ok "Slack recovery: bootstrap succeeds" '[[ $(rc) == 0 ]]'
ok "Slack recovery: all seven webhook values restored" 'slack_secret_check initial'

FAKE_SLACK_VERSION=updated run_case

ok "Slack recovery: bootstrap rerun succeeds" '[[ $(rc) == 0 ]]'
ok "Slack recovery: updated credentials reconciled" 'slack_secret_check updated'
ok "Slack recovery: no resources deleted" '! grep -q " delete " "$C/log"'

slack_credentials_not_logged() {
  "$PYTHON" - "$C" <<'PY'
import base64
import sys
from pathlib import Path

directory = Path(sys.argv[1])

files = [
    directory / "out",
    directory / "log",
    *directory.glob("applied/*.args"),
]

keys = (
    "platform", "links", "analytics", "accounts",
    "growth", "integrations", "mobile",
)

for path in files:
    content = path.read_bytes()

    for version in ("initial", "updated"):
        for key in keys:
            value = f"https://example.invalid/slack-test-{version}-{key}".encode()
            assert value not in content
            assert base64.b64encode(value) not in content
PY
}

new_case slack_trace
TRACE=1 run_case

ok "Slack recovery: traced bootstrap succeeds" '[[ $(rc) == 0 ]]'
ok "Slack recovery: credentials absent from trace, logs and arguments" 'slack_credentials_not_logged'

slack_preflight_failed() {
  [[ $(rc) != 0 ]] &&
    ! grep -qE '^(aws eks update-kubeconfig|helm upgrade|kubectl)' "$C/log" &&
    [[ -z "$(ls "$C/applied")" ]]
}

new_case slack_wrong_role
FAKE_SLACK_READER_ARN="arn:aws:sts::111122223333:assumed-role/wrong-role/test" run_case

ok "Slack recovery: incorrect reader role rejected" '
  slack_preflight_failed &&
  grep -q "not using the expected IAM role" "$C/out"'

new_case slack_retrieval_failure
FAKE_SLACK_ERROR=1 run_case

ok "Slack recovery: retrieval failure stops bootstrap" '
  slack_preflight_failed &&
  grep -q "could not retrieve Slack webhook credentials" "$C/out"'

new_case slack_missing_key
FAKE_SLACK_MODE=missing run_case

ok "Slack recovery: missing key rejected" '
  slack_preflight_failed &&
  grep -q "missing or invalid Slack webhook value: mobile" "$C/out"'

new_case slack_empty_value
FAKE_SLACK_MODE=empty run_case

ok "Slack recovery: empty value rejected" '
  slack_preflight_failed &&
  grep -q "missing or invalid Slack webhook value: mobile" "$C/out"'

new_case slack_extra_key
FAKE_SLACK_MODE=extra run_case

ok "Slack recovery: unexpected key rejected" '
  slack_preflight_failed &&
  grep -q "unexpected keys" "$C/out"'

new_case slack_malformed_json
FAKE_SLACK_MODE=malformed run_case

ok "Slack recovery: malformed JSON rejected" '
  slack_preflight_failed &&
  grep -q "invalid JSON" "$C/out"'

echo; echo "$pass passed, $failn failed"; [[ $failn == 0 ]]
