"""The apply gate must revisit resource commits after the last successful apply."""
import os
import re 
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts.provisioning import resource_approval_range as approval


class PendingCommits(unittest.TestCase):
    def test_failed_earlier_change_is_included_with_later_change(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()
            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            def commit(path, message):
                file = Path(directory) / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(message)
                git("add", ".")
                git("commit", "-qm", message)
                return git("rev-parse", "HEAD")
            baseline = commit("README.md", "baseline")
            failed = commit("terraform/resources/services/first.json", "first request")
            commit("docs/notes.md", "unrelated docs")
            later = commit("terraform/resources/services/second.json", "later request")
            old = os.getcwd()
            try:
                os.chdir(directory)
                self.assertEqual(approval.pending_commits(baseline, later), [failed, later])
            finally:
                os.chdir(old)

    def test_ecr_only_change_is_included(self):
        # Regression: the workflow applies ECR module changes, so a later approved
        # resource PR must not apply an earlier ECR-only commit unchecked.
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()
            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            def commit(path, message):
                file = Path(directory) / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(message)
                git("add", ".")
                git("commit", "-qm", message)
                return git("rev-parse", "HEAD")
            baseline = commit("README.md", "baseline")
            ecr = commit("terraform/modules/ecr/main.tf", "ECR-only change")
            later = commit("terraform/resources/services/second.json", "later request")
            old = os.getcwd()
            try:
                os.chdir(directory)
                self.assertEqual(approval.pending_commits(baseline, later), [ecr, later])
            finally:
                os.chdir(old)

    def test_paths_match_the_workflow_triggers(self):
        # Anything that triggers an apply must also be in the approval check.
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/terraform-resources.yml"
        triggers = set(re.findall(r'^\s+- "([^"]+)"$', workflow.read_text(), re.MULTILINE))
        self.assertEqual({path.removesuffix("/**") for path in triggers}, set(approval.PATHS))
        
    def test_invalid_sha_is_rejected(self):
        with self.assertRaises(ValueError):
            approval.pending_commits("main", "a" * 40)

    def test_no_successful_apply_stops(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "org/repo", "GITHUB_SHA": "a" * 40}), \
             mock.patch.object(approval, "github_api", return_value={"workflow_runs": []}), \
             self.assertRaises(SystemExit):
            approval.main()

    def test_skipped_apply_is_not_a_baseline(self):
        replies = [{"workflow_runs": [{"id": 1, "head_sha": "b" * 40, "event": "push", "head_branch": "main"}]},
                   {"jobs": [{"name": "Resources Apply", "conclusion": "skipped"}]}]
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "org/repo", "GITHUB_SHA": "a" * 40}), \
             mock.patch.object(approval, "github_api", side_effect=replies), self.assertRaises(SystemExit):
            approval.main()

    def test_all_pending_commits_are_checked_and_failure_stops(self):
        replies = [{"workflow_runs": [{"id": 1, "head_sha": "b" * 40, "event": "push", "head_branch": "main"}]},
                   {"jobs": [{"name": "Resources Apply", "conclusion": "success"}]}]
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "org/repo", "GITHUB_SHA": "a" * 40}), \
             mock.patch.object(approval, "github_api", side_effect=replies), \
             mock.patch.object(approval, "pending_commits", return_value=["c" * 40, "a" * 40]), \
             mock.patch.object(approval.subprocess, "run", side_effect=[None, subprocess.CalledProcessError(1, "verify")]) as run, \
             self.assertRaises(subprocess.CalledProcessError):
            approval.main()
        self.assertEqual([call.kwargs["env"]["GITHUB_SHA"] for call in run.call_args_list], ["a" * 40, "c" * 40])


if __name__ == "__main__":
    unittest.main()
