#!/usr/bin/env bash
# Offline tests for propose_resource_request.sh.
#
# GitHub is replaced by tests/provisioning/mock_gh.py and the golden-path
# remote by a local bare repository. No network access or real credentials are
# used. Each case starts from a fresh remote and fresh mock state.

set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
SCRIPT="$ROOT/scripts/provisioning/propose_resource_request.sh"

TEST_DIR=$(mktemp -d)
trap 'rm -rf -- "$TEST_DIR"' EXIT

export GH_TOKEN="mock-workflow-token-not-real"
export PR_TOKEN="mock-app-token-not-real"
export MOCK_STATE="$TEST_DIR/state"
export MOCK_REMOTE="$TEST_DIR/remote.git"
export RUNNER_TEMP="$TEST_DIR/runner"
export GIT_CONFIG_GLOBAL="$TEST_DIR/gitconfig"
export GIT_CONFIG_NOSYSTEM=1

REPO_URL="https://github.com/golden-path-teambravo/golden-path"
TARGET="terraform/resources/services/orders.json"
BRANCH="feat/resource-request-orders"

mkdir -p "$TEST_DIR/bin" "$RUNNER_TEMP"
install -m 0755 "$ROOT/tests/provisioning/mock_gh.py" "$TEST_DIR/bin/gh"
# Git network operations authenticate through the credential helper that
# `gh auth setup-git` installs, with whatever GH_TOKEN is set when Git runs.
# This shim records that token's label (never its value) for each one.
REAL_GIT=$(command -v git)
cat > "$TEST_DIR/bin/git" <<EOF
#!/usr/bin/env bash
for arg in "\$@"; do
  case "\$arg" in
    push|fetch|ls-remote)
      case "\${GH_TOKEN:-}" in
        mock-app-token-not-real) label=app ;;
        mock-workflow-token-not-real) label=workflow ;;
        *) label=unknown ;;
      esac
      if [[ -d "\${MOCK_STATE:-}" ]]; then echo "\$label \$arg" >> "\$MOCK_STATE/git-tokens.log"; fi
      break ;;
  esac
done
exec "$REAL_GIT" "\$@"
EOF
chmod 0755 "$TEST_DIR/bin/git"
export PATH="$TEST_DIR/bin:$PATH"

git config --file "$GIT_CONFIG_GLOBAL" user.name "Test Seeder"
git config --file "$GIT_CONFIG_GLOBAL" user.email "seeder@example.invalid"
git config --file "$GIT_CONFIG_GLOBAL" init.defaultBranch main

PASSED=0
FAILED=0

config() {
  # config FILE SERVICE TEAM TYPE RESOURCES_JSON [ENVIRONMENTS_JSON]
  jq -n --arg service "$2" --arg team "$3" --arg type "$4" \
    --argjson resources "$5" --argjson environments "${6:-[\"dev\"]}" '{
      service: $service, team: $team, language: "go", type: $type,
      public: false, environments: $environments,
      namespaces: [$environments[] | "\($team)-\(.)"], size: "small",
      resources: {}, aws_resources: $resources, requested_by: "someone"
    }' > "$1"
}

reset() {
  rm -rf -- "$MOCK_STATE" "$MOCK_REMOTE" "$TEST_DIR/seed" "$TEST_DIR/ws" "$TEST_DIR/helper"
  mkdir -p "$MOCK_STATE" "$TEST_DIR/ws" "$TEST_DIR/configs"
  git init --quiet --bare "$MOCK_REMOTE"
  git init --quiet "$TEST_DIR/seed"
  mkdir -p "$TEST_DIR/seed/terraform/resources/services"
  echo "# Service resource manifests" > "$TEST_DIR/seed/terraform/resources/services/README.md"
  echo "seed" > "$TEST_DIR/seed/README.md"
  git -C "$TEST_DIR/seed" add -A
  git -C "$TEST_DIR/seed" commit --quiet -m "seed"
  git -C "$TEST_DIR/seed" push --quiet "$MOCK_REMOTE" HEAD:refs/heads/main

  config "$TEST_DIR/configs/orders-101.json" orders links worker '["queue"]'
  config "$TEST_DIR/configs/orders-202.json" orders links worker '["queue"]'
  config "$TEST_DIR/configs/reports-303.json" reports analytics web '["bucket"]' '["dev","prod"]'
  config "$TEST_DIR/configs/web-404.json" plain-web links web '[]'
  config "$TEST_DIR/configs/worker-505.json" lonely-worker links worker '[]'
  config "$TEST_DIR/configs/worker-506.json" bucket-worker links worker '["bucket"]'
  config "$TEST_DIR/configs/long-607.json" bucket-name-limit-is-thirty-eight-chars growth web '["bucket"]'
}

