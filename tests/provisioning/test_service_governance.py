"""Offline tests: new service repositories get squad access and protections (TEAMBRAVO-113)."""

import base64
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts.provisioning import service_rules as sr

SHA = "a" * 40
ACTIONS_APP_ID = 15368
CHECKS = f"repos/golden-path-teambravo/orders/commits/{SHA}/check-runs"


def check(status="completed", conclusion="success", slug="github-actions", check_id=100):
    return {"id": check_id, "head_sha": SHA, "name": sr.REQUIRED_CHECK, "status": status, "conclusion": conclusion,
            "app": {"slug": slug, "id": ACTIONS_APP_ID}}


def protection(**changes):
    policy = {
        "required_status_checks": {"strict": True, "checks": [{"context": sr.REQUIRED_CHECK, "app_id": ACTIONS_APP_ID}]},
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

    def test_a_role_higher_than_push_fails(self):
        # j166a's #116 review: maintain or admin must not be recorded as success.
        for role in ("maintain", "admin"):
            with self.subTest(role=role):
                api, _ = self.fake(teams=[{"slug": "links", "permission": role}])
                with patch.object(sr, "github_api", side_effect=api):
                    with self.assertRaisesRegex(ValueError, "nothing higher"):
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


    def test_separate_successful_suites_no_longer_block_retry(self):
        self.run_wait([[check(check_id=100), check(check_id=200)]])

    def test_newer_failure_cannot_fall_back_to_old_success(self):
        with self.assertRaisesRegex(ValueError, "did not pass"):
            self.run_wait([[check(check_id=100), check(check_id=200, conclusion="failure")]])

    def test_waits_for_newer_pending_check_even_with_old_success(self):
        _, sleeps = self.run_wait([
            [check(), check(check_id=200, status="in_progress", conclusion=None)],
            [check(), check(check_id=200)],
        ])
        self.assertEqual(sleeps, [20])

    def test_invalid_sha_is_refused(self):
        with patch.object(sr, "github_api") as api:
            with self.assertRaises(ValueError):
                sr.wait_for_required_check("orders", "main")
            api.assert_not_called()


class VerifyGovernance(unittest.TestCase):
    def verify(self, settings=None, branch=None, check_runs=None, reads=None, sleeps=None):
        info = dict(sr.REPOSITORY_SETTINGS, default_branch="main")
        info.update(settings or {})
        # reads: successive repository responses, to model GitHub catching up.
        reads = list(reads or [])

        def api(path, method="GET", data=None):
            if path == "repos/golden-path-teambravo/orders":
                return dict(sr.REPOSITORY_SETTINGS, **reads.pop(0)) if reads else info
            if path.endswith("/branches/main/protection"):
                return branch or protection()
            if path.endswith("/commits/main"):
                return {"sha": SHA}
            if "/check-runs" in path:
                return {"check_runs": check_runs if check_runs is not None else [check()]}
            raise AssertionError(path)

        with patch.object(sr, "github_api", side_effect=api):
            sr.verify_governance("orders", sleep=(sleeps.append if sleeps is not None else lambda s: None))

    def test_applied_policy_passes(self):
        self.verify()

    def test_settings_that_settle_after_a_delay_pass(self):
        # The #121 live test: GitHub briefly returned the old merge settings.
        sleeps = []
        self.verify(reads=[{"allow_merge_commit": True}, {"allow_merge_commit": True}], sleeps=sleeps)
        self.assertEqual(sleeps, [sr.SETTINGS_READ_DELAY_SECONDS] * 2)

    def test_settings_still_wrong_after_every_read_fail(self):
        sleeps = []
        with self.assertRaisesRegex(ValueError, "not in place: allow_merge_commit"):
            self.verify(settings={"allow_merge_commit": True}, sleeps=sleeps)
        self.assertEqual(len(sleeps), sr.SETTINGS_READ_ATTEMPTS - 1)

    def test_correct_settings_are_not_read_twice(self):
        sleeps = []
        self.verify(sleeps=sleeps)
        self.assertEqual(sleeps, [])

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
            # j166a's #116 review: the check must be bound to the GitHub Actions app.
            (None, protection(required_status_checks={"strict": True, "checks": [
                {"context": sr.REQUIRED_CHECK, "app_id": -1}]})),
            (None, protection(required_status_checks={"strict": True, "checks": [
                {"context": sr.REQUIRED_CHECK, "app_id": 99999}]})),
            (None, protection(required_status_checks={"strict": True, "checks": [
                {"context": sr.REQUIRED_CHECK}]})),
        )
        for settings, branch in cases:
            with self.subTest(settings=settings, branch=branch):
                with self.assertRaisesRegex(ValueError, "not in place"):
                    self.verify(settings, branch)


