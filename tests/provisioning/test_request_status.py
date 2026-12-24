import unittest
from unittest.mock import patch

from scripts.provisioning import request_status as status


class TestRequestStatus(unittest.TestCase):
    def setUp(self):
        self.issue = 72
        self.repository = "https://github.com/golden-path-teambravo/example-service"
        self.infra = "https://github.com/golden-path-teambravo/golden-path/pull/123"
        self.gitops = "https://github.com/golden-path-teambravo/golden-path-gitops/pull/456"
        self.progress = {
            "version": 1,
            "issue": self.issue,
            "steps": {
                "request_validated": {"status": "succeeded", "reference": "sha256:" + "a" * 64},
                "repository_created": {"status": "succeeded", "reference": self.repository},
                "source_published": {"status": "succeeded", "reference": self.repository + "/commit/" + "a" * 40},
                "team_recorded": {"status": "succeeded", "reference": "team:links"},
                "resource_request_created": {"status": "succeeded", "reference": self.infra},
                "image_published": {"status": "pending", "reference": None},
                "gitops_pr_created": {"status": "pending", "reference": None},
            },
        }

    def render(self, outcome="success", reason="setup", dashboard="https://argocd.example.net"):
        return status.render_status(self.issue, self.progress, "resources", outcome, reason, 12345, dashboard)

    def test_waiting_for_initial_image(self):
        body = self.render()
        self.assertIn(self.repository, body)
        self.assertIn(self.infra, body)
        self.assertIn("Once Resources Apply succeeds, the platform starts the first image publish automatically", body)
        self.assertIn("AWS infrastructure applied | Pending", body)
        self.assertNotIn("foundation apply", body)
        self.assertIn("Initial image published | Pending", body)
        self.assertIn("https://argocd.example.net/applications", body)
        self.assertIn("links-example-service-dev", body)
        self.assertIn("/actions/runs/12345", body)
        self.assertNotIn("sha256:" + "a" * 64, body)

    def test_gitops_reference_and_no_false_deployed_claim(self):
        self.progress["steps"]["image_published"] = {
            "status": "succeeded",
            "reference": "123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/example-service@sha256:" + "c" * 64,
        }
        self.progress["steps"]["gitops_pr_created"] = {"status": "succeeded", "reference": self.gitops}
        body = self.render()
        self.assertIn(self.gitops, body)
        self.assertIn("After merge", body)
        self.assertIn("not proof of a synced or healthy application", body)

    def test_applied_infrastructure_moves_on_to_the_first_publish(self):
        run = "https://github.com/golden-path-teambravo/golden-path/actions/runs/777"
        self.progress["steps"]["infrastructure_applied"] = {"status": "succeeded", "reference": run}
        body = self.render()
        self.assertIn(f"AWS infrastructure applied | Recorded | [Open]({run})", body)
        self.assertIn("CI was started to publish the first image", body)

    def test_requests_from_before_the_combined_pipeline_still_render(self):
        # Older progress records hold a separate ECR request step.
        self.progress["steps"]["ecr_request_created"] = {
            "status": "succeeded",
            "reference": "https://github.com/golden-path-teambravo/golden-path/pull/90",
        }
        body = self.render()
        self.assertIn("Initial image published | Pending", body)

    def test_failure_has_reason_and_safe_retry_action(self):
        body = self.render("failure", "resources")
        self.assertIn("Action required", body)
        self.assertIn("AWS infrastructure request could not be proposed or verified", body)
        self.assertIn("/retry", body)
        self.assertIn(self.repository, body)

    def test_governance_failure_and_recorded_protections(self):
        body = self.render("failure", "governance")
        self.assertIn("Squad access or repository protections could not be applied", body)
        self.assertIn("/retry", body)
        self.assertIn("Squad access and repository protections | Pending", body)

        self.progress["steps"]["governance_applied"] = {
            "status": "succeeded",
            "reference": "https://github.com/golden-path-teambravo/example-service/settings/branches",
        }
        body = self.render()
        self.assertIn("Squad access and repository protections | Recorded", body)

    def test_arbitrary_failure_message_is_rejected(self):
        with self.assertRaises(ValueError):
            self.render("failure", "secret-token-from-api")

    def test_invalid_reference_is_rejected(self):
        self.progress["steps"]["repository_created"]["reference"] = "https://user:secret@example.net"
        with self.assertRaises(ValueError):
            self.render()

    def test_dashboard_never_includes_credentials_or_query(self):
        for url in (
            "https://user:secret@argocd.example.net",
            "https://argocd.example.net?token=secret",
            "https://argocd.example.net/#secret",
            "https://argocd.example.net/secret",
            "http://argocd.example.net",
            "https://argocd.example.net) [fake](https://other.example.net",
            "",
        ):
            with self.subTest(url=url):
                body = self.render(dashboard=url)
                self.assertNotIn(url if url else "an impossible string", body)
                self.assertIn("not configured", body)
                self.assertIn("https://localhost:8080", body)
                self.assertIn("loopback-only port forward", body)
                self.assertNotIn("secret", body.replace("non-secret", ""))

    def test_creates_status_without_overwriting_progress_comment(self):
        other = [
            {"id": 1, "user": {"login": "github-actions[bot]"}, "body": "<!-- linkly-request-progress:v1 -->\nstate"},
            {"id": 2, "user": {"login": "developer"}, "body": status.MARKER + "\nspoof"},
        ]
        with patch.object(status, "github_api", side_effect=[other, {}]) as api, patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "resources", "success", "resources", 12345)
        self.assertEqual(api.call_args_list[-1].kwargs["method"], "POST")
        self.assertTrue(api.call_args_list[-1].kwargs["payload"]["body"].startswith(status.MARKER + "\n"))
        self.assertEqual(api.call_args_list[-1].args[0], f"repos/{status.REPOSITORY}/issues/{self.issue}/comments")

    def test_updates_existing_comment_and_reuses_unchanged_status(self):
        original = {"id": 10, "user": {"login": "github-actions[bot]"}, "body": status.MARKER + "\nold"}
        with patch.object(status, "github_api", side_effect=[[original], {}]) as api, patch.object(status, "read_progress", return_value=self.progress):
            body = status.update_status(self.issue, "resources", "success", "resources", 12345)
        self.assertEqual(api.call_args_list[-1].args[0], f"repos/{status.REPOSITORY}/issues/comments/10")
        self.assertEqual(api.call_args_list[-1].kwargs["method"], "PATCH")
        original["body"] = body
        with patch.object(status, "github_api", return_value=[original]) as api, patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "resources", "success", "resources", 12345)
        self.assertEqual(api.call_count, 1)

    def test_gitops_cannot_report_against_unverified_issue(self):
        empty = {"version": 1, "issue": self.issue, "steps": {}}
        with patch.object(status, "github_api", return_value=[]) as api, patch.object(status, "read_progress", return_value=empty):
            with self.assertRaises(ValueError):
                status.update_status(self.issue, "gitops", "failure", "gitops", 12345)
        self.assertEqual(api.call_count, 1)

    def test_duplicate_bot_status_comments_rejected(self):
        comment = {"id": 10, "user": {"login": "github-actions[bot]"}, "body": status.MARKER + "\nold"}
        with patch.object(status, "github_api", return_value=[comment, dict(comment, id=11)]) as api:
            with self.assertRaises(ValueError):
                status.update_status(self.issue, "resources", "success", "resources", 12345)
        self.assertEqual(api.call_count, 1)

    def test_finds_status_on_second_page(self):
        other = {"id": 1, "user": {"login": "developer"}, "body": "comment"}
        comment = {"id": 101, "user": {"login": "github-actions[bot]"}, "body": status.MARKER + "\nold"}
        with patch.object(status, "github_api", side_effect=[[other] * 100, [comment]]) as api:
            self.assertEqual(status.find_status(self.issue), comment)
        self.assertEqual(api.call_count, 2)


if __name__ == "__main__":
    unittest.main()
