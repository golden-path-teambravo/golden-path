"""Tests for scripts/deploy-verifier/run.py (TEAMBRAVO-116, 117).

Run from the repository root (Linux; needs git and openssl):
  python3 -m unittest discover -s tests/deploy_verifier -t .

The GitHub API is a local fake server, kubectl and the two verification tools
are stand-ins (tests/deploy_verifier/fakes.py), and the GitOps repository is a
local git repository. Nothing reaches GitHub, a cluster or AWS.
"""

import contextlib
import glob
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.deploy_verifier import fakes

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPTS = os.path.join(REPO, "scripts", "deploy-verifier")


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, SCRIPTS)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(SCRIPTS)
    return module


run = load("run")

T = 1_800_000_000           # a fixed "now" for the tests (2027-01-15)
INSTALLED = T - 3000
A, B, C = "a" * 40, "b" * 40, "c" * 40


def iso(ts):
    return run.iso(ts)


def same(older, newer):
    """contains() for unit tests: commits are ordered a < b < c."""
    return older <= newer


def app(history=(), automated=True, op=None):
    a = {"metadata": {"name": "links-hello-web-dev"},
         "spec": {"syncPolicy": {"automated": {"prune": True}} if automated else {}},
         "status": {"history": [{"revision": r, "deployStartedAt": iso(t)} for r, t in history]}}
    if op:
        a["status"]["operationState"] = op
    return a


class SyncStartTest(unittest.TestCase):
    def test_first_sync_containing_the_release(self):
        a = app(history=[(A, T - 900), (B, T - 500), (C, T - 100)])
        self.assertEqual(run.sync_start(a, B, same), T - 500)
        self.assertEqual(run.sync_start(a, A, same), T - 900)

    def test_running_operation_counts(self):
        a = app(history=[(A, T - 900)], op={"phase": "Running", "startedAt": iso(T - 30),
                                              "operation": {"sync": {"revision": B}}})
        self.assertEqual(run.sync_start(a, B, same), T - 30)

    def test_multi_source_revisions(self):
        a = app(op={"phase": "Succeeded", "startedAt": iso(T - 40), "syncResult": {"revisions": [B, "x" * 40]}})
        self.assertEqual(run.sync_start(a, B, same), T - 40)

    def test_no_sync_yet(self):
        self.assertIsNone(run.sync_start(app(history=[(A, T - 900)]), B, same))
        self.assertIsNone(run.sync_start(app(), B, same))

    def test_unparseable_times_are_ignored(self):
        a = {"status": {"history": [{"revision": B, "deployStartedAt": "yesterday"}]}}
        self.assertIsNone(run.sync_start(a, B, same))


class PlanReleaseTest(unittest.TestCase):
    def plan(self, release=(C, T - 200), latest=C, runs=(), a=None, t=T, installed=INSTALLED, env="dev",
             budget=run.RUN_BUDGET):
        return run.plan_release(release, latest, list(runs), a, t, installed, same, env, budget=budget)

    def test_completed_run_is_final(self):
        for conclusion in ("success", "failure", "neutral"):
            self.assertEqual(self.plan(runs=[{"status": "completed", "conclusion": conclusion}])["action"], "done")

    def test_more_than_one_run_is_a_conflict(self):
        p = self.plan(runs=[{"status": "completed", "conclusion": "success"}, {"status": "in_progress"}])
        self.assertEqual(p["action"], "conflict")

    def test_older_release_is_superseded(self):
        p = self.plan(release=(B, T - 400), latest=C, a=app(history=[(B, T - 300)]))
        self.assertEqual(p["action"], "supersede")
        self.assertIn(C, p["reason"])

    def test_deadline_from_first_sync_start(self):
        a = app(history=[(C, T - 100)])
        p = self.plan(a=a)
        self.assertEqual((p["action"], p["clock"], p["deadline"]), ("verify", T - 100, T - 100 + run.DEADLINE))
        self.assertEqual(p["timeout"], run.RUN_BUDGET)
        # Not from this attempt: a later poll gets only the time that is left.
        p = self.plan(a=a, t=T + 400)
        self.assertEqual(p["timeout"], run.DEADLINE - 500)
        self.assertEqual(self.plan(a=a, t=T + 490)["action"], "wait")       # under MIN_ATTEMPT left
        self.assertEqual(self.plan(a=a, t=T + 500)["action"], "timeout")
        # A later sync of a descendant does not restart the clock.
        later = app(history=[(C, T - 100), ("d" * 40, T + 300)])
        self.assertEqual(self.plan(a=later, t=T + 500)["action"], "timeout")

    def test_attempt_never_runs_past_the_run_budget(self):
        # Plenty of time before the deadline, but little left in this run: wait for the next run
        # rather than start an attempt the CronJob's deadline would cut off.
        a = app(history=[(C, T - 100)])
        self.assertEqual(self.plan(a=a, budget=run.MIN_ATTEMPT - 1)["action"], "wait")
        p = self.plan(a=a, budget=run.MIN_ATTEMPT)
        self.assertEqual((p["action"], p["timeout"]), ("verify", run.MIN_ATTEMPT))

    def test_clock_never_starts_before_installation(self):
        p = self.plan(a=app(history=[(C, T - 9000)]), installed=T - 50)
        self.assertEqual((p["action"], p["clock"]), ("verify", T - 50))

    def test_automated_app_must_start_syncing(self):
        p = self.plan(release=(C, T - 100), a=app(history=[(B, T - 2000)]))
        self.assertEqual(p["action"], "queue")
        p = self.plan(release=(C, T - run.AWAIT_SYNC), a=app(history=[(B, T - 2000)]))
        self.assertEqual(p["action"], "timeout")
        self.assertIn("did not start a sync", p["reason"])

    def test_missing_application_fails_after_await(self):
        self.assertEqual(self.plan(release=(C, T - 10), a=None)["action"], "queue")
        p = self.plan(release=(C, T - run.AWAIT_SYNC - 1), a=None)
        self.assertEqual(p["action"], "timeout")
        self.assertIn("does not exist", p["reason"])

    def test_missing_prod_application_waits(self):
        # Prod is synced by hand: an Application not created yet is not a late automated sync.
        p = self.plan(release=(C, T - 99999), a=None, env="prod")
        self.assertEqual(p["action"], "queue")
        self.assertIn("does not exist", p["reason"])

    def test_started_clock_is_never_moved_later(self):
        a = app(history=[(C, T - 100)])
        # A re-installation after the check run started does not restart the clock.
        started = {"status": "in_progress", "started_at": iso(T - 400)}
        p = self.plan(a=a, runs=[started], installed=T - 50)
        self.assertEqual((p["action"], p["clock"]), ("verify", T - 400))
        self.assertEqual(self.plan(a=a, runs=[started], installed=T - 50, t=T + 200)["action"], "timeout")
        # Argo CD's history no longer shows the sync: the started clock still applies.
        p = self.plan(a=app(history=[]), runs=[started])
        self.assertEqual((p["action"], p["clock"]), ("verify", T - 400))
        self.assertEqual(self.plan(a=None, runs=[started], t=T + 200)["action"], "timeout")
        # A queued run's started_at is only its creation time, not a clock.
        queued = {"status": "queued", "started_at": iso(T - 5000)}
        p = self.plan(a=a, runs=[queued])
        self.assertEqual((p["action"], p["clock"]), ("verify", T - 100))
        # An earlier sync start than the stored clock still counts.
        p = self.plan(a=a, runs=[{"status": "in_progress", "started_at": iso(T - 10)}])
        self.assertEqual(p["clock"], T - 100)

    def test_manual_app_waits_for_a_sync(self):
        p = self.plan(release=(C, T - 99999), a=app(history=[(B, T - 99999)], automated=False))
        self.assertEqual(p["action"], "queue")
        self.assertIn("manual", p["reason"])


