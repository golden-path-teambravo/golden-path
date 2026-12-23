#!/usr/bin/env python3
"""Offline stand-in for the GitHub CLI used by test_resource_pr.sh.

Pull requests and issue comments live in JSON files under $MOCK_STATE; the
repository is the local bare repository $MOCK_REMOTE. No network is used.

Tokens: progress calls (issue comments) must use the workflow token and every
other call the platform App token, as in propose_resource_request.sh (#80). Each
call's token label, never its value, is appended to $MOCK_STATE/tokens.log.

Test controls (environment variables):
  MOCK_RACE_ON_LIST   script run once, after `gh pr list` has printed its result
  MOCK_RACE_ON_VIEW   script run once, before `gh pr view` prints its result
  MOCK_CREATE_TIMEOUT if set, `gh pr create` creates the PR and then fails
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ["MOCK_STATE"])
REMOTE = os.environ["MOCK_REMOTE"]
REPO = "golden-path-teambravo/golden-path"
BOT = "github-actions[bot]"

# Stand-ins for the two real tokens. Only their labels are ever logged.
TOKENS = {
    "mock-workflow-token-not-real": "workflow",
    "mock-app-token-not-real": "app",
}
PROGRESS_ENDPOINT = re.compile(
    rf"repos/{re.escape(REPO)}/issues/("
    r"[1-9][0-9]*/comments(\?per_page=100&page=[1-9][0-9]*)?"
    r"|comments/[1-9][0-9]*)"
)


def load(name, default):
    path = STATE / name
    return json.loads(path.read_text()) if path.exists() else default


def save(name, value):
    (STATE / name).write_text(json.dumps(value, indent=2))


def git(*args):
    return subprocess.run(
        ["git", "--git-dir", REMOTE, *args],
        capture_output=True, text=True, check=False,
    )


def option(args, name):
    return args[args.index(name) + 1]


def race(variable):
    script = os.environ.get(variable)
    flag = STATE / f"{variable}.done"
    if script and not flag.exists():
        flag.write_text("done")
        env = {k: v for k, v in os.environ.items() if not k.startswith("MOCK_RACE_")}
        env.pop("MOCK_CREATE_TIMEOUT", None)
        # A concurrent run is a separate job, starting with its own workflow token.
        env["GH_TOKEN"] = "mock-workflow-token-not-real"
        subprocess.run(["bash", script], env=env, check=True,
                       stdout=sys.stderr)


def live_details(pr):
    """Head commit and changed files as GitHub would report them."""
    if pr["state"] != "OPEN":
        return pr.get("headRefOid", ""), pr.get("files", [])
    head = git("rev-parse", "--verify", "-q", f"refs/heads/{pr['headRefName']}")
    if head.returncode != 0:
        return "", []
    oid = head.stdout.strip()
    files = git("diff", "--name-only", f"refs/heads/main...{oid}").stdout.split()
    return oid, files


def pr_list(args):
    head = option(args, "--head")
    pulls = [
        {k: pr[k] for k in ("url", "state", "body", "isCrossRepository")}
        for pr in load("prs.json", []) if pr["headRefName"] == head
    ]
    print(json.dumps(pulls))
    sys.stdout.flush()
    race("MOCK_RACE_ON_LIST")


def pr_create(args):
    head = option(args, "--head")
    prs = load("prs.json", [])
    if any(pr["headRefName"] == head and pr["state"] == "OPEN" for pr in prs):
        sys.exit("a pull request for branch already exists")
    if git("rev-parse", "--verify", "-q", f"refs/heads/{head}").returncode != 0:
        sys.exit("head branch does not exist")
    number = len(prs) + 1
    url = f"https://github.com/{REPO}/pull/{number}"
    prs.append({
        "number": number, "url": url, "state": "OPEN",
        "title": option(args, "--title"), "body": option(args, "--body"),
        "headRefName": head, "baseRefName": option(args, "--base"),
        "isCrossRepository": False,
    })
    save("prs.json", prs)
    if os.environ.get("MOCK_CREATE_TIMEOUT"):
        sys.exit("HTTP 504: gateway timeout")
    print(url)


def pr_view(args):
    url = args[2]
    race("MOCK_RACE_ON_VIEW")
    for pr in load("prs.json", []):
        if pr["url"] == url:
            oid, files = live_details(pr)
            print(json.dumps({
                "url": pr["url"], "state": pr["state"], "body": pr["body"],
                "headRefName": pr["headRefName"], "headRefOid": oid,
                "baseRefName": pr["baseRefName"],
                "isCrossRepository": pr["isCrossRepository"],
                "files": [{"path": name} for name in files],
            }))
            return
    sys.exit("no pull requests found")


def api(args):
    method, endpoint = args[2], args[3]
    comments = load("comments.json", [])
    prefix = f"repos/{REPO}/issues/"
    if method == "GET":
        issue = int(endpoint[len(prefix):].split("/", 1)[0])
        page = int(endpoint.rsplit("page=", 1)[1])
        mine = [c for c in comments if c["issue"] == issue]
        print(json.dumps(mine[(page - 1) * 100:page * 100]))
        return
    payload = json.loads(sys.stdin.read())
    if method == "POST":
        issue = int(endpoint[len(prefix):].split("/", 1)[0])
        comment = {"id": len(comments) + 1, "issue": issue,
                   "user": {"login": BOT}, "body": payload["body"]}
        comments.append(comment)
    elif method == "PATCH":
        comment_id = int(endpoint.rsplit("/", 1)[1])
        comment = next(c for c in comments if c["id"] == comment_id)
        comment["body"] = payload["body"]
    else:
        sys.exit("unexpected API method")
    save("comments.json", comments)
    print(json.dumps(comment))


def main():
    args = sys.argv[1:]
    with (STATE / "calls.log").open("a") as log:
        log.write(" ".join(args[:2]) + "\n")
    # As in propose_resource_request.sh (#80): progress reads and writes (issue
    # comments) use the workflow token; Git setup and pull requests use the
    # platform App token. Any other API call is not expected from this script.
    if args[:2] == ["api", "--method"]:
        if not PROGRESS_ENDPOINT.fullmatch(args[3]):
            sys.exit(f"mock gh: unexpected API endpoint {args[3]}")
        expected, operation = "workflow", f"api {args[2]}"
    else:
        expected, operation = "app", " ".join(args[:2])
    label = TOKENS.get(os.environ.get("GH_TOKEN", ""), "unknown")
    with (STATE / "tokens.log").open("a") as log:
        log.write(f"{label} {operation}\n")
    if label != expected:
        sys.exit(f"mock gh: {operation} needs the {expected} token, got the {label} token")
    command = " ".join(args[:2])
    if command == "auth setup-git":
        return
    if command == "pr list":
        return pr_list(args)
    if command == "pr create":
        return pr_create(args)
    if command == "pr view":
        return pr_view(args)
    if args[0] == "api" and args[1] == "--method":
        return api(args)
    sys.exit(f"mock gh: unsupported command {command}")


if __name__ == "__main__":
    main()
