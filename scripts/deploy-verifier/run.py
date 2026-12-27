#!/usr/bin/env python3
"""In-cluster runner for the automatic release checks (TEAMBRAVO-116, 117).

Runs from the CronJobs in the deploy-verifier namespace; see
kubernetes/platform/deploy-verifier/README.md for the design and operation.

  run.py deploy   as ServiceAccount deploy-verifier (read-only access). For
                  every release, a commit on GitOps main that changes
                  services/<team>/<service>/values-<env>.yaml, it runs
                  scripts/verify_deployment.py --expected-revision <commit>
                  and reports the check run deploy-check/<team>/<service>/<env>
                  on that commit.
  run.py access   as ServiceAccount access-verifier (Jobs in squad namespaces
                  only). After a release's deploy-check passed, for services
                  whose resource request has a queue or bucket, it runs
                  scripts/verify_service_access.py once and reports the check
                  run access-check/<team>/<service>/<env> on that commit.

The results are GitHub check runs. Each runner has its own GitHub App and
mounts only that App's key: deploy-check runs come from linkly-deploy-verifier
(DEPLOY_VERIFIER_APP_ID), access-check runs from linkly-access-verifier
(ACCESS_VERIFIER_APP_ID). Consumers trust a run only from the App that is
meant to create it, so neither runner can make the other's results. This is the
contract that the promotion gate and the request-issue reporting (separate
changes) rely on:

  name         deploy-check/<team>/<service>/<env>, access-check/...
  head_sha     the release commit R (the latest commit to that values file)
  external_id  deploy-check/<team>/<service>/<env>/<R>[/<digest> on success]
               access-check/<team>/<service>/<env>/<R>
  conclusion   success only if the tool passed for R within the deadline

Every release gets a pass or fail: every commit on GitOps main since
COVERAGE_SINCE that changes a values file, also those made while the verifier
was not running, gets exactly one check run per values file it changes. The
ConfigMap deploy-verifier-progress records how far that is done, so a run only
looks at newer releases, the latest release of every values file, and the few
older ones still open; if it is lost (a new cluster), the next runs work
through the backlog again from COVERAGE_SINCE, LOOKUP_BUDGET seconds at a time,
latest releases first. A release that was replaced before it
was verified fails ("superseded"): it was never shown to work. A Kubernetes
Lease plus the CronJob's concurrencyPolicy Forbid keep runs from overlapping;
a run never creates a second check run for a release, and a completed check
run is never changed.

Deadline: a release must pass within DEADLINE seconds of the start of the first
Argo CD sync that contains it (or of the verifier's installation, if later).
The clock is written to the check run's started_at when verification begins
and is never moved later, even if Argo CD's history no longer shows the sync
or the verifier is installed again. An automatically synced application that
has not started such a sync within AWAIT_SYNC seconds of the release (or the
installation) fails. A manually synced (prod) release waits, queued, until
someone syncs it, also while its Application does not exist yet. Each attempt
gets only the time left before the deadline, so a pass is never reported after
it.

Nothing secret is printed: the App key is read from the mounted Secret, tokens
stay in memory and reach git only through environment variables.
"""

import base64
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import github_app  # noqa: E402

