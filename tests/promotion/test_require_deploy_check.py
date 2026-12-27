"""Tests for scripts/promotion/require_deploy_check.py and its step in promote-image.yml (TEAMBRAVO-116).

Run from the repository root:
  python3 -B -m unittest discover -s tests/promotion

The GitHub API is a local fake server; nothing reaches GitHub.
"""

import contextlib
import http.server
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
import urllib.parse

import yaml

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
spec = importlib.util.spec_from_file_location("gate", os.path.join(REPO, "scripts", "promotion",
                                                                   "require_deploy_check.py"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

GITOPS = "golden-path-teambravo/golden-path-gitops"
APP = "424242"
ACCESS_APP = "434343"      # the access verifier App: never trusted by the gate
NAME = "deploy-check/links/hello-web/dev"
R, OLD = "c" * 40, "b" * 40
DIGEST = "sha256:" + "a" * 64
TOKEN = "ghs_promotiontoken"


class FakeGitHub:
    def __init__(self):
        self.latest = R          # latest commit to the dev values file
        self.runs = []
        self.status = {}         # path -> forced HTTP status
        self.calls = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                q = dict(urllib.parse.parse_qsl(url.query))
                fake.calls.append((url.path, q, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self.reply(401, {"message": "Bad credentials"})
                if url.path in fake.status:
                    return self.reply(fake.status[url.path], {"message": "nope"})
                if url.path == f"/repos/{GITOPS}/commits":
                    ok = q == {"sha": "main", "path": "services/links/hello-web/values-dev.yaml", "per_page": "1"}
                    return self.reply(200, [{"sha": fake.latest}] if ok and fake.latest else [])
                if url.path.startswith(f"/repos/{GITOPS}/commits/") and url.path.endswith("/check-runs"):
                    sha = url.path.split("/")[-2]
                    # Like GitHub: filtered by commit, name and app_id.
                    runs = [r for r in fake.runs if r["head_sha"] == sha and r["name"] == q.get("check_name")
                            and str(r["app"]["id"]) == q.get("app_id")]
                    return self.reply(200, {"total_count": len(runs), "check_runs": runs})
                return self.reply(404, {"message": "Not Found"})

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, head=R, status="completed", conclusion="success", external_id=None, app=APP, name=NAME):
        n = len(self.runs) + 1
        run = {"id": n, "name": name, "head_sha": head, "status": status, "conclusion": conclusion,
               "external_id": external_id if external_id is not None else f"{name}/{head}/{DIGEST}",
               "app": {"id": int(app)}, "html_url": f"https://github.com/{GITOPS}/runs/{n}"}
        self.runs.append(run)
        return run

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class GateTest(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.close)

    def run_gate(self, evidence=None, digest=DIGEST, app=APP, token=TOKEN, service="hello-web",
                 access_app=ACCESS_APP, github_output=None):
        if evidence is None:
            evidence = f"https://github.com/{GITOPS}/runs/1"
        out = io.StringIO()
        env = {"GH_TOKEN": token} if token else {}
        if github_output:
            env["GITHUB_OUTPUT"] = github_output
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                unittest.mock.patch.dict(os.environ, env, clear=True):
            rc = gate.main(["gate", "--team", "links", "--service", service, "--verified-digest", digest,
                            "--evidence", evidence, "--app-id", app, "--access-app-id", access_app,
                            "--api", self.gh.url])
        self.output = out.getvalue()
        self.assertNotIn(TOKEN, self.output)
        return rc

    def assert_refused(self, words, **kw):
        self.assertEqual(self.run_gate(**kw), 1, self.output)
        self.assertIn(words, self.output)
        self.assertTrue(self.output.startswith("::error::Promotion refused: "))
        self.assertEqual(self.output.count("\n"), 1)        # one workflow command line only

    def test_passing_check_for_this_release_and_digest(self):
        self.gh.add()
        self.assertEqual(self.run_gate(), 0, self.output)
        self.assertIn("runs/1", self.output)

    def test_no_check_run(self):
        self.assert_refused("no check run from the deploy verifier")

    def test_pending(self):
        for status in ("queued", "in_progress"):
            self.gh.runs = []
            self.gh.add(status=status, conclusion=None)
            self.assert_refused(f"still {status}")

    def test_not_successful(self):
        for conclusion in ("failure", "neutral", "cancelled", "timed_out", "action_required", "skipped", None):
            self.gh.runs = []
            self.gh.add(conclusion=conclusion)
            self.assert_refused(f"concluded {conclusion}")

    def test_untrusted_app(self):
        self.gh.add(app="999")       # a passing run from another App (or a workflow) does not count
        self.assert_refused("no check run from the deploy verifier")

    def test_untrusted_app_even_if_the_api_ignored_the_filter(self):
        self.gh.add(app="999")
        runs = self.gh.runs
        with unittest.mock.patch.object(gate, "get", side_effect=[[{"sha": R}], {"check_runs": runs}]):
            self.assert_refused("no check run from the deploy verifier")

    def test_passing_run_from_the_access_app_cannot_authorise(self):
        # Same name, release, digest and conclusion as a genuine pass, but created
        # with the access verifier App's key.
        self.gh.add(app=ACCESS_APP)
        self.assert_refused("no check run from the deploy verifier")
        runs = self.gh.runs
        with unittest.mock.patch.object(gate, "get", side_effect=[[{"sha": R}], {"check_runs": runs}]):
            self.assert_refused("no check run from the deploy verifier")

    def test_access_app_run_is_ignored_beside_a_failed_deploy_run(self):
        # A failed run from the deploy App stays failed when the access App adds a pass.
        self.gh.add(conclusion="failure")
        access = self.gh.add(app=ACCESS_APP)
        runs = self.gh.runs
        with unittest.mock.patch.object(gate, "get", side_effect=[[{"sha": R}], {"check_runs": runs}]):
            self.assert_refused("concluded failure", evidence=access["html_url"])
        self.assertNotIn("check runs exist", self.output)

    def test_one_app_for_both_verifiers_is_refused(self):
        self.gh.add()
        self.assertEqual(self.run_gate(access_app=APP), 2)
        self.assertIn("separate GitHub Apps", self.output)
        self.assertEqual(self.run_gate(access_app=""), 2)
        self.assertIn("ACCESS_VERIFIER_APP_ID", self.output)
        self.assertEqual(self.run_gate(access_app="0x1"), 2)
        self.assertEqual(self.gh.calls, [])

    def test_stale_release(self):
        # A newer dev release exists: a pass on the older one does not authorise promotion.
        self.gh.add(head=OLD)
        self.gh.latest = R
        self.assert_refused(f"latest dev release {R}")

    def test_digest_mismatch(self):
        self.gh.add(external_id=f"{NAME}/{R}/sha256:{'f' * 64}")
        self.assert_refused("not the one verified in dev")

    def test_external_id_without_digest_or_for_another_release(self):
        for ext in (f"{NAME}/{R}", f"{NAME}/{OLD}/{DIGEST}", f"deploy-check/links/hello-web/prod/{R}/{DIGEST}", ""):
            self.gh.runs = []
            self.gh.add(external_id=ext)
            self.assert_refused("not the one verified in dev")

    def test_duplicate_runs(self):
        self.gh.add()
        self.gh.add()
        self.assert_refused("2 check runs exist")

    def test_other_check_names_are_ignored(self):
        self.gh.add(name="deploy-check/links/hello-web/prod", external_id=f"{NAME}/{R}/{DIGEST}")
        self.assert_refused("no check run from the deploy verifier")

    def test_evidence_must_be_the_check_run(self):
        self.gh.add()
        for evidence in (f"https://github.com/{GITOPS}/runs/2", "https://example.com/healthy", "nonsense"):
            self.assert_refused("must be the passing check run", evidence=evidence)

    def test_no_dev_release(self):
        self.gh.latest = None
        self.assert_refused("no commit on GitOps main changes services/links/hello-web/values-dev.yaml")

    def test_api_errors_refuse(self):
        self.gh.add()
        self.gh.status[f"/repos/{GITOPS}/commits/{R}/check-runs"] = 403
        self.assert_refused("checks:read")

    def test_bad_input(self):
        self.assertEqual(self.run_gate(app=""), 2)
        self.assertIn("DEPLOY_VERIFIER_APP_ID", self.output)
        self.assertEqual(self.run_gate(digest="sha256:abc"), 2)
        self.assertEqual(self.run_gate(token=""), 2)
        self.assertEqual(self.run_gate(service="Hello_Web"), 2)
        self.assertEqual(self.gh.calls, [])

    def test_api_text_cannot_inject_workflow_commands(self):
        self.gh.add(external_id="x\n::add-mask::y\n::set-env name=A::b")
        self.assert_refused("not the one verified in dev")
        self.gh.runs = []
        self.gh.add(status="in_progress\n::add-mask::y", conclusion=None)
        self.assert_refused("still in_progress ::add-mask::y")
        self.assertNotIn("\n::", self.output.rstrip("\n"))

    def test_run_on_another_commit_even_if_the_api_returned_it(self):
        run = self.gh.add(head=OLD)
        with unittest.mock.patch.object(gate, "get", side_effect=[[{"sha": R}], {"check_runs": [run]}]):
            self.assert_refused("no check run from the deploy verifier")


class OneClickTest(unittest.TestCase):
    """TEAMBRAVO-118: empty digest and evidence mean "release what passed in dev"."""

    setUp = GateTest.setUp
    run_gate = GateTest.run_gate

    def find(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.remove, path)
        rc = self.run_gate(digest="", evidence="", github_output=path)
        with open(path, encoding="utf-8") as fh:
            return rc, fh.read()

    def test_finds_the_digest_and_evidence_of_the_passing_dev_release(self):
        self.gh.add()
        rc, outputs = self.find()
        self.assertEqual(rc, 0, self.output)
        self.assertEqual(outputs, f"verified_digest={DIGEST}\n"
                                  f"verification_evidence=https://github.com/{GITOPS}/runs/1\n")

    def test_finding_keeps_every_gate_rule(self):
        for setup, words in (
            (lambda: None, "no check run from the deploy verifier"),
            (lambda: self.gh.add(conclusion="failure"), "concluded failure"),
            (lambda: self.gh.add(status="in_progress", conclusion=None), "still in_progress"),
            (lambda: self.gh.add(head=OLD), "no check run from the deploy verifier"),
            (lambda: self.gh.add(app=ACCESS_APP), "no check run from the deploy verifier"),
            (lambda: (self.gh.add(), self.gh.add()), "2 check runs exist"),
        ):
            with self.subTest(words=words):
                self.gh.runs = []
                setup()
                rc, outputs = self.find()
                self.assertEqual(rc, 1, self.output)
                self.assertIn(words, self.output)
                self.assertEqual(outputs, "")       # nothing for later steps to use

    def test_finding_needs_a_recorded_digest_for_this_release(self):
        for ext in (f"{NAME}/{R}", f"{NAME}/{R}/sha256:abc", f"{NAME}/{OLD}/{DIGEST}",
                    f"{NAME}/{R}/{DIGEST}\nverified_digest=sha256:{'f' * 64}", ""):
            with self.subTest(ext=ext):
                self.gh.runs = []
                self.gh.add(external_id=ext)
                rc, outputs = self.find()
                self.assertEqual(rc, 1, self.output)
                self.assertIn("does not record a verified digest", self.output)
                self.assertEqual(outputs, "")

    def test_finding_refuses_an_unexpected_run_url(self):
        run = self.gh.add()
        run["html_url"] = "https://example.com/runs/1"
        rc, outputs = self.find()
        self.assertEqual(rc, 1)
        self.assertIn("unexpected check run URL", self.output)
        self.assertEqual(outputs, "")

    def test_digest_and_evidence_go_together(self):
        self.gh.add()
        self.assertEqual(self.run_gate(digest=""), 2)
        self.assertIn("give both", self.output)
        self.assertEqual(self.run_gate(evidence=""), 2)
        self.assertEqual(self.gh.calls, [])

    def test_given_values_are_also_passed_on(self):
        self.gh.add()
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.remove, path)
        self.assertEqual(self.run_gate(github_output=path), 0, self.output)
        with open(path, encoding="utf-8") as fh:
            self.assertIn(f"verified_digest={DIGEST}", fh.read())


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(REPO, ".github", "workflows", "promote-image.yml"), encoding="utf-8") as fh:
            self.workflow = yaml.safe_load(fh)
        self.steps = self.workflow["jobs"]["promote"]["steps"]
        self.names = [s.get("name") for s in self.steps]

    def step(self, name):
        return self.steps[self.names.index(name)]

    def test_gate_runs_before_anything_is_proposed(self):
        gate_at = self.names.index("Require Passing Dev Deploy Check")
        for later in ("Verify and Copy Dev Digest", "Create Promotion Pull Request"):
            self.assertLess(gate_at, self.names.index(later))
        self.assertLess(self.names.index("Checkout Platform Repository"), gate_at)

    def test_gate_inputs(self):
        s = self.step("Require Passing Dev Deploy Check")
        self.assertEqual(s["env"], {"GH_TOKEN": "${{ steps.app-token.outputs.token }}",
                                    "DEPLOY_VERIFIER_APP_ID": "${{ vars.DEPLOY_VERIFIER_APP_ID }}",
                                    "ACCESS_VERIFIER_APP_ID": "${{ vars.ACCESS_VERIFIER_APP_ID }}"})
        for arg in ('--team "$TEAM"', '--service "$SERVICE_NAME"', '--verified-digest "$VERIFIED_DIGEST"',
                    '--evidence "$VERIFICATION_EVIDENCE"', '--app-id "$DEPLOY_VERIFIER_APP_ID"',
                    '--access-app-id "$ACCESS_VERIFIER_APP_ID"',
                    "platform/scripts/promotion/require_deploy_check.py"):
            self.assertIn(arg, s["run"])
        # Inputs reach the script through the environment, never interpolated into the shell.
        self.assertNotIn("${{ inputs", s["run"])
        self.assertNotIn("continue-on-error", s)
        self.assertNotIn("if", s)

    def test_token_can_read_checks(self):
        w = self.step("Generate GitHub App Token")["with"]
        self.assertEqual(w["permission-checks"], "read")
        self.assertEqual(w["repositories"], "golden-path-gitops")

    def test_platform_checkout_keeps_no_credentials(self):
        s = self.step("Checkout Platform Repository")
        self.assertEqual(s["with"], {"path": "platform", "persist-credentials": False})
        self.assertRegex(s["uses"], r"^actions/checkout@[0-9a-f]{40}$")

    def test_one_click_inputs_are_optional(self):
        inputs = self.workflow[True]["workflow_dispatch"]["inputs"] if True in self.workflow \
            else self.workflow["on"]["workflow_dispatch"]["inputs"]
        for name in ("verified_digest", "verification_evidence"):
            self.assertIs(inputs[name]["required"], False)
            self.assertEqual(inputs[name]["default"], "")
        self.assertIs(inputs["team"]["required"], True)
        self.assertIs(inputs["service_name"]["required"], True)

    def test_later_steps_use_only_what_the_gate_checked(self):
        self.assertEqual(self.step("Require Passing Dev Deploy Check")["id"], "gate")
        for name in ("Verify and Copy Dev Digest", "Create Promotion Pull Request"):
            env = self.step(name)["env"]
            self.assertEqual(env["VERIFIED_DIGEST"], "${{ steps.gate.outputs.verified_digest }}")
            self.assertEqual(env["VERIFICATION_EVIDENCE"], "${{ steps.gate.outputs.verification_evidence }}")

    def test_clicking_again_reuses_the_open_pr_for_the_same_digest(self):
        run = self.step("Create Promotion Pull Request")["run"]
        self.assertIn('"Verified dev digest: ${VERIFIED_DIGEST}"', run)
        self.assertIn("already open", run)
        self.assertIn("for another digest is open", run)
        self.assertNotIn("A promotion PR already exists for this service", run)

    def test_only_from_main(self):
        self.assertIn("github.ref == 'refs/heads/main'", self.workflow["jobs"]["promote"]["if"])


if __name__ == "__main__":
    unittest.main()
