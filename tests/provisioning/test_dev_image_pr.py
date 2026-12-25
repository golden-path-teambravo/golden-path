"""Offline tests: only dev-only digest updates are approved automatically (TEAMBRAVO-115)."""

import base64
import copy
import unittest
import unittest.mock
from pathlib import Path

import yaml

from scripts.provisioning import dev_image_pr as d

TEAM = "mobile"
SERVICE = "rowaida-demo"
PATH = f"services/{TEAM}/{SERVICE}/values-dev.yaml"
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
HEAD = "c" * 40
BASE = "d" * 40
REPO = "golden-path-teambravo/golden-path-gitops"

VALUES = f"""replicaCount: 1
image:
  repository: 264724983119.dkr.ecr.eu-west-2.amazonaws.com/linkly/{SERVICE}
  digest: "{OLD}"
containerPort: 8080
"""


def pull_request(**changes):
    pr = {
        "state": "open",
        "draft": False,
        "user": {"login": "teambravo-gitops[bot]"},
        "base": {"ref": "main", "sha": BASE},
        "head": {"ref": f"ci/image-{TEAM}-{SERVICE}", "sha": HEAD, "repo": {"full_name": REPO}},
    }
    pr.update(changes)
    return pr


def encoded(text):
    return {"content": base64.b64encode(text.encode()).decode()}


class FakeGitHub:
    def __init__(self, pr=None, files=None, base_text=VALUES, head_text=None, moved_to=None, later=None):
        self.pr = pr or pull_request()
        self.files = files if files is not None else [{"filename": PATH, "status": "modified"}]
        self.base_text = base_text
        self.head_text = head_text if head_text is not None else VALUES.replace(OLD, NEW)
        self.moved_to = moved_to
        self.later = later
        self.pr_reads = 0

    def __call__(self, endpoint):
        if endpoint == f"repos/{REPO}/pulls/7":
            self.pr_reads += 1
            if self.moved_to and self.pr_reads > 1:
                moved = copy.deepcopy(self.pr)
                moved["head"]["sha"] = self.moved_to
                return moved
            if self.later and self.pr_reads > 1:
                return self.later
            return self.pr
        if endpoint.startswith(f"repos/{REPO}/pulls/7/files"):
            return self.files
        if endpoint == f"repos/{REPO}/contents/{PATH}?ref={BASE}":
            return encoded(self.base_text)
        if endpoint == f"repos/{REPO}/contents/{PATH}?ref={HEAD}":
            return encoded(self.head_text)
        raise AssertionError(endpoint)


def run(**fake):
    return d.verify("7", TEAM, SERVICE, NEW, api=FakeGitHub(**fake))


class Accepted(unittest.TestCase):
    def test_a_dev_digest_update_is_accepted_and_returns_the_checked_commit(self):
        self.assertEqual(run(), HEAD)

    def test_main_prints_outputs_for_the_workflow(self):
        original = d.github_api
        d.github_api = FakeGitHub()
        try:
            with unittest.mock.patch("builtins.print") as printed:
                self.assertEqual(d.main(["--pr", "7", "--team", TEAM, "--service", SERVICE, "--digest", NEW]), 0)
        finally:
            d.github_api = original
        lines = [call.args[0] for call in printed.call_args_list]
        self.assertEqual(lines, ["pr_number=7", f"head_sha={HEAD}"])