SQUADS = ("accounts", "analytics", "growth", "integrations", "links", "mobile")
SQUAD_NAMESPACES = tuple(f"{s}-{e}" for s in SQUADS for e in ("dev", "prod"))
VALUES_RE = re.compile(r"^services/(accounts|analytics|growth|integrations|links|mobile)/"
                       r"([a-z0-9]([-a-z0-9]*[a-z0-9])?)/values-(dev|prod)\.yaml$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
CANARY = "access-test"

DEADLINE = 600         # seconds from the sync start for a passing result
AWAIT_SYNC = 900       # seconds an automated application may take to start syncing a release
RUN_BUDGET = 180       # seconds from the run's start by which every attempt ends (the CronJob allows 240)
MIN_ATTEMPT = 20       # an attempt with less time left is not started
ACCESS_TIMEOUT = 200   # seconds each access Job may take
MONITORING_TIMEOUT = 150
MONITORING_BATCH_SIZE = 3

ACCESS_STALE = 900     # an access check still in progress after this was interrupted: run it again
ACCESS_START_BUDGET = 360  # no new access check starts this long after the run began (the CronJob allows 840)
COVERAGE_SINCE = 1798243200  # 2026-12-26T00:00:00Z: every release from then on gets a check run
LOOKUP_BUDGET = 30     # seconds a run spends on older releases before it verifies the latest ones
PROGRESS = "deploy-verifier-progress"  # ConfigMap: how far every release has a result
LEASE_SECONDS = {"deploy": 300, "access": 900}
OUTPUT_LIMIT = 60000   # GitHub allows 65535 characters per output field

GITOPS_PERMISSIONS = {"checks": "write", "contents": "read"}
PLATFORM_PERMISSIONS = {"contents": "read"}


class Error(Exception):
    pass


# --- configuration -----------------------------------------------------------------
class Config:
    def __init__(self, env=os.environ):
        self.gitops_repo = env.get("GITOPS_REPO", "golden-path-teambravo/golden-path-gitops")
        self.platform_repo = env.get("PLATFORM_REPO", "golden-path-teambravo/golden-path")
        self.api = env.get("GITHUB_API", github_app.API)
        self.git_base = env.get("GITHUB_GIT_BASE", "https://github.com")
        self.secret_dir = env.get("GITHUB_APP_DIR", "/secrets/github-app")
        self.code_dir = env.get("CODE_DIR", "/opt/gp")
        self.work_dir = env.get("WORK_DIR", "/work")
        self.kubectl = env.get("KUBECTL", "kubectl")
        self.pod = env.get("POD_NAME", "")
        self.python = env.get("PYTHON", sys.executable)
        try:
            self.installed_at = int(env.get("INSTALLED_AT", ""))
        except ValueError:
            raise Error("INSTALLED_AT must be the installation time in seconds since the epoch") from None
        if not self.pod:
            raise Error("POD_NAME is not set")
        # Both IDs are public settings: each runner needs its own, and the access
        # runner needs the deploy App's to tell real deploy-check results apart.
        self.app_ids = {}
        for mode, var in (("deploy", "DEPLOY_VERIFIER_APP_ID"), ("access", "ACCESS_VERIFIER_APP_ID")):
            value = env.get(var, "")
            if not value.isdigit():
                raise Error(f"{var} must be the GitHub App ID")
            self.app_ids[mode] = value
        if self.app_ids["deploy"] == self.app_ids["access"]:
            raise Error("the deploy and access runners must use separate GitHub Apps")

    def app(self, mode):
        """(App ID, private key) for this runner: its own ID and the one key its pod mounts."""
        try:
            with open(os.path.join(self.secret_dir, "private-key.pem"), encoding="utf-8") as fh:
                key = github_app.load_private_key(fh.read())
        except (OSError, ValueError) as e:
            raise Error(f"cannot read the GitHub App key: {type(e).__name__}") from None
        return self.app_ids[mode], key


def now():
    return time.time()


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value):
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def log(message):
    print(f"{iso(now())} {message}", flush=True)


# --- Kubernetes ----------------------------------------------------------------------
def kubectl(cfg, *argv, stdin=None, check=True, timeout=60):
    p = subprocess.run([cfg.kubectl, *argv], input=stdin, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        last = (p.stderr.strip().splitlines() or ["no output"])[-1]
        raise Error(f"kubectl {' '.join(argv[:4])} failed: {last[:300]}")
    return p


def micro(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def acquire_lease(cfg, name, seconds):
    """True if this pod now holds the Lease; False if another live run holds it."""
    p = kubectl(cfg, "-n", "deploy-verifier", "get", "lease", name, "-o", "json", check=False)
    t = now()
    spec = {"holderIdentity": cfg.pod, "leaseDurationSeconds": seconds,
            "acquireTime": micro(t), "renewTime": micro(t)}
    if p.returncode:
        if "NotFound" not in p.stderr:
            raise Error(f"cannot read Lease {name}: {p.stderr.strip()[-200:]}")
        lease = {"apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
                 "metadata": {"name": name, "namespace": "deploy-verifier"}, "spec": spec}
        return kubectl(cfg, "create", "-f", "-", stdin=json.dumps(lease), check=False).returncode == 0
    lease = json.loads(p.stdout)
    held = lease.get("spec") or {}
    renewed = parse_time(held.get("renewTime")) or 0
    if held.get("holderIdentity") and held["holderIdentity"] != cfg.pod and \
            renewed + int(held.get("leaseDurationSeconds") or 0) > t:
        return False
    lease["spec"] = spec
    # replace sends the resourceVersion read above: a concurrent change makes it fail.
    return kubectl(cfg, "replace", "-f", "-", stdin=json.dumps(lease), check=False).returncode == 0


def release_lease(cfg, name):
    p = kubectl(cfg, "-n", "deploy-verifier", "get", "lease", name, "-o", "json", check=False)
    if p.returncode:
        return
    lease = json.loads(p.stdout)
    if (lease.get("spec") or {}).get("holderIdentity") == cfg.pod:
        lease["spec"]["holderIdentity"] = ""
        kubectl(cfg, "replace", "-f", "-", stdin=json.dumps(lease), check=False)


# --- git -----------------------------------------------------------------------------
def git(*argv, cwd=None, env=None, check=True):
    p = subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True, timeout=120,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})})
    if check and p.returncode:
        raise Error(f"git {argv[0]} failed: {p.stderr.strip()[-300:]}")
    return p


def clone(cfg, token, repository, dest):
    """A no-checkout clone; the token reaches git only through its environment."""
    header = "AUTHORIZATION: basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{cfg.git_base}/.extraheader",
           "GIT_CONFIG_VALUE_0": header}
    git("clone", "--quiet", "--no-checkout", f"{cfg.git_base}/{repository}.git", dest, env=env)
    return dest


def values_key(path):
    m = VALUES_RE.match(path)
    return (m.group(1), m.group(2), m.group(4)) if m else None


