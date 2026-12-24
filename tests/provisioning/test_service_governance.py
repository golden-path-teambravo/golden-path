"""Offline tests: new service repositories get squad access and protections (TEAMBRAVO-113)."""

import subprocess
import unittest
from unittest.mock import patch

from scripts.provisioning import service_rules as sr

SHA = "a" * 40
CHECKS = f"repos/golden-path-teambravo/orders/commits/{SHA}/check-runs"


def check(status="completed", conclusion="success", slug="github-actions"):
    return {"name": sr.REQUIRED_CHECK, "status": status, "conclusion": conclusion,
            "app": {"slug": slug, "id": 15368}}


def protection(**changes):
    policy = {
        "required_status_checks": {"strict": True, "checks": [{"context": sr.REQUIRED_CHECK}]},
        "enforce_admins": {"enabled": True},
        "required_pull_request_reviews": {
            "required_approving_review_count": 1,
            "require_code_owner_reviews": True,
            "dismiss_stale_reviews": True,
            "require_last_push_approval": True,
        },
        "required_linear_history": {"enabled": True},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
        "required_conversation_resolution": {"enabled": True},
    }
    policy.update(changes)
    return policy


class GrantTeamAccess(unittest.TestCase):
    def fake(self, teams=None, team_exists=True):
        calls = []

        def api(endpoint, method="GET", data=None):
            calls.append((method, endpoint, data))
            if endpoint == "orgs/golden-path-teambravo/teams/links":
                if not team_exists:
                    raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 404")
                return {"slug": "links"}
            if method == "PUT":
                return {}
            if endpoint == "repos/golden-path-teambravo/orders/teams":
                return teams if teams is not None else [{"slug": "links", "permission": "push"}]
            raise AssertionError((method, endpoint))

        return api, calls

    def test_squad_team_gets_write_access_only(self):
        api, calls = self.fake()
        with patch.object(sr, "github_api", side_effect=api):
            sr.grant_team_access("orders", "links")
        self.assertIn(("PUT", "orgs/golden-path-teambravo/teams/links/repos/golden-path-teambravo/orders",
                       {"permission": "push"}), calls)
        self.assertEqual([c for c in calls if c[0] != "GET"],
                         [("PUT", "orgs/golden-path-teambravo/teams/links/repos/golden-path-teambravo/orders",
                           {"permission": "push"})])

    def test_missing_team_explains_and_changes_nothing(self):
        api, calls = self.fake(team_exists=False)
        with patch.object(sr, "github_api", side_effect=api):
            with self.assertRaisesRegex(ValueError, "organisation owner"):
                sr.grant_team_access("orders", "links")
        self.assertNotIn("PUT", [c[0] for c in calls])

    def test_unknown_team_or_platform_repository_is_refused(self):
        for repository, team in (("orders", "admins"), ("golden-path", "links"), ("orders", "Links")):
            with self.subTest(repository=repository, team=team):
                with patch.object(sr, "github_api") as api:
                    with self.assertRaises(ValueError):
                        sr.grant_team_access(repository, team)
                    api.assert_not_called()

    def test_access_that_did_not_stick_fails(self):
        for teams in ([], [{"slug": "links", "permission": "pull"}], [{"slug": "growth", "permission": "push"}]):
            with self.subTest(teams=teams):
                api, _ = self.fake(teams=teams)
                with patch.object(sr, "github_api", side_effect=api):
                    with self.assertRaisesRegex(ValueError, "could not be verified"):
                        sr.grant_team_access("orders", "links")


class WaitForRequiredCheck(unittest.TestCase):
    def run_wait(self, responses, timeout=60):
        clock = {"now": 0}
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        with patch.object(sr, "github_api", side_effect=[{"check_runs": r} for r in responses]) as api:
            sr.wait_for_required_check("orders", SHA, timeout=timeout, poll=20,
                                       sleep=sleep, clock=lambda: clock["now"])
        return api, sleeps

    def test_waits_until_the_first_run_passes(self):
        api, sleeps = self.run_wait([[], [check(status="in_progress", conclusion=None)], [check()]])
        self.assertEqual(sleeps, [20, 20])
        self.assertTrue(api.call_args.args[0].startswith(CHECKS))

    def test_failed_first_run_stops_setup(self):
        with self.assertRaisesRegex(ValueError, "did not pass"):
            self.run_wait([[check(conclusion="failure")]])

    def test_times_out_without_a_finished_run(self):
        with self.assertRaisesRegex(ValueError, "Timed out"):
            self.run_wait([[]] * 5, timeout=60)

    def test_checks_from_other_apps_are_ignored(self):
        with self.assertRaisesRegex(ValueError, "Timed out"):
            self.run_wait([[check(slug="someone-else")]] * 5, timeout=60)

    def test_invalid_sha_is_refused(self):
        with patch.object(sr, "github_api") as api:
            with self.assertRaises(ValueError):
                sr.wait_for_required_check("orders", "main")
            api.assert_not_called()


class VerifyGovernance(unittest.TestCase):
    def verify(self, settings=None, branch=None):
        info = dict(sr.REPOSITORY_SETTINGS, default_branch="main")
        info.update(settings or {})
        with patch.object(sr, "github_api", side_effect=[info, branch or protection()]):
            sr.verify_governance("orders")

    def test_applied_policy_passes(self):
        self.verify()

    def test_weaker_settings_fail(self):
        cases = (
            ({"allow_merge_commit": True}, None),
            (None, protection(enforce_admins={"enabled": False})),
            (None, protection(allow_force_pushes={"enabled": True})),
            (None, protection(required_status_checks={"strict": True, "checks": []})),
            (None, protection(required_pull_request_reviews={
                "required_approving_review_count": 0, "require_code_owner_reviews": True,
                "dismiss_stale_reviews": True, "require_last_push_approval": True})),
            (None, protection(required_pull_request_reviews=None)),
        )
        for settings, branch in cases:
            with self.subTest(settings=settings, branch=branch):
                with self.assertRaisesRegex(ValueError, "not in place"):
                    self.verify(settings, branch)


class GitHubApi(unittest.TestCase):
    def test_empty_response_is_an_empty_object(self):
        done = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch.object(sr.subprocess, "run", return_value=done):
            self.assertEqual(sr.github_api("orgs/x", method="PUT", data={}), {})


if __name__ == "__main__":
    unittest.main()
