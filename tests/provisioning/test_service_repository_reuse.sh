#!/usr/bin/env bash
# Exercise the real repository creation step twice using an offline API double.
set -euo pipefail

ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT"
TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT

export RUNNER_TEMP="$TEST_DIR"
export ORG=golden-path-teambravo ISSUE=70 SERVICE=ticket70-repo-test
export API=https://api.github.com TOKEN=offline-test-token PROGRESS_TOKEN=offline-test-token
export MOCK_REPO="$TEST_DIR/repo.json"
export MOCK_POSTS="$TEST_DIR/posts"
mkdir "$TEST_DIR/bin"

python3 - "$TEST_DIR/create.sh" <<'PY'
import sys
from pathlib import Path
import yaml

workflow = yaml.safe_load(Path(".github/workflows/service-repository.yml").read_text())
step = next(s for s in workflow["jobs"]["create"]["steps"] if s.get("name") == "Create Repository")
Path(sys.argv[1]).write_text(step["run"])
PY

cat > "$TEST_DIR/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1 $2 $3" == "api --method GET" ]]
[[ "$4" == "repos/$ORG/golden-path/issues/$ISSUE/comments?per_page=100&page=1" ]]
echo '[]'
EOF

cat > "$TEST_DIR/bin/curl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
method=GET
output=""
body=""
url=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -X) method="$2"; shift ;;
    -o) output="$2"; shift ;;
    --data) body="$2"; shift ;;
    -H|-w) shift ;;
    https://*) url="$1" ;;
  esac
  shift
done
case "$method" in
  GET)
    [[ "$url" == "$API/repos/$ORG/$SERVICE" ]]
    if [[ -e "$MOCK_REPO" ]]; then
      cp "$MOCK_REPO" "$output"
      echo 200
    else
      echo '{}' > "$output"
      echo 404
    fi
    ;;
  POST)
    [[ "$url" == "$API/orgs/$ORG/repos" && ! -e "$MOCK_REPO" ]]
    jq -e --arg service "$SERVICE" --arg description "Created by service request #$ISSUE" '
      .name == $service and .description == $description and .private == true
    ' <<< "$body" >/dev/null
    printf '%s\n' "$body" > "$MOCK_REPO"
    cp "$MOCK_REPO" "$output"
    echo POST >> "$MOCK_POSTS"
    if [[ "${MOCK_AMBIGUOUS_POST:-false}" == true ]]; then
      # GitHub created the repository, but the response reports a server error.
      echo 503
    else
      echo 201
    fi
    ;;
  *) exit 1 ;;
esac
EOF

chmod +x "$TEST_DIR/bin/"*
export PATH="$TEST_DIR/bin:$PATH"

bash "$TEST_DIR/create.sh"
bash "$TEST_DIR/create.sh"
[[ "$(cat "$MOCK_POSTS")" == "POST" ]]
echo "PASS: Two runs attempted exactly one service repository creation."

# Another issue must not claim the repository already created for this issue.
export ISSUE=71
if bash "$TEST_DIR/create.sh" > "$TEST_DIR/conflict.log" 2>&1; then
  echo "FAIL: Repository belonging to another request was accepted." >&2
  exit 1
fi
grep -F 'Existing repository belongs to a different request' "$TEST_DIR/conflict.log"
[[ "$(cat "$MOCK_POSTS")" == "POST" ]]
echo "PASS: Repository belonging to another request rejected."

# A transient POST error may conceal successful creation. Recheck before retry.
export ISSUE=70 SERVICE=ticket71-ambiguous-test
export MOCK_REPO="$TEST_DIR/ambiguous-repo.json"
export MOCK_POSTS="$TEST_DIR/ambiguous-posts"
export MOCK_AMBIGUOUS_POST=true
bash "$TEST_DIR/create.sh"
[[ "$(cat "$MOCK_POSTS")" == "POST" ]]
echo "PASS: Ambiguous repository creation recovered without a second POST."