# propose NAME ISSUE CONFIG [REPOSITORY]: run the script in its own fresh
# workspace. REPOSITORY defaults to the config's own service repository.
propose() {
  local workspace="$TEST_DIR/ws/$1"
  local service repository
  service=$(jq -r .service "$TEST_DIR/configs/$3.json")
  repository=${4:-"golden-path-teambravo@363236741/$service@1"}
  rm -rf -- "$workspace"
  mkdir -p "$workspace"
  ln -s "$ROOT/scripts" "$workspace/scripts"
  git clone --quiet "$MOCK_REMOTE" "$workspace/resource-platform"
  GITHUB_WORKSPACE="$workspace" bash "$SCRIPT" "$2" "$TEST_DIR/configs/$3.json" "$repository"
}

# A helper clone for changing the remote outside the script.
helper() {
  rm -rf -- "$TEST_DIR/helper"
  git clone --quiet "$MOCK_REMOTE" "$TEST_DIR/helper"
}

remote_sha() {
  git --git-dir "$MOCK_REMOTE" rev-parse --verify -q "refs/heads/$1" || true
}

pr_count() {
  if [[ -f "$MOCK_STATE/prs.json" ]]; then jq length "$MOCK_STATE/prs.json"; else echo 0; fi
}

recorded() {
  # recorded ISSUE: the recorded resource PR, or nothing.
  local issue=$1
  [[ -f "$MOCK_STATE/comments.json" ]] || return 0
  jq -r --argjson issue "$issue" '
    [.[] | select(.issue == $issue) | .body
      | ltrimstr("<!-- linkly-request-progress:v1 -->\n```json\n")
      | rtrimstr("\n```") | fromjson
      | .steps.resource_request_created.reference // empty] | .[0] // empty
  ' "$MOCK_STATE/comments.json"
}

set_pr() {
  # set_pr NUMBER JQ_FILTER
  jq --argjson n "$1" "map(if .number == \$n then $2 else . end)" \
    "$MOCK_STATE/prs.json" > "$MOCK_STATE/prs.tmp"
  mv "$MOCK_STATE/prs.tmp" "$MOCK_STATE/prs.json"
}

# Squash-merge a PR's branch into main, as GitHub would.
merge_pr() {
  local number=$1 branch oid files paths
  branch=$(jq -r --argjson n "$number" '.[] | select(.number == $n) | .headRefName' "$MOCK_STATE/prs.json")
  oid=$(remote_sha "$branch")
  files=$(git --git-dir "$MOCK_REMOTE" diff --name-only "refs/heads/main...$oid" | jq -R . | jq -sc .)
  helper
  mapfile -t paths < <(jq -r '.[]' <<< "$files")
  git -C "$TEST_DIR/helper" checkout --quiet "origin/$branch" -- "${paths[@]}"
  git -C "$TEST_DIR/helper" commit --quiet -m "squash merge #$number"
  git -C "$TEST_DIR/helper" push --quiet origin HEAD:main
  git --git-dir "$MOCK_REMOTE" update-ref -d "refs/heads/$branch"
  set_pr "$number" ".state = \"MERGED\" | .headRefOid = \"$oid\" | .files = $files"
}

expect() {
  # expect DESCRIPTION COMMAND...: the command must succeed.
  local description=$1
  shift
  if "$@"; then
    PASSED=$((PASSED + 1))
    echo "ok   - $description"
  else
    FAILED=$((FAILED + 1))
    echo "FAIL - $description"
  fi
}

runs() {
  # runs EXPECTED_STATUS NAME ISSUE CONFIG: run and compare the exit status.
  local expected=$1 status=0
  shift
  # Token logs cover only this run (and any concurrent run it triggers).
  rm -f -- "$MOCK_STATE/tokens.log" "$MOCK_STATE/git-tokens.log"
  propose "$@" > "$TEST_DIR/last.log" 2>&1 || status=$?
  if [[ $expected == ok && $status -eq 0 ]] || [[ $expected == fails && $status -ne 0 ]]; then
    return 0
  fi
  echo "    unexpected exit status $status; output:" >&2
  sed 's/^/    | /' "$TEST_DIR/last.log" >&2
  return 1
}

with_env() {
  # with_env NAME=VALUE COMMAND...: run a command with one extra variable.
  (
    export "${1?}"
    shift
    "$@"
  )
}

log_has() {
  grep -qF -- "$1" "$TEST_DIR/last.log" && return 0
  echo "    expected output to contain: $1" >&2
  sed 's/^/    | /' "$TEST_DIR/last.log" >&2
  return 1
}
no_gh_calls() { [[ ! -s "$MOCK_STATE/calls.log" ]]; }

# Token checks for the last run. tokens.log has "<label> <operation>" per gh
# call, git-tokens.log "<label> <push|fetch|ls-remote>" per Git network call.
tokens_split() {
  # Every progress call used the workflow token, every other call the App token,
  # and the run did both.
  local log="$MOCK_STATE/tokens.log"
  [[ -s "$log" ]] || { echo "    no gh calls logged" >&2; return 1; }
  if grep -vE '^(workflow api (GET|POST|PATCH)|app (auth setup-git|pr list|pr view|pr create))$' "$log" >&2; then
    echo "    gh calls above used the wrong token or an unexpected operation" >&2; return 1
  fi
  grep -q '^workflow api ' "$log" && grep -q '^app ' "$log"
}
git_uses_app_token() {
  local log="$MOCK_STATE/git-tokens.log"
  [[ -s "$log" ]] || { echo "    no Git network calls logged" >&2; return 1; }
  if grep -v '^app ' "$log" >&2; then
    echo "    Git calls above did not use the App token" >&2; return 1
  fi
}
token_log_has() { grep -qx -- "$2" "$MOCK_STATE/$1"; }
token_log_lacks() { ! grep -qx -- "$2" "$MOCK_STATE/$1"; }
no_token_values() {
  # no_token_values FILE...: neither token appears in these files.
  ! grep -q -E 'mock-(app|workflow)-token-not-real' "$@"
}
branch_files() { git --git-dir "$MOCK_REMOTE" diff --name-only "refs/heads/main...refs/heads/$1"; }

write_race() {
  # write_race FILE BODY: a script the mock runs once at a race point.
  printf '#!/usr/bin/env bash\nset -euo pipefail\n%s\n' "$2" > "$1"
}

race_propose() {
  # A complete concurrent run of the script, used inside race scripts.
  declare -f config propose
  echo "TEST_DIR='$TEST_DIR' SCRIPT='$SCRIPT' ROOT='$ROOT'"
  echo "propose $1 $2 $3 > '$TEST_DIR/race.log' 2>&1"
}

expected_manifest='{
  "github_repository": "golden-path-teambravo@363236741/orders@1",
  "team": "links",
  "environments": [
    "dev"
  ],
  "queue": true,
  "bucket": false,
  "request_issue": 101
}'

