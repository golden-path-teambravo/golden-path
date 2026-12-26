"""Unit tests for service repository governance."""

import base64
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.provisioning import service_rules as sr


class TestServiceRules(unittest.TestCase):

    def test_repository_settings(self):
        self.assertTrue(sr.REPOSITORY_SETTINGS["allow_squash_merge"])
        self.assertFalse(sr.REPOSITORY_SETTINGS["allow_merge_commit"])
        self.assertFalse(sr.REPOSITORY_SETTINGS["allow_rebase_merge"])
        self.assertFalse(sr.REPOSITORY_SETTINGS["delete_branch_on_merge"])

    def test_protected_repositories(self):
        for repository in ("golden-path", "golden-path-gitops"):
            with self.assertRaises(ValueError):
                sr.repository_endpoint(repository)

    def test_invalid_repository_name(self):
        with self.assertRaises(ValueError):
            sr.repository_endpoint("../invalid")

    def test_generate_codeowners(self):
        self.assertEqual(
            sr.generate_codeowners("analytics"),
            "* @golden-path-teambravo/analytics\n",
        )

    def test_invalid_team_slug(self):
        with self.assertRaises(ValueError):
            sr.generate_codeowners("invalid team")

    def test_write_codeowners(self):
        with tempfile.TemporaryDirectory() as directory:
            target = sr.write_codeowners(directory, "analytics")

            self.assertEqual(
                target,
                Path(directory) / ".github" / "CODEOWNERS",
            )

            self.assertEqual(
                target.read_text(encoding="utf-8"),
                sr.generate_codeowners("analytics"),
            )

            with self.assertRaises(FileExistsError):
                sr.write_codeowners(directory, "analytics")

    def test_branch_protection(self):
        policy = sr.branch_protection(sr.REQUIRED_CHECK, 123)

        reviews = policy["required_pull_request_reviews"]
        checks = policy["required_status_checks"]

        self.assertEqual(reviews["required_approving_review_count"], 1)
        self.assertTrue(reviews["dismiss_stale_reviews"])
        self.assertTrue(reviews["require_code_owner_reviews"])
        self.assertTrue(reviews["require_last_push_approval"])

        self.assertTrue(checks["strict"])
        self.assertEqual(
            checks["checks"],
            [{"context": sr.REQUIRED_CHECK, "app_id": 123}],
        )

        self.assertTrue(policy["enforce_admins"])
        self.assertTrue(policy["required_linear_history"])
        self.assertTrue(policy["required_conversation_resolution"])
        self.assertFalse(policy["allow_force_pushes"])
        self.assertFalse(policy["allow_deletions"])


class TestRepositoryConfiguration(unittest.TestCase):

    def setUp(self):
        self.repository = "governance-test"
        self.team = "analytics"
        self.sha = "a" * 40
        self.app_id = sr.ACTIONS_APP_ID
        self.writes = []
        self.conclusion = "success"
        self.codeowners_errors = []

    def mock_api(self, endpoint, method="GET", data=None):
        if method != "GET":
            self.writes.append((method, endpoint, data))
            # GitHub answers the settings change with the repository as it now is.
            return dict(data, default_branch="main") if method == "PATCH" else {}

        if "/contents/.github/CODEOWNERS" in endpoint:
            content = sr.generate_codeowners(self.team)

            return {
                "content": base64.b64encode(
                    content.encode("utf-8")
                ).decode("utf-8")
            }

        if "/codeowners/errors" in endpoint:
            return {"errors": self.codeowners_errors}

        if "/check-runs" in endpoint:
            return {
                "check_runs": [{
                    "id": 100,
                    "head_sha": self.sha,
                    "status": "completed",
                    "name": sr.REQUIRED_CHECK,
                    "conclusion": self.conclusion,
                    "app": {
                        "id": self.app_id,
                        "slug": "github-actions",
                    },
                }]
            }

        if endpoint.endswith("/commits/main"):
            return {"sha": self.sha}

        if endpoint == sr.repository_endpoint(self.repository):
            return {"default_branch": "main"}

        raise AssertionError(f"Unexpected API endpoint: {endpoint}")

    def configure(self, apply=False):
        with patch.object(sr, "github_api", self.mock_api):
            with contextlib.redirect_stdout(io.StringIO()):
                sr.configure_repository(
                    self.repository,
                    self.team,
                    apply,
                )

    def test_dry_run(self):
        self.configure()
        self.assertEqual(self.writes, [])

    def test_apply(self):
        self.configure(apply=True)

        endpoint = sr.repository_endpoint(self.repository)

        self.assertEqual(self.writes, [
            ("PATCH", endpoint, sr.REPOSITORY_SETTINGS),
            (
                "PUT",
                f"{endpoint}/branches/main/protection",
                sr.branch_protection(sr.REQUIRED_CHECK, self.app_id),
            ),
        ])

    def test_failed_ci_blocks_configuration(self):
        self.conclusion = "failure"

        with self.assertRaises(ValueError):
            self.configure(apply=True)

        self.assertEqual(self.writes, [])

    def test_invalid_codeowners_blocks_configuration(self):
        self.codeowners_errors = [{"message": "Unknown team"}]

        with self.assertRaises(ValueError):
            self.configure(apply=True)

        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
