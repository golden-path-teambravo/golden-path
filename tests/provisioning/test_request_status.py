import subprocess
import contextlib
import io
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

    # TEAMBRAVO-123: who acts, where to look, service dashboard, requester notice.

    def test_says_who_needs_to_act_next(self):
        body = self.render()
        self.assertIn("**Who needs to act:** An approver from the agreed approver list (not you).", body)
        self.progress["steps"]["infrastructure_applied"] = {
            "status": "succeeded",
            "reference": "https://github.com/golden-path-teambravo/golden-path/actions/runs/777",
        }
        self.assertIn("**Who needs to act:** Nobody. The platform is doing this step automatically.", self.render())
        waiting = status.render_status(self.issue, self.progress, "verification", "in_progress", "verification",
                                       12345, waiting="url_dns")
        self.assertIn("Waiting for its DNS record", waiting)
        self.assertIn("**Who needs to act:** Nobody. The platform is doing this step automatically.", waiting)

    def test_failure_says_what_went_wrong_who_acts_and_where_to_look(self):
        body = self.render("failure", "governance")
        self.assertIn("**What went wrong:** Squad access or repository protections could not be applied.", body)
        self.assertIn("**What to do:**", body)
        self.assertIn("**Who needs to act:** Whoever looks after the platform", body)
        self.assertIn("**Where to look:**", body)
        self.assertIn("Apply Repository Protections", body)

        body = self.render("failure", "validation")
        self.assertIn("**Who needs to act:** You, the person who requested this service.", body)
        self.assertIn("request form at the top of this issue", body)

        body = self.render("failure", "url_dns")
        self.assertIn("**Where to look:** Nothing in your service.", body)

        body = self.render("failure", "verification")
        self.assertIn("**Who needs to act:** You and your squad.", body)
        self.assertIn("`kubectl logs`", body)

    def test_every_failure_has_an_owner_and_a_place_to_look(self):
        for reason in status.FAILURES:
            with self.subTest(reason=reason):
                body = self.render("failure", reason)
                # The platform team leaves after handover; never send developers to it.
                self.assertNotIn("platform team", body.lower())
                self.assertIn("**Who needs to act:** ", body)
                self.assertIn("**Where to look:** ", body)

    def test_service_dashboard_links_to_this_service(self):
        body = self.render()
        dev = ("http://localhost:3000/d/linkly-service-overview?var-team=links&var-environment=dev"
               "&var-namespace=links-dev&var-service=example-service")
        self.assertIn(f"[Grafana: example-service in dev]({dev})", body)
        self.assertIn("var-environment=prod&var-namespace=links-prod", body)
        self.assertIn("svc/monitoring-grafana 3000:80", body)
        self.assertIn("Shared Grafana URL is not configured", body)

        shared = status.render_status(self.issue, self.progress, "resources", "success", "setup", 12345,
                                      grafana="https://grafana.example.net/")
        self.assertIn("(https://grafana.example.net/d/linkly-service-overview?var-team=links", shared)
        self.assertNotIn("not configured. With approved", shared)
        self.assertNotIn("localhost:3000", shared)

    def test_service_dashboard_never_uses_an_unsafe_url(self):
        for url in ("https://user:secret@grafana.example.net", "https://grafana.example.net/?token=secret",
                    "http://grafana.example.net", "https://grafana.example.net/secret"):
            with self.subTest(url=url):
                body = status.render_status(self.issue, self.progress, "resources", "success", "setup", 12345,
                                            grafana=url)
                self.assertNotIn("secret", body.replace("non-secret", ""))
                self.assertIn("http://localhost:3000/d/linkly-service-overview", body)

    def test_no_dashboard_before_the_service_has_a_name(self):
        del self.progress["steps"]["repository_created"]
        self.assertNotIn("Service health dashboard", self.render())

    def notify_api(self, comments, author=None):
        author = author or {"login": "priya-dev", "type": "User"}

        def api(endpoint, method="GET", payload=None):
            if method == "GET" and "page=" in endpoint:
                return list(comments)
            if method == "GET" and endpoint == f"repos/{status.REPOSITORY}/issues/{self.issue}":
                return {"user": author}
            if method == "POST":
                comment = {"id": len(comments) + 1, "user": {"login": "github-actions[bot]"}, "body": payload["body"]}
                comments.append(comment)
                return comment
            if method == "PATCH":
                cid = int(endpoint.rsplit("/", 1)[1])
                for comment in comments:
                    if comment["id"] == cid:
                        comment["body"] = payload["body"]
                        return comment
            raise AssertionError(f"unexpected API call {method} {endpoint}")
        return api

    def notices(self, comments):
        return [c["body"] for c in comments if c["body"].startswith(status.NOTICE_MARKER)]

    def test_first_release_text_matches_who_acts(self):
        self.progress["steps"]["image_published"] = {
            "status": "succeeded",
            "reference": "123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/example-service@sha256:" + "c" * 64,
        }
        self.progress["steps"]["gitops_pr_created"] = {"status": "succeeded", "reference": self.gitops}
        body = self.render()
        # A new service's first GitOps PR is reviewed and merged by a person; only later
        # dev image updates merge automatically (TEAMBRAVO-115).
        self.assertIn("must be reviewed and merged by an approver", body)
        self.assertIn("new images for dev are merged and deployed automatically", body)
        self.assertNotIn("merges by itself", body)
        self.assertIn("**Who needs to act:** An approver from the agreed approver list (not you) "
                      "reviews and merges the first GitOps PR.", body)

    def test_after_dev_the_developer_is_told_how_to_reach_prod(self):
        self.progress["steps"]["image_published"] = {
            "status": "succeeded",
            "reference": "123456789012.dkr.ecr.eu-west-2.amazonaws.com/linkly/example-service@sha256:" + "c" * 64,
        }
        self.progress["steps"]["gitops_pr_created"] = {"status": "succeeded", "reference": self.gitops}
        self.progress["steps"]["deployment_verified"] = {
            "status": "succeeded",
            "reference": "https://github.com/golden-path-teambravo/golden-path-gitops/runs/11",
        }
        body = self.render()
        self.assertIn("passed its checks in the cluster", body)
        self.assertIn("**Promote Dev Image to Prod**", body)
        self.assertIn("For prod, you start the release, then an approver from the agreed list (not you) approves it.", body)

        dev = "https://example-service.links.dev.project-hub.click/"
        prod = "https://example-service.links.project-hub.click/"
        self.progress["steps"]["dev_url_ready"] = {"status": "succeeded", "reference": dev}
        self.assertIn("Promote Dev Image to Prod", self.render())
        self.progress["steps"]["prod_url_ready"] = {"status": "succeeded", "reference": prod}
        body = self.render()
        self.assertNotIn("Promote Dev Image to Prod", body)
        self.assertIn("**Who needs to act:** Nobody. Your service is running.", body)

    def test_requester_is_told_once_when_the_service_is_live(self):
        url = "https://example-service.links.dev.project-hub.click/"
        self.progress["steps"]["dev_url_ready"] = {"status": "succeeded", "reference": url}
        comments = []
        with patch.object(status, "github_api", side_effect=self.notify_api(comments)), \
                patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "verification", "success", "verification", 12345)
            status.update_status(self.issue, "verification", "success", "verification", 12346)
        (notice,) = self.notices(comments)
        self.assertIn("@priya-dev your service `example-service` is live in dev: " + url, notice)

    def test_requester_is_told_when_blocked_and_again_only_if_it_changes(self):
        comments = []
        with patch.object(status, "github_api", side_effect=self.notify_api(comments)), \
                patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "resources", "failure", "resources", 12345)
            status.update_status(self.issue, "resources", "failure", "resources", 12346)
            self.assertEqual(len(self.notices(comments)), 1)
            status.update_status(self.issue, "resources", "in_progress", "resources", 12347)
            status.update_status(self.issue, "resources", "failure", "resources", 12348)
        notices = self.notices(comments)
        self.assertEqual(len(notices), 2)
        self.assertIn("@priya-dev your service request for `example-service` needs attention.", notices[0])
        self.assertIn("**What went wrong:** The AWS infrastructure request could not be proposed or verified.", notices[0])
        self.assertIn("**Who needs to act:** Whoever looks after the platform", notices[0])

    def test_requester_is_told_about_a_failure_before_the_repository_exists(self):
        # Imad's P1: an invalid request form fails before any repository is created.
        self.progress = {"version": 1, "issue": self.issue, "steps": {}}
        comments = []
        with patch.object(status, "github_api", side_effect=self.notify_api(comments)), \
                patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "setup", "failure", "validation", 12345)
        (notice,) = self.notices(comments)
        self.assertIn("@priya-dev your service request needs attention.", notice)
        self.assertIn("**Who needs to act:** You, the person who requested this service.", notice)
        self.assertNotIn("`", notice.split("needs attention")[0])

    def test_a_failed_notice_is_retried_and_delivered_once(self):
        # Imad's P2: a notice that fails to post must not be recorded as delivered.
        comments = []
        api = self.notify_api(comments)
        attempts = []

        def flaky(endpoint, method="GET", payload=None):
            if method == "POST" and payload["body"].startswith(status.NOTICE_MARKER):
                attempts.append(1)
                if len(attempts) == 1:
                    raise subprocess.CalledProcessError(1, ["gh", "api"])
            return api(endpoint, method, payload)

        with patch.object(status, "github_api", side_effect=flaky), \
                patch.object(status, "read_progress", return_value=self.progress), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            status.update_status(self.issue, "resources", "failure", "resources", 12345)
            self.assertEqual(self.notices(comments), [])
            self.assertIn("requester notice not sent", out.getvalue())
            (saved,) = [c for c in comments if c["body"].startswith(status.MARKER)]
            self.assertIn("Action required", saved["body"])          # the status was still saved
            self.assertIsNone(status.stored_state(saved["body"])[0])  # but not marked as delivered
            status.update_status(self.issue, "resources", "failure", "resources", 12346)
            status.update_status(self.issue, "resources", "failure", "resources", 12347)
        self.assertEqual(len(self.notices(comments)), 1)
        self.assertEqual(len(attempts), 2)

    def test_a_delivered_notice_is_not_repeated_when_the_status_save_failed(self):
        # Imad's second review: the mention is posted, then saving the status fails.
        comments = []
        api = self.notify_api(comments)
        saves = []

        def status_save_fails_once(endpoint, method="GET", payload=None):
            if method in ("POST", "PATCH") and payload["body"].startswith(status.MARKER):
                saves.append(1)
                if len(saves) == 1:
                    raise subprocess.CalledProcessError(1, ["gh", "api"])
            return api(endpoint, method, payload)

        with patch.object(status, "github_api", side_effect=status_save_fails_once), \
                patch.object(status, "read_progress", return_value=self.progress):
            with self.assertRaises(subprocess.CalledProcessError):
                status.update_status(self.issue, "resources", "failure", "resources", 12345)
            self.assertEqual(len(self.notices(comments)), 1)
            status.update_status(self.issue, "resources", "failure", "resources", 12346)
            status.update_status(self.issue, "resources", "failure", "resources", 12347)
        self.assertEqual(len(self.notices(comments)), 1)                # never mentioned twice
        (saved,) = [c for c in comments if c["body"].startswith(status.MARKER)]
        self.assertIn("Action required", saved["body"])                  # the status was saved on retry
        self.assertEqual(status.stored_state(saved["body"]), ("blocked-resources", 1))

    def test_the_same_failure_after_a_recovery_is_announced_again(self):
        comments = []
        with patch.object(status, "github_api", side_effect=self.notify_api(comments)), \
                patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "resources", "failure", "resources", 1)
            status.update_status(self.issue, "resources", "in_progress", "resources", 2)
            status.update_status(self.issue, "resources", "failure", "resources", 3)
        notices = self.notices(comments)
        self.assertEqual(len(notices), 2)
        self.assertIn("<!-- linkly-request-notice-for:1:blocked-resources -->", notices[0])
        self.assertIn("<!-- linkly-request-notice-for:2:blocked-resources -->", notices[1])

    def test_rebuilding_the_status_keeps_the_shared_dashboards(self):
        comments = []
        env = {"ARGOCD_DASHBOARD_URL": "https://argocd.example.net", "GRAFANA_DASHBOARD_URL": "https://grafana.example.net"}
        with patch.object(status, "github_api", side_effect=self.notify_api(comments)), \
                patch.object(status, "read_progress", return_value=self.progress), \
                patch.dict(status.os.environ, env):
            body = status.update_status(self.issue, "verification", "success", "verification", 12345)
        self.assertIn("(https://grafana.example.net/d/linkly-service-overview?var-team=links", body)
        self.assertIn("https://argocd.example.net/applications", body)
        self.assertNotIn("localhost:3000", body)

    def test_no_notice_while_work_is_in_progress(self):
        comments = []
        with patch.object(status, "github_api", side_effect=self.notify_api(comments)), \
                patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "resources", "in_progress", "resources", 12345)
        self.assertEqual(self.notices(comments), [])

    def test_bots_and_unsafe_logins_are_never_mentioned(self):
        for author in ({"login": "renovate[bot]", "type": "Bot"}, {"login": "bad name", "type": "User"},
                       {"login": "-start", "type": "User"}, None):
            with self.subTest(author=author):
                comments = []
                api = self.notify_api(comments, author or {"type": "User"})
                with patch.object(status, "github_api", side_effect=api), \
                        patch.object(status, "read_progress", return_value=self.progress):
                    status.update_status(self.issue, "resources", "failure", "resources", 12345)
                self.assertEqual(self.notices(comments), [])

    def test_notice_has_no_secrets_or_raw_errors(self):
        comments = []
        with patch.object(status, "github_api", side_effect=self.notify_api(comments)), \
                patch.object(status, "read_progress", return_value=self.progress):
            status.update_status(self.issue, "setup", "failure", "governance", 12345)
        (notice,) = self.notices(comments)
        self.assertNotIn("sha256:", notice)
        self.assertNotIn("token", notice.lower())


if __name__ == "__main__":
    unittest.main()