class ProtectBeforeAccess(unittest.TestCase):
    """Eid's #116 review: main is protected before the squad gets write access."""

    def setup_api(self, codeowners_errors=(), teams=None):
        calls = []
        endpoint = "repos/golden-path-teambravo/orders"

        def api(path, method="GET", data=None):
            calls.append((method, path))
            if method == "PATCH":
                # GitHub answers with the repository as it now is.
                return dict(sr.REPOSITORY_SETTINGS, default_branch="main")
            if method != "GET":
                return {}
            if path == endpoint:
                return dict(sr.REPOSITORY_SETTINGS, default_branch="main")
            if path.endswith("/commits/main"):
                return {"sha": SHA}
            if "/contents/.github/CODEOWNERS" in path:
                return {"content": base64.b64encode(sr.generate_codeowners("links").encode()).decode()}
            if "/codeowners/errors" in path:
                return {"errors": list(codeowners_errors)}
            if "/check-runs" in path:
                return {"check_runs": [check()]}
            if path.endswith("/branches/main/protection"):
                return protection()
            if path.endswith("/teams"):
                return teams if teams is not None else [{"slug": "links", "permission": "push"}]
            raise AssertionError(path)

        return api, calls

    def test_protection_before_access_skips_the_codeowners_errors_check(self):
        # Until the squad has access GitHub reports its team as a CODEOWNERS error.
        api, calls = self.setup_api(codeowners_errors=[{"message": "Unknown owner"}])
        with patch.object(sr, "github_api", side_effect=api), patch("builtins.print"):
            sr.configure_repository("orders", "links", apply=True, before_team_access=True)
        self.assertNotIn("codeowners/errors", " ".join(path for _, path in calls))
        self.assertIn(("PUT", "repos/golden-path-teambravo/orders/branches/main/protection"), calls)

    def test_wrong_codeowners_still_blocks_protection_before_access(self):
        api, calls = self.setup_api()

        def wrong(path, method="GET", data=None):
            if "/contents/.github/CODEOWNERS" in path:
                return {"content": base64.b64encode(b"* @someone/else\n").decode()}
            return api(path, method, data)

        with patch.object(sr, "github_api", side_effect=wrong), patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "CODEOWNERS"):
                sr.configure_repository("orders", "links", apply=True, before_team_access=True)
        self.assertEqual([c for c in calls if c[0] != "GET"], [])

    def test_settings_github_did_not_accept_stop_before_protection(self):
        api, calls = self.setup_api()

        def refused(path, method="GET", data=None):
            if method == "PATCH":
                calls.append((method, path))
                return dict(sr.REPOSITORY_SETTINGS, allow_merge_commit=True)
            return api(path, method, data)

        with patch.object(sr, "github_api", side_effect=refused), patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "did not accept the repository settings: allow_merge_commit"):
                sr.configure_repository("orders", "links", apply=True, before_team_access=True)
        self.assertNotIn(("PUT", "repos/golden-path-teambravo/orders/branches/main/protection"), calls)

    def test_finished_setup_passes_verification(self):
        api, _ = self.setup_api()
        with patch.object(sr, "github_api", side_effect=api):
            sr.verify_setup("orders", "links")

    def test_verification_fails_without_squad_access_or_with_codeowners_errors(self):
        for errors, teams in (
            ([{"message": "Unknown owner"}], None),
            ((), []),
            ((), [{"slug": "links", "permission": "admin"}]),
            ((), [{"slug": "links", "permission": "maintain"}]),
        ):
            with self.subTest(errors=errors, teams=teams):
                api, _ = self.setup_api(codeowners_errors=errors, teams=teams)
                with patch.object(sr, "github_api", side_effect=api):
                    with self.assertRaises(ValueError):
                        sr.verify_setup("orders", "links")