def latest_releases(repo):
    """{(team, service, env): (sha, commit time)}: the latest release of every values file on main."""
    out = {}
    for path in git("ls-tree", "-r", "--name-only", "main", "--", "services", cwd=repo).stdout.split():
        key = values_key(path)
        if not key:
            continue
        line = git("log", "--first-parent", "-1", "--format=%H %ct", "main", "--", path, cwd=repo).stdout.split()
        if len(line) == 2:
            out[key] = (line[0], int(line[1]))
    return out


def releases_after(repo, watermark, since):
    """[(sha, commit time, [keys])], oldest first: the first-parent commits on main that
    change values files, after watermark (or, without one, committed at or after since)."""
    out = git("log", "--first-parent", "--reverse", "--format=@%H %ct", "--name-status", "--no-renames",
              f"{watermark}..main" if watermark else "main", "--", "services", cwd=repo).stdout
    commits = []
    for line in out.splitlines():
        if line.startswith("@"):
            sha, ts = line[1:].split()
            commits.append((sha, int(ts), []))
        elif line.strip() and commits:
            status, _, path = line.partition("\t")
            key = values_key(path.strip())
            # Removing a values file is not a release.
            if key and status != "D" and key not in commits[-1][2]:
                commits[-1][2].append(key)
    return [c for c in commits if c[2] and (watermark or c[1] >= since)]


def read_progress(cfg, contains, head):
    """(ConfigMap or None, watermark or None, [(sha, key, commit time)] still open at or before it)."""
    p = kubectl(cfg, "-n", "deploy-verifier", "get", "configmap", PROGRESS, "-o", "json", check=False)
    if p.returncode:
        if "NotFound" not in p.stderr:
            raise Error(f"cannot read ConfigMap {PROGRESS}: {p.stderr.strip()[-200:]}")
        log(f"ConfigMap {PROGRESS} is missing (run the bootstrap): every release since COVERAGE_SINCE is looked at")
        return None, None, []
    obj = json.loads(p.stdout)
    try:
        state = json.loads((obj.get("data") or {}).get("state") or "{}")
    except ValueError:
        state = {}
    if not isinstance(state, dict) or state.get("repository") != cfg.gitops_repo:
        return obj, None, []
    watermark = state.get("watermark")
    if not (SHA_RE.match(str(watermark)) and contains(watermark, head)):
        watermark = None  # none yet, or not on main any more: start again from COVERAGE_SINCE
    pending = []
    for entry in state.get("pending") or []:
        if isinstance(entry, list) and len(entry) == 5 and SHA_RE.match(str(entry[0])) and \
                contains(entry[0], head) and values_key(f"services/{entry[1]}/{entry[2]}/values-{entry[3]}.yaml") \
                and isinstance(entry[4], int):
            pending.append((entry[0], (entry[1], entry[2], entry[3]), entry[4]))
    return obj, watermark, pending


def write_progress(cfg, obj, watermark, pending):
    if obj is None:
        return  # created only by the bootstrap; the runner may not create ConfigMaps
    obj["data"] = {"state": json.dumps({"repository": cfg.gitops_repo, "watermark": watermark,
                                        "pending": [[sha, *key, ts] for sha, key, ts in pending]}, sort_keys=True)}
    # replace sends the resourceVersion read at the start: a concurrent change makes it fail.
    p = kubectl(cfg, "replace", "-f", "-", stdin=json.dumps(obj), check=False)
    if p.returncode:
        log(f"could not record progress in {PROGRESS}; the next run looks at these releases again")


def advance(watermark, pending, backlog, looked, completed):
    """The new watermark and open list.

    The watermark moves past every backlog commit whose releases were all looked at
    in this run. Every release looked at and still open (a latest release waiting for
    its sync, or a conflict), unless the backlog will bring it back, stays on the open
    list until it is completed, so no release is passed over without a result.
    looked: {(key, sha): commit time}.
    """
    n = 0
    while n < len(backlog) and all((key, backlog[n][0]) in looked for key in backlog[n][2]):
        n += 1
    if n:
        watermark = backlog[n - 1][0]
    ahead = {sha for sha, ts, keys in backlog[n:]}
    still_open, kept = [], set()
    for sha, key, ts in pending + [(sha, key, ts) for (key, sha), ts in looked.items()]:
        if (key, sha) in completed or (key, sha) in kept or sha in ahead:
            continue
        kept.add((key, sha))
        still_open.append((sha, key, ts))
    return watermark, still_open


def contains_fn(repo):
    """contains(older, newer): True if commit newer is older or a descendant of it."""
    cache = {}

    def contains(older, newer):
        if not (SHA_RE.match(older or "") and SHA_RE.match(newer or "")):
            return False
        if (older, newer) not in cache:
            p = git("merge-base", "--is-ancestor", older, newer, cwd=repo, check=False)
            cache[(older, newer)] = p.returncode == 0
        return cache[(older, newer)]
    return contains


# --- check runs ----------------------------------------------------------------------
def our_runs(gh, cfg, app_id, sha, name):
    """This App's check runs with that name on that commit."""
    runs = gh.paginate(f"/repos/{cfg.gitops_repo}/commits/{sha}/check-runs", key="check_runs",
                       params={"check_name": name, "filter": "all", "app_id": app_id})
    return [r for r in runs if r.get("name") == name and str((r.get("app") or {}).get("id")) == str(app_id)
            and r.get("head_sha") == sha]


