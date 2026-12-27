#!/usr/bin/env python3
"""Refuses promotion unless the dev release passed its deploy check (TEAMBRAVO-116).

  GH_TOKEN=<token with checks:read on golden-path-gitops> \
  python3 scripts/promotion/require_deploy_check.py --team links --service hello-web \
      --verified-digest sha256:... --evidence <check run URL> --app-id <deploy verifier App ID> \
      --access-app-id <access verifier App ID>

Used by .github/workflows/promote-image.yml before the prod values change is
proposed. The deploy verifier (kubernetes/platform/deploy-verifier/README.md)
reports deploy-check/<team>/<service>/dev as a GitHub check run on each GitOps
release commit. Promotion is allowed only when all of these hold:

  - R is the latest commit on GitOps main that changed
    services/<team>/<service>/values-dev.yaml (an older release cannot be
    promoted while a newer one is deployed or still unverified)
  - exactly one check run named deploy-check/<team>/<service>/dev exists on R
    from the deploy verifier App (--app-id); runs from any other App are
    ignored, including the access verifier App (--access-app-id), whose key
    is held by a different runner. The two IDs must differ: a passing run from
    the access App, or from a workflow, can never authorise promotion
  - it is completed with conclusion success (not pending, failed, neutral,
    cancelled or timed out)
  - its external_id is deploy-check/<team>/<service>/dev/<R>/<verified digest>:
    the runner verified exactly this release and digest
  - --evidence is that check run's URL

promote_image.py separately checks that the verified digest is the dev
values digest on GitOps main. Exit codes: 0 allowed, 1 refused, 2 bad input.

One-click release (TEAMBRAVO-118): pass an empty --verified-digest and an
empty --evidence and the gate finds both itself, from the same passing check
run: the digest the verifier recorded in its external_id and the run's URL.
Every rule above still applies. With GITHUB_OUTPUT set, the allowed digest and
evidence are written there as verified_digest and verification_evidence, so
later workflow steps use exactly what the gate checked.
Nothing secret is printed; the token is read from GH_TOKEN only.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TEAMS = ("accounts", "analytics", "growth", "integrations", "links", "mobile")
RUN_URL_RE = re.compile(r"^https://github\.com/golden-path-teambravo/golden-path-gitops/runs/[1-9][0-9]*$")


class Refused(Exception):
    pass


def get(api, token, path, params):
    url = f"{api.rstrip('/')}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "X-GitHub-Api-Version": "2022-11-28",
                                               "Authorization": f"Bearer {token}",
                                               "User-Agent": "linkly-promotion-gate"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise Refused(f"GitHub {path} returned {e.code}; is checks:read granted to the promotion token?") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Refused(f"GitHub {path} failed: {type(e).__name__}") from None


def check(api, token, repo, team, service, digest, evidence, app_id):
    """(check run URL, verified digest); Refused with the reason otherwise.

    An empty digest and evidence mean: use what the passing run verified."""
    path = f"services/{team}/{service}/values-dev.yaml"
    commits = get(api, token, f"/repos/{repo}/commits", {"sha": "main", "path": path, "per_page": 1})
    if not commits or not SHA_RE.match(str(commits[0].get("sha", ""))):
        raise Refused(f"no commit on GitOps main changes {path}")
    release = commits[0]["sha"]
    name = f"deploy-check/{team}/{service}/dev"
    data = get(api, token, f"/repos/{repo}/commits/{release}/check-runs",
               {"check_name": name, "filter": "all", "app_id": app_id, "per_page": 100})
    runs = [r for r in data.get("check_runs") or [] if r.get("name") == name and r.get("head_sha") == release
            and str((r.get("app") or {}).get("id")) == app_id]
    where = f"{name} on the latest dev release {release}"
    if not runs:
        raise Refused(f"{where}: no check run from the deploy verifier yet; wait for it, or check that the "
                      "verifier is installed")
    if len(runs) > 1:
        raise Refused(f"{where}: {len(runs)} check runs exist; a person must look at the verifier")
    run = runs[0]
    if run.get("status") != "completed":
        raise Refused(f"{where} is still {run.get('status')}: {run.get('html_url')}")
    if run.get("conclusion") != "success":
        raise Refused(f"{where} concluded {run.get('conclusion')}: {run.get('html_url')}")
    if not digest:
        # The verifier records the release and digest it checked; take the digest from there.
        prefix = f"{name}/{release}/"
        recorded = str(run.get("external_id") or "")
        if not recorded.startswith(prefix) or not DIGEST_RE.match(recorded[len(prefix):]):
            raise Refused(f"{where} does not record a verified digest for this release")
        digest = recorded[len(prefix):]
    expected = f"{name}/{release}/{digest}"
    if run.get("external_id") != expected:
        raise Refused(f"{where} verified {run.get('external_id')!r}, not {expected!r}: the requested digest "
                      "is not the one verified in dev")
    if not RUN_URL_RE.match(str(run.get("html_url"))):
        raise Refused(f"{where} has an unexpected check run URL")
    if evidence and evidence != run.get("html_url"):
        raise Refused(f"verification_evidence must be the passing check run, {run.get('html_url')}")
    return run["html_url"], digest


def main(argv):
    ap = argparse.ArgumentParser(description="Refuse promotion unless the dev release passed its deploy check.")
    ap.add_argument("--team", required=True, choices=TEAMS)
    ap.add_argument("--service", required=True)
    ap.add_argument("--verified-digest", required=True)
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--app-id", required=True, help="the deploy verifier GitHub App's ID")
    ap.add_argument("--access-app-id", required=True,
                    help="the access verifier GitHub App's ID; never trusted, only checked to differ")
    ap.add_argument("--gitops-repo", default="golden-path-teambravo/golden-path-gitops")
    ap.add_argument("--api", default="https://api.github.com")
    args = ap.parse_args(argv[1:])
    token = os.environ.get("GH_TOKEN", "")
    problems = []
    if not NAME_RE.match(args.service):
        problems.append("--service must be a DNS label")
    if bool(args.verified_digest) != bool(args.evidence):
        problems.append("give both --verified-digest and --evidence, or leave both empty to use the "
                        "latest dev release that passed its deploy check")
    elif args.verified_digest and not DIGEST_RE.match(args.verified_digest):
        problems.append("--verified-digest must be sha256:<64 lowercase hex>")
    if not re.fullmatch(r"[1-9][0-9]*", args.app_id):
        problems.append("--app-id must be the deploy verifier App ID (set vars.DEPLOY_VERIFIER_APP_ID)")
    if not re.fullmatch(r"[1-9][0-9]*", args.access_app_id):
        problems.append("--access-app-id must be the access verifier App ID (set vars.ACCESS_VERIFIER_APP_ID)")
    elif args.access_app_id == args.app_id:
        problems.append("DEPLOY_VERIFIER_APP_ID and ACCESS_VERIFIER_APP_ID must name separate GitHub Apps")
    if not token:
        problems.append("GH_TOKEN is not set")
    if problems:
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        return 2
    try:
        url, digest = check(args.api, token, args.gitops_repo, args.team, args.service, args.verified_digest,
                            args.evidence, args.app_id)
    except Refused as e:
        # One line: text from the API can never start another workflow command.
        print("::error::Promotion refused: " + " ".join(str(e).split()))
        return 1
    print(f"Deploy check passed for {args.team}/{args.service} in dev with {digest}: {url}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        # Both values matched strict patterns above, so neither can carry a newline.
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"verified_digest={digest}\nverification_evidence={url}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
