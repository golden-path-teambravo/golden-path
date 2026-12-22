#!/usr/bin/env bash
# Offline tests for scripts/verify-resource-approval.sh: a real Git commit, mocked GitHub API.
set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
SCRIPT="$ROOT/scripts/verify-resource-approval.sh"
TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT

# A merged commit containing one service manifest from request #58.
REPO="$TEST_DIR/repo"
mkdir -p "$REPO/terraform/resources/services" "$TEST_DIR/bin"
echo '{"team":"links","request_issue":58}' > "$REPO/terraform/resources/services/demo-api.json"
git -C "$REPO" init -q
git -C "$REPO" add .
git -C "$REPO" -c user.name=test -c user.email=test@example.invalid -c commit.gpgsign=false commit -qm fixture
export GITHUB_SHA
GITHUB_SHA=$(git -C "$REPO" rev-parse HEAD)
export GITHUB_REPOSITORY=golden-path-teambravo/golden-path

# Mock gh: answers from fixture files; FAIL_ENDPOINT makes one endpoint fail.
cat > "$TEST_DIR/bin/gh" <<'MOCK'
#!/usr/bin/env bash
args=("$@"); jq_expr=""; endpoint=""
for ((i = 0; i < ${#args[@]}; i++)); do
  case "${args[$i]}" in
    --jq) jq_expr="${args[$((i + 1))]}" ;;
    repos/*) endpoint="${args[$i]}" ;;
  esac
done
case "$endpoint" in
  */commits/*/pulls) name=prs ;;
  */pulls/*/commits) name=commits ;;
  */pulls/*/files) name=files ;;
  */pulls/*/reviews) name=reviews ;;
  */issues/*) name=issue ;;
  *) echo "Unexpected endpoint $endpoint" >&2; exit 1 ;;
esac
if [[ "${FAIL_ENDPOINT:-}" == "$name" ]]; then
  echo "gh: Server Error (HTTP 502)" >&2
  exit 1
fi
if [[ -n "$jq_expr" ]]; then jq -r "$jq_expr" "$FIXTURES/$name.json"; else cat "$FIXTURES/$name.json"; fi
MOCK
chmod +x "$TEST_DIR/bin/gh"
export PATH="$TEST_DIR/bin:$PATH"

LIST="EidAbokor1, Fer-as, j166a, Marwaa-m, Rowaida03"
HUMAN_COMMITS='[{"author":{"login":"Rowaida03"},"committer":{"login":"web-flow"}}]'
BOT_COMMITS='[{"author":{"login":"linkly-bot[bot]"},"committer":{"login":"linkly-bot[bot]"}}]'
NO_MANIFEST='[{"filename":"terraform/resources/main.tf"}]'
MANIFEST='[{"filename":"terraform/resources/services/demo-api.json"}]'
FAILURES=0

review() {
  printf '[{"user":{"login":"%s"},"state":"%s","commit_id":"%s","submitted_at":"2026-12-22T10:00:00Z"}]' \
    "$1" "${2:-APPROVED}" "${3:-HEAD1}"
}

# check NAME EXPECT(apply|refuse) APPROVER_LIST AUTHOR COMMITS FILES REVIEWS [FAIL_ENDPOINT]
check() {
  export FIXTURES="$TEST_DIR/fixtures-$RANDOM"
  mkdir -p "$FIXTURES"
  printf '[{"number":80,"merged_at":"2026-12-22T11:00:00Z","merge_commit_sha":"%s","base":{"ref":"main"},"user":{"login":"%s"},"head":{"sha":"HEAD1"}}]' \
    "$GITHUB_SHA" "$4" > "$FIXTURES/prs.json"
  echo "$5" > "$FIXTURES/commits.json"
  echo "$6" > "$FIXTURES/files.json"
  echo "$7" > "$FIXTURES/reviews.json"
  echo '{"user":{"login":"Rowaida03"}}' > "$FIXTURES/issue.json"

  if (cd "$REPO" && APPROVER_LIST="$3" FAIL_ENDPOINT="${8:-}" bash "$SCRIPT") > "$FIXTURES/out.log" 2>&1; then
    result=apply
  else
    result=refuse
  fi

  if [[ "$result" == "$2" ]]; then
    echo "PASS: $1 ($result)"
  else
    echo "FAIL: $1 (expected $2, got $result)" >&2
    sed 's/^/    /' "$FIXTURES/out.log" >&2
    FAILURES=$((FAILURES + 1))
  fi
}

check "Agreed approver applies" apply "$LIST" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review EidAbokor1)"
check "Approver not on the list" refuse "EidAbokor1" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review j166a)"
check "Approver wrote a commit" refuse "$LIST" Rowaida03 '[{"author":{"login":"j166a"},"committer":{"login":"web-flow"}}]' "$NO_MANIFEST" "$(review j166a)"
check "Author approves own PR" refuse "$LIST" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review Rowaida03)"
check "Requester approves own manifest" refuse "$LIST" "linkly-bot[bot]" "$BOT_COMMITS" "$MANIFEST" "$(review Rowaida03)"
check "Other approver applies manifest" apply "$LIST" "linkly-bot[bot]" "$BOT_COMMITS" "$MANIFEST" "$(review EidAbokor1)"
check "Approval on an older commit" refuse "$LIST" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review EidAbokor1 APPROVED OLD1)"
check "Approval then changes requested" refuse "$LIST" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" \
  '[{"user":{"login":"EidAbokor1"},"state":"APPROVED","commit_id":"HEAD1","submitted_at":"2026-12-22T10:00:00Z"},{"user":{"login":"EidAbokor1"},"state":"CHANGES_REQUESTED","commit_id":"HEAD1","submitted_at":"2026-12-22T11:00:00Z"}]'
check "No approver list" refuse "" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review EidAbokor1)"
check "Approver list in other case" apply "eidabokor1" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review EidAbokor1)"

# API failures must block the apply, never skip a check.
check "Changed files cannot be read" refuse "$LIST" "linkly-bot[bot]" "$BOT_COMMITS" "$MANIFEST" "$(review Rowaida03)" files
check "Changed files cannot be read (other approver)" refuse "$LIST" "linkly-bot[bot]" "$BOT_COMMITS" "$MANIFEST" "$(review EidAbokor1)" files
check "Commits cannot be read" refuse "$LIST" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review EidAbokor1)" commits
check "Requester cannot be read" refuse "$LIST" "linkly-bot[bot]" "$BOT_COMMITS" "$MANIFEST" "$(review EidAbokor1)" issue
check "Reviews cannot be read" refuse "$LIST" Rowaida03 "$HUMAN_COMMITS" "$NO_MANIFEST" "$(review EidAbokor1)" reviews

if [[ "$FAILURES" -gt 0 ]]; then
  echo "$FAILURES test(s) failed." >&2
  exit 1
fi
echo "All approval checks passed."
