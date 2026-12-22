#!/usr/bin/env bash
set -euo pipefail
ROOT=$(git rev-parse --show-toplevel)
source "$ROOT/scripts/provisioning/retry_http.sh"

TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT
mkdir "$TEST_DIR/bin"
export MOCK_RESPONSES="$TEST_DIR/responses"
export MOCK_CALLS="$TEST_DIR/calls"
export PATH="$TEST_DIR/bin:$PATH"

cat > "$TEST_DIR/bin/curl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo call >> "$MOCK_CALLS"
n=$(wc -l < "$MOCK_CALLS" | tr -d ' ')
response=$(sed -n "${n}p" "$MOCK_RESPONSES")
[[ -n "$response" ]]
case "$response" in
  exit:*) exit "${response#exit:}" ;;
  *) echo "$response" ;;
esac
EOF
# Avoid sleeping in a deterministic offline test.
printf '#!/usr/bin/env bash\nexit 0\n' > "$TEST_DIR/bin/sleep"
chmod +x "$TEST_DIR/bin/"*

check() {
  local expected="$1" attempts="$2"
  shift 2
  printf '%s\n' "$@" > "$MOCK_RESPONSES"
  : > "$MOCK_CALLS"
  [[ "$(retry_http_get)" == "$expected" ]]
  [[ "$(wc -l < "$MOCK_CALLS" | tr -d ' ')" == "$attempts" ]]
}

check 200 3 503 502 200
check 503 3 503 503 503
check 403 1 403
check 404 1 404
check 200 2 exit:28 200

printf '%s\n' exit:60 > "$MOCK_RESPONSES"
: > "$MOCK_CALLS"
if retry_http_get; then
  echo "FAIL: Permanent transport failure accepted." >&2
  exit 1
fi
[[ "$(wc -l < "$MOCK_CALLS" | tr -d ' ')" == 1 ]]
echo "PASS: Temporary HTTP/transport failures retry at most three times; permanent failures are not retried."
