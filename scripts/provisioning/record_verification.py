"""Report the in-cluster release checks on the original service request (TEAMBRAVO-116, 117).

Run by .github/workflows/record-verification.yml from the repository root:
  GITOPS_TOKEN=<checks:read on golden-path-gitops> GH_TOKEN=<GITHUB_TOKEN> \
  DEPLOY_VERIFIER_APP_ID=<App ID> ACCESS_VERIFIER_APP_ID=<App ID> \
  python3 -B -m scripts.provisioning.record_verification

For each approved resource request in terraform/resources/services/*.json that
names its request issue, and each of its environments, it reads the deploy
verifier's check runs on the latest GitOps release of that service
(kubernetes/platform/deploy-verifier/README.md):

  - a passing deploy-check records the progress step deployment_verified
  - a completed access-check (pass or fail) is posted once on the request
    issue with its result; a passing one records access_verified

Progress records successes only, each step once, and never overwrites a step
(request_progress.record_success). Each kind of check run counts only from
the App whose runner reports it: deploy-check from DEPLOY_VERIFIER_APP_ID,
access-check from ACCESS_VERIFIER_APP_ID (two separate GitHub Apps, each key
held by one runner). A run from the other App, or any other, is ignored. Issue comments are written with the workflow's GITHUB_TOKEN, so they
come from github-actions[bot] like the rest of the request's progress.
"""

import base64
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

from scripts.provisioning import app_url, request_progress, request_status
from scripts.provisioning.gitops_values import service_host
from scripts.provisioning.request_progress import BOT_LOGIN, REPOSITORY, github_api

GITOPS = "golden-path-teambravo/golden-path-gitops"
REQUESTS = Path(__file__).resolve().parents[2] / "terraform" / "resources" / "services"
TEAMS = ("accounts", "analytics", "growth", "integrations", "links", "mobile")
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
RUN_URL = re.compile(r"^https://github\.com/golden-path-teambravo/golden-path-gitops/runs/[1-9][0-9]*$")
ACCESS_MARKER = "<!-- linkly-access-check:{id} -->"
MONITORING_MARKER = "<!-- linkly-monitoring-check:{id} -->"
COMMENT_LIMIT = 60000
# How long after a passing deploy check a web service's URL may keep waiting
# for DNS, its certificate or routing before the request shows a failure.
URL_WAIT_SECONDS = 1800


