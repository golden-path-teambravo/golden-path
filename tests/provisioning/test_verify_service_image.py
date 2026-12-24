"""Tests for service image provenance verification."""

import unittest
from copy import deepcopy

from scripts.provisioning.verify_service_image import (
    verify_service_image,
)

SHA = "a" * 40
PUBLISH_SHA = "b" * 40
DIGEST = "sha256:" + "c" * 64


class TestVerifyServiceImage(unittest.TestCase):

    def setUp(self):
        repository = {
            "id": 200,
            "owner": {"id": 100},
            "fork": False,
        }

        self.data = {
            "service": "demo-api",
            "manifest": {
                "github_repository": (
                    "golden-path-teambravo@100/demo-api@200"
                )
            },
            "main_sha": SHA,
            "workflow_id": 300,
            "run": {
                "id": 400,
                "workflow_id": 300,
                "run_attempt": 1,
                "repository": repository,
                "head_repository": deepcopy(repository),
                "head_branch": "main",
                "head_sha": SHA,
                "event": "push",
                "status": "completed",
                "conclusion": "success",
                "referenced_workflows": [
                    {
                        "path": (
                            "golden-path-teambravo/golden-path/"
                            ".github/workflows/reusable-publish.yml"
                            "@refs/tags/workflows-v0.2.0"
                        ),
                        "sha": PUBLISH_SHA,
                    }
                ],
            },
            "latest_run": {
                "id": 400,
                "run_attempt": 1,
            },
            "jobs": [
                {
                    "name": "publish / Publish Accepted Image",
                    "status": "completed",
                    "conclusion": "success",
                }
            ],
            "image": {
                "registryId": "264724983119",
                "repositoryName": "linkly/demo-api",
                "imageTags": [f"{SHA}-400-1"],
                "imageDigest": DIGEST,
            },
            "approved_publish_shas": {PUBLISH_SHA},
        }

    def test_valid_image(self):
        self.assertEqual(
            verify_service_image(**self.data),
            DIGEST,
        )

    def test_wrong_repository(self):
        self.data["run"]["repository"]["id"] = 999

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_fork(self):
        self.data["run"]["head_repository"]["id"] = 999

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_wrong_branch(self):
        self.data["run"]["head_branch"] = "feature"

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_stale_commit(self):
        self.data["main_sha"] = "d" * 40

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_failed_workflow(self):
        self.data["run"]["conclusion"] = "failure"

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_incomplete_workflow(self):
        self.data["run"]["status"] = "in_progress"

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_superseded_run(self):
        self.data["latest_run"]["id"] = 401

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_superseded_attempt(self):
        self.data["latest_run"]["run_attempt"] = 2

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_unapproved_workflow(self):
        self.data["approved_publish_shas"] = {"e" * 40}

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_failed_publishing_job(self):
        self.data["jobs"][0]["conclusion"] = "failure"

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_wrong_image_tag(self):
        self.data["image"]["imageTags"] = [f"{SHA}-399-1"]

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_wrong_ecr_repository(self):
        self.data["image"]["repositoryName"] = "linkly/other-api"

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)

    def test_invalid_digest(self):
        self.data["image"]["imageDigest"] = "latest"

        with self.assertRaises(ValueError):
            verify_service_image(**self.data)


if __name__ == "__main__":
    unittest.main()
