"""Resource connection regressions: no deployment before a matching successful apply."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.provisioning import resource_readiness as readiness, image_sync
from scripts.provisioning.gitops_values import generate_values
from scripts.provisioning.resource_request import build_manifest

CONFIG = {"service": "demo-worker", "team": "links", "language": "go", "type": "worker",
          "environments": ["dev", "prod"], "size": "small", "aws_resources": ["queue", "bucket"]}
IMAGE = "264724983119.dkr.ecr.eu-west-2.amazonaws.com/linkly/demo-worker"
REPOSITORY = "golden-path-teambravo@363236741/demo-worker@1507000001"
DIGEST = "sha256:" + "a" * 64


class ResourceValues(unittest.TestCase):
    def test_each_environment_gets_its_own_resources(self):
        values = generate_values(CONFIG, IMAGE, DIGEST)
        for env, value in values.items():
            settings = {item["name"]: item["value"] for item in value["env"]}
            self.assertEqual(settings, {"ENVIRONMENT": env, "AWS_REGION": "eu-west-2",
                "QUEUE_URL": f"https://sqs.eu-west-2.amazonaws.com/264724983119/linkly-demo-worker-{env}",
                "BUCKET_NAME": f"linkly-demo-worker-{env}-264724983119"})
            self.assertFalse(value["service"]["enabled"])
            self.assertFalse(value["ingress"]["enabled"])
            self.assertIsNone(value["containerPort"])
            self.assertNotIn("eks.amazonaws.com/role-arn", json.dumps(value))

    def test_web_keeps_port_and_only_selected_resource(self):
        cfg = {**CONFIG, "type": "web", "aws_resources": ["bucket"]}
        value = generate_values(cfg, IMAGE, DIGEST)["dev"]
        env = {item["name"]: item["value"] for item in value["env"]}
        self.assertEqual(env["PORT"], "8080")
        self.assertIn("BUCKET_NAME", env)
        self.assertNotIn("QUEUE_URL", env)

    def test_unexpected_region_rejected_for_resources(self):
        with self.assertRaises(ValueError):
            generate_values(CONFIG, IMAGE.replace("eu-west-2", "us-east-1"), DIGEST)


class ResourceReadiness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "manifest.json"
        self.manifest = build_manifest(CONFIG, 88, REPOSITORY)[1]
        self.path.write_text(json.dumps(self.manifest))
        self.progress = {"steps": {"resource_request_created": {"reference":
            "https://github.com/golden-path-teambravo/golden-path/pull/91"}}}
        self.pr = {"merged_at": "now", "merge_commit_sha": "a" * 40,
                   "base": {"ref": "main", "repo": {"full_name": readiness.REPO}}}
        self.runs = {"workflow_runs": [{"id": 7, "event": "push", "head_branch": "main", "head_sha": "b" * 40}]}
        self.jobs = {"jobs": [{"name": "Resources Apply", "conclusion": "success"}]}
        self.applied = self.manifest
        self.comparison = "ahead"

    def api(self, endpoint):
        if "/pulls/91/files" in endpoint:
            return [{"filename": "terraform/resources/services/demo-worker.json"}]
        if endpoint.endswith("/pulls/91"):
            return self.pr
        if "/actions/workflows/" in endpoint:
            return self.runs
        if "/compare/" in endpoint:
            return {"status": self.comparison}
        if "/contents/" in endpoint:
            return {"encoding": "base64", "content": base64.b64encode(json.dumps(self.applied).encode()).decode()}
        if "/jobs?" in endpoint:
            return self.jobs
        raise AssertionError(endpoint)

    def ready(self):
        # Redirect only the current manifest path; no AWS/GitHub calls are made.
        with mock.patch.object(readiness, "read_progress", return_value=self.progress), \
             mock.patch.object(readiness, "github_api", side_effect=self.api), \
             mock.patch.object(readiness, "Path", return_value=self.path):
            return readiness.ready(CONFIG, 88)

    def test_matching_successful_apply_is_ready(self):
        self.assertTrue(self.ready())

    def test_no_resources_still_waits_for_the_apply_that_creates_ecr(self):
        image_only = {**CONFIG, "type": "web", "aws_resources": []}
        self.manifest = build_manifest(image_only, 88, REPOSITORY)[1]
        self.path.write_text(json.dumps(self.manifest))
        self.applied = self.manifest
        with mock.patch.object(readiness, "read_progress", return_value=self.progress), \
             mock.patch.object(readiness, "github_api", side_effect=self.api), \
             mock.patch.object(readiness, "Path", return_value=self.path):
            self.assertTrue(readiness.ready(image_only, 88))
            self.jobs["jobs"][0]["conclusion"] = "skipped"
            self.assertFalse(readiness.ready(image_only, 88))

    def test_unmerged_pr_waits(self):
        self.pr["merged_at"] = None
        self.assertFalse(self.ready())

    def test_missing_pr_waits(self):
        self.progress["steps"]["resource_request_created"]["reference"] = None
        self.assertFalse(self.ready())

    def test_pr_plan_does_not_count_as_apply(self):
        self.runs["workflow_runs"][0]["event"] = "pull_request"
        self.assertFalse(self.ready())

    def test_skipped_or_failed_apply_does_not_count(self):
        for result in ("skipped", "failure", None):
            self.jobs["jobs"][0]["conclusion"] = result
            self.assertFalse(self.ready())

    def test_old_apply_before_resource_merge_does_not_count(self):
        self.comparison = "behind"
        self.assertFalse(self.ready())

    def test_another_request_manifest_does_not_count(self):
        self.applied = {**self.manifest, "request_issue": 99}
        self.assertFalse(self.ready())

    def test_current_manifest_mismatch_fails_closed(self):
        self.path.write_text(json.dumps({**self.manifest, "team": "analytics"}))
        with self.assertRaises(ValueError):
            self.ready()

    def test_another_services_repository_fails_closed(self):
        other = "golden-path-teambravo@363236741/payments@1507000002"
        self.path.write_text(json.dumps({**self.manifest, "github_repository": other}))
        with self.assertRaises(ValueError):
            self.ready()

    def test_applied_manifest_with_another_repository_does_not_count(self):
        self.applied = {**self.manifest,
                        "github_repository": "golden-path-teambravo@363236741/demo-worker@9"}
        self.assertFalse(self.ready())

    def test_api_failure_fails_closed(self):
        with mock.patch.object(readiness, "read_progress", side_effect=RuntimeError("API failed")), self.assertRaises(RuntimeError):
            readiness.ready(CONFIG, 88)


if __name__ == "__main__":
    unittest.main()

class ImageSyncGate(unittest.TestCase):
    def test_first_image_waits_for_resources_without_recording_or_proposing(self):
        item = {"service": "demo-worker", "team": "links", "issue": 88,
                "repository": IMAGE, "digest": DIGEST}
        with mock.patch.object(image_sync, "values_on_main", return_value=False), \
             mock.patch.object(image_sync, "initial_pr_state", return_value=None), \
             mock.patch.object(image_sync, "approved_request", return_value=CONFIG), \
             mock.patch.object(image_sync, "resources_ready", return_value=False), \
             mock.patch.object(image_sync, "record_image") as record:
            initial, updates, skipped = image_sync.plan([item], "gitops", "workflow")
        self.assertEqual((initial, updates), ([], []))
        self.assertEqual(skipped[0]["initial_pr"], "waiting for Resources Apply")
        record.assert_not_called()
