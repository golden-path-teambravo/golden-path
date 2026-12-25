"""Offline tests for persistent request progress."""

import json
import unittest
from unittest.mock import patch

from scripts.provisioning import request_progress as progress


class TestRequestProgress(unittest.TestCase):

    def setUp(self):
        self.issue = 123
        self.digest = "sha256:" + "a" * 64

        self.repository = (
            "https://github.com/golden-path-teambravo/example-service"
        )

        self.comments = []
        self.writes = []

        patcher = patch.object(
            progress, "github_api", side_effect=self.fake_api
        )

        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_api(self, endpoint, method="GET", payload=None):
        """Simulate GitHub issue comments without network calls."""

        if method == "GET":
            page = int(endpoint.rsplit("page=", 1)[1])
            start = (page - 1) * 100
            return self.comments[start:start + 100]

        self.writes.append(method)

        if method == "POST":
            comment = {
                "id": len(self.comments) + 1,
                "user": {"login": progress.BOT_LOGIN},
                "body": payload["body"],
            }

            self.comments.append(comment)
            return comment

        if method == "PATCH":
            comment_id = int(endpoint.rsplit("/", 1)[1])

            for comment in self.comments:
                if comment["id"] == comment_id:
                    comment["body"] = payload["body"]
                    return comment

        raise AssertionError("Unexpected API operation")

    def record_validation(self):
        return progress.record_success(
            self.issue,
            "request_validated",
            self.digest,
        )

    def test_new_request_has_pending_steps(self):
        state = progress.read_progress(self.issue)

        for entry in state["steps"].values():
            self.assertEqual(entry["status"], "pending")

        self.assertEqual(self.writes, [])

    def test_success_creates_progress_comment(self):
        self.record_validation()

        self.assertEqual(len(self.comments), 1)
        self.assertEqual(self.writes, ["POST"])

        state = progress.read_progress(self.issue)

        self.assertEqual(
            state["steps"]["request_validated"]["status"],
            "succeeded",
        )

    def test_subsequent_step_preserves_completed_steps(self):
        self.record_validation()

        progress.record_success(
            self.issue,
            "repository_created",
            self.repository,
        )

        state = progress.read_progress(self.issue)

        self.assertEqual(len(self.comments), 1)
        self.assertEqual(self.writes, ["POST", "PATCH"])

        self.assertEqual(
            state["steps"]["request_validated"]["reference"],
            self.digest,
        )

        self.assertEqual(
            state["steps"]["repository_created"]["reference"],
            self.repository,
        )

        self.assertEqual(
            state["steps"]["gitops_pr_created"]["status"],
            "pending",
        )

    def test_repeated_step_does_not_create_duplicate_comment(self):
        self.record_validation()
        self.record_validation()

        self.assertEqual(len(self.comments), 1)
        self.assertEqual(self.writes, ["POST"])

    def test_completed_step_cannot_be_overwritten(self):
        self.record_validation()

        with self.assertRaises(ValueError):
            progress.record_success(
                self.issue,
                "request_validated",
                "sha256:" + "b" * 64,
            )

        self.assertEqual(self.writes, ["POST"])

    def test_invalid_reference_is_not_saved(self):
        with self.assertRaises(ValueError):
            progress.record_success(
                self.issue,
                "repository_created",
                self.repository + "?token=fake-secret",
            )

        self.assertEqual(self.writes, [])
        self.assertEqual(self.comments, [])

    def test_unknown_step_is_rejected(self):
        with self.assertRaises(ValueError):
            progress.record_success(
                self.issue,
                "unknown_step",
                "example",
            )

        self.assertEqual(self.writes, [])

    def test_developer_comment_is_not_trusted(self):
        state = progress.empty_progress(self.issue)

        self.comments.append({
            "id": 1,
            "user": {"login": "developer"},
            "body": (
                progress.MARKER
                + "\n```json\n"
                + json.dumps(state)
                + "\n```"
            ),
        })

        self.record_validation()

        self.assertEqual(len(self.comments), 2)
        self.assertEqual(self.writes, ["POST"])

    def test_duplicate_bot_comments_are_rejected(self):
        self.record_validation()

        duplicate = dict(self.comments[0])
        duplicate["id"] = 2
        self.comments.append(duplicate)

        with self.assertRaises(ValueError):
            progress.read_progress(self.issue)

    def test_malformed_progress_comment_is_rejected(self):
        self.comments.append({
            "id": 1,
            "user": {"login": progress.BOT_LOGIN},
            "body": progress.MARKER + "\ninvalid JSON",
        })

        with self.assertRaises(ValueError):
            progress.read_progress(self.issue)

    def test_progress_is_found_across_multiple_pages(self):
        for number in range(100):
            self.comments.append({
                "id": number + 1,
                "user": {"login": "developer"},
                "body": "Unrelated comment",
            })

        self.record_validation()

        state = progress.read_progress(self.issue)

        self.assertEqual(
            state["steps"]["request_validated"]["status"],
            "succeeded",
        )

    def test_governance_applied_accepts_only_the_services_branch_settings(self):
        progress.validate_reference(
            "governance_applied",
            "https://github.com/golden-path-teambravo/orders/settings/branches",
        )
        for reference in (
            "https://github.com/someone/orders/settings/branches",
            "https://github.com/golden-path-teambravo/orders/settings",
            "https://github.com/golden-path-teambravo/Orders/settings/branches",
            "team:links",
        ):
            with self.subTest(reference=reference):
                with self.assertRaises(ValueError):
                    progress.validate_reference("governance_applied", reference)

    def test_infrastructure_applied_accepts_only_a_platform_run(self):
        progress.validate_reference(
            "infrastructure_applied",
            "https://github.com/golden-path-teambravo/golden-path/actions/runs/777",
        )
        for reference in (
            "https://github.com/golden-path-teambravo/orders/actions/runs/777",
            "https://github.com/someone/golden-path/actions/runs/777",
            "https://github.com/golden-path-teambravo/golden-path/actions/runs/0",
            "https://github.com/golden-path-teambravo/golden-path/pull/7",
        ):
            with self.subTest(reference=reference):
                with self.assertRaises(ValueError):
                    progress.validate_reference("infrastructure_applied", reference)


if __name__ == "__main__":
    unittest.main()