class Rejected(unittest.TestCase):
    """Anything other than a dev-only digest update is left for a person."""

    def assertRejected(self, message=None, **fake):
        with self.assertRaisesRegex(ValueError, message or "."):
            run(**fake)

    def test_another_field_changed(self):
        self.assertRejected("more than image.digest",
                            head_text=VALUES.replace(OLD, NEW).replace("replicaCount: 1", "replicaCount: 5"))

    def test_image_repository_changed(self):
        head = VALUES.replace(OLD, NEW).replace("linkly/rowaida-demo", "linkly/someone-else")
        self.assertRejected("more than image.digest", head_text=head)

    def test_a_type_change_in_another_field(self):
        # j166a's #120 review: 1 == True in Python, so loaded values hid this.
        self.assertRejected("more than image.digest",
                            head_text=VALUES.replace(OLD, NEW).replace("replicaCount: 1", "replicaCount: true"))

    def test_a_comment_or_formatting_change(self):
        self.assertRejected("more than image.digest",
                            head_text=VALUES.replace(OLD, NEW) + "# extra\n")

    def test_wrong_digest(self):
        self.assertRejected("published digest", head_text=VALUES.replace(OLD, "sha256:" + "e" * 64))

    def test_digest_already_on_main(self):
        self.assertRejected("already has", base_text=VALUES.replace(OLD, NEW))

    def test_new_service_registration(self):
        self.assertRejected("existing", files=[{"filename": PATH, "status": "added"}])

    def test_prod_file(self):
        self.assertRejected("existing", files=[{"filename": PATH.replace("dev", "prod"), "status": "modified"}])

    def test_extra_file(self):
        self.assertRejected("existing", files=[{"filename": PATH, "status": "modified"},
                                                {"filename": "charts/service/values.yaml", "status": "modified"}])

    def test_another_service(self):
        other = "services/links/hello-web/values-dev.yaml"
        self.assertRejected("existing", files=[{"filename": other, "status": "modified"}])

    def test_not_opened_by_the_automation(self):
        self.assertRejected("not opened by", pr=pull_request(user={"login": "someone"}))

    def test_wrong_branch(self):
        pr = pull_request()
        pr["head"]["ref"] = "feat/sneaky"
        self.assertRejected("branch", pr=pr)

    def test_branch_from_a_fork(self):
        pr = pull_request()
        pr["head"]["repo"] = {"full_name": "someone/golden-path-gitops"}
        self.assertRejected("GitOps repository", pr=pr)

    def test_closed_draft_or_wrong_base(self):
        for pr in (pull_request(state="closed"), pull_request(draft=True),
                   pull_request(base={"ref": "dev", "sha": BASE})):
            with self.subTest(pr=pr):
                self.assertRejected(pr=pr)

    def test_branch_moved_while_checking(self):
        self.assertRejected("changed while", moved_to="f" * 40)

    def test_retargeted_while_checking(self):
        # j166a's #120 review: the head stays the same but the target changes.
        later = pull_request(base={"ref": "dev", "sha": BASE})
        self.assertRejected("does not target main", later=later)

    def test_main_moved_while_checking(self):
        later = pull_request(base={"ref": "main", "sha": "e" * 40})
        self.assertRejected("changed while", later=later)

    def test_closed_or_made_draft_while_checking(self):
        for later in (pull_request(state="closed"), pull_request(draft=True)):
            with self.subTest(later=later):
                self.assertRejected(later=later)

    def test_bad_inputs_are_refused_before_any_call(self):
        for args in (("7", "Mobile", SERVICE, NEW), ("7", TEAM, SERVICE, "latest"), ("7;", TEAM, SERVICE, NEW)):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    d.verify(*args, api=lambda endpoint: self.fail(endpoint))

    def test_main_reports_and_fails(self):
        original = d.github_api
        d.github_api = FakeGitHub(files=[])
        try:
            with unittest.mock.patch("sys.stderr"):
                self.assertEqual(d.main(["--pr", "7", "--team", TEAM, "--service", SERVICE, "--digest", NEW]), 1)
        finally:
            d.github_api = original


class WorkflowSteps(unittest.TestCase):
    """The approval runs only after the check, with the approver App, on the checked commit."""

    def setUp(self):
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/reusable-gitops-update.yml"
        self.steps = yaml.safe_load(workflow.read_text())["jobs"]["update"]["steps"]
        self.ids = [step.get("id") for step in self.steps]
        self.names = [step.get("name") for step in self.steps]

    def step(self, name):
        return self.steps[self.names.index(name)]

    def test_order_is_update_verify_token_approve(self):
        order = [self.ids.index("update-pr"), self.ids.index("verify-pr"),
                 self.ids.index("approver-token"), self.names.index("Approve and Enable Auto-Merge")]
        self.assertEqual(order, sorted(order))

    def test_approver_token_and_approval_need_a_successful_check(self):
        for name in ("Generate Approver Token", "Approve and Enable Auto-Merge"):
            with self.subTest(step=name):
                self.assertEqual(self.step(name)["if"], "steps.verify-pr.outcome == 'success'")
                self.assertNotIn("continue-on-error", self.step(name))
        self.assertNotIn("continue-on-error", self.step("Verify Dev Image Pull Request"))

    def test_approval_uses_the_separate_approver_app(self):
        token = self.step("Generate Approver Token")["with"]
        self.assertEqual(token["app-id"], "${{ vars.DEV_IMAGE_APPROVER_APP_ID }}")
        self.assertEqual(token["repositories"], "golden-path-gitops")
        self.assertEqual(self.step("Approve and Enable Auto-Merge")["env"]["GH_TOKEN"],
                         "${{ steps.approver-token.outputs.token }}")
        # The pushing App never approves its own commit.
        self.assertEqual(self.step("Verify Dev Image Pull Request")["env"]["GH_TOKEN"],
                         "${{ steps.app-token.outputs.token }}")

    def test_approval_and_merge_are_pinned_to_the_checked_commit(self):
        run = self.step("Approve and Enable Auto-Merge")["run"]
        self.assertIn('commit_id="$HEAD_SHA"', run)
        self.assertIn('--match-head-commit "$HEAD_SHA"', run)
        self.assertIn("--auto", run)
        self.assertEqual(self.step("Approve and Enable Auto-Merge")["env"]["HEAD_SHA"],
                         "${{ steps.verify-pr.outputs.head_sha }}")

    def test_without_the_approver_app_the_pull_request_waits_for_a_person(self):
        self.assertIn("vars.DEV_IMAGE_APPROVER_APP_ID == ''", self.step("Leave for Human Review")["if"])
        self.assertIn("vars.DEV_IMAGE_APPROVER_APP_ID != ''", self.step("Verify Dev Image Pull Request")["if"])

    def test_no_run_script_expands_workflow_values_directly(self):
        for step in self.steps:
            with self.subTest(step=step.get("name")):
                self.assertNotIn("${{", step.get("run", ""))


if __name__ == "__main__":
    unittest.main()