echo "# image-only requests and invalid requests"

reset
expect "request without SQS/S3 still proposes its ECR infrastructure" runs ok a 404 web-404
expect "image-only request opens one PR" test "$(pr_count)" = 1
expect "image-only manifest has no queue or bucket" test "$(git --git-dir "$MOCK_REMOTE" show refs/heads/feat/resource-request-plain-web:terraform/resources/services/plain-web.json | jq -c '[.queue, .bucket, .github_repository]')" = '[false,false,"golden-path-teambravo@363236741/plain-web@1"]'

reset
expect "another service's repository is rejected" runs fails a 101 orders-101 "golden-path-teambravo@363236741/payments@1"
expect "wrong repository: refusal explains" log_has "Invalid service repository"
expect "wrong repository makes no GitHub call" no_gh_calls

reset
expect "worker template without a queue is rejected" runs fails a 505 worker-505
expect "worker without queue: refusal explains" log_has "needs an SQS queue"
expect "rejected worker makes no GitHub call" no_gh_calls
reset
expect "worker template with only a bucket is rejected" runs fails a 506 worker-506
expect "39-character service with a bucket is rejected" runs fails a 607 long-607
expect "39-character bucket service: refusal explains" log_has "at most 38 characters"
expect "invalid requests make no GitHub call" no_gh_calls