def clip(text):
    return text if len(text) <= OUTPUT_LIMIT else text[:OUTPUT_LIMIT] + "\n... (truncated)"


def put_run(gh, cfg, existing, name, sha, external_id, status, title, summary, text="",
            conclusion=None, started_at=None):
    """Create the check run, or update the one that exists. Completed runs are final."""
    body = {"external_id": external_id, "status": status,
            "output": {"title": title[:255], "summary": clip(summary), **({"text": clip(text)} if text else {})}}
    if conclusion:
        body.update(conclusion=conclusion, completed_at=iso(now()))
    # The deadline clock: set when verification begins (also from queued), never moved afterwards.
    if started_at and (not existing or existing.get("status") != "in_progress"):
        body["started_at"] = iso(started_at)
    if existing:
        if existing.get("status") == "completed":
            raise Error(f"refusing to change completed check run {existing.get('id')}")
        return gh.request("PATCH", f"/repos/{cfg.gitops_repo}/check-runs/{existing['id']}", body=body)
    return gh.request("POST", f"/repos/{cfg.gitops_repo}/check-runs", body={"name": name, "head_sha": sha, **body})


# --- deploy mode: deciding what to do -------------------------------------------------
def sync_start(app, sha, contains):
    """When Argo CD first started a sync that contains sha (from history and the current operation)."""
    status = (app or {}).get("status") or {}
    entries = []
    for h in status.get("history") or []:
        entries.append((h.get("revisions") or [h.get("revision")], h.get("deployStartedAt") or h.get("deployedAt")))
    op = status.get("operationState") or {}
    sync_op = (op.get("operation") or {}).get("sync") or {}
    result = op.get("syncResult") or {}
    # The operation in progress (or last finished): what it was asked to sync, and what it synced.
    entries.append((sync_op.get("revisions") or [sync_op.get("revision")], op.get("startedAt")))
    entries.append((result.get("revisions") or [result.get("revision")], op.get("startedAt")))
    times = [parse_time(t) for revs, t in entries
             if t and any(contains(sha, r) for r in revs if r)]
    times = [t for t in times if t is not None]
    return min(times) if times else None


def plan_release(release, latest, runs, app, t, installed_at, contains, env="dev", budget=RUN_BUDGET):
    """What to do for one release now: a dict with action and the facts behind it.

    actions: done (already final), conflict (more than one check run), supersede,
    queue (waiting for a sync), timeout (final failure), wait, verify.
    """
    sha, committed = release
    if len(runs) > 1:
        return {"action": "conflict", "reason": f"{len(runs)} check runs exist for this release"}
    run = runs[0] if runs else None
    if run and run.get("status") == "completed":
        return {"action": "done"}
    if sha != latest:
        return {"action": "supersede", "reason": f"superseded by {latest} before it was verified" if latest
                else "the values file was removed before this release was verified"}
    # Prod is synced by hand: until its Application exists, it is waiting for a person, not late.
    if app is None:
        automated = env != "prod"
    else:
        automated = bool(((app.get("spec") or {}).get("syncPolicy") or {}).get("automated"))
    start = sync_start(app, sha, contains) if app else None
    # The clock this check run already started with (its started_at): never moved later.
    pinned = parse_time(run.get("started_at")) if run and run.get("status") == "in_progress" else None
    if start is None and pinned is None:
        missing = " (the Argo CD Application does not exist)" if app is None else ""
        if not automated:
            return {"action": "queue", "reason": f"waiting for a manual Argo CD sync of this release{missing}"}
        clock = max(committed, installed_at)
        deadline = clock + AWAIT_SYNC
        if t >= deadline:
            return {"action": "timeout", "clock": clock, "deadline": deadline,
                    "reason": f"Argo CD did not start a sync containing this release within {AWAIT_SYNC}s "
                              f"of {iso(clock)}{missing}"}
        return {"action": "queue", "clock": clock, "deadline": deadline,
                "reason": f"waiting for Argo CD to sync this release{missing}"}
    clock = max(start, installed_at) if start is not None else pinned
    if pinned is not None:
        clock = min(clock, pinned)
    deadline = clock + DEADLINE
    left = deadline - t
    if left <= 0:
        return {"action": "timeout", "clock": clock, "deadline": deadline,
                "reason": f"no passing verification within {DEADLINE}s of the sync start {iso(clock)}"}
    if min(left, budget) < MIN_ATTEMPT:
        return {"action": "wait", "clock": clock, "deadline": deadline}
    return {"action": "verify", "clock": clock, "deadline": deadline, "timeout": int(min(left, budget))}


