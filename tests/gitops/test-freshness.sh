#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT

CURRENT_SHA=$(printf '%040d' 1)
OLD_SHA=$(printf '%040d' 2)

cat > "$TEST_DIR/gh" <<'MOCK'
#!/usr/bin/env bash
case "$*" in
  *"/git/ref/heads/main"*)
    echo "$MOCK_MAIN_SHA"
    ;;
  *"/actions/runs/"*)
    echo 1
    ;;
  *"/actions/workflows/"*)
    if [[ "${MOCK_API_FAILURE:-0}" == 1 ]]; then exit 1; fi
    printf '%s\n' "${MOCK_RUNS:-7
8}"
    ;;
  *)
    exit 1
    ;;
esac
MOCK

chmod +x "$TEST_DIR/gh"

run_guard() {
  : > "$TEST_DIR/output"
  PATH="$TEST_DIR:$PATH" \
  GITHUB_OUTPUT="$TEST_DIR/output" \
  MOCK_MAIN_SHA="$CURRENT_SHA" \
  GITHUB_REPOSITORY="golden-path-teambravo/golden-path" \
  GITHUB_SHA="$1" \
  GITHUB_RUN_ID="123" \
  GITHUB_RUN_NUMBER="$2" \
  bash "$ROOT_DIR/scripts/check-gitops-freshness.sh"
}

run_guard "$CURRENT_SHA" 8
[[ "$(tail -n 1 "$TEST_DIR/output")" == 'fresh=true' ]]
echo "PASS: latest workflow run accepted"

printf 'newer-digest\n' > "$TEST_DIR/proposed-image"
cp "$TEST_DIR/proposed-image" "$TEST_DIR/before"

run_guard "$CURRENT_SHA" 7
if [[ "$(tail -n 1 "$TEST_DIR/output")" == 'fresh=true' ]]; then
  printf 'older-digest\n' > "$TEST_DIR/proposed-image"
  echo "FAIL: superseded workflow allowed a GitOps write"
  exit 1
fi
[[ "$(cat "$TEST_DIR/output")" == 'fresh=false' ]]

cmp "$TEST_DIR/before" "$TEST_DIR/proposed-image"
echo "PASS: superseded workflow skips cleanly and preserves proposed digest"

if run_guard "$OLD_SHA" 8; then
  echo "FAIL: outdated source commit accepted"
  exit 1
fi

echo "PASS: outdated source commit rejected"
[[ "$(cat "$TEST_DIR/output")" == 'fresh=false' ]]

if MOCK_API_FAILURE=1 run_guard "$CURRENT_SHA" 8; then
  echo "FAIL: API failure accepted"
  exit 1
fi
[[ "$(cat "$TEST_DIR/output")" == 'fresh=false' ]]
echo "PASS: API failure cannot enable a GitOps write"

if MOCK_RUNS=garbage run_guard "$CURRENT_SHA" 8; then
  echo "FAIL: malformed response accepted"
  exit 1
fi
[[ "$(cat "$TEST_DIR/output")" == 'fresh=false' ]]
echo "PASS: malformed response cannot enable a GitOps write"

if MOCK_RUNS=7 run_guard "$CURRENT_SHA" 8; then
  echo "FAIL: missing current run accepted"
  exit 1
fi
[[ "$(cat "$TEST_DIR/output")" == 'fresh=false' ]]
echo "PASS: missing current run fails closed"

echo "All freshness tests passed"