class ClassifyTest(unittest.TestCase):
    DIGEST = "sha256:" + "a" * 64

    def report(self, result="pass", sha=C, digest=DIGEST, detail="ok"):
        return {"result": result, "expected_revision": sha, "expected_digest": digest,
                "checks": [{"check": "sync", "result": result, "detail": detail}]}

    def test_pass_needs_all_evidence(self):
        self.assertEqual(run.classify(0, self.report(), C, T + 100, T)[0], "success")
        self.assertIsNone(run.classify(1, self.report(), C, T + 100, T)[0])         # exit code
        self.assertIsNone(run.classify(0, self.report(sha=B), C, T + 100, T)[0])    # other release
        self.assertIsNone(run.classify(0, self.report(digest="sha256:zz"), C, T + 100, T)[0])
        self.assertIsNone(run.classify(0, None, C, T + 100, T)[0])
        self.assertIsNone(run.classify(1, None, C, T + 100, T)[0])                 # no report
        self.assertIsNone(run.classify(2, ["not", "a", "report"], C, T + 100, T)[0])
        self.assertIsNone(run.classify(0, self.report(result="fail"), C, T + 100, T)[0])

    def test_definite_failure_is_final(self):
        c, title = run.classify(1, self.report("fail", detail="Argo CD sync Failed: boom"), C, T + 100, T)
        self.assertEqual(c, "failure")
        self.assertIn("boom", title)

    def test_timeouts_retry_until_the_deadline(self):
        r = self.report("fail", detail="timed out after 180s: rollout not complete")
        self.assertIsNone(run.classify(1, r, C, T + 100, T)[0])
        self.assertEqual(run.classify(1, r, C, T + 100, T + 100)[0], "failure")
        self.assertEqual(run.classify(2, None, C, T + 100, T + 100)[0], "failure")

    def test_pass_wrong_sha_at_deadline_fails(self):
        self.assertEqual(run.classify(0, self.report(sha=B), C, T, T)[0], "failure")

    def test_pass_before_the_deadline_succeeds(self):
        self.assertEqual(run.classify(0, self.report(), C, 100, 99)[0], "success")

    def test_pass_at_or_after_the_deadline_is_a_final_failure(self):
        # Eid's reproduction: deadline 100, a passing result checked at 101. The
        # deadline is "within DEADLINE seconds", as in plan_release: at it, time is up.
        for t in (100, 101, 100 + run.DEADLINE):
            c, title = run.classify(0, self.report(), C, 100, t)
            self.assertEqual(c, "failure", t)
            self.assertIn("after the deadline", title)


class PlanAccessTest(unittest.TestCase):
    OK = {"status": "completed", "conclusion": "success"}

    def test_needs_exactly_one_passing_deploy_check(self):
        self.assertEqual(run.plan_access([self.OK], [], T)[0], "run")
        for deploy in ([], [self.OK, self.OK], [{"status": "completed", "conclusion": "failure"}],
                       [{"status": "in_progress"}], [{"status": "completed", "conclusion": "neutral"}]):
            self.assertEqual(run.plan_access(deploy, [], T)[0], "skip", deploy)

    def test_runs_once_and_resumes_only_interrupted_checks(self):
        self.assertEqual(run.plan_access([self.OK], [{"status": "completed"}], T)[0], "skip")
        fresh = {"status": "in_progress", "started_at": iso(T - 60)}
        stale = {"status": "in_progress", "started_at": iso(T - run.ACCESS_STALE - 1)}
        self.assertEqual(run.plan_access([self.OK], [fresh], T)[0], "skip")
        self.assertEqual(run.plan_access([self.OK], [stale], T)[0], "run")
        self.assertEqual(run.plan_access([self.OK], [fresh, stale], T)[0], "conflict")


class OurRunsTest(unittest.TestCase):
    def test_only_this_apps_runs_for_that_name_and_commit(self):
        name = "deploy-check/links/hello-web/dev"
        runs = [{"id": 1, "name": name, "head_sha": C, "app": {"id": 7}},
                {"id": 2, "name": name, "head_sha": C, "app": {"id": 8}},          # another App
                {"id": 3, "name": name + "x", "head_sha": C, "app": {"id": 7}},    # another check
                {"id": 4, "name": name, "head_sha": B, "app": {"id": 7}},          # another commit
                {"id": 5, "name": name, "head_sha": C, "app": None}]
        gh = mock.Mock()
        gh.paginate.return_value = runs
        got = run.our_runs(gh, mock.Mock(gitops_repo=fakes.GITOPS), "7", C, name)
        self.assertEqual([r["id"] for r in got], [1])
        self.assertEqual(gh.paginate.call_args.kwargs["params"], {"check_name": name, "filter": "all", "app_id": "7"})