def classify(rc, report, sha, deadline, t):
    """(conclusion or None, title) for one verify_deployment.py attempt; None means try again.

    t is when the result is read. As in plan_release, time is up at the deadline
    itself: a pass read then or later is a final failure, never a success.
    """
    passed = rc == 0 and isinstance(report, dict) and report.get("result") == "pass" and \
        report.get("expected_revision") == sha and DIGEST_RE.match(str(report.get("expected_digest", "")))
    if passed and t >= deadline:
        return "failure", f"Failed: the passing result came after the deadline ({DEADLINE}s from the sync start)"
    if passed:
        return "success", f"Verified {report['expected_digest']}"
    detail = ""
    if isinstance(report, dict) and report.get("checks"):
        detail = str(report["checks"][0].get("detail", ""))
    final = t >= deadline - 1
    # A definite failure: the tool reported fail for a reason other than running out of time.
    if rc == 1 and isinstance(report, dict) and report.get("result") == "fail" and detail and not detail.startswith("timed out after"):
        return "failure", f"Failed: {detail[:200]}"
    if final:
        return "failure", f"Failed: no passing verification within {DEADLINE}s of the sync start" + \
            (f" ({detail[:150]})" if detail else "")
    return None, f"Verifying: {detail[:200] or 'the check could not run yet'}"


def deploy_summary(team, service, env, sha, cfg, plan, report=None, note=""):
    lines = [f"**{team}/{service}** in **{env}**, release "
             f"[`{sha[:12]}`](https://github.com/{cfg.gitops_repo}/commit/{sha}) "
             f"(`services/{team}/{service}/values-{env}.yaml`).", ""]
    if plan.get("clock"):
        lines.append(f"Clock started {iso(plan['clock'])}; deadline {iso(plan['deadline'])} "
                     f"({DEADLINE}s from the Argo CD sync start, TEAMBRAVO-116).")
    if note:
        lines += ["", note]
    if report:
        if report.get("expected_digest"):
            lines += ["", f"Expected digest: `{report['expected_digest']}`"]
        if report.get("revision"):
            lines.append(f"Argo CD revision: `{report['revision']}`")
        lines += ["", "| Check | Result | Detail |", "|---|---|---|"]
        for c in report.get("checks") or []:
            lines.append(f"| {c.get('check')} | {c.get('result')} | {str(c.get('detail', '')).replace('|', '/')} |")
    return "\n".join(lines)


def run_deploy(cfg):
    started = now()
    app_id, key = cfg.app("deploy")
    token = github_app.installation_token(app_id, key, cfg.gitops_repo, GITOPS_PERMISSIONS, api=cfg.api)
    gh = github_app.Client(token, api=cfg.api)
    base = clone(cfg, token, cfg.gitops_repo, os.path.join(cfg.work_dir, "gitops"))
    contains = contains_fn(base)
    apps = {a["metadata"]["name"]: a for a in json.loads(
        kubectl(cfg, "-n", "argocd", "get", "applications.argoproj.io", "-o", "json").stdout).get("items", [])}
    head = git("rev-parse", "main", cwd=base).stdout.strip()
    latest = latest_releases(base)
    progress, watermark, pending = read_progress(cfg, contains, head)
    backlog = releases_after(base, watermark, COVERAGE_SINCE)
    # Latest releases first (promotion and deadlines depend on them), then the open
    # ones, then older releases oldest first, as long as LOOKUP_BUDGET allows.
    work, seen = [], set()
    for key, (sha, ts) in sorted(latest.items()):
        work.append((key, (sha, ts), True))
        seen.add((key, sha))
    for sha, key, ts in pending + [(sha, key, ts) for sha, ts, keys in backlog for key in keys]:
        if (key, sha) not in seen:
            work.append((key, (sha, ts), False))
            seen.add((key, sha))
    todo, problems, looked, completed = [], 0, {}, set()
    for (team, service, env), release, is_latest in work:
        if not is_latest and now() - started > LOOKUP_BUDGET:
            log("older releases left for the next run (time budget used)")
            break
        key, sha = (team, service, env), release[0]
        name = f"deploy-check/{team}/{service}/{env}"
        runs = our_runs(gh, cfg, app_id, sha, name)
        looked[(key, sha)] = release[1]
        # A values file removed since then has no latest release: this one was never verified.
        newest = latest.get(key, (None,))[0]
        plan = plan_release(release, newest, runs, apps.get(f"{team}-{service}-{env}"), now(),
                            cfg.installed_at, contains, env, budget=RUN_BUDGET - (now() - started))
        existing = runs[0] if runs else None
        ext = f"{name}/{sha}"
        action = plan["action"]
        if action in ("done", "supersede", "timeout"):
            completed.add((key, sha))
        if action == "done":
            continue
        log(f"{name} {sha[:12]}: {action}{': ' + plan['reason'] if plan.get('reason') else ''}")
        if action == "conflict":
            problems += 1  # promotion refuses; never resolved automatically
        elif action == "supersede":
            put_run(gh, cfg, existing, name, sha, ext, "completed",
                    f"Not verified: superseded by {newest[:12]} before it was verified" if newest else
                    "Not verified: the values file was removed before it was verified",
                    deploy_summary(team, service, env, sha, cfg, plan, note=plan["reason"]), conclusion="failure")
        elif action == "queue":
            if not existing or existing.get("status") != "queued":
                put_run(gh, cfg, existing, name, sha, ext, "queued", "Waiting for Argo CD",
                        deploy_summary(team, service, env, sha, cfg, plan, note=plan["reason"]))
        elif action == "timeout":
            last = ((existing or {}).get("output") or {}).get("text") or ""
            put_run(gh, cfg, existing, name, sha, ext, "completed", f"Failed: {plan['reason']}"[:255],
                    deploy_summary(team, service, env, sha, cfg, plan, note=plan["reason"]),
                    text=last, conclusion="failure")
        elif action == "verify":
            if not existing or existing.get("status") != "in_progress":
                existing = put_run(gh, cfg, existing, name, sha, ext, "in_progress", "Verifying",
                                   deploy_summary(team, service, env, sha, cfg, plan), started_at=plan["clock"])
            todo.append((team, service, env, sha, plan, existing))
    # Attempts run in parallel, each in its own clone of the same snapshot of main.
    procs = []
    for i, (team, service, env, sha, plan, existing) in enumerate(todo):
        repo = os.path.join(cfg.work_dir, f"verify-{i}")
        git("clone", "--quiet", "--no-checkout", "--local", base, repo)
        report = os.path.join(cfg.work_dir, f"report-{i}.json")
        argv = [cfg.python, os.path.join(cfg.code_dir, "scripts", "verify_deployment.py"), "--team", team,
                "--service", service, "--env", env, "--gitops-dir", repo, "--expected-revision", sha,
                "--timeout", str(plan["timeout"]), "--report", report, "--kubectl", cfg.kubectl]
        procs.append((subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
                      report, team, service, env, sha, plan, existing))
    for proc, report_path, team, service, env, sha, plan, existing in procs:
        try:
            rc = proc.wait(timeout=plan["timeout"] + 45)  # the tool's own deadline plus its diagnostics
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            rc = 2
        try:
            with open(report_path, encoding="utf-8") as fh:
                report = json.load(fh)
        except (OSError, ValueError):
            report = None
        if not isinstance(report, dict):
            report = None
        name = f"deploy-check/{team}/{service}/{env}"
        conclusion, title = classify(rc, report, sha, plan["deadline"], now())
        log(f"{name} {sha[:12]}: {conclusion or 'not yet'} ({title[:120]})")
        text = json.dumps(report, indent=2) if report else ""
        summary = deploy_summary(team, service, env, sha, cfg, plan, report)
        if conclusion:
            completed.add(((team, service, env), sha))
        if conclusion == "success":
            put_run(gh, cfg, existing, name, sha, f"{name}/{sha}/{report['expected_digest']}", "completed",
                    title, summary, text=text, conclusion="success")
        elif conclusion:
            put_run(gh, cfg, existing, name, sha, f"{name}/{sha}", "completed", title, summary, text=text,
                    conclusion="failure")
        else:
            put_run(gh, cfg, existing, name, sha, f"{name}/{sha}", "in_progress", title, summary, text=text)
    write_progress(cfg, progress, *advance(watermark, pending, backlog, looked, completed))
    return 1 if problems else 0