class GitOps:
    """Read-only access to the verifier's check runs on golden-path-gitops."""

    def __init__(self, token, deploy_app_id, access_app_id, api="https://api.github.com"):
        if str(deploy_app_id) == str(access_app_id):
            raise ValueError("DEPLOY_VERIFIER_APP_ID and ACCESS_VERIFIER_APP_ID must name separate GitHub Apps")
        self.token, self.api = token, api.rstrip("/")
        self.app_ids = {
            "deploy-check": str(deploy_app_id),
            "access-check": str(access_app_id),
            "monitoring-check": str(access_app_id),
        }

    def get(self, path, params):
        url = f"{self.api}{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "X-GitHub-Api-Version": "2022-11-28",
                                                   "Authorization": f"Bearer {self.token}",
                                                   "User-Agent": "linkly-record-verification"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GitHub {path} returned {e.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise RuntimeError(f"GitHub {path} failed: {type(e).__name__}") from None

    def latest_release(self, team, service, env):
        commits = self.get(f"/repos/{GITOPS}/commits", {"sha": "main", "per_page": 1,
                                                        "path": f"services/{team}/{service}/values-{env}.yaml"})
        sha = str((commits or [{}])[0].get("sha", "")) if commits else ""
        return sha if SHA_RE.match(sha) else None

    def values(self, team, service, env, release):
        """The service's GitOps values at the release commit."""
        data = self.get(f"/repos/{GITOPS}/contents/services/{team}/{service}/values-{env}.yaml", {"ref": release})
        values = yaml.safe_load(base64.b64decode(data["content"]).decode("utf-8"))
        return values if isinstance(values, dict) else {}

    def run(self, kind, team, service, env, release):
        """The one completed check run of this kind from the App that reports it, or None."""
        app_id = self.app_ids[kind]
        name = f"{kind}/{team}/{service}/{env}"
        data = self.get(f"/repos/{GITOPS}/commits/{release}/check-runs",
                        {"check_name": name, "filter": "all", "app_id": app_id, "per_page": 100})
        runs = [r for r in data.get("check_runs") or [] if r.get("name") == name and r.get("head_sha") == release
                and str((r.get("app") or {}).get("id")) == app_id and RUN_URL.match(str(r.get("html_url")))]
        if len(runs) != 1 or runs[0].get("status") != "completed":
            return None  # none yet, still running, or a conflict the verifier leaves for a person
        return runs[0]


def web_host(values, service, team, env):
    """The service's own public host if its values route exactly that host, else None.

    Workers (no Ingress) and anything other than the owned host are skipped, so
    only <service>.<squad>[.dev].<domain> is ever checked or published.
    """
    ingress = values.get("ingress") if isinstance(values, dict) else None
    if not isinstance(ingress, dict) or ingress.get("enabled") is not True:
        return None
    hosts = [h.get("host") for h in ingress.get("hosts") or [] if isinstance(h, dict)]
    expected = service_host(service, team, env)
    return expected if hosts == [expected] else None


def seconds_since(timestamp, now):
    """Seconds since a GitHub ISO timestamp; unknown times count as just now."""
    try:
        then = datetime.datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    except ValueError:
        return 0
    return (now - then).total_seconds()


def load_requests(folder=REQUESTS):
    """{service: (team, [environments], issue)} for valid requests that name their issue."""
    out = {}
    for path in sorted(folder.glob("*.json")):
        service = path.stem
        try:
            request = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print(f"skipping {path.name}: not valid JSON")
            continue
        issue = request.get("request_issue") if isinstance(request, dict) else None
        envs = request.get("environments") if isinstance(request, dict) else None
        if not (NAME_RE.match(service) and request.get("team") in TEAMS and envs in (["dev"], ["dev", "prod"])
                and isinstance(issue, int) and not isinstance(issue, bool) and issue >= 1):
            continue
        out[service] = (request["team"], envs, issue)
    return out


def bot_comments(issue):
    comments, page = [], 1
    while True:
        batch = github_api(f"repos/{REPOSITORY}/issues/{issue}/comments?per_page=100&page={page}")
        comments += [c for c in batch if (c.get("user") or {}).get("login") == BOT_LOGIN]
        if len(batch) < 100:
            return comments
        page += 1


def access_comment(run, team, service, env, release):
    passed = run.get("conclusion") == "success"
    summary = str((run.get("output") or {}).get("summary") or "")
    body = "\n".join([
        ACCESS_MARKER.format(id=int(run["id"])),
        f"## AWS access check: {'passed' if passed else 'failed'}",
        "",
        f"`{team}/{service}` in **{env}**, GitOps release "
        f"[`{release[:12]}`](https://github.com/{GITOPS}/commit/{release}). "
        f"[Check run]({run['html_url']}) (TEAMBRAVO-117).",
        "",
        summary,
    ])
    return body[:COMMENT_LIMIT]


def monitoring_comment(run, team, service, env, release):
    """Report monitoring results and a service-filtered dashboard."""
    passed = run.get("conclusion") == "success"
    summary = str((run.get("output") or {}).get("summary") or "")

    params = urllib.parse.urlencode({
        "var-team": team,
        "var-environment": env,
        "var-namespace": f"{team}-{env}",
        "var-service": service,
    })

    dashboard = (
        "http://localhost:3000/d/linkly-service-overview?"
        + params
    )

    body = "\n".join([
        MONITORING_MARKER.format(id=int(run["id"])),
        f"## Monitoring check: {'passed' if passed else 'failed'}",
        "",
        f"`{team}/{service}` in **{env}**, GitOps release "
        f"[`{release[:12]}`](https://github.com/{GITOPS}/commit/{release}). "
        f"[Check run]({run['html_url']}) (TEAMBRAVO-122).",
        "",
        f"[Open service dashboard]({dashboard})",
        "",
        "Grafana requires an authorised local port-forward to port 3000.",
        "",
        summary,
    ])

    return body[:COMMENT_LIMIT]


def record(gitops, requests, run_id, check_url=app_url.check, now=None):
    """Report every new result; returns the number of changes made."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    changes = 0
    for service, (team, envs, issue) in sorted(requests.items()):
        done = {s for s, e in request_progress.read_progress(issue)["steps"].items() if e["status"] == "succeeded"}
        posted = None
        touched = False
        monitoring_touched = False
        waiting = []  # (reason, too late) for web URLs that do not work yet, dev first
        for env in envs:
            release = gitops.latest_release(team, service, env)
            if not release:
                continue
            deploy = gitops.run("deploy-check", team, service, env, release)
            if deploy and deploy.get("conclusion") == "success" and "deployment_verified" not in done:
                request_progress.record_success(issue, "deployment_verified", deploy["html_url"])
                done.add("deployment_verified")
                touched = True
            url_step = f"{env}_url_ready"
            if deploy and deploy.get("conclusion") == "success" and url_step not in done:
                # TEAMBRAVO-121: after the release is verified in the cluster,
                # check its public URL from outside and publish it once it works.
                try:
                    host = web_host(gitops.values(team, service, env, release), service, team, env)
                except (RuntimeError, KeyError, ValueError, yaml.YAMLError):
                    print(f"{service}: {env} values could not be read; URL not checked")
                    host = None
                if host:
                    problem = check_url(host)
                    if problem is None:
                        request_progress.record_success(issue, url_step, f"https://{host}/")
                        done.add(url_step)
                        touched = True
                    else:
                        late = seconds_since(deploy.get("completed_at"), now) >= URL_WAIT_SECONDS
                        waiting.append((f"url_{problem}", late))
            access = gitops.run("access-check", team, service, env, release)
            if access and access.get("conclusion") in ("success", "failure"):
                if posted is None:
                    posted = {c.get("body", "").split("\n", 1)[0] for c in bot_comments(issue)}
                marker = ACCESS_MARKER.format(id=int(access["id"]))
                if marker not in posted:
                    github_api(f"repos/{REPOSITORY}/issues/{issue}/comments", method="POST",
                               payload={"body": access_comment(access, team, service, env, release)})
                    posted.add(marker)
                    touched = True
                if access["conclusion"] == "success" and "access_verified" not in done:
                    request_progress.record_success(issue, "access_verified", access["html_url"])
                    done.add("access_verified")
                    touched = True
            monitoring = gitops.run(
                "monitoring-check", team, service, env, release
            )
            if monitoring and monitoring.get("conclusion") in (
                "success", "failure"
            ):
                if posted is None:
                    posted = {
                        c.get("body", "").split("\n", 1)[0]
                        for c in bot_comments(issue)
                    }

                marker = MONITORING_MARKER.format(
                    id=int(monitoring["id"])
                )

                if marker not in posted:
                    github_api(
                        f"repos/{REPOSITORY}/issues/{issue}/comments",
                        method="POST",
                        payload={
                            "body": monitoring_comment(
                                monitoring, team, service, env, release
                            )
                        },
                    )
                    posted.add(marker)
                    monitoring_touched = True

        if touched or monitoring_touched:
            changes += 1
            print(f"{service}: reported on #{issue}")
        if touched or waiting:
            try:
                if waiting and waiting[0][1]:
                    request_status.update_status(issue, "verification", "failure", waiting[0][0], run_id)
                elif waiting:
                    request_status.update_status(issue, "verification", "in_progress", "verification", run_id,
                                                 waiting=waiting[0][0])
                else:
                    request_status.update_status(issue, "verification", "success", "verification", run_id)
            except ValueError as e:
                # Requests from before request status comments existed keep their progress record only.
                print(f"{service}: status comment not updated ({e})")
    return changes


def main():
    token, run_id = os.environ.get("GITOPS_TOKEN", ""), os.environ.get("GITHUB_RUN_ID", "")
    deploy_app = os.environ.get("DEPLOY_VERIFIER_APP_ID", "")
    access_app = os.environ.get("ACCESS_VERIFIER_APP_ID", "")
    if not token or not all(re.fullmatch(r"[1-9][0-9]*", v) for v in (deploy_app, access_app, run_id)):
        print("error: GITOPS_TOKEN, DEPLOY_VERIFIER_APP_ID, ACCESS_VERIFIER_APP_ID and GITHUB_RUN_ID must be set",
              file=sys.stderr)
        return 2
    if deploy_app == access_app:
        print("error: DEPLOY_VERIFIER_APP_ID and ACCESS_VERIFIER_APP_ID must name separate GitHub Apps",
              file=sys.stderr)
        return 2
    if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY:
        print("error: runs only in the golden-path repository", file=sys.stderr)
        return 2
    try:
        changes = record(GitOps(token, deploy_app, access_app), load_requests(), run_id)
    except (RuntimeError, ValueError, KeyError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except request_progress.subprocess.CalledProcessError:
        print("error: a GitHub issue request failed", file=sys.stderr)
        return 1
    print(f"{changes} request(s) updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