reset
expect "invalid issue number is rejected" runs fails a 0abc orders-101
expect "invalid arguments make no GitHub call" no_gh_calls

# A missing token stops the run at the start, from a complete workspace,
# before any GitHub or Git network call.
without() { ( unset "$1"; shift; "$@" ); }
no_git_network() { [[ ! -s "$MOCK_STATE/git-tokens.log" ]]; }
for case in "with_env GH_TOKEN=:empty workflow:GH_TOKEN must hold the workflow token" \
            "without GH_TOKEN:unset workflow:GH_TOKEN must hold the workflow token" \
            "with_env PR_TOKEN=:empty App:PR_TOKEN must hold the platform App installation token" \
            "without PR_TOKEN:unset App:PR_TOKEN must hold the platform App installation token"; do
  IFS=: read -r how what message <<< "$case"
  reset
  # shellcheck disable=SC2086 # $how is a helper name and its argument
  expect "$what token is rejected" $how runs fails a 101 orders-101
  expect "$what token: refusal names the token" log_has "$message"
  expect "$what token: no GitHub call" no_gh_calls
  expect "$what token: no Git network call" no_git_network
  expect "$what token: no branch or PR" bash -c "[[ -z \$(git --git-dir '$MOCK_REMOTE' rev-parse --verify -q 'refs/heads/$BRANCH') ]] && [[ ! -e '$MOCK_STATE/prs.json' ]]"
done

reset
expect "swapped tokens are refused" with_env GH_TOKEN=mock-app-token-not-real with_env PR_TOKEN=mock-workflow-token-not-real runs fails a 101 orders-101
expect "swapped tokens: the mock names the wrong token" log_has "needs the app token, got the workflow token"
expect "swapped tokens: no PR and nothing recorded" bash -c "[[ \$(jq length '$MOCK_STATE/prs.json' 2>/dev/null || echo 0) == 0 ]] && [[ ! -s '$MOCK_STATE/comments.json' ]]"
expect "swapped tokens: no token value printed" no_token_values "$TEST_DIR/last.log"

echo "# first creation and repeats"

reset
expect "first run creates the PR" runs ok a 101 orders-101
expect "one PR exists" test "$(pr_count)" = 1
expect "progress records the PR" test "$(recorded 101)" = "$REPO_URL/pull/1"
expect "branch changes only the manifest" test "$(branch_files "$BRANCH")" = "$TARGET"
expect "manifest content is exact" test "$(git --git-dir "$MOCK_REMOTE" show "refs/heads/$BRANCH:$TARGET")" = "$expected_manifest"
expect "commit message has no trailers" test "$(git --git-dir "$MOCK_REMOTE" log -1 --format=%B "refs/heads/$BRANCH")" = "feat(resources): set up AWS infrastructure for orders"
expect "commit uses the automation identity" test "$(git --git-dir "$MOCK_REMOTE" log -1 --format='%an <%ae>' "refs/heads/$BRANCH")" = "Linkly Resource Automation <linkly-resources@users.noreply.github.com>"
expect "PR body names the request and the EKS window" bash -c "jq -e '.[0].body | contains(\"Service request: golden-path-teambravo/golden-path#101.\") and contains(\"EKS is running\")' '$MOCK_STATE/prs.json' >/dev/null"
expect "tokens are never printed" no_token_values "$TEST_DIR/last.log" "$MOCK_STATE/tokens.log" "$MOCK_STATE/git-tokens.log"
expect "new request: progress uses the workflow token, PRs the App token" tokens_split
expect "new request: PR created with the App token" token_log_has tokens.log "app pr create"
expect "new request: progress read with the workflow token" token_log_has tokens.log "workflow api GET"
expect "new request: progress written with the workflow token" token_log_has tokens.log "workflow api POST"
expect "new request: Git fetch and push use the App token" git_uses_app_token
expect "new request: branch pushed with the App token" token_log_has git-tokens.log "app push"
first_sha=$(remote_sha "$BRANCH")
: > "$MOCK_STATE/calls.log"
expect "repeated run succeeds" runs ok b 101 orders-101
expect "repeated run creates no second PR" test "$(pr_count)" = 1
expect "repeated run does not call pr create" bash -c "! grep -q 'pr create' '$MOCK_STATE/calls.log'"
expect "repeated run leaves the branch unchanged" test "$(remote_sha "$BRANCH")" = "$first_sha"
expect "repeated run keeps the recorded PR" test "$(recorded 101)" = "$REPO_URL/pull/1"
expect "repeated run: tokens split as required" tokens_split
expect "repeated run: Git uses the App token" git_uses_app_token