class PutRunTest(unittest.TestCase):
    def test_completed_runs_are_never_changed(self):
        gh = mock.Mock()
        with self.assertRaises(run.Error):
            run.put_run(gh, mock.Mock(gitops_repo=fakes.GITOPS), {"id": 3, "status": "completed"},
                        "deploy-check/x/y/dev", C, "e", "completed", "t", "s", conclusion="success")
        gh.request.assert_not_called()


# --- end to end ------------------------------------------------------------------------
def make_key(directory):
    path = os.path.join(directory, "private-key.pem")
    subprocess.run(["openssl", "genrsa", "-out", path, "2048"], check=True, capture_output=True)
    return path


class Harness(unittest.TestCase):
    """A GitOps repository, the fake GitHub server and the fake cluster."""

    @classmethod
    def setUpClass(cls):
        cls.keydir = tempfile.mkdtemp()
        make_key(cls.keydir)
        with open(os.path.join(cls.keydir, "private-key.pem")) as fh:
            cls.pem = fh.read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.keydir)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.github = fakes.GitHub()
        self.addCleanup(self.github.close)
        # The GitOps repository, served as file://<tmp>/remote/<org>/<repo>.git
        self.remote = os.path.join(self.tmp, "remote", fakes.GITOPS + ".git")
        self.work = os.path.join(self.tmp, "src")
        os.makedirs(self.work)
        fakes.git(self.work, "init", "-q", "-b", "main")
        # The initial release is from before COVERAGE_SINCE.
        self.commit("services/links/hello-web/values-dev.yaml", "1", when=run.COVERAGE_SINCE - 5000)
        # Code: the stand-ins for the two tools, as the ConfigMap would mount them.
        self.code = os.path.join(self.tmp, "code")
        fakes.write_exec(os.path.join(self.code, "scripts", "verify_deployment.py"), fakes.VERIFY_DEPLOYMENT)
        fakes.write_exec(os.path.join(self.code, "scripts", "verify_service_access.py"), fakes.VERIFY_ACCESS)
        fakes.write_exec(os.path.join(self.code, "scripts", "verify_monitoring.py"), fakes.VERIFY_MONITORING)
        self.kubectl = fakes.write_exec(os.path.join(self.tmp, "bin", "kubectl"), fakes.KUBECTL)
        self.k8s = os.path.join(self.tmp, "k8s.json")
        self.set_k8s(applications=[])
        self.verify = os.path.join(self.tmp, "verify.json")
        self.access = os.path.join(self.tmp, "access.json")
        self.monitoring = os.path.join(self.tmp, "monitoring.json")
        with open(self.monitoring, "w") as fh:
            json.dump({}, fh)
        self.set_verify({})
        with open(self.access, "w") as fh:
            json.dump({}, fh)
        self.env = {"GITOPS_REPO": fakes.GITOPS, "PLATFORM_REPO": fakes.PLATFORM, "GITHUB_API": self.github.url,
                    "GITHUB_GIT_BASE": "file://" + os.path.join(self.tmp, "remote"), "GITHUB_APP_DIR": self.keydir,
                    "CODE_DIR": self.code, "WORK_DIR": os.path.join(self.tmp, "work"), "KUBECTL": self.kubectl,
                    "POD_NAME": "deploy-check-1-abcde", "PYTHON": sys.executable, "INSTALLED_AT": str(INSTALLED),
                    "DEPLOY_VERIFIER_APP_ID": fakes.APP_ID, "ACCESS_VERIFIER_APP_ID": fakes.ACCESS_APP_ID,
                    "FAKE_K8S": self.k8s, "FAKE_VERIFY": self.verify, "FAKE_ACCESS": self.access, "FAKE_MONITORING": self.monitoring}

    def commit(self, path, digit, when):
        full = os.path.join(self.work, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(f"image:\n  repository: r\n  digest: sha256:{digit * 64}\n")
        fakes.git(self.work, "add", "-A")
        fakes.git(self.work, "commit", "-q", "-m", f"release {digit}", when=when)
        sha = fakes.git(self.work, "rev-parse", "HEAD")
        self.github.latest[path] = sha
        if os.path.isdir(self.remote):
            fakes.git(self.work, "push", "-q", self.remote, "main")
        else:
            os.makedirs(os.path.dirname(self.remote), exist_ok=True)
            fakes.git(self.tmp, "clone", "-q", "--bare", self.work, self.remote)
        return sha

    def set_k8s(self, **state):
        with open(self.k8s, "w") as fh:
            json.dump(state, fh)

    def set_verify(self, behaviour):
        with open(self.verify, "w") as fh:
            json.dump(behaviour, fh)

    def calls(self, path):
        if not os.path.exists(path + ".calls"):
            return []
        with open(path + ".calls") as fh:
            return [json.loads(line) for line in fh]

    def main(self, mode, t=T, clock=None, **env):
        out = io.StringIO()
        when = {"side_effect": clock} if clock else {"return_value": t}
        with mock.patch.dict(os.environ, {**self.env, **env}), mock.patch.object(run, "now", **when), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = run.main(["run.py", mode])
        self.output = out.getvalue()
        # Nothing secret reaches the log.
        for token in self.github.tokens:
            self.assertNotIn(token, self.output)
        self.assertNotIn("PRIVATE KEY", self.output)
        self.assertNotIn(self.pem.splitlines()[1][:40], self.output)
        return rc

    def app(self, name, history=(), automated=True):
        a = app(history=history, automated=automated)
        a["metadata"]["name"] = name
        return a


class DeployModeTest(Harness):
    def finishing_at(self, start, finish):
        """A clock at start until the verification tool has written its report, then at finish."""
        reports = os.path.join(self.env["WORK_DIR"], "deploy-*", "report-*.json")  # main() runs in a subfolder
        return lambda: finish if glob.glob(reports) else start

    def late_release(self):
        """A release whose sync started so that the deadline is T + 60."""
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 1000)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T + 60 - run.DEADLINE)])])
        self.set_verify({r2: {"result": "pass", "expected_digest": "sha256:" + "2" * 64}})
        return r2, T + 60

    def test_pass_finishing_before_the_deadline_succeeds(self):
        r2, deadline = self.late_release()
        self.assertEqual(self.main("deploy", clock=self.finishing_at(T, deadline - 1)), 0, self.output)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual((r["status"], r["conclusion"]), ("completed", "success"))

    def test_pass_finishing_at_or_after_the_deadline_fails(self):
        # The attempt starts in time (60 s left) but its passing result comes at or after the deadline.
        for finish in (0, 1, 120):
            with self.subTest(finish=finish):
                self.setUp()
                r2, deadline = self.late_release()
                self.assertEqual(self.main("deploy", clock=self.finishing_at(T, deadline + finish)), 0, self.output)
                (call,) = self.calls(self.verify)
                self.assertEqual(int(call["timeout"]), 60)
                (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
                self.assertEqual((r["status"], r["conclusion"]), ("completed", "failure"))
                self.assertIn("after the deadline", r["output"]["title"])
                name = "deploy-check/links/hello-web/dev"
                self.assertEqual(r["external_id"], f"{name}/{r2}")       # no digest: nothing to promote
                # Final: a later run neither retries nor turns it into a success.
                self.set_verify({r2: {"result": "pass", "expected_digest": "sha256:" + "2" * 64}})
                writes = len(self.github.writes())
                self.main("deploy", t=deadline + 300)
                self.assertEqual(len(self.github.writes()), writes)
                self.assertEqual(len(self.calls(self.verify)), 1)

    def test_late_pass_after_a_retry_and_restart_keeps_the_first_deadline(self):
        r2, deadline = self.late_release()
        # First attempt: not ready yet, retried later; the check run pins the clock.
        self.set_verify({r2: {"result": "fail", "detail": "timed out after 60s: rollout not complete"}})
        self.main("deploy", t=T)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual((r["status"], r["started_at"]), ("in_progress", iso(deadline - run.DEADLINE)))
        # A new pod, Argo CD history rolled off: the stored clock still decides.
        shutil.rmtree(self.env["WORK_DIR"], ignore_errors=True)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[])])
        self.set_verify({r2: {"result": "pass", "expected_digest": "sha256:" + "2" * 64}})
        self.main("deploy", clock=self.finishing_at(deadline - 30, deadline + 1))
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual((r["status"], r["conclusion"]), ("completed", "failure"))
        self.assertIn("after the deadline", r["output"]["title"])
        self.assertFalse([x for x in self.github.runs_named("deploy-check/links/hello-web/dev")
                          if x.get("conclusion") == "success"])

    def test_old_releases_since_coverage_start_are_all_reported(self):
        # Released weeks ago, while no verifier was running, and replaced since: still a result.
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=run.COVERAGE_SINCE + 10)
        r3 = self.commit("services/links/hello-web/values-dev.yaml", "3", when=T - 1000)
        old = fakes.git(self.work, "rev-list", "--max-parents=0", "HEAD")
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r3, T - 300)])])
        self.set_verify({r3: {"result": "pass", "expected_digest": "sha256:" + "3" * 64}})
        self.main("deploy")
        runs = {r["head_sha"]: r for r in self.github.runs_named("deploy-check/links/hello-web/dev")}
        self.assertEqual(set(runs), {r2, r3})
        self.assertEqual(runs[r2]["conclusion"], "failure")
        self.assertNotIn(old, runs)

    def test_queued_release_starts_its_clock_when_verification_begins(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 200)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[])])
        self.main("deploy")
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual(r["status"], "queued")
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T + 50)])])
        self.set_verify({r2: {"result": "fail", "detail": "timed out after 180s: rollout not complete"}})
        self.main("deploy", t=T + 60)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual((r["status"], r["started_at"]), ("in_progress", iso(T + 50)))
        # Argo CD's history loses the sync: the deadline is still counted from the stored clock.
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[])])
        self.main("deploy", t=T + 50 + run.DEADLINE)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual((r["status"], r["conclusion"]), ("completed", "failure"))

    def test_every_release_since_installation_gets_one_result(self):
        r1 = self.commit("services/links/hello-web/values-dev.yaml", "4", when=INSTALLED - 1000)
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 2000)
        r3 = self.commit("services/links/hello-web/values-dev.yaml", "3", when=T - 1000)
        old = fakes.git(self.work, "rev-list", "--max-parents=0", "HEAD")
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T - 1900), (r3, T - 300)])])
        self.set_verify({r3: {"result": "pass", "expected_digest": "sha256:" + "3" * 64}})
        self.assertEqual(self.main("deploy"), 0, self.output)
        name = "deploy-check/links/hello-web/dev"
        runs = {r["head_sha"]: r for r in self.github.runs_named(name)}
        # Every release in the coverage window gets a result, also one from before the installation.
        self.assertEqual(set(runs), {r1, r2, r3})
        self.assertNotIn(old, runs)                                # from before COVERAGE_SINCE
        for r in (r1, r2):
            self.assertEqual((runs[r]["status"], runs[r]["conclusion"]), ("completed", "failure"))
            self.assertIn("superseded", runs[r]["output"]["title"])
        self.assertEqual(runs[r2]["external_id"], f"{name}/{r2}")
        self.assertEqual((runs[r3]["status"], runs[r3]["conclusion"]), ("completed", "success"))
        self.assertEqual(runs[r3]["external_id"], f"{name}/{r3}/sha256:{'3' * 64}")
        # The tool was asked for that release, with only the time left before the deadline.
        (call,) = self.calls(self.verify)
        self.assertEqual((call["expected_revision"], call["team"], call["service"], call["env"]),
                         (r3, "links", "hello-web", "dev"))
        self.assertEqual(int(call["timeout"]), run.RUN_BUDGET)
        self.assertEqual(call["kubectl"], self.kubectl)
        # A second run changes nothing and creates no second check run.
        writes = len(self.github.writes())
        self.assertEqual(self.main("deploy", t=T + 60), 0)
        self.assertEqual(len(self.github.writes()), writes)
        self.assertEqual(len(self.calls(self.verify)), 1)

    def test_latest_release_before_installation_is_reported(self):
        r1 = fakes.git(self.work, "rev-parse", "HEAD")
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r1, run.COVERAGE_SINCE - 4900)])])
        self.set_verify({r1: {"result": "pass"}})
        self.assertEqual(self.main("deploy", t=INSTALLED + 10), 0, self.output)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual((r["head_sha"], r["conclusion"]), (r1, "success"))
        # The clock started at installation, not at the old sync.
        (call,) = self.calls(self.verify)
        self.assertEqual(int(call["timeout"]), run.RUN_BUDGET)

    def test_failure_is_final_and_retries_stay_in_progress(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 200)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T - 100)])])
        self.set_verify({r2: {"result": "fail", "detail": "timed out after 180s: rollout not complete"}})
        self.main("deploy")
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual(r["status"], "in_progress")
        self.assertIn("rollout not complete", r["output"]["title"])
        # Next poll: time left is counted from the sync start, not from this attempt.
        self.main("deploy", t=T + 450)
        self.assertEqual(int(self.calls(self.verify)[-1]["timeout"]), run.DEADLINE - 550)
        # Past the deadline: failure without running the tool again.
        n = len(self.calls(self.verify))
        self.main("deploy", t=T + run.DEADLINE)
        self.assertEqual(len(self.calls(self.verify)), n)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual((r["status"], r["conclusion"]), ("completed", "failure"))
        self.assertEqual(r["external_id"], f"deploy-check/links/hello-web/dev/{r2}")

    def test_old_healthy_deployment_is_not_green(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 200)
        # The tool passed, but for another release (an old healthy deployment): never success.
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T - 100)])])
        old = fakes.git(self.work, "rev-list", "--max-parents=0", "HEAD")
        self.set_verify({r2: {"result": "pass", "expected_revision": old}})
        self.main("deploy", t=T + run.DEADLINE - 100 - run.MIN_ATTEMPT)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertNotEqual(r.get("conclusion"), "success")

    def test_conflicting_runs_are_left_alone(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 200)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T - 100)])])
        name = "deploy-check/links/hello-web/dev"
        self.github.add_run(name, r2, status="in_progress")
        self.github.add_run(name, r2, status="completed", conclusion="success")
        self.assertEqual(self.main("deploy"), 1)
        self.assertEqual(self.github.writes(), [])
        self.assertEqual(self.calls(self.verify), [])

    def test_deploy_runner_reports_only_as_the_deploy_app(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 200)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T - 100)])])
        self.set_verify({r2: {"result": "pass"}})
        name = "deploy-check/links/hello-web/dev"
        # A success created with the access verifier's App is not this runner's and changes nothing.
        self.github.add_run(name, r2, status="completed", conclusion="success", app_id=fakes.ACCESS_APP_ID)
        self.main("deploy")
        ours = [r for r in self.github.runs_named(name) if str(r["app"]["id"]) == fakes.APP_ID]
        self.assertEqual([r["conclusion"] for r in ours], ["success"])
        self.assertEqual(len(self.calls(self.verify)), 1)
        self.assertEqual(set(self.github.token_app.values()), {fakes.APP_ID})

    def test_one_app_for_both_runners_is_refused(self):
        self.set_k8s(applications=[])
        self.assertEqual(self.main("deploy", ACCESS_VERIFIER_APP_ID=fakes.APP_ID), 1)
        self.assertIn("separate GitHub Apps", self.output)
        self.assertEqual(self.github.calls, [])
        self.assertEqual(self.main("deploy", DEPLOY_VERIFIER_APP_ID=""), 1)

    # --- release coverage: the progress record --------------------------------------
    def progress(self):
        with open(self.k8s) as fh:
            cm = json.load(fh).get("configmaps", {}).get(run.PROGRESS)
        return json.loads(cm["data"]["state"]) if cm and cm.get("data") else None

    def with_progress(self, **state):
        self.set_k8s(**state, configmaps={run.PROGRESS: {
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": run.PROGRESS, "namespace": "deploy-verifier", "resourceVersion": "1"}}})

    def test_progress_is_recorded_and_older_releases_are_not_looked_at_again(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 2000)
        r3 = self.commit("services/links/hello-web/values-dev.yaml", "3", when=T - 1000)
        self.with_progress(applications=[self.app("links-hello-web-dev", history=[(r3, T - 300)])])
        self.set_verify({r3: {"result": "pass"}})
        self.main("deploy")
        self.assertEqual(self.progress(), {"repository": fakes.GITOPS, "watermark": r3, "pending": []})
        reads = lambda: [c[1] for c in self.github.calls if c[0] == "GET" and c[1].endswith("/check-runs")]
        before = len(reads())
        self.main("deploy", t=T + 60)
        # Only the latest release of each values file is looked up again.
        self.assertEqual([p.split("/")[-2] for p in reads()[before:]], [r3])
        self.assertEqual(len(self.github.runs_named("deploy-check/links/hello-web/dev")), 2)

    def test_every_release_after_the_watermark_is_reported_whatever_its_commit_time(self):
        # Commit times can be set to anything: once there is a watermark, a release after
        # it gets a result even if its commit time is before COVERAGE_SINCE.
        r3 = self.commit("services/links/hello-web/values-dev.yaml", "3", when=T - 1000)
        self.with_progress(applications=[self.app("links-hello-web-dev", history=[(r3, T - 300)])])
        self.set_verify({r3: {"result": "pass"}})
        self.main("deploy")
        self.assertEqual(self.progress()["watermark"], r3)
        backdated = self.commit("services/links/hello-web/values-dev.yaml", "4", when=run.COVERAGE_SINCE - 100)
        r5 = self.commit("services/links/hello-web/values-dev.yaml", "5", when=T + 30)
        self.main("deploy", t=T + 60)
        runs = {r["head_sha"]: r for r in self.github.runs_named("deploy-check/links/hello-web/dev")}
        self.assertIn(backdated, runs)
        self.assertEqual((runs[backdated]["status"], runs[backdated]["conclusion"]), ("completed", "failure"))
        self.assertIn(r5, runs)
        self.assertEqual(self.progress()["watermark"], r5)

    def test_open_release_not_reached_in_a_run_stays_open(self):
        # An open release that is not the latest (here: one left open by an earlier run)
        # and is not looked at because the lookup budget ran out stays on the open list.
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 2000)
        r3 = self.commit("services/links/hello-web/values-dev.yaml", "3", when=T - 1000)
        self.with_progress(applications=[self.app("links-hello-web-dev", history=[(r3, T - 300)])])
        with open(self.k8s) as fh:
            state = json.load(fh)
        state["configmaps"][run.PROGRESS]["data"] = {"state": json.dumps(
            {"repository": fakes.GITOPS, "watermark": r3, "pending": [[r2, "links", "hello-web", "dev", T - 2000]]})}
        with open(self.k8s, "w") as fh:
            json.dump(state, fh)
        self.set_verify({r3: {"result": "pass"}})
        with mock.patch.object(run, "LOOKUP_BUDGET", -1):
            self.main("deploy")
        self.assertNotIn(r2, {r["head_sha"] for r in self.github.runs_named("deploy-check/links/hello-web/dev")})
        self.assertEqual(self.progress()["pending"], [[r2, "links", "hello-web", "dev", T - 2000]])
        # Once there is time again, it gets its result and leaves the list.
        self.main("deploy", t=T + 60)
        runs = {r["head_sha"]: r for r in self.github.runs_named("deploy-check/links/hello-web/dev")}
        self.assertEqual((runs[r2]["status"], runs[r2]["conclusion"]), ("completed", "failure"))
        self.assertEqual(self.progress()["pending"], [])

    def test_lost_progress_means_looking_at_everything_again(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 2000)
        r3 = self.commit("services/links/hello-web/values-dev.yaml", "3", when=T - 1000)
        # A watermark that is not on main (or from another repository) is ignored.
        self.with_progress(applications=[self.app("links-hello-web-dev", history=[(r3, T - 300)])])
        with open(self.k8s) as fh:
            state = json.load(fh)
        state["configmaps"][run.PROGRESS]["data"] = {"state": json.dumps(
            {"repository": fakes.GITOPS, "watermark": "f" * 40, "pending": []})}
        with open(self.k8s, "w") as fh:
            json.dump(state, fh)
        self.main("deploy")
        heads = {r["head_sha"] for r in self.github.runs_named("deploy-check/links/hello-web/dev")}
        self.assertEqual(heads, {r2, r3})
        self.assertEqual(self.progress()["watermark"], r3)

    def test_backlog_is_worked_through_across_runs(self):
        shas = [self.commit("services/links/hello-web/values-dev.yaml", str(i), when=T - 3000 + i) for i in range(2, 8)]
        self.with_progress(applications=[self.app("links-hello-web-dev", history=[(shas[-1], T - 300)])])
        clock = iter(range(T, T + 10_000, 7))  # every call to now() moves 7 s on: the budget runs out
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), mock.patch.object(run, "now", side_effect=lambda: next(clock)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            run.main(["run.py", "deploy"])
        self.assertIn("left for the next run", out.getvalue())
        first = {r["head_sha"] for r in self.github.runs_named("deploy-check/links/hello-web/dev")}
        self.assertIn(shas[-1], first)                     # the latest release comes first
        self.assertLess(len(first), len(shas))
        wm = self.progress()["watermark"]
        self.assertIn(wm, shas[:-1])
        for t in (T + 120, T + 240, T + 360):
            self.main("deploy", t=t)
        runs = {r["head_sha"]: r for r in self.github.runs_named("deploy-check/links/hello-web/dev")}
        self.assertEqual(set(runs), set(shas))
        self.assertTrue(all(runs[s]["conclusion"] == "failure" for s in shas[:-1]))
        self.assertEqual(self.progress()["watermark"], shas[-1])

    def test_open_latest_release_is_kept_until_it_has_a_result(self):
        # A prod release waits for its manual sync; the watermark moves past it, but it stays open.
        r2 = self.commit("services/links/hello-web/values-prod.yaml", "2", when=T - 2000)
        self.with_progress(applications=[self.app("links-hello-web-prod", automated=False),
                                         self.app("links-hello-web-dev", history=[])])
        self.main("deploy")
        self.assertIn([r2, "links", "hello-web", "prod", T - 2000], self.progress()["pending"])
        # A newer prod release replaces it: the old one fails as superseded, and is no longer open.
        r3 = self.commit("services/links/hello-web/values-prod.yaml", "3", when=T - 100)
        self.main("deploy", t=T + 60)
        runs = {r["head_sha"]: r for r in self.github.runs_named("deploy-check/links/hello-web/prod")}
        self.assertEqual((runs[r2]["status"], runs[r2]["conclusion"]), ("completed", "failure"))
        self.assertEqual(runs[r3]["status"], "queued")
        pending = self.progress()["pending"]
        self.assertNotIn(r2, [p[0] for p in pending])
        self.assertIn(r3, [p[0] for p in pending])

    def test_open_release_from_before_coverage_start_still_gets_a_result(self):
        # The initial release (before COVERAGE_SINCE) is latest and open, then replaced.
        r1 = fakes.git(self.work, "rev-parse", "HEAD")
        self.with_progress(applications=[self.app("links-hello-web-dev", history=[])])
        self.main("deploy", t=INSTALLED + 10)  # still within AWAIT_SYNC: queued, open
        self.assertIn(r1, [p[0] for p in self.progress()["pending"]])
        self.commit("services/links/hello-web/values-dev.yaml", "2", when=T + 10)
        self.main("deploy", t=T + 60)
        runs = {r["head_sha"]: r for r in self.github.runs_named("deploy-check/links/hello-web/dev")}
        self.assertEqual(runs[r1]["conclusion"], "failure")

    def test_removed_values_file(self):
        r2 = self.commit("services/links/old-api/values-dev.yaml", "2", when=T - 2000)
        os.remove(os.path.join(self.work, "services/links/old-api/values-dev.yaml"))
        fakes.git(self.work, "add", "-A")
        fakes.git(self.work, "commit", "-q", "-m", "remove old-api", when=T - 1000)
        removal = fakes.git(self.work, "rev-parse", "HEAD")
        fakes.git(self.work, "push", "-q", self.remote, "main")
        self.set_k8s(applications=[])
        self.main("deploy")
        runs = {r["head_sha"]: r for r in self.github.runs_named("deploy-check/links/old-api/dev")}
        # The release that was never verified fails; the removal itself is not a release.
        self.assertEqual(set(runs), {r2})
        self.assertEqual(runs[r2]["conclusion"], "failure")
        self.assertIn("removed", runs[r2]["output"]["title"])
        self.assertNotIn(removal, runs)

    def test_runs_of_other_apps_are_ignored(self):
        r2 = self.commit("services/links/hello-web/values-dev.yaml", "2", when=T - 200)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[(r2, T - 100)])])
        self.set_verify({r2: {"result": "pass"}})
        name = "deploy-check/links/hello-web/dev"
        self.github.add_run(name, r2, status="completed", conclusion="success", app_id="999")
        self.main("deploy")
        ours = [r for r in self.github.runs_named(name) if str(r["app"]["id"]) == fakes.APP_ID]
        self.assertEqual([r["conclusion"] for r in ours], ["success"])
        # The fake asks for app_id in the query; the runner filters on it too.
        reads = [c for c in self.github.calls if c[0] == "GET" and c[1].endswith("/check-runs")]
        self.assertTrue(reads and all(q.get("app_id") == fakes.APP_ID for _, _, q, _ in reads))

    def test_manual_prod_waits_queued(self):
        r2 = self.commit("services/links/hello-web/values-prod.yaml", "2", when=T - 99999 + 5000)
        self.set_k8s(applications=[self.app("links-hello-web-dev", history=[]),
                                   self.app("links-hello-web-prod", automated=False)])
        self.main("deploy")
        (r,) = self.github.runs_named("deploy-check/links/hello-web/prod")
        self.assertEqual((r["head_sha"], r["status"]), (r2, "queued"))
        writes = len(self.github.writes())
        self.main("deploy", t=T + 5000)
        self.assertEqual(len(self.github.writes()), writes)        # still queued, not rewritten

    def test_missing_application_fails(self):
        self.set_k8s(applications=[])
        self.main("deploy", t=INSTALLED + run.AWAIT_SYNC)
        (r,) = self.github.runs_named("deploy-check/links/hello-web/dev")
        self.assertEqual(r["conclusion"], "failure")
        self.assertIn("does not exist", r["output"]["title"] + r["output"]["summary"])

    def test_live_lease_holder_blocks_overlap(self):
        self.set_k8s(applications=[], leases={"deploy-check": {
            "apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
            "metadata": {"name": "deploy-check", "namespace": "deploy-verifier", "resourceVersion": "5"},
            "spec": {"holderIdentity": "deploy-check-0-other", "leaseDurationSeconds": 300,
                     "renewTime": run.micro(T - 10)}}})
        self.assertEqual(self.main("deploy"), 0)
        self.assertEqual(self.github.calls, [])
        self.assertIn("another run holds", self.output)

    def test_expired_lease_is_taken_and_released(self):
        self.set_k8s(applications=[], leases={"deploy-check": {
            "apiVersion": "coordination.k8s.io/v1", "kind": "Lease",
            "metadata": {"name": "deploy-check", "namespace": "deploy-verifier", "resourceVersion": "5"},
            "spec": {"holderIdentity": "deploy-check-0-other", "leaseDurationSeconds": 300,
                     "renewTime": run.micro(T - 301)}}})
        self.main("deploy")
        self.assertTrue(self.github.calls)
        with open(self.k8s) as fh:
            self.assertEqual(json.load(fh)["leases"]["deploy-check"]["spec"]["holderIdentity"], "")

    def test_token_is_limited_and_never_stored(self):
        self.set_k8s(applications=[])
        self.main("deploy")
        self.assertEqual([v for v in self.github.tokens.values()],
                         [(fakes.GITOPS, {"checks": "write", "contents": "read", "metadata": "read"})])
        token = next(iter(self.github.tokens))
        for root, _, files in os.walk(os.path.join(self.tmp, "work")):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    self.assertNotIn(token.encode(), fh.read(), os.path.join(root, f))

    def test_extra_permissions_are_refused(self):
        self.github.grant = lambda repo: {"checks": "write", "contents": "write", "metadata": "read"}
        self.set_k8s(applications=[])
        self.assertEqual(self.main("deploy"), 1)
        self.assertIn("expected", self.output)
        self.assertEqual(self.github.writes(), [])