# --- access mode ----------------------------------------------------------------------
def fetch_requests(cfg, token, dest):
    """The approved resource requests on golden-path main: {service: request}."""
    gh = github_app.Client(token, api=cfg.api)
    folder = "terraform/resources/services"
    os.makedirs(dest, exist_ok=True)
    requests = {}
    for entry in gh.request("GET", f"/repos/{cfg.platform_repo}/contents/{folder}", params={"ref": "main"}):
        name = entry.get("name", "")
        if entry.get("type") != "file" or not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?\.json", name):
            continue
        blob = gh.request("GET", f"/repos/{cfg.platform_repo}/contents/{folder}/{name}", params={"ref": "main"})
        text = base64.b64decode(blob.get("content", "")).decode("utf-8")
        with open(os.path.join(dest, name), "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            requests[name[:-5]] = json.loads(text)
        except ValueError:
            log(f"skipping {name}: not valid JSON")
    return requests


def remove_stale_jobs(cfg):
    """Delete access-test Jobs a killed run left behind (their TTL also removes them)."""
    for namespace in SQUAD_NAMESPACES:
        p = kubectl(cfg, "-n", namespace, "get", "jobs", "-l", "app.kubernetes.io/managed-by=verify-service-access",
                    "-o", "json", check=False)
        if p.returncode:
            continue
        for job in json.loads(p.stdout).get("items", []):
            created = parse_time(job["metadata"].get("creationTimestamp")) or now()
            if now() - created > 600:
                log(f"removing stale Job {namespace}/{job['metadata']['name']}")
                kubectl(cfg, "-n", namespace, "delete", "job", job["metadata"]["name"], "--ignore-not-found",
                        "--cascade=foreground", "--wait=false", check=False)


def plan_access(deploy_runs, access_runs, t):
    """run, skip (with reason) or conflict for one release."""
    if len(deploy_runs) != 1 or deploy_runs[0].get("status") != "completed" or \
            deploy_runs[0].get("conclusion") != "success":
        return "skip", "deploy-check has not passed for this release"
    if len(access_runs) > 1:
        return "conflict", f"{len(access_runs)} access check runs exist for this release"
    if access_runs:
        run = access_runs[0]
        if run.get("status") == "completed":
            return "skip", "already reported"
        started = parse_time(run.get("started_at")) or t
        if t - started < ACCESS_STALE:
            return "skip", "still in progress"
    return "run", ""


def monitoring_attempt(cfg, tree, team, service, env, digest):
    """Run the read-only monitoring verifier for one release."""
    report_path = os.path.join(
        cfg.work_dir, f"monitoring-{service}-{env}.json"
    )
    summary_path = os.path.join(
        cfg.work_dir, f"monitoring-{service}-{env}.md"
    )

    argv = [
        cfg.python,
        os.path.join(tree, "scripts", "verify_monitoring.py"),
        "--team", team,
        "--service", service,
        "--env", env,
        "--expected-digest", digest,
        "--prometheus-via-kubernetes",
        "--timeout", str(MONITORING_TIMEOUT),
        "--report", report_path,
        "--markdown", summary_path,
        "--kubectl", cfg.kubectl,
    ]

    try:
        rc = subprocess.run(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=MONITORING_TIMEOUT + 15,
        ).returncode
    except (OSError, subprocess.TimeoutExpired):
        rc = 2

    try:
        with open(report_path, encoding="utf-8") as fh:
            report = json.load(fh)
        with open(summary_path, encoding="utf-8") as fh:
            summary = fh.read()
    except (OSError, ValueError):
        return False, None, "Monitoring verification could not run."

    if not isinstance(report, dict) or not isinstance(
        report.get("checks"), dict
    ):
        return False, None, "Invalid monitoring verification report."

    identity = report.get("cluster_identity")
    identity_check = report["checks"].get(
        "prometheus_cluster_identity", {}
    )

    identity_valid = (
        isinstance(identity, dict)
        and identity.get("transport") == "kubernetes-service-proxy"
        and identity.get("namespace") == "monitoring"
        and identity.get("service") == "monitoring-kube-prometheus-prometheus"
        and isinstance(identity.get("service_uid"), str)
        and bool(identity["service_uid"])
        and isinstance(identity_check, dict)
        and identity_check.get("pass") is True
        and identity_check.get("detail") == identity
    )

    passed = (
        rc == 0
        and identity_valid
        and report.get("result") == "pass"
        and report.get("team") == team
        and report.get("service") == service
        and report.get("environment") == env
        and report.get("expected_digest") == digest
    )

    if not passed and report.get("result") == "pass":
        report["result"] = "fail"
        summary = "Monitoring verification evidence did not match the release."

    return passed, report, summary


def run_monitoring(cfg, gh, app_id, tree, base, requests, started):
    """Verify monitoring after a trusted deployment check."""
    from concurrent.futures import ThreadPoolExecutor

    candidates = []
    problems = 0

    for (team, service, env), (sha, _) in sorted(
        latest_releases(base).items()
    ):
        if now() - started > ACCESS_START_BUDGET - MONITORING_TIMEOUT - 15:
            break

        request = requests.get(service)

        if (
            service == CANARY
            or not isinstance(request, dict)
            or request.get("team") != team
            or env not in (request.get("environments") or [])
        ):
            continue

        name = f"monitoring-check/{team}/{service}/{env}"

        deploy_runs = our_runs(
            gh, cfg, cfg.app_ids["deploy"], sha,
            f"deploy-check/{team}/{service}/{env}",
        )

        runs = our_runs(gh, cfg, app_id, sha, name)

        action, reason = plan_access(
            deploy_runs, runs, now()
        )

        if action != "run":
            if action == "conflict":
                log(f"{name}: {reason}")
                problems += 1
            continue

        external_id = deploy_runs[0].get("external_id") or ""
        prefix = f"deploy-check/{team}/{service}/{env}/{sha}/"
        digest = external_id.removeprefix(prefix)

        if (
            not external_id.startswith(prefix)
            or not DIGEST_RE.fullmatch(digest)
        ):
            log(f"{name}: invalid deployment evidence")
            problems += 1
            continue

        existing = put_run(
            gh, cfg, runs[0] if runs else None,
            name, sha, f"{name}/{sha}",
            "in_progress",
            "Checking service monitoring",
            f"Release `{sha[:12]}` of {team}/{service} in {env}.",
            started_at=now(),
        )

        candidates.append(
            (team, service, env, sha, digest, existing)
        )

        if len(candidates) >= MONITORING_BATCH_SIZE:
            break

    with ThreadPoolExecutor(
        max_workers=MONITORING_BATCH_SIZE
    ) as executor:
        pending = [
            (
                candidate,
                executor.submit(
                    monitoring_attempt,
                    cfg, tree, *candidate[:3], candidate[4],
                ),
            )
            for candidate in candidates
        ]

        for candidate, future in pending:
            team, service, env, sha, digest, existing = candidate
            name = f"monitoring-check/{team}/{service}/{env}"

            passed, report, summary = future.result()

            path = f"services/{team}/{service}/values-{env}.yaml"

            commits = gh.request(
                "GET",
                f"/repos/{cfg.gitops_repo}/commits",
                params={
                    "sha": "main",
                    "path": path,
                    "per_page": 1,
                },
            )

            if not commits or commits[0].get("sha") != sha:
                passed = False
                summary = "Release changed during monitoring verification."

                if isinstance(report, dict):
                    report["result"] = "fail"
                    report["checks"]["release_unchanged"] = {
                        "pass": False,
                        "detail": summary,
                    }

            put_run(
                gh, cfg, existing,
                name, sha, f"{name}/{sha}",
                "completed",
                (
                    "Monitoring verified"
                    if passed
                    else "Monitoring verification failed"
                ),
                summary,
                text=json.dumps(report, indent=2) if report else "",
                conclusion="success" if passed else "failure",
            )

            log(
                f"{name} {sha[:12]}: "
                f"{'success' if passed else 'failure'}"
            )

    return problems


def run_access(cfg):
    app_id, key = cfg.app("access")
    gitops_token = github_app.installation_token(app_id, key, cfg.gitops_repo, GITOPS_PERMISSIONS, api=cfg.api)
    platform_token = github_app.installation_token(app_id, key, cfg.platform_repo, PLATFORM_PERMISSIONS, api=cfg.api)
    gh = github_app.Client(gitops_token, api=cfg.api)
    # The tool and probe from the pinned code; the requests from golden-path main.
    tree = os.path.join(cfg.work_dir, "gp")
    shutil.copytree(cfg.code_dir, tree, dirs_exist_ok=True)
    requests = fetch_requests(cfg, platform_token, os.path.join(tree, "terraform", "resources", "services"))
    base = clone(cfg, gitops_token, cfg.gitops_repo, os.path.join(cfg.work_dir, "gitops"))
    remove_stale_jobs(cfg)
    started, problems = now(), 0
    problems += run_monitoring(
        cfg, gh, app_id, tree, base, requests, started
    )
    for service, request in sorted(requests.items()):
        if service == CANARY or not isinstance(request, dict) or not (request.get("queue") or request.get("bucket")):
            continue
        team = request.get("team")
        for env in request.get("environments") or []:
            if team not in SQUADS or env not in ("dev", "prod"):
                continue
            path = f"services/{team}/{service}/values-{env}.yaml"
            head = git("log", "--first-parent", "-1", "--format=%H", "main", "--", path, cwd=base).stdout.strip()
            if not SHA_RE.match(head):
                continue  # not deployed yet
            name = f"access-check/{team}/{service}/{env}"
            access_runs = our_runs(gh, cfg, app_id, head, name)
            # deploy-check results count only from the deploy verifier's own App.
            deploy_runs = our_runs(gh, cfg, cfg.app_ids["deploy"], head, f"deploy-check/{team}/{service}/{env}")
            action, reason = plan_access(deploy_runs,
                                         access_runs, now())
            if action != "run":
                if action == "conflict":
                    log(f"{name} {head[:12]}: {reason}")
                    problems += 1
                continue
            if now() - started > ACCESS_START_BUDGET:
                log(f"{name} {head[:12]}: left for the next run (time budget used)")
                continue
            existing = put_run(gh, cfg, access_runs[0] if access_runs else None, name, head, f"{name}/{head}",
                               "in_progress", "Checking AWS access",
                               f"Release `{head[:12]}` of {team}/{service} in {env}.", started_at=now())
            report_path = os.path.join(cfg.work_dir, f"access-{service}-{env}.json")
            summary_path = os.path.join(cfg.work_dir, f"access-{service}-{env}.md")
            argv = [cfg.python, os.path.join(tree, "scripts", "verify_service_access.py"), "--service", service,
                    "--env", env, "--timeout", str(ACCESS_TIMEOUT), "--report", report_path, "--markdown", summary_path,
                    "--kubectl", cfg.kubectl]
            try:
                rc = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                    timeout=2 * ACCESS_TIMEOUT + 120).returncode
            except subprocess.TimeoutExpired:
                rc = 2
            try:
                with open(report_path, encoding="utf-8") as fh:
                    report = json.load(fh)
                with open(summary_path, encoding="utf-8") as fh:
                    summary = fh.read()
            except (OSError, ValueError):
                report, summary = None, "The access check could not run; see the runner's log."
            passed = rc == 0 and isinstance(report, dict) and report.get("result") == "pass"
            log(f"{name} {head[:12]}: {'success' if passed else 'failure'}")
            put_run(gh, cfg, existing, name, head, f"{name}/{head}", "completed",
                    "AWS access verified" if passed else "AWS access check failed", summary,
                    text=json.dumps(report, indent=2) if report else "", conclusion="success" if passed else "failure")
    return 1 if problems else 0


def main(argv):
    if len(argv) != 2 or argv[1] not in ("deploy", "access"):
        print("usage: run.py deploy|access", file=sys.stderr)
        return 2
    mode = argv[1]
    try:
        cfg = Config()
        os.makedirs(cfg.work_dir, exist_ok=True)
        cfg.work_dir = tempfile.mkdtemp(prefix=f"{mode}-", dir=cfg.work_dir)
        lease = f"{mode}-check"
        if not acquire_lease(cfg, lease, LEASE_SECONDS[mode]):
            log(f"another run holds Lease {lease}; nothing to do")
            return 0
        try:
            return run_deploy(cfg) if mode == "deploy" else run_access(cfg)
        finally:
            release_lease(cfg, lease)
    except (Error, github_app.GitHubError, subprocess.TimeoutExpired) as e:
        log(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