echo "# open PR reuse after main moves"

helper
echo "unrelated" > "$TEST_DIR/helper/unrelated.txt"
git -C "$TEST_DIR/helper" add unrelated.txt
git -C "$TEST_DIR/helper" commit --quiet -m "unrelated change on main"
git -C "$TEST_DIR/helper" push --quiet origin HEAD:main
expect "open PR is reused after main moves" runs ok c 101 orders-101
expect "reuse still has one PR" test "$(pr_count)" = 1
expect "branch was updated by fast-forward from the earlier commit" git --git-dir "$MOCK_REMOTE" merge-base --is-ancestor "$first_sha" "$(remote_sha "$BRANCH")"
expect "branch still changes only the manifest" test "$(branch_files "$BRANCH")" = "$TARGET"
expect "open PR reuse: tokens split as required" tokens_split
expect "open PR reuse: branch update pushed with the App token" token_log_has git-tokens.log "app push"
expect "open PR reuse: Git uses only the App token" git_uses_app_token

echo "# merged and closed PRs"

reset
expect "setup: PR created" runs ok a 101 orders-101
rm "$MOCK_STATE/comments.json"
merge_pr 1
expect "matching merged PR is reused" runs ok b 101 orders-101
expect "merged PR is recorded" test "$(recorded 101)" = "$REPO_URL/pull/1"
expect "no new PR after merge" test "$(pr_count)" = 1
expect "merged PR recovery: tokens split as required" tokens_split
expect "merged PR recovery: missing progress written with the workflow token" token_log_has tokens.log "workflow api POST"
expect "merged PR recovery: no PR created" token_log_lacks tokens.log "app pr create"
expect "merged PR recovery: Git uses the App token" git_uses_app_token

reset
expect "setup: PR created" runs ok a 101 orders-101
rm "$MOCK_STATE/comments.json"
merge_pr 1
helper
jq '.queue = false | .bucket = true' "$TEST_DIR/helper/$TARGET" > "$TEST_DIR/tampered.json"
cp "$TEST_DIR/tampered.json" "$TEST_DIR/helper/$TARGET"
git -C "$TEST_DIR/helper" commit --quiet -am "change manifest on main"
git -C "$TEST_DIR/helper" push --quiet origin HEAD:main
expect "merged PR with a different manifest on main is refused" runs fails b 101 orders-101
expect "merged mismatch: refusal explains" log_has "does not match this request"
expect "refused merge records nothing" test -z "$(recorded 101)"

reset
expect "setup: PR created" runs ok a 101 orders-101
rm "$MOCK_STATE/comments.json"
set_pr 1 '.state = "CLOSED"'
expect "closed PR is refused" runs fails b 101 orders-101
expect "closed PR: refusal explains" log_has "closed without merging"
expect "closed PR records nothing" test -z "$(recorded 101)"
expect "closed PR is not replaced" test "$(pr_count)" = 1

echo "# ownership conflicts"

reset
expect "setup: request 101 PR created" runs ok a 101 orders-101
sha=$(remote_sha "$BRANCH")
expect "another request for the same service is refused" runs fails b 202 orders-202
expect "refusal names a different request" log_has "belongs to a different request"
expect "other request's branch is untouched" test "$(remote_sha "$BRANCH")" = "$sha"
expect "refused request records nothing" test -z "$(recorded 202)"

reset
expect "setup: request 101 PR created" runs ok a 101 orders-101
merge_pr 1
expect "another request after merge is refused" runs fails b 202 orders-202
expect "refused request records nothing after merge" test -z "$(recorded 202)"