class AccessModeTest(Harness):
    def setUp(self):
        super().setUp()
        self.env["POD_NAME"] = "access-check-1-abcde"
        folder = "terraform/resources/services"
        self.github.files = {
            f"{folder}/orders.json": json.dumps({"team": "mobile", "environments": ["dev", "prod"],
                                                 "queue": True, "bucket": True, "request_issue": 108}),
            f"{folder}/plain.json": json.dumps({"team": "mobile", "environments": ["dev"],
                                                "queue": False, "bucket": False}),
            f"{folder}/access-test.json": json.dumps({"team": "platform", "environments": ["dev"],
                                                      "queue": True, "bucket": True}),
        }
        self.orders_dev = self.commit("services/mobile/orders/values-dev.yaml", "4", when=T - 600)
        self.plain_dev = self.commit("services/mobile/plain/values-dev.yaml", "5", when=T - 590)

    def add_successful_deploy(self, service="orders"):
        sha, digit = (
            (self.orders_dev, "4")
            if service == "orders"
            else (self.plain_dev, "5")
        )
        name = f"deploy-check/mobile/{service}/dev"

        return self.github.add_run(
            name, sha, conclusion="success",
            external_id=f"{name}/{sha}/sha256:{digit * 64}",
        )

    def test_runs_once_after_a_passing_deploy_check(self):
        self.add_successful_deploy()
        self.add_successful_deploy("plain")
        self.assertEqual(self.main("access"), 0, self.output)
        (call,) = self.calls(self.access)          # not plain (no resources), not prod (not released)
        self.assertEqual((call["service"], call["env"], call["kubectl"]), ("orders", "dev", self.kubectl))
        (r,) = self.github.runs_named("access-check/mobile/orders/dev")
        self.assertEqual((r["head_sha"], r["status"], r["conclusion"]), (self.orders_dev, "completed", "success"))
        self.assertEqual(r["external_id"], f"access-check/mobile/orders/dev/{self.orders_dev}")
        self.assertIn("Access check for orders in dev: pass", r["output"]["summary"])
        # Once only.
        self.main("access", t=T + 300)
        self.assertEqual(len(self.calls(self.access)), 1)

    def test_monitoring_runs_for_services_without_aws_resources(self):
        self.add_successful_deploy()
        self.add_successful_deploy("plain")

        self.assertEqual(self.main("access"), 0, self.output)

        calls = self.calls(self.monitoring)
        self.assertEqual(
            {c["service"] for c in calls},
            {"orders", "plain"},
        )

        for service in ("orders", "plain"):
            (result,) = self.github.runs_named(
                f"monitoring-check/mobile/{service}/dev"
            )
            self.assertEqual(result["conclusion"], "success")
            self.assertEqual(
                str(result["app"]["id"]), fakes.ACCESS_APP_ID
            )

        self.main("access", t=T + 300)
        self.assertEqual(len(self.calls(self.monitoring)), 2)

    def test_monitoring_failure_does_not_block_aws_access(self):
        self.add_successful_deploy()

        with open(self.monitoring, "w") as fh:
            json.dump({"orders/dev": "fail"}, fh)

        self.assertEqual(self.main("access"), 0, self.output)

        (monitoring,) = self.github.runs_named(
            "monitoring-check/mobile/orders/dev"
        )
        (access,) = self.github.runs_named(
            "access-check/mobile/orders/dev"
        )

        self.assertEqual(monitoring["conclusion"], "failure")
        self.assertEqual(access["conclusion"], "success")

    def test_monitoring_rejects_invalid_deployment_evidence(self):
        self.github.add_run(
            "deploy-check/mobile/orders/dev",
            self.orders_dev,
            conclusion="success",
        )

        self.assertEqual(self.main("access"), 1, self.output)
        self.assertEqual(self.calls(self.monitoring), [])
        self.assertIn("invalid deployment evidence", self.output)

    def test_monitoring_rejects_superseded_release(self):
        self.add_successful_deploy()

        self.github.latest[
            "services/mobile/orders/values-dev.yaml"
        ] = "f" * 40

        self.assertEqual(self.main("access"), 0, self.output)

        (result,) = self.github.runs_named(
            "monitoring-check/mobile/orders/dev"
        )
        self.assertEqual(result["conclusion"], "failure")
        self.assertIn(
            "Release changed", result["output"]["summary"]
        )

    def test_access_app_identity_and_deploy_app_trust(self):
        # A passing deploy-check from the access verifier's own App (or any App but the
        # deploy verifier's) does not count: no access test runs.
        for app_id in (fakes.ACCESS_APP_ID, "999"):
            self.github.add_run("deploy-check/mobile/orders/dev", self.orders_dev, conclusion="success", app_id=app_id)
        self.main("access")
        self.assertEqual(self.calls(self.access), [])
        reads = [q for m, path, q, _ in self.github.calls if m == "GET" and path.endswith("/check-runs")
                 and q.get("check_name", "").startswith("deploy-check/")]
        self.assertTrue(reads and all(q["app_id"] == fakes.APP_ID for q in reads))
        # With the deploy App's result it runs, and reports as the access App.
        self.add_successful_deploy()
        self.main("access", t=T + 300)
        (r,) = self.github.runs_named("access-check/mobile/orders/dev")
        self.assertEqual(str(r["app"]["id"]), fakes.ACCESS_APP_ID)
        # The access App's tokens are the only ones minted.
        self.assertEqual(set(self.github.token_app.values()), {fakes.ACCESS_APP_ID})

    def test_no_run_without_a_passing_deploy_check(self):
        self.github.add_run("deploy-check/mobile/orders/dev", self.orders_dev, conclusion="failure")
        self.main("access")
        self.assertEqual(self.calls(self.access), [])
        self.assertEqual(self.github.runs_named("access-check/mobile/orders/dev"), [])

    def test_failure_is_reported(self):
        self.add_successful_deploy()
        with open(self.access, "w") as fh:
            json.dump({"orders/dev": "fail"}, fh)
        self.main("access")
        (r,) = self.github.runs_named("access-check/mobile/orders/dev")
        self.assertEqual(r["conclusion"], "failure")

    def test_tokens_per_repository(self):
        self.main("access")
        self.assertEqual(sorted(self.github.tokens.values()),
                         [(fakes.PLATFORM, {"contents": "read", "metadata": "read"}),
                          (fakes.GITOPS, {"checks": "write", "contents": "read", "metadata": "read"})])
        platform = next(t for t, (repo, _) in self.github.tokens.items() if repo == fakes.PLATFORM)
        contents = [c for c in self.github.calls if "/contents/" in c[1]]
        self.assertTrue(contents and all(c[3] == f"token {platform}" for c in contents))

    def test_stale_jobs_are_removed(self):
        old = {"metadata": {"name": "access-test-service-0123456789ab", "creationTimestamp": iso(T - 700)}}
        new = {"metadata": {"name": "access-test-service-ba9876543210", "creationTimestamp": iso(T - 100)}}
        self.set_k8s(jobs={"mobile-dev": [old, new]})
        self.main("access")
        deletes = [c for c in self.calls(self.k8s) if "delete" in c]
        self.assertEqual(deletes, [["-n", "mobile-dev", "delete", "job", old["metadata"]["name"], "--ignore-not-found",
                                    "--cascade=foreground", "--wait=false"]])

    def test_time_budget_leaves_work_for_the_next_run(self):
        self.add_successful_deploy()
        times = iter([T, T, T + run.ACCESS_START_BUDGET + 1] + [T + 999] * 50)
        with mock.patch.object(run, "now", side_effect=lambda: next(times)):
            out = io.StringIO()
            with mock.patch.dict(os.environ, self.env), contextlib.redirect_stdout(out):
                run.main(["run.py", "access"])
        self.assertEqual(self.calls(self.access), [])
        self.assertEqual(self.github.runs_named("access-check/mobile/orders/dev"), [])


if __name__ == "__main__":
    unittest.main()
