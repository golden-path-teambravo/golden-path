"""Offline tests for exact-tag ECR image verification."""

import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from scripts.provisioning import verify_image_candidates as verifier

SHA = "a" * 40
DIGEST = "sha256:" + "c" * 64
TAG = f"{SHA}-400-2"
REPOSITORY = (
    "264724983119.dkr.ecr.eu-west-2.amazonaws.com/linkly/demo-api"
)


def source_evidence():
    run = {
        "id": 400,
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
            "sha": "f266bb04ff7b9d594bca5f4208a02342b2228c1d",
        }],
    }
    return {
        "service": "demo-api",
        "manifest": {
            "github_repository": (
                "golden-path-teambravo@100/demo-api@200"
            ),
            "team": "growth",
            "request_issue": 108,
        },
        "main_sha": SHA,
        "workflow_id": 300,
        "run": run,
        "latest_run": {"id": 400, "run_attempt": 2},
        "jobs": [{
            "name": "publish / Publish Accepted Image",
            "status": "completed",
            "conclusion": "success",
        }],
    }


def image_details():
    return {
        "registryId": "264724983119",
        "repositoryName": "linkly/demo-api",
        "imageTags": [TAG],
        "imageDigest": DIGEST,
    }


class TestVerifyCandidates(unittest.TestCase):
    def setUp(self):
        self.evidence = source_evidence()
        self.image = image_details()
        patcher = patch.object(verifier, "describe_image")
        self.describe = patcher.start()
        self.addCleanup(patcher.stop)
        self.describe.side_effect = (
            lambda service, tag: deepcopy(self.image)
        )

    def test_valid_candidate_matches_existing_planner_schema(self):
        result = verifier.verify_candidates([self.evidence])

        self.assertEqual(result, [{
            "service": "demo-api",
            "team": "growth",
            "issue": 108,
            "repository": REPOSITORY,
            "digest": DIGEST,
        }])
        self.describe.assert_called_once_with("demo-api", TAG)

    def test_both_fixed_publisher_identities_are_accepted(self):
        for sha in verifier.APPROVED_PUBLISH_SHAS:
            with self.subTest(sha=sha):
                self.evidence["run"]["referenced_workflows"][0]["sha"] = sha
                result = verifier.verify_candidates([self.evidence])
                self.assertEqual(result[0]["digest"], DIGEST)

    def test_unapproved_publisher_is_rejected(self):
        self.evidence["run"]["referenced_workflows"][0]["sha"] = "d" * 40

        with self.assertRaisesRegex(ValueError, "Approved reusable"):
            verifier.verify_candidates([self.evidence])

    def test_wrong_ecr_identity_tag_or_digest_is_rejected(self):
        for change in (
            {"registryId": "999999999999"},
            {"repositoryName": "linkly/another-service"},
            {"imageTags": [f"{SHA}-399-2"]},
            {"imageDigest": "latest"},
        ):
            with self.subTest(change=change):
                self.image = {**image_details(), **change}
                with self.assertRaises(ValueError):
                    verifier.verify_candidates([self.evidence])

    def test_untrusted_source_run_is_rejected(self):
        for change in (
            {"event": "pull_request"},
            {"head_branch": "feature"},
            {"head_sha": "d" * 40},
            {"workflow_id": 999},
            {"status": "in_progress"},
            {"conclusion": "failure"},
        ):
            with self.subTest(change=change):
                item = source_evidence()
                item["run"].update(change)
                with self.assertRaises(ValueError):
                    verifier.verify_candidates([item])

    def test_wrong_source_repository_is_rejected(self):
        self.evidence["run"]["repository"]["id"] = 999

        with self.assertRaisesRegex(ValueError, "source repository"):
            verifier.verify_candidates([self.evidence])

    def test_superseded_source_is_rejected(self):
        for latest in (
            {"id": 401, "run_attempt": 2},
            {"id": 400, "run_attempt": 3},
        ):
            with self.subTest(latest=latest):
                self.evidence["latest_run"] = latest
                with self.assertRaisesRegex(ValueError, "superseded"):
                    verifier.verify_candidates([self.evidence])

    def test_duplicate_services_are_rejected_before_aws_lookup(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            verifier.verify_candidates([
                self.evidence,
                deepcopy(self.evidence),
            ])
        self.describe.assert_not_called()

    def test_empty_batch_needs_no_aws_lookup(self):
        self.assertEqual(verifier.verify_candidates([]), [])
        self.describe.assert_not_called()

    def test_malformed_evidence_is_rejected_before_aws_lookup(self):
        for value in (None, {}, [None], [{"service": "../other"}]):
            with self.subTest(value=value):
                self.describe.reset_mock()
                with self.assertRaises(ValueError):
                    verifier.verify_candidates(value)
                self.describe.assert_not_called()

    def test_incomplete_candidate_is_rejected(self):
        del self.evidence["jobs"]

        with self.assertRaisesRegex(ValueError, "Incomplete"):
            verifier.verify_candidates([self.evidence])
        self.describe.assert_not_called()

    def test_aws_failure_propagates(self):
        self.describe.side_effect = RuntimeError("ECR unavailable")

        with self.assertRaisesRegex(RuntimeError, "ECR unavailable"):
            verifier.verify_candidates([self.evidence])


class TestDescribeImage(unittest.TestCase):
    @patch.object(verifier.subprocess, "run")
    def test_lookup_uses_exact_tag_account_repository_and_region(self, run):
        import json

        run.return_value = SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"imageDetails": [image_details()]}),
        )

        self.assertEqual(
            verifier.describe_image("demo-api", TAG),
            image_details(),
        )
        self.assertEqual(run.call_args.args[0], [
            "aws", "ecr", "describe-images",
            "--registry-id", "264724983119",
            "--repository-name", "linkly/demo-api",
            "--image-ids", f"imageTag={TAG}",
            "--region", "eu-west-2",
            "--output", "json",
            "--no-cli-pager",
        ])

    @patch.object(verifier.subprocess, "run")
    def test_failed_lookup_is_rejected_without_fallback(self, run):
        run.return_value = SimpleNamespace(returncode=1, stdout="")

        with self.assertRaises(RuntimeError):
            verifier.describe_image("demo-api", TAG)
        run.assert_called_once()

    @patch.object(verifier.subprocess, "run")
    def test_invalid_json_is_rejected(self, run):
        run.return_value = SimpleNamespace(
            returncode=0, stdout="invalid"
        )

        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            verifier.describe_image("demo-api", TAG)

    @patch.object(verifier.subprocess, "run")
    def test_malformed_or_ambiguous_image_response_is_rejected(self, run):
        import json

        for response in (
            None,
            {},
            {"imageDetails": []},
            {"imageDetails": [image_details(), image_details()]},
            {"imageDetails": [None]},
        ):
            with self.subTest(response=response):
                run.return_value = SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(response),
                )
                with self.assertRaises(ValueError):
                    verifier.describe_image("demo-api", TAG)


if __name__ == "__main__":
    unittest.main()
