import copy
import unittest

from scripts.provisioning.request_retry import authorize


class TestRequestRetry(unittest.TestCase):
    def setUp(self):
        self.issue = {
            "number": 71,
            "state": "open",
            "user": {"login": "developer"},
            "labels": [{"name": "approved"}, {"name": "service-request"}],
            "body": "Current validated request",
        }
        self.event = {
            "repository": {"full_name": "golden-path-teambravo/golden-path"},
            "issue": copy.deepcopy(self.issue),
            "action": "created",
            "sender": {"login": "Reviewer"},
            "comment": {"body": "/retry", "user": {"login": "Reviewer"}},
        }

    def check(self):
        return authorize("issue_comment", self.event, self.issue, "another, reviewer")

    def test_authorized_retry_reads_current_body(self):
        self.assertEqual(self.check(), (self.issue["body"], "developer"))

    def test_rejects_body_edited_after_authorization(self):
        self.issue["body"] = "Edited after approval or retry"
        with self.assertRaises(ValueError):
            self.check()

    def test_original_approval(self):
        self.event["action"] = "labeled"
        self.event["label"] = {"name": "approved"}
        self.assertEqual(
            authorize("issues", self.event, self.issue, "reviewer"),
            (self.issue["body"], "developer"),
        )

    def test_unapproved_or_closed_request(self):
        for update in ({"labels": [{"name": "service-request"}]}, {"state": "closed"}):
            with self.subTest(update=update):
                old = copy.deepcopy(self.issue)
                self.issue.update(update)
                with self.assertRaises(ValueError):
                    self.check()
                self.issue = old

    def test_unauthorized_comment(self):
        self.event["sender"]["login"] = "review"
        self.event["comment"]["user"]["login"] = "review"
        with self.assertRaises(ValueError):
            self.check()

    def test_requester_cannot_authorize_own_retry(self):
        self.event["sender"]["login"] = "developer"
        self.event["comment"]["user"]["login"] = "developer"
        with self.assertRaises(ValueError):
            authorize("issue_comment", self.event, self.issue, "developer")

    def test_requires_exact_command_and_created_event(self):
        for body, action in (("/retry now", "created"), ("retry", "created"), ("/retry", "edited")):
            with self.subTest(body=body, action=action):
                self.event["comment"]["body"] = body
                self.event["action"] = action
                with self.assertRaises(ValueError):
                    self.check()

    def test_rejects_pr_comment(self):
        self.event["issue"]["pull_request"] = {}
        with self.assertRaises(ValueError):
            self.check()

    def test_rejects_different_issue_or_repository(self):
        self.issue["number"] = 72
        with self.assertRaises(ValueError):
            self.check()
        self.issue["number"] = 71
        self.event["repository"]["full_name"] = "other/golden-path"
        with self.assertRaises(ValueError):
            self.check()


if __name__ == "__main__":
    unittest.main()
