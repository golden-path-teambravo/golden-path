import json
import subprocess
import unittest
from unittest import mock

from scripts.provisioning import image_sync, request_status
from scripts.provisioning.image_sync import check_image, decide, plan, record_image, request_hash

DIGEST = "sha256:" + "a" * 64
IMAGE = {
    "service": "demo-api",
    "team": "links",
    "issue": 58,
    "digest": DIGEST,
    "repository": "264724983119.dkr.ecr.eu-west-2.amazonaws.com/linkly/demo-api",
}


class TestDecide(unittest.TestCase):
    def test_values_on_main_means_update(self):
        self.assertEqual(decide(True, None), "update")

    def test_no_values_and_no_pr_means_initial(self):
        self.assertEqual(decide(False, None), "initial")

    def test_existing_initial_pr_is_never_repeated(self):
        for state in ("OPEN", "MERGED", "CLOSED"):
            with self.subTest(state=state):
                self.assertEqual(decide(False, state), "skip")


class TestCheckImage(unittest.TestCase):
    def test_valid_image_accepted(self):
        check_image(IMAGE)

    def test_invalid_images_rejected(self):
        for change in (
            {"service": "Bad_Name"},
            {"team": "platform"},
            {"issue": 0},
            {"issue": True},
            {"digest": "latest"},
            {"repository": "264724983119.dkr.ecr.eu-west-2.amazonaws.com/linkly/other-api"},
            {"repository": "docker.io/library/demo-api"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_image({**IMAGE, **change})


class TestRequestHash(unittest.TestCase):
    def test_matches_the_hash_recorded_at_approval(self):
        config = {"service": "demo-api", "team": "links", "size": "small",
                  "aws_resources": [], "requested_by": "Rowaida03"}
        recorded = subprocess.run(
            ["bash", "-c", "jq -cS . | sha256sum | awk '{print $1}'"],
            input=json.dumps(config, indent=2), capture_output=True, text=True, check=True,
        ).stdout.strip()
        self.assertEqual(request_hash(config), "sha256:" + recorded)


class TestPlan(unittest.TestCase):
    def run_plan(self, has_values, pr_state):
        with mock.patch.object(image_sync, "values_on_main", return_value=has_values), \
             mock.patch.object(image_sync, "initial_pr_state", return_value=pr_state), \
             mock.patch.object(image_sync, "approved_request",
                               return_value={"service": "demo-api"}) as approved, \
             mock.patch.object(image_sync, "record_image",
                               side_effect=lambda item: item) as recorded:
            result = plan([IMAGE], "gitops-token", "platform-token")
        self.recorded = recorded
        return result, approved

    def test_first_image_gets_initial_values(self):
        (initial, updates, skipped), approved = self.run_plan(False, None)
        self.assertEqual([i["service"] for i in initial], ["demo-api"])
        self.assertEqual(json.loads(initial[0]["request_json"]), {"service": "demo-api"})
        self.assertEqual((updates, skipped), ([], []))
        approved.assert_called_once()
        self.recorded.assert_called_once_with(IMAGE)

    def test_later_image_gets_update(self):
        (initial, updates, skipped), approved = self.run_plan(True, None)
        self.assertEqual((initial, updates, skipped), ([], [IMAGE], []))
        approved.assert_not_called()
        self.recorded.assert_not_called()

    def test_open_initial_pr_is_skipped(self):
        (initial, updates, skipped), _ = self.run_plan(False, "OPEN")
        self.assertEqual((initial, updates), ([], []))
        self.assertEqual(skipped, [{"service": "demo-api", "initial_pr": "OPEN"}])

    def test_invalid_image_stops_the_plan(self):
        with self.assertRaises(ValueError):
            plan([{**IMAGE, "digest": "latest"}], "gitops-token", "platform-token")


PUBLISHED = f"{IMAGE['repository']}@{IMAGE['digest']}"


def progress_with(image_reference):
    return {"steps": {"image_published": {"status": "succeeded" if image_reference else "pending",
                                          "reference": image_reference}}}


class TestRecordImage(unittest.TestCase):
    def test_saves_the_verified_image(self):
        with mock.patch.object(
            image_sync, "read_progress", return_value=progress_with(None)
        ), mock.patch.object(image_sync, "record_success") as record:
            self.assertEqual(record_image(IMAGE), IMAGE)

        record.assert_called_once_with(58, "image_published", PUBLISHED)

    def test_reuses_an_identical_saved_image(self):
        with mock.patch.object(
            image_sync, "read_progress", return_value=progress_with(PUBLISHED)
        ), mock.patch.object(image_sync, "record_success") as record:
            self.assertEqual(record_image(IMAGE), IMAGE)

        record.assert_not_called()

    def test_different_saved_digest_is_refused(self):
        older = "sha256:" + "b" * 64
        saved = f"{IMAGE['repository']}@{older}"

        with mock.patch.object(
            image_sync, "read_progress", return_value=progress_with(saved)
        ), mock.patch.object(image_sync, "record_success") as record:
            with self.assertRaisesRegex(ValueError, "different initial image"):
                record_image(IMAGE)

        record.assert_not_called()

    def test_image_for_another_repository_is_refused(self):
        saved = (
            "264724983119.dkr.ecr.eu-west-2.amazonaws.com/linkly/other-api@"
            + DIGEST
        )

        with mock.patch.object(
            image_sync, "read_progress", return_value=progress_with(saved)
        ), mock.patch.object(image_sync, "record_success") as record:
            with self.assertRaises(ValueError):
                record_image(IMAGE)

        record.assert_not_called()


class TestStatusAfterImage(unittest.TestCase):
    def test_status_shows_image_and_moves_on_to_gitops(self):
        org = "https://github.com/golden-path-teambravo"
        steps = {
            "request_validated": "sha256:" + "c" * 64,
            "repository_created": f"{org}/demo-api",
            "source_published": f"{org}/demo-api/commit/" + "d" * 40,
            "team_recorded": "team:links",
            "ecr_request_created": f"{org}/golden-path/pull/90",
            "image_published": PUBLISHED,
        }
        progress = {"version": 1, "issue": 58, "steps": {
            step: {"status": "succeeded", "reference": reference} for step, reference in steps.items()
        }}
        body = request_status.render_status(58, progress, "gitops", "in_progress", "gitops", 12345)
        self.assertIn("| Initial image published | Recorded | Verified image digest |", body)
        self.assertIn("| Initial GitOps PR | Pending | — |", body)
        self.assertIn("Propose initial GitOps values using the verified image digest.", body)
        self.assertNotIn("publish the initial accepted image", body)


class TestApprovedRequest(unittest.TestCase):
    def issue(self, body):
        return subprocess.CompletedProcess([], 0, json.dumps(
            {"body": body, "author": {"login": "Rowaida03"}}), "")

    def test_changed_request_is_refused(self):
        config = {"service": "demo-api", "team": "links"}
        with mock.patch.object(image_sync, "gh", return_value=self.issue("body")), \
             mock.patch.object(image_sync, "validate", return_value=(config, [])), \
             mock.patch.object(image_sync, "read_progress", return_value={
                 "steps": {"request_validated": {"reference": "sha256:" + "0" * 64}}}):
            with self.assertRaises(ValueError):
                image_sync.approved_request(IMAGE, "platform-token")

    def test_unchanged_request_is_accepted(self):
        config = {"service": "demo-api", "team": "links"}
        with mock.patch.object(image_sync, "gh", return_value=self.issue("body")), \
             mock.patch.object(image_sync, "validate", return_value=(config, [])), \
             mock.patch.object(image_sync, "read_progress", return_value={
                 "steps": {"request_validated": {"reference": request_hash(config)}}}):
            self.assertEqual(image_sync.approved_request(IMAGE, "platform-token"), config)

    def test_request_for_another_service_is_refused(self):
        config = {"service": "other-api", "team": "links"}
        with mock.patch.object(image_sync, "gh", return_value=self.issue("body")), \
             mock.patch.object(image_sync, "validate", return_value=(config, [])):
            with self.assertRaises(ValueError):
                image_sync.approved_request(IMAGE, "platform-token")


if __name__ == "__main__":
    unittest.main()