reset
helper
git -C "$TEST_DIR/helper" switch --quiet -c "$BRANCH"
jq '.request_issue = 999' <<< "$expected_manifest" > "$TEST_DIR/helper/$TARGET"
git -C "$TEST_DIR/helper" add "$TARGET"
git -C "$TEST_DIR/helper" commit --quiet -m "manifest from request 999"
git -C "$TEST_DIR/helper" push --quiet origin "HEAD:refs/heads/$BRANCH"
sha=$(remote_sha "$BRANCH")
expect "branch holding another request's manifest is refused" runs fails a 101 orders-101
expect "foreign branch: refusal explains" log_has "manifest for a different request"
expect "foreign branch is not overwritten" test "$(remote_sha "$BRANCH")" = "$sha"
expect "no PR is opened over a foreign branch" test "$(pr_count)" = 0

reset
helper
mkdir -p "$TEST_DIR/helper/terraform/resources/services"
printf '%s\n' "$expected_manifest" > "$TEST_DIR/helper/$TARGET"
git -C "$TEST_DIR/helper" add "$TARGET"
git -C "$TEST_DIR/helper" commit --quiet -m "manifest without a PR"
git -C "$TEST_DIR/helper" push --quiet origin HEAD:main
expect "manifest on main without a PR is refused" runs fails a 101 orders-101
expect "manifest on main: refusal explains" log_has "already exists on main"
expect "no PR is opened when main already has the manifest" test "$(pr_count)" = 0

echo "# concurrency"

reset
write_race "$TEST_DIR/race.sh" "$(race_propose r 202 orders-202)"
expect "concurrent request for the same service: first run fails" with_env MOCK_RACE_ON_LIST="$TEST_DIR/race.sh" runs fails a 101 orders-101
expect "concurrent request for the same service: refused by the guarded push" log_has "(stale info)"
expect "concurrent request for the same service: racing run succeeded" grep -qF "Resource request PR:" "$TEST_DIR/race.log"
expect "concurrent request for the same service: the other request owns the PR" bash -c "jq -e '.[0].body | contains(\"#202.\")' '$MOCK_STATE/prs.json' >/dev/null"
expect "concurrent request for the same service: one PR only" test "$(pr_count)" = 1
expect "concurrent request for the same service: loser records nothing" test -z "$(recorded 101)"
expect "concurrent request for the same service: winner is recorded" test "$(recorded 202)" = "$REPO_URL/pull/1"
expect "concurrent runs: every call used the right token" tokens_split
expect "concurrent runs: Git uses the App token" git_uses_app_token
expect "concurrent runs: no token value printed" no_token_values "$TEST_DIR/last.log" "$TEST_DIR/race.log"
expect "concurrent request for the same service: winner's manifest kept" test "$(git --git-dir "$MOCK_REMOTE" show "refs/heads/$BRANCH:$TARGET" | jq .request_issue)" = 202

reset
write_race "$TEST_DIR/race.sh" "$(race_propose r 101 orders-101)"
expect "concurrent runs of one request: first run fails safely" with_env MOCK_RACE_ON_LIST="$TEST_DIR/race.sh" runs fails a 101 orders-101
# Two runs of one request can build byte-identical commits within the same
# second. Then the push changes nothing and the PR creation is refused instead.
refused_concurrently() {
  grep -qF "(stale info)" "$TEST_DIR/last.log" ||
    grep -qF "a pull request for branch already exists" "$TEST_DIR/last.log"
}
expect "concurrent runs of one request: refused by the guarded push or by PR creation" refused_concurrently
expect "concurrent runs of one request: one PR only" test "$(pr_count)" = 1
expect "concurrent runs of one request: recorded once" test "$(recorded 101)" = "$REPO_URL/pull/1"
expect "concurrent runs of one request: rerun succeeds" runs ok b 101 orders-101
expect "concurrent runs of one request: still one PR" test "$(pr_count)" = 1

reset
write_race "$TEST_DIR/race.sh" "$(race_propose r 303 reports-303)"
expect "concurrent different services: both succeed" with_env MOCK_RACE_ON_LIST="$TEST_DIR/race.sh" runs ok a 101 orders-101
expect "concurrent different services: racing run succeeded" grep -qF "Resource request PR:" "$TEST_DIR/race.log"
expect "concurrent different services: two PRs" test "$(pr_count)" = 2
expect "concurrent different services: each recorded" test -n "$(recorded 101)" -a -n "$(recorded 303)" -a "$(recorded 101)" != "$(recorded 303)"
expect "concurrent different services: orders branch has only its manifest" test "$(branch_files "$BRANCH")" = "$TARGET"
expect "concurrent different services: reports branch has only its manifest" test "$(branch_files feat/resource-request-reports)" = "terraform/resources/services/reports.json"