class WorkflowOrder(unittest.TestCase):
    """The setup steps run in this order, and any failure stops the rest."""

    STEPS = ["first-ci", "governance", "team-access", "verify-setup", "record-governance"]

    def setUp(self):
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/service-repository.yml"
        self.steps = yaml.safe_load(workflow.read_text())["jobs"]["create"]["steps"]
        self.ids = [step.get("id") for step in self.steps]

    def step(self, step_id):
        return self.steps[self.ids.index(step_id)]

    def test_main_is_protected_before_the_squad_gets_access(self):
        positions = [self.ids.index(step_id) for step_id in self.STEPS]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("--before-team-access", self.step("governance")["run"])

    def test_a_failed_step_stops_the_steps_after_it(self):
        # No condition or continue-on-error: if protection fails, access is never granted.
        for step_id in self.STEPS:
            with self.subTest(step=step_id):
                self.assertNotIn("if", self.step(step_id))
                self.assertNotIn("continue-on-error", self.step(step_id))

    def test_setup_is_verified_after_access_is_granted(self):
        self.assertIn('verify "$SERVICE" "$TEAM"', self.step("verify-setup")["run"])


class GitHubApi(unittest.TestCase):
    def test_empty_response_is_an_empty_object(self):
        done = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch.object(sr.subprocess, "run", return_value=done):
            self.assertEqual(sr.github_api("orgs/x", method="PUT", data={}), {})




class LatestRequiredCheck(unittest.TestCase):
    def select(self, checks):
        with patch.object(sr, "github_api", return_value={"check_runs": checks}):
            return sr.get_required_check_app_id("orders", SHA)

    def test_selection_does_not_depend_on_api_order(self):
        self.assertEqual(self.select([check(check_id=200), check(check_id=100)]), ACTIONS_APP_ID)
        with self.assertRaisesRegex(ValueError, "not passed"):
            self.select([check(check_id=200, conclusion="failure"), check(check_id=100)])

    def test_wrong_sha_and_missing_ids_fail_closed(self):
        for changes in ({"head_sha": "b" * 40}, {"id": None}):
            candidate = check()
            candidate.update(changes)
            with self.assertRaises(ValueError):
                self.select([candidate])

    def test_other_app_with_same_slug_is_not_trusted(self):
        candidate = check()
        candidate['app']['id'] = 999
        with self.assertRaisesRegex(ValueError, "No matching"):
            self.select([candidate])

    def test_newest_pending_check_does_not_pass_governance(self):
        with self.assertRaisesRegex(ValueError, "not passed"):
            self.select([check(), check(check_id=200, status="queued", conclusion=None)])

    def test_truncated_page_fails_closed(self):
        with patch.object(sr, "github_api", return_value={"check_runs": [check()], "total_count": 2}):
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                sr.get_required_check_app_id("orders", SHA)

    def test_later_pages_are_checked_before_accepting_success(self):
        pages = [{"check_runs": [check(check_id=i) for i in range(1, 101)], "total_count": 101},
                 {"check_runs": [check(check_id=101, conclusion="failure")], "total_count": 101}]
        with patch.object(sr, "github_api", side_effect=pages) as api:
            with self.assertRaisesRegex(ValueError, "not passed"):
                sr.get_required_check_app_id("orders", SHA)
        self.assertIn('page=2', api.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
