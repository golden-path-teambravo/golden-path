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
    printf '7\n8\n'
    ;;
  *)
    exit 1
    ;;
esac
MOCK

chmod +x "$TEST_DIR/gh"

run_guard() {
  PATH="$TEST_DIR:$PATH" \
  MOCK_MAIN_SHA="$CURRENT_SHA" \
  GITHUB_REPOSITORY="golden-path-teambravo/golden-path" \
  GITHUB_SHA="$1" \
  GITHUB_RUN_ID="123" \
  GITHUB_RUN_NUMBER="$2" \
  bash "$ROOT_DIR/scripts/check-gitops-freshness.sh"
}

run_guard "$CURRENT_SHA" 8
echo "PASS: latest workflow run accepted"

printf 'newer-digest\n' > "$TEST_DIR/proposed-image"
cp "$TEST_DIR/proposed-image" "$TEST_DIR/before"

if run_guard "$CURRENT_SHA" 7; then
  printf 'older-digest\n' > "$TEST_DIR/proposed-image"
  echo "FAIL: older workflow run accepted"
  exit 1
fi

cmp "$TEST_DIR/before" "$TEST_DIR/proposed-image"
echo "PASS: older workflow rejected and proposed digest preserved"

if run_guard "$OLD_SHA" 8; then
  echo "FAIL: outdated source commit accepted"
  exit 1
fi

echo "PASS: outdated source commit rejected"
echo "All freshness tests passed"