reset
expect "setup: PR created" runs ok a 101 orders-101
write_race "$TEST_DIR/race.sh" "
git clone --quiet '$MOCK_REMOTE' '$TEST_DIR/racer'
git -C '$TEST_DIR/racer' switch --quiet '$BRANCH'
echo extra > '$TEST_DIR/racer/extra.txt'
git -C '$TEST_DIR/racer' add extra.txt
git -C '$TEST_DIR/racer' commit --quiet -m 'concurrent branch change'
git -C '$TEST_DIR/racer' push --quiet origin HEAD:'$BRANCH'"
helper
echo "move main" > "$TEST_DIR/helper/moved.txt"
git -C "$TEST_DIR/helper" add moved.txt
git -C "$TEST_DIR/helper" commit --quiet -m "move main so the rerun must push"
git -C "$TEST_DIR/helper" push --quiet origin HEAD:main
expect "branch changed between check and write: run fails" with_env MOCK_RACE_ON_LIST="$TEST_DIR/race.sh" runs fails b 101 orders-101
expect "branch changed between check and write: refused by the guarded push" log_has "(stale info)"
expect "branch changed between check and write: concurrent commit kept" test "$(git --git-dir "$MOCK_REMOTE" log -1 --format=%s "refs/heads/$BRANCH")" = "concurrent branch change"
rm -rf -- "$TEST_DIR/racer"

reset
write_race "$TEST_DIR/race.sh" "
git clone --quiet '$MOCK_REMOTE' '$TEST_DIR/racer'
mkdir -p '$TEST_DIR/racer/terraform/resources/services'
jq '.request_issue = 999' > '$TEST_DIR/racer/$TARGET' <<'JSON'
$expected_manifest
JSON
git -C '$TEST_DIR/racer' add '$TARGET'
git -C '$TEST_DIR/racer' commit --quiet -m 'manifest lands on main'
git -C '$TEST_DIR/racer' push --quiet origin HEAD:main"
expect "manifest appears on main between check and write: run fails" with_env MOCK_RACE_ON_LIST="$TEST_DIR/race.sh" runs fails a 101 orders-101
expect "manifest appears on main: refusal explains" log_has "appeared on main during this run"
expect "manifest appears on main: no PR opened" test "$(pr_count)" = 0
expect "manifest appears on main: nothing recorded" test -z "$(recorded 101)"
rm -rf -- "$TEST_DIR/racer"

echo "# timeouts and progress references"

reset
expect "timeout after creation fails the run" with_env MOCK_CREATE_TIMEOUT="1" runs fails a 101 orders-101
expect "timeout: failure comes from the API" log_has "gateway timeout"
expect "timeout: PR exists" test "$(pr_count)" = 1
expect "timeout: nothing recorded" test -z "$(recorded 101)"
expect "rerun after timeout reuses the PR" runs ok b 101 orders-101
expect "rerun after timeout: still one PR" test "$(pr_count)" = 1
expect "rerun after timeout: recorded" test "$(recorded 101)" = "$REPO_URL/pull/1"
expect "existing PR recovery after timeout: tokens split as required" tokens_split
expect "existing PR recovery after timeout: PR verified with the App token" token_log_has tokens.log "app pr view"
expect "existing PR recovery after timeout: progress written with the workflow token" token_log_has tokens.log "workflow api POST"
expect "existing PR recovery after timeout: no second PR create" token_log_lacks tokens.log "app pr create"
expect "existing PR recovery after timeout: Git uses the App token" git_uses_app_token
expect "existing PR recovery after timeout: no token value printed" no_token_values "$TEST_DIR/last.log"

reset
(
  cd "$ROOT"
  python3 -m scripts.provisioning.request_progress record 101 resource_request_created "$REPO_URL/pull/7"
) > /dev/null
expect "missing recorded PR is refused" runs fails a 101 orders-101
expect "missing recorded PR: refusal explains" log_has "missing or does not match"
expect "missing recorded PR: no new PR" test "$(pr_count)" = 0

