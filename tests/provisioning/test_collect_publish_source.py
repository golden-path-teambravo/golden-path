"""Offline tests for collecting service publishing evidence."""

import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from scripts.provisioning import collect_publish_source as source
from scripts.provisioning.verify_service_image import verify_service_image

SHA = "a" * 40
PUBLISH_SHA = "b" * 40
DIGEST = "sha256:" + "c" * 64


class TestCollectPublishSource(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "github_repository": "golden-path-teambravo@100/demo-api@200"
        }
        self.prefix = "repos/golden-path-teambravo/demo-api"
        self.runs_path = (
            f"{self.prefix}/actions/workflows/300/runs"
            f"?branch=main&head_sha={SHA}&per_page=100"
        )
        self.jobs_path = (
            f"{self.prefix}/actions/runs/400/attempts/2/jobs"
            "?per_page=100"
        )
        self.run = {
            "id": 400,
            "run_number": 10,
            "run_attempt": 2,
            "workflow_id": 300,
            "repository": {
                "id": 200,
                "owner": {"id": 100},
                "fork": False,
            },
            "head_repository": {"id": 200},
            "head_branch": "main",
            "head_sha": SHA,
            "event": "push",
            "status": "completed",
            "conclusion": "success",
            "referenced_workflows": [{
                "path": (
                    "golden-path-teambravo/golden-path/"
                    ".github/workflows/reusable-publish.yml@workflows-v0.2.0"
                ),
                "sha": PUBLISH_SHA,
            }],
        }
        self.publish_job = {
            "name": "publish / Publish Accepted Image",
            "status": "completed",
            "conclusion": "success",
        }
        self.responses = {
            f"{self.prefix}/git/ref/heads/main": {"object": {"sha": SHA}},
            f"{self.prefix}/actions/workflows/ci.yml": {"id": 300},
            self.runs_path: [{"workflow_runs": [deepcopy(self.run)]}],
            f"{self.prefix}/actions/runs/400": deepcopy(self.run),
            self.jobs_path: [
                {"jobs": [{"name": "build", "conclusion": "success"}]},
                {"jobs": [deepcopy(self.publish_job)]},
            ],
        }

        patcher = patch.object(
            source, "github_api", side_effect=self.read_response
        )
        self.api = patcher.start()
        self.addCleanup(patcher.stop)

    def read_response(self, endpoint, *, paginate=False):
        self.assertIn(endpoint, self.responses)
        response = self.responses[endpoint]
        self.assertEqual(paginate, isinstance(response, list))
        return deepcopy(response)

    def collect(self, **kwargs):
        return source.collect_publish_source(
            service="demo-api",
            manifest=self.manifest,
            **kwargs,
        )

    def verify(self, evidence):
        return verify_service_image(
            **evidence,
            approved_publish_shas={PUBLISH_SHA},
            image={
                "registryId": "264724983119",
                "repositoryName": "linkly/demo-api",
                "imageTags": [f"{SHA}-400-2"],
                "imageDigest": DIGEST,
            },
        )

    def add_newer_run(self, *, conclusion="success"):
        newer = {
            **deepcopy(self.run),
            "id": 401,
            "run_number": 11,
            "conclusion": conclusion,
        }
        self.responses[self.runs_path].append({
            "workflow_runs": [newer]
        })
        self.responses[f"{self.prefix}/actions/runs/401"] = newer
        self.responses[
            f"{self.prefix}/actions/runs/401/attempts/2/jobs?per_page=100"
        ] = [{"jobs": [deepcopy(self.publish_job)]}]

    def test_explicit_run_collects_verifiable_evidence(self):
        evidence = self.collect(source_run_id=400, source_run_attempt=2)

        self.assertEqual(self.verify(evidence), DIGEST)
        self.assertEqual(len(evidence["jobs"]), 2)
        self.api.assert_any_call(self.jobs_path, paginate=True)

    def test_reconciliation_selects_newest_run_across_pages(self):
        self.add_newer_run()
        evidence = self.collect()

        self.assertEqual(evidence["run"]["id"], 401)
        self.assertEqual(evidence["latest_run"]["id"], 401)
        self.api.assert_any_call(self.runs_path, paginate=True)
        self.assertNotIn("status=", self.runs_path)

    def test_newest_failure_does_not_fall_back_to_older_success(self):
        self.add_newer_run(conclusion="failure")
        evidence = self.collect()

        self.assertEqual(evidence["run"]["id"], 401)
        with self.assertRaisesRegex(ValueError, "did not succeed"):
            self.verify(evidence)

    def test_verifier_rejects_superseded_explicit_run(self):
        self.add_newer_run()
        evidence = self.collect(source_run_id=400, source_run_attempt=2)

        with self.assertRaisesRegex(ValueError, "superseded"):
            self.verify(evidence)

    def test_old_attempt_is_rejected_before_jobs_are_read(self):
        with self.assertRaisesRegex(ValueError, "attempt.*superseded"):
            self.collect(source_run_id=400, source_run_attempt=1)

        self.assertFalse(any(
            "/jobs" in call.args[0]
            for call in self.api.call_args_list
        ))

    def test_invalid_or_partial_run_identity_is_rejected(self):
        for run_id, attempt in (
            (400, None),
            (None, 2),
            (True, 2),
            (400, True),
            (0, 2),
            (400, -1),
            ("400", 2),
        ):
            with self.subTest(run_id=run_id, attempt=attempt):
                self.api.reset_mock()
                with self.assertRaises(ValueError):
                    self.collect(
                        source_run_id=run_id,
                        source_run_attempt=attempt,
                    )
                self.api.assert_not_called()

    def test_repository_mismatch_is_rejected_before_api_access(self):
        self.manifest["github_repository"] = (
            "golden-path-teambravo@100/another-service@200"
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.collect()
        self.api.assert_not_called()

    def test_invalid_repository_identity_is_rejected(self):
        self.manifest["github_repository"] = "untrusted/demo-api"
        with self.assertRaisesRegex(ValueError, "repository identity"):
            self.collect()
        self.api.assert_not_called()

    def test_no_runs_returns_none_for_reconciliation(self):
        self.responses[self.runs_path] = [{"workflow_runs": []}]
        self.assertIsNone(self.collect())

    def test_no_runs_rejects_explicit_notification(self):
        self.responses[self.runs_path] = [{"workflow_runs": []}]
        with self.assertRaisesRegex(ValueError, "cannot be verified"):
            self.collect(source_run_id=400, source_run_attempt=2)

    def test_invalid_run_listing_is_rejected(self):
        for change in (
            {"id": True},
            {"run_number": 0},
            {"run_attempt": None},
            {"workflow_id": 999},
            {"head_sha": "d" * 40},
            {"head_branch": "feature"},
        ):
            with self.subTest(change=change):
                run = {**deepcopy(self.run), **change}
                self.responses[self.runs_path] = [{
                    "workflow_runs": [run]
                }]
                with self.assertRaisesRegex(ValueError, "run listing"):
                    self.collect()

    def test_malformed_jobs_response_is_rejected(self):
        self.responses[self.jobs_path] = [{"jobs": {}}]
        with self.assertRaisesRegex(ValueError, "Missing GitHub jobs"):
            self.collect()

    def test_api_failure_propagates(self):
        self.api.side_effect = RuntimeError("API unavailable")
        with self.assertRaisesRegex(RuntimeError, "API unavailable"):
            self.collect()


class TestGitHubAPI(unittest.TestCase):
    @patch.object(source.subprocess, "run")
    def test_paginated_request_uses_slurp(self, run):
        run.return_value = SimpleNamespace(
            returncode=0,
            stdout=json.dumps([{"jobs": []}]),
        )
        self.assertEqual(
            source.github_api("example", paginate=True),
            [{"jobs": []}],
        )
        self.assertEqual(
            run.call_args.args[0],
            ["gh", "api", "example", "--paginate", "--slurp"],
        )

    @patch.object(source.subprocess, "run")
    def test_failed_request_is_rejected(self, run):
        run.return_value = SimpleNamespace(returncode=1, stdout="")
        with self.assertRaises(RuntimeError):
            source.github_api("example")

    @patch.object(source.subprocess, "run")
    def test_invalid_json_is_rejected(self, run):
        run.return_value = SimpleNamespace(returncode=0, stdout="invalid")
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            source.github_api("example")


if __name__ == "__main__":
    unittest.main()
