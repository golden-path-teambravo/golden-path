"""Offline tests for recording release verification on request issues (TEAMBRAVO-116, 117)."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts.provisioning import record_verification as rv
from scripts.provisioning import request_progress as progress
from scripts.provisioning import request_status as status

APP = "424242"           # the deploy verifier App
ACCESS_APP = "434343"    # the access verifier App
R = "c" * 40
RUNS = "https://github.com/golden-path-teambravo/golden-path-gitops/runs/"


def check_run(n, kind="deploy-check", env="dev", conclusion="success", status_="completed", app=APP, head=R,
              summary="All checks passed."):
    return {"id": n, "name": f"{kind}/mobile/orders/{env}", "head_sha": head, "status": status_,
            "conclusion": conclusion, "app": {"id": int(app)}, "html_url": f"{RUNS}{n}",
            "output": {"summary": summary}}


class FakeGitOps:
    def __init__(self):
        self.releases = {"dev": R}
        self.runs = {}
        self.service_values = {}  # env -> values; none means no Ingress (like a worker)

    def latest_release(self, team, service, env):
        return self.releases.get(env)

    def values(self, team, service, env, release):
        return self.service_values.get(env, {"ingress": {"enabled": False}})

    def run(self, kind, team, service, env, release):
        return self.runs.get((kind, env))


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.issue = 108
        self.comments = []
        self.writes = []
        for module in (progress, status, rv):
            p = patch.object(module, "github_api", side_effect=self.fake_api)
            p.start()
            self.addCleanup(p.stop)
        self.gitops = FakeGitOps()
        self.requests = {"orders": ("mobile", ["dev", "prod"], self.issue)}

    def fake_api(self, endpoint, method="GET", payload=None):
        if method == "GET" and "page=" not in endpoint:
            return {"user": {"login": "priya-dev", "type": "User"}}  # the request issue's author
        if method == "GET":
            page = int(endpoint.rsplit("page=", 1)[1])
            return self.comments[(page - 1) * 100:page * 100]
        self.writes.append((method, endpoint))
        if method == "POST":
            comment = {"id": len(self.comments) + 1, "user": {"login": progress.BOT_LOGIN}, "body": payload["body"]}
            self.comments.append(comment)
            return comment
        if method == "PATCH":
            cid = int(endpoint.rsplit("/", 1)[1])
            for c in self.comments:
                if c["id"] == cid:
                    c["body"] = payload["body"]
                    return c
        raise AssertionError("unexpected API call")

    def record(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return rv.record(self.gitops, self.requests, "777")

    def steps(self):
        return {s: e["reference"] for s, e in progress.read_progress(self.issue)["steps"].items()
                if e["status"] == "succeeded"}

    def access_comments(self):
        return [c for c in self.comments if c["body"].startswith("<!-- linkly-access-check:")]

    def test_passing_deploy_check_is_recorded_once(self):
        self.gitops.runs[("deploy-check", "dev")] = check_run(11)
        self.assertEqual(self.record(), 1)
        self.assertEqual(self.steps(), {"deployment_verified": RUNS + "11"})
        status_comment = [c for c in self.comments if c["body"].startswith(status.MARKER)]
        self.assertEqual(len(status_comment), 1)
        self.assertIn("Deployment verified in the cluster | Recorded | [Open](" + RUNS + "11)", status_comment[0]["body"])
        self.assertIn("Release verification", status_comment[0]["body"])
        writes = len(self.writes)
        self.assertEqual(self.record(), 0)
        self.assertEqual(len(self.writes), writes)

    def test_failed_or_pending_deploy_checks_record_nothing(self):
        self.gitops.runs[("deploy-check", "dev")] = check_run(11, conclusion="failure")
        self.assertEqual(self.record(), 0)
        self.assertEqual(self.writes, [])

    def test_completed_steps_are_never_overwritten(self):
        self.gitops.runs[("deploy-check", "dev")] = check_run(11)
        self.record()
        self.gitops.runs[("deploy-check", "dev")] = check_run(12)
        self.gitops.runs[("deploy-check", "prod")] = check_run(13, env="prod")
        self.gitops.releases["prod"] = "d" * 40
        self.record()
        self.assertEqual(self.steps(), {"deployment_verified": RUNS + "11"})

    def test_access_failure_is_reported_once(self):
        self.gitops.runs[("deploy-check", "dev")] = check_run(11)
        self.gitops.runs[("access-check", "dev")] = check_run(21, kind="access-check", conclusion="failure",
                                                              summary="s3-cleanup failed")
        self.record()
        (comment,) = self.access_comments()
        self.assertTrue(comment["body"].startswith("<!-- linkly-access-check:21 -->\n## AWS access check: failed"))
        self.assertIn("s3-cleanup failed", comment["body"])
        self.assertIn(RUNS + "21", comment["body"])
        self.assertNotIn("access_verified", self.steps())
        self.record()
        self.assertEqual(len(self.access_comments()), 1)

    def test_access_pass_is_reported_and_recorded(self):
        self.gitops.runs[("access-check", "dev")] = check_run(21, kind="access-check")
        self.gitops.releases["prod"] = "d" * 40
        self.gitops.runs[("access-check", "prod")] = check_run(22, kind="access-check", env="prod", head="d" * 40)
        self.record()
        self.assertEqual([c["body"].split("\n", 1)[0] for c in self.access_comments()],
                         ["<!-- linkly-access-check:21 -->", "<!-- linkly-access-check:22 -->"])
        self.assertEqual(self.steps(), {"access_verified": RUNS + "21"})

    def monitoring_comments(self):
        return [
            c for c in self.comments
            if c["body"].startswith("<!-- linkly-monitoring-check:")
        ]

    def test_monitoring_success_is_reported_once(self):
        self.gitops.runs[("monitoring-check", "dev")] = check_run(
            31, kind="monitoring-check", app=ACCESS_APP
        )

        self.assertEqual(self.record(), 1)

        (comment,) = self.monitoring_comments()
        self.assertIn("Monitoring check: passed", comment["body"])
        self.assertIn(RUNS + "31", comment["body"])
        self.assertIn("var-team=mobile", comment["body"])
        self.assertIn("var-environment=dev", comment["body"])
        self.assertIn("var-namespace=mobile-dev", comment["body"])
        self.assertIn("var-service=orders", comment["body"])

        self.assertEqual(self.record(), 0)
        self.assertEqual(len(self.monitoring_comments()), 1)

    def test_monitoring_failure_is_reported(self):
        self.gitops.runs[("monitoring-check", "dev")] = check_run(
            31, kind="monitoring-check", app=ACCESS_APP,
            conclusion="failure", summary="Empty metric result"
        )

        self.assertEqual(self.record(), 1)

        (comment,) = self.monitoring_comments()
        self.assertIn("Monitoring check: failed", comment["body"])
        self.assertIn("Empty metric result", comment["body"])
        self.assertEqual(self.steps(), {})

        self.assertFalse(any(
            c["body"].startswith(status.MARKER)
            for c in self.comments
        ))

    def test_monitoring_prod_dashboard_is_filtered(self):
        self.gitops.releases["prod"] = "d" * 40
        self.gitops.runs[("monitoring-check", "prod")] = check_run(
            32, kind="monitoring-check", app=ACCESS_APP,
            env="prod", head="d" * 40
        )

        self.record()

        (comment,) = self.monitoring_comments()
        self.assertIn("var-environment=prod", comment["body"])
        self.assertIn("var-namespace=mobile-prod", comment["body"])

    def test_comment_is_bounded(self):
        self.gitops.runs[("access-check", "dev")] = check_run(21, kind="access-check", summary="x" * 70000)
        self.record()
        self.assertLessEqual(len(self.access_comments()[0]["body"]), rv.COMMENT_LIMIT)


class GitOpsTest(unittest.TestCase):
    def runs(self, *runs, kind="deploy-check"):
        g = rv.GitOps("t", APP, ACCESS_APP)
        with patch.object(g, "get", return_value={"check_runs": list(runs)}) as get:
            found = g.run(kind, "mobile", "orders", "dev", R)
        self.asked_app = get.call_args.args[1]["app_id"]
        return found

    def test_only_one_completed_run_from_the_verifier(self):
        self.assertEqual(self.runs(check_run(1))["id"], 1)
        self.assertIsNone(self.runs())
        self.assertIsNone(self.runs(check_run(1, app="999")))
        self.assertIsNone(self.runs(check_run(1, head="b" * 40)))
        self.assertIsNone(self.runs(check_run(1, status_="in_progress", conclusion=None)))
        self.assertIsNone(self.runs(check_run(1), check_run(2)))
        self.assertIsNone(self.runs(check_run(1, kind="access-check")))
        bad = check_run(1)
        bad["html_url"] = "https://evil.example/runs/1"
        self.assertIsNone(self.runs(bad))

    def test_each_check_counts_only_from_its_own_app(self):
        # A passing deploy-check created with the access App's key is ignored ...
        self.assertIsNone(self.runs(check_run(1, app=ACCESS_APP)))
        self.assertEqual(self.asked_app, APP)
        # ... and so is an access-check created with the deploy App's key.
        self.assertIsNone(self.runs(check_run(1, kind="access-check", app=APP), kind="access-check"))
        self.assertEqual(self.asked_app, ACCESS_APP)
        self.assertEqual(self.runs(check_run(2, kind="access-check", app=ACCESS_APP), kind="access-check")["id"], 2)
        # The other App's run does not even count as a conflicting duplicate.
        self.assertEqual(self.runs(check_run(1), check_run(3, app=ACCESS_APP))["id"], 1)

    def test_monitoring_requires_the_access_verifier_app(self):
        self.assertIsNone(self.runs(
            check_run(1, kind="monitoring-check", app=APP),
            kind="monitoring-check",
        ))

        self.assertEqual(self.asked_app, ACCESS_APP)

        result = self.runs(
            check_run(2, kind="monitoring-check", app=ACCESS_APP),
            kind="monitoring-check",
        )

        self.assertEqual(result["id"], 2)

    def test_one_app_for_both_checks_is_refused(self):
        with self.assertRaises(ValueError):
            rv.GitOps("t", APP, APP)

    def test_latest_release(self):
        g = rv.GitOps("t", APP, ACCESS_APP)
        with patch.object(g, "get", return_value=[{"sha": R}]) as get:
            self.assertEqual(g.latest_release("mobile", "orders", "prod"), R)
        self.assertEqual(get.call_args.args[1]["path"], "services/mobile/orders/values-prod.yaml")
        with patch.object(g, "get", return_value=[]):
            self.assertIsNone(g.latest_release("mobile", "orders", "prod"))


class LoadRequestsTest(unittest.TestCase):
    def test_only_valid_requests_with_an_issue(self):
        with tempfile.TemporaryDirectory() as d:
            files = {
                "orders.json": {"team": "mobile", "environments": ["dev", "prod"], "queue": True, "bucket": True,
                                "request_issue": 108},
                "old.json": {"team": "links", "environments": ["dev"], "queue": False, "bucket": False},
                "bad-team.json": {"team": "platform", "environments": ["dev"], "request_issue": 3},
                "bad-issue.json": {"team": "links", "environments": ["dev"], "request_issue": True},
            }
            for name, data in files.items():
                Path(d, name).write_text(json.dumps(data))
            Path(d, "broken.json").write_text("{")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rv.load_requests(Path(d)), {"orders": ("mobile", ["dev", "prod"], 108)})

    def test_repository_requests_load(self):
        # The default folder is the repository's request folder, and every
        # manifest there that names its request issue loads with its values.
        # Expected entries come from the files, not a named service, so removing
        # a temporary request (as #132 did) does not break the test.
        self.assertEqual(rv.REQUESTS, Path(__file__).resolve().parents[2] / "terraform" / "resources" / "services")
        expected = {}
        for path in sorted(rv.REQUESTS.glob("*.json")):
            request = json.loads(path.read_text(encoding="utf-8"))
            if "request_issue" in request:
                expected[path.stem] = (request["team"], request["environments"], request["request_issue"])
        self.assertTrue(expected, "no repository request names its request issue")
        self.assertEqual(rv.load_requests(), expected)


class MainTest(unittest.TestCase):
    def test_settings_are_required(self):
        base = {"GITOPS_TOKEN": "t", "DEPLOY_VERIFIER_APP_ID": APP, "ACCESS_VERIFIER_APP_ID": ACCESS_APP,
                "GITHUB_RUN_ID": "5", "GITHUB_REPOSITORY": progress.REPOSITORY}
        for missing in ("GITOPS_TOKEN", "DEPLOY_VERIFIER_APP_ID", "ACCESS_VERIFIER_APP_ID", "GITHUB_RUN_ID",
                        "GITHUB_REPOSITORY"):
            env = {k: v for k, v in base.items() if k != missing}
            with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(rv.main(), 2, missing)

    def test_one_app_for_both_checks_is_refused(self):
        env = {"GITOPS_TOKEN": "t", "DEPLOY_VERIFIER_APP_ID": APP, "ACCESS_VERIFIER_APP_ID": APP,
               "GITHUB_RUN_ID": "5", "GITHUB_REPOSITORY": progress.REPOSITORY}
        err = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err), \
                patch.object(rv, "record", side_effect=AssertionError("must not run")):
            self.assertEqual(rv.main(), 2)
        self.assertIn("separate GitHub Apps", err.getvalue())


class StatusTest(unittest.TestCase):
    def test_new_steps_are_known_and_rendered(self):
        for step in ("deployment_verified", "access_verified"):
            progress.validate_reference(step, RUNS + "5")
            with self.assertRaises(ValueError):
                progress.validate_reference(step, "https://github.com/golden-path-teambravo/golden-path/runs/5")
            self.assertIn(step, status.LABELS)
        steps = list(progress.REFERENCE_PATTERNS)
        self.assertEqual(steps[steps.index("gitops_pr_created") + 1:][:2], ["deployment_verified", "access_verified"])
        labels = list(status.LABELS)
        self.assertEqual(labels[labels.index("gitops_pr_created") + 1:][:2], ["deployment_verified", "access_verified"])


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[2] / ".github/workflows/record-verification.yml"
        self.workflow = yaml.safe_load(path.read_text())
        self.job = self.workflow["jobs"]["record"]
        self.steps = {s["name"]: s for s in self.job["steps"]}

    def test_runs_only_on_main_and_when_a_window_is_active(self):
        cond = self.job["if"]
        self.assertIn("github.ref == 'refs/heads/main'", cond)
        self.assertIn("vars.DEPLOY_VERIFIER_ACTIVE == 'true'", cond)
        self.assertEqual(self.workflow["permissions"], {"contents": "read", "issues": "write"})
        self.assertFalse(self.workflow["concurrency"]["cancel-in-progress"])

    def test_tokens(self):
        w = self.steps["Generate GitHub App Token"]["with"]
        self.assertEqual((w["repositories"], w["permission-checks"], w["permission-contents"]),
                         ("golden-path-gitops", "read", "read"))
        self.assertNotIn("permission-issues", w)
        env = self.steps["Record Results on Request Issues"]["env"]
        self.assertEqual(env, {"GITOPS_TOKEN": "${{ steps.app-token.outputs.token }}",
                               "GH_TOKEN": "${{ github.token }}",
                               "DEPLOY_VERIFIER_APP_ID": "${{ vars.DEPLOY_VERIFIER_APP_ID }}",
                               "ACCESS_VERIFIER_APP_ID": "${{ vars.ACCESS_VERIFIER_APP_ID }}",
                               # Non-secret: keep the shared dashboards when the status is rebuilt (#153).
                               "ARGOCD_DASHBOARD_URL": "${{ vars.ARGOCD_DASHBOARD_URL }}",
                               "GRAFANA_DASHBOARD_URL": "${{ vars.GRAFANA_DASHBOARD_URL }}"})
        self.assertFalse(self.steps["Checkout Repository"]["with"]["persist-credentials"])


if __name__ == "__main__":
    unittest.main()