reset
expect "setup: PR created" runs ok a 101 orders-101
rm "$MOCK_STATE/comments.json"
(
  cd "$ROOT"
  python3 -m scripts.provisioning.request_progress record 101 resource_request_created "$REPO_URL/pull/9"
) > /dev/null
expect "stale recorded PR is refused" runs fails b 101 orders-101
expect "stale recorded PR: refusal explains" log_has "missing or does not match"
expect "stale recorded PR is kept, not overwritten" test "$(recorded 101)" = "$REPO_URL/pull/9"

echo "# unexpected changes to a resource PR"

reset
expect "setup: PR created" runs ok a 101 orders-101
helper
git -C "$TEST_DIR/helper" switch --quiet "$BRANCH"
echo "extra" > "$TEST_DIR/helper/extra.txt"
git -C "$TEST_DIR/helper" add extra.txt
git -C "$TEST_DIR/helper" commit --quiet -m "extra file"
git -C "$TEST_DIR/helper" push --quiet origin "HEAD:$BRANCH"
sha=$(remote_sha "$BRANCH")
expect "extra file on the resource branch is refused" runs fails b 101 orders-101
expect "extra file: refusal explains" log_has "contains unexpected changes"
expect "modified branch is left as it is" test "$(remote_sha "$BRANCH")" = "$sha"

reset
expect "setup: PR created" runs ok a 101 orders-101
helper
git -C "$TEST_DIR/helper" switch --quiet "$BRANCH"
jq '.bucket = true' "$TEST_DIR/helper/$TARGET" > "$TEST_DIR/edited.json"
cp "$TEST_DIR/edited.json" "$TEST_DIR/helper/$TARGET"
git -C "$TEST_DIR/helper" commit --quiet -am "edit manifest"
git -C "$TEST_DIR/helper" push --quiet origin "HEAD:$BRANCH"
expect "edited manifest on the resource branch is refused" runs fails b 101 orders-101
expect "edited manifest: refusal explains" log_has "manifest for a different request"

reset
write_race "$TEST_DIR/race.sh" "
git clone --quiet '$MOCK_REMOTE' '$TEST_DIR/racer'
git -C '$TEST_DIR/racer' switch --quiet '$BRANCH'
echo extra > '$TEST_DIR/racer/extra.txt'
git -C '$TEST_DIR/racer' add extra.txt
git -C '$TEST_DIR/racer' commit --quiet -m 'pushed after the script'
git -C '$TEST_DIR/racer' push --quiet origin HEAD:'$BRANCH'"
expect "PR head moving before verification fails the run" with_env MOCK_RACE_ON_VIEW="$TEST_DIR/race.sh" runs fails a 101 orders-101
expect "PR head moving: refused by verification" log_has "does not match the expected request"
expect "PR head moving: nothing recorded" test -z "$(recorded 101)"
rm -rf -- "$TEST_DIR/racer"

reset
expect "setup: PR created" runs ok a 101 orders-101
rm "$MOCK_STATE/comments.json"
set_pr 1 '.body = (.body + " Service request: golden-path-teambravo/golden-path#202.")'
expect "PR body naming two requests is refused" runs fails b 101 orders-101
expect "two requests: refusal explains" log_has "belongs to a different request"

reset
expect "setup: PR created" runs ok a 101 orders-101
rm "$MOCK_STATE/comments.json"
set_pr 1 '.isCrossRepository = true'
expect "cross-repository PR is refused" runs fails b 101 orders-101
expect "cross-repository: refusal explains" log_has "does not come from this repository"

reset
expect "setup: PR created" runs ok a 101 orders-101
rm "$MOCK_STATE/comments.json"
set_pr 1 '.state = "CLOSED"'
jq '. + [(.[0] | .number = 2 | .url = "https://github.com/golden-path-teambravo/golden-path/pull/2" | .state = "OPEN")]' \
  "$MOCK_STATE/prs.json" > "$MOCK_STATE/prs.tmp"
mv "$MOCK_STATE/prs.tmp" "$MOCK_STATE/prs.json"
expect "several PRs for one branch are refused" runs fails b 101 orders-101
expect "several PRs: refusal explains" log_has "More than one resource PR"
expect "several PRs: nothing recorded" test -z "$(recorded 101)"

echo
echo "$PASSED passed, $FAILED failed"
[[ $FAILED -eq 0 ]]
