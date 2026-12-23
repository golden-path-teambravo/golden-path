"""Offline tests: requests continue once their infrastructure is applied (TEAMBRAVO-112)."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.provisioning import continue_requests as cont

REPOSITORY = "golden-path-teambravo@363236741/orders@1507000001"
RUN_URL = "https://github.com/golden-path-teambravo/golden-path/actions/runs/777"
MANIFEST = {"github_repository": REPOSITORY, "team": "links", "environments": ["dev"],
            "queue": False, "bucket": False, "request_issue": 101}
REPO = {"name": "orders", "id": 1507000001, "archived": False,
        "owner": {"login": "golden-path-teambravo", "id": 363236741}}


def progress(*done):
    steps = {step: {"status": "pending", "reference": None}
             for step in ("resource_request_created", "infrastructure_applied", "image_published")}
    for step in done:
        steps[step] = {"status": "succeeded", "reference": "x"}
    return {"version": 1, "issue": 101, "steps": steps}


class FakeGitHub:
    """Records service repository calls; the variable starts missing.

    A dispatch adds a queued workflow_dispatch run, as GitHub does.
    """

    def __init__(self, repo=REPO, variable=None, runs=None):
        self.repo, self.variable, self.calls = dict(repo), variable, []
        self.runs = list(runs or [])

    def __call__(self, endpoint, method="GET", payload=None):
        self.calls.append((method, endpoint, payload))
        if "/actions/workflows/ci.yml/runs?" in endpoint and method == "GET":
            self.assert_dispatch_runs_only(endpoint)
            return {"workflow_runs": self.runs}
        if endpoint == "repos/golden-path-teambravo/orders" and method == "GET":
            return self.repo
        if endpoint.endswith("/actions/variables/PUBLISH_READY") and method == "GET":
            if self.variable is None:
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 404: Not Found")
            return {"name": "PUBLISH_READY", "value": self.variable}
        if endpoint.endswith("/actions/variables") and method == "POST":
            self.variable = payload["value"]
            return {}
        if endpoint.endswith("/actions/variables/PUBLISH_READY") and method == "PATCH":
            self.variable = payload["value"]
            return {}
        if endpoint.endswith("/actions/workflows/ci.yml/dispatches") and method == "POST":
            self.runs.append({"status": "queued", "conclusion": None})
            return {}
        raise AssertionError((method, endpoint))

    @staticmethod
    def assert_dispatch_runs_only(endpoint):
        assert "event=workflow_dispatch" in endpoint and "branch=main" in endpoint, endpoint

    def dispatched(self):
        return [call for call in self.calls if call[1].endswith("/dispatches")]


class ContinueRequest(unittest.TestCase):
    def run_one(self, github, state, manifest=MANIFEST):
        with mock.patch.object(cont, "repo_api", side_effect=github), \
             mock.patch.object(cont, "read_progress", return_value=state), \
             mock.patch.object(cont, "record_success") as record, \
             mock.patch.object(cont, "update_status") as status:
            result = cont.continue_request("orders", manifest, RUN_URL, "777")
        return result, record, status

    def test_applied_request_is_marked_ready_started_and_recorded(self):
        github = FakeGitHub()
        result, record, status = self.run_one(github, progress("resource_request_created"))
        self.assertEqual(result, "publish started")
        self.assertEqual(github.variable, "true")
        self.assertEqual(github.dispatched(),
                         [("POST", "repos/golden-path-teambravo/orders/actions/workflows/ci.yml/dispatches",
                           {"ref": "main"})])
        record.assert_called_once_with(101, "infrastructure_applied", RUN_URL)
        status.assert_called_once_with(101, "resources", "success", "resources", "777")

    def test_publish_is_started_only_after_the_repository_is_ready(self):
        github = FakeGitHub()
        self.run_one(github, progress())
        methods = [(method, endpoint.rsplit("/", 1)[-1]) for method, endpoint, _ in github.calls]
        self.assertLess(methods.index(("POST", "variables")), methods.index(("POST", "dispatches")))

    def test_retry_after_progress_failed_does_not_publish_twice(self):
        # Regression (#107 review): CI started, then saving progress failed.
        github = FakeGitHub()
        with mock.patch.object(cont, "repo_api", side_effect=github), \
             mock.patch.object(cont, "read_progress", return_value=progress()), \
             mock.patch.object(cont, "record_success", side_effect=subprocess.CalledProcessError(1, "gh")), \
             mock.patch.object(cont, "update_status"):
            with self.assertRaises(subprocess.CalledProcessError):
                cont.continue_request("orders", MANIFEST, RUN_URL, "777")
        self.assertEqual(len(github.dispatched()), 1)

        # The retry finds the run already started and only records progress.
        result, record, _ = self.run_one(github, progress())
        self.assertEqual(result, "publish already started")
        self.assertEqual(len(github.dispatched()), 1)
        record.assert_called_once_with(101, "infrastructure_applied", RUN_URL)

    def test_running_or_passed_run_is_not_started_again(self):
        for run in ({"status": "in_progress", "conclusion": None},
                    {"status": "completed", "conclusion": "success"}):
            with self.subTest(run=run):
                github = FakeGitHub(runs=[run])
                result, record, _ = self.run_one(github, progress())
                self.assertEqual(result, "publish already started")
                self.assertEqual(github.dispatched(), [])
                record.assert_called_once()

    def test_failed_or_cancelled_run_is_started_again(self):
        for conclusion in ("failure", "cancelled"):
            with self.subTest(conclusion=conclusion):
                github = FakeGitHub(runs=[{"status": "completed", "conclusion": conclusion}])
                result, _, _ = self.run_one(github, progress())
                self.assertEqual(result, "publish started")
                self.assertEqual(len(github.dispatched()), 1)

    def test_runs_that_cannot_be_listed_start_nothing(self):
        github = FakeGitHub()

        def failing(endpoint, method="GET", payload=None):
            if "/runs?" in endpoint:
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")
            return github(endpoint, method, payload)

        with mock.patch.object(cont, "repo_api", side_effect=failing), \
             mock.patch.object(cont, "read_progress", return_value=progress()), \
             mock.patch.object(cont, "record_success") as record, \
             mock.patch.object(cont, "update_status"):
            with self.assertRaises(subprocess.CalledProcessError):
                cont.continue_request("orders", MANIFEST, RUN_URL, "777")
        self.assertEqual(github.dispatched(), [])
        record.assert_not_called()

    def test_existing_variable_is_corrected_and_true_is_left_alone(self):
        github = FakeGitHub(variable="false")
        self.run_one(github, progress())
        self.assertEqual(github.variable, "true")
        github = FakeGitHub(variable="true")
        self.run_one(github, progress())
        self.assertNotIn("PATCH", [method for method, _, _ in github.calls])

    def test_already_continued_request_repeats_nothing(self):
        github = FakeGitHub()
        result, record, _ = self.run_one(github, progress("infrastructure_applied"))
        self.assertEqual(result, "already continued")
        self.assertEqual(github.calls, [])
        record.assert_not_called()

    def test_request_with_a_published_image_repeats_nothing(self):
        github = FakeGitHub()
        result, _, _ = self.run_one(github, progress("image_published"))
        self.assertEqual(result, "image already published")
        self.assertEqual(github.calls, [])

    def test_recreated_or_renamed_repository_is_refused(self):
        for change in ({"id": 1507000999}, {"name": "orders-v2"}, {"owner": {"login": "someone", "id": 1}}):
            with self.subTest(change=change):
                github = FakeGitHub(repo={**REPO, **change})
                with self.assertRaisesRegex(ValueError, "does not match"):
                    self.run_one(github, progress())
                self.assertEqual(github.dispatched(), [])
                self.assertIsNone(github.variable)

    def test_archived_repository_is_refused(self):
        github = FakeGitHub(repo={**REPO, "archived": True})
        with self.assertRaisesRegex(ValueError, "archived"):
            self.run_one(github, progress())
        self.assertEqual(github.dispatched(), [])

    def test_dispatch_failure_records_nothing(self):
        github = FakeGitHub()

        def failing(endpoint, method="GET", payload=None):
            if endpoint.endswith("/dispatches"):
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 403")
            return github(endpoint, method, payload)

        with mock.patch.object(cont, "repo_api", side_effect=failing), \
             mock.patch.object(cont, "read_progress", return_value=progress()), \
             mock.patch.object(cont, "record_success") as record, \
             mock.patch.object(cont, "update_status"):
            with self.assertRaises(subprocess.CalledProcessError):
                cont.continue_request("orders", MANIFEST, RUN_URL, "777")
        record.assert_not_called()

    def test_status_comment_failure_does_not_fail_the_request(self):
        github = FakeGitHub()
        with mock.patch.object(cont, "repo_api", side_effect=github), \
             mock.patch.object(cont, "read_progress", return_value=progress()), \
             mock.patch.object(cont, "record_success") as record, \
             mock.patch.object(cont, "update_status", side_effect=ValueError("status")):
            self.assertEqual(cont.continue_request("orders", MANIFEST, RUN_URL, "777"), "publish started")
        record.assert_called_once()

    def test_other_variable_errors_are_not_treated_as_missing(self):
        def forbidden(endpoint, method="GET", payload=None):
            if endpoint.endswith("/variables/PUBLISH_READY"):
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 403: Forbidden")
            return FakeGitHub()(endpoint, method, payload)

        with mock.patch.object(cont, "repo_api", side_effect=forbidden):
            with self.assertRaises(subprocess.CalledProcessError):
                cont.mark_ready("orders")


class Manifests(unittest.TestCase):
    def write(self, directory, name, manifest):
        (Path(directory) / name).write_text(json.dumps(manifest))

    def test_reads_and_validates_every_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write(directory, "orders.json", MANIFEST)
            self.assertEqual(cont.manifests(directory), {"orders": MANIFEST})

    def test_empty_directory_continues_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(cont.manifests(directory), {})

    def test_invalid_manifests_are_refused(self):
        for name, manifest in (
            ("orders.json", {**MANIFEST, "github_repository": REPOSITORY.replace("orders", "payments")}),
            ("orders.json", {**MANIFEST, "request_issue": "101"}),
            ("orders.json", {**MANIFEST, "request_issue": 0}),
            ("Orders.json", MANIFEST),
        ):
            with self.subTest(name=name, manifest=manifest):
                with tempfile.TemporaryDirectory() as directory:
                    self.write(directory, name, manifest)
                    with self.assertRaises(ValueError):
                        cont.manifests(directory)


class CommandLine(unittest.TestCase):
    def test_list_prints_services(self):
        with mock.patch.object(cont, "manifests", return_value={"orders": MANIFEST, "reports": MANIFEST}), \
             mock.patch("sys.argv", ["continue_requests.py", "--list"]), \
             mock.patch("builtins.print") as output:
            cont.main()
        output.assert_called_once_with("orders,reports")

    def test_run_url_must_be_this_run(self):
        for url, run_id in ((RUN_URL, "778"), ("https://example.com/actions/runs/777", "777"), ("", "777")):
            with self.subTest(url=url):
                with mock.patch.object(cont, "manifests", return_value={}), \
                     mock.patch.dict("os.environ", {"RUN_URL": url, "GITHUB_RUN_ID": run_id}), \
                     mock.patch("sys.argv", ["continue_requests.py"]), \
                     self.assertRaises(SystemExit):
                    cont.main()

    def test_one_failure_does_not_stop_the_others_and_fails_the_run(self):
        calls = []

        def fake(service, manifest, run_url, run_id):
            calls.append(service)
            if service == "orders":
                raise ValueError("Service repository does not match its manifest")
            return "publish started"

        with mock.patch.object(cont, "manifests", return_value={"orders": MANIFEST, "reports": MANIFEST}), \
             mock.patch.object(cont, "continue_request", side_effect=fake), \
             mock.patch.dict("os.environ", {"RUN_URL": RUN_URL, "GITHUB_RUN_ID": "777"}), \
             mock.patch("sys.argv", ["continue_requests.py"]), \
             mock.patch("builtins.print"), \
             self.assertRaises(SystemExit) as stopped:
            cont.main()
        self.assertEqual(calls, ["orders", "reports"])
        self.assertIn("orders", str(stopped.exception))


if __name__ == "__main__":
    unittest.main()
