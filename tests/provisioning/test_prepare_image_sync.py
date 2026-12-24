"""Offline tests for the image-sync receiver entry point."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from scripts.provisioning import prepare_image_sync as receiver


def manifest(service, repository_id=200):
    return {
        "github_repository": (
            f"golden-path-teambravo@100/{service}@{repository_id}"
        ),
        "team": "growth",
        "request_issue": 108,
    }


def evidence(service, status="completed", conclusion="success"):
    return {
        "service": service,
        "run": {"status": status, "conclusion": conclusion},
        "jobs": [{
            "name": "publish / Publish Accepted Image",
            "status": "completed",
            "conclusion": "success",
        }],
    }


class TestNotificationInputs(unittest.TestCase):
    def test_empty_inputs_mean_reconciliation(self):
        self.assertEqual(
            receiver.parse_notification("", "", ""),
            (None, None),
        )

    def test_complete_notification_parses_ids(self):
        self.assertEqual(
            receiver.parse_notification(
                "golden-path-teambravo/demo-api", "400", "2"
            ),
            (400, 2),
        )

    def test_partial_notifications_are_rejected(self):
        for values in (
            ("repo", "", ""),
            ("", "400", ""),
            ("", "", "2"),
            ("repo", "400", ""),
            ("repo", "", "2"),
            ("", "400", "2"),
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    receiver.parse_notification(*values)

    def test_invalid_ids_are_rejected(self):
        for value in ("0", "-1", "1.5", "1e3", " 2", "2 ", "true", "02"):
            with self.subTest(value=value):
                for run_id, attempt in ((value, "2"), ("400", value)):
                    with self.assertRaises(ValueError):
                        receiver.parse_notification("repo", run_id, attempt)


class TestPrepareImageSync(unittest.TestCase):
    def setUp(self):
        self.manifests = {
            "demo-api": manifest("demo-api"),
            "other-api": manifest("other-api", 201),
        }
        patcher = patch.object(receiver, "collect_publish_source")
        self.collect = patcher.start()
        self.addCleanup(patcher.stop)
        self.collect.side_effect = (
            lambda **kwargs: evidence(kwargs["service"])
        )

    def notify(self, repository="golden-path-teambravo/demo-api"):
        return receiver.prepare(
            self.manifests,
            source_repository=repository,
            source_run_id="400",
            source_run_attempt="2",
        )

    def test_notification_reconciles_current_sources_independently_of_hint(self):
        for run_id, attempt in (
            ("400", "2"), ("399", "1"), ("400", "1"), ("999", "99")
        ):
            with self.subTest(run_id=run_id, attempt=attempt):
                self.collect.reset_mock()
                result = receiver.prepare(
                    self.manifests,
                    source_repository="golden-path-teambravo/demo-api",
                    source_run_id=run_id,
                    source_run_attempt=attempt,
                )
                self.assertEqual(result, [
                    evidence("demo-api"),
                    evidence("other-api"),
                ])
                self.assertEqual(self.collect.call_count, 2)
                for call in self.collect.call_args_list:
                    self.assertIsNone(call.kwargs["source_run_id"])
                    self.assertIsNone(call.kwargs["source_run_attempt"])

    def test_unregistered_repository_is_rejected_before_lookup(self):
        with self.assertRaisesRegex(ValueError, "not a registered service"):
            self.notify("golden-path-teambravo/unregistered")
        self.collect.assert_not_called()

    def test_different_owner_is_rejected_before_lookup(self):
        with self.assertRaises(ValueError):
            self.notify("another-owner/demo-api")
        self.collect.assert_not_called()

    def test_partial_notification_is_rejected_before_lookup(self):
        with self.assertRaises(ValueError):
            receiver.prepare(
                self.manifests,
                source_repository="golden-path-teambravo/demo-api",
            )
        self.collect.assert_not_called()

    def test_reconciliation_collects_all_registered_services(self):
        result = receiver.prepare(self.manifests)

        self.assertEqual(
            [item["service"] for item in result],
            ["demo-api", "other-api"],
        )
        self.assertEqual(self.collect.call_count, 2)
        for call in self.collect.call_args_list:
            self.assertIsNone(call.kwargs["source_run_id"])
            self.assertIsNone(call.kwargs["source_run_attempt"])

    def test_manifests_without_request_issues_are_excluded(self):
        del self.manifests["other-api"]["request_issue"]
        result = receiver.prepare(self.manifests)

        self.assertEqual(result, [evidence("demo-api")])
        self.collect.assert_called_once()

    def test_invalid_manifests_are_rejected_before_lookup(self):
        invalid = (
            None,
            {**manifest("demo-api"), "request_issue": True},
            {**manifest("demo-api"), "team": "unknown"},
            {**manifest("demo-api"), "github_repository": "untrusted/repo"},
            manifest("wrong-name"),
        )
        for value in invalid:
            with self.subTest(manifest=value):
                self.collect.reset_mock()
                with self.assertRaises(ValueError):
                    receiver.prepare({"demo-api": deepcopy(value)})
                self.collect.assert_not_called()

    def test_unsuccessful_current_sources_are_skipped_after_notification(self):
        for status, conclusion in (
            ("completed", "failure"),
            ("completed", "cancelled"),
            ("in_progress", None),
        ):
            with self.subTest(status=status, conclusion=conclusion):
                self.collect.side_effect = None
                self.collect.return_value = evidence(
                    "demo-api", status, conclusion
                )
                self.assertEqual(self.notify(), [])

    def test_reconciliation_skips_unsuccessful_source_without_retry(self):
        self.collect.side_effect = None
        self.collect.return_value = evidence(
            "demo-api", "completed", "failure"
        )

        result = receiver.prepare({
            "demo-api": self.manifests["demo-api"]
        })

        self.assertEqual(result, [])
        self.collect.assert_called_once()

    def test_reconciliation_skips_services_with_no_runs(self):
        self.collect.side_effect = None
        self.collect.return_value = None

        self.assertEqual(receiver.prepare(self.manifests), [])

    def test_lookup_failure_propagates(self):
        self.collect.side_effect = RuntimeError("API unavailable")

        with self.assertRaisesRegex(RuntimeError, "API unavailable"):
            self.notify()

    def test_notification_skips_current_sources_without_successful_publish(self):
        item = evidence("demo-api")
        item["jobs"][0]["conclusion"] = "skipped"
        self.collect.side_effect = None
        self.collect.return_value = item
        self.assertEqual(self.notify(), [])

    def test_reconciliation_skips_successful_ci_without_publishing(self):
        item = evidence("demo-api")
        item["jobs"][0]["conclusion"] = "skipped"
        self.collect.side_effect = None
        self.collect.return_value = item

        result = receiver.prepare({
            "demo-api": self.manifests["demo-api"]
        })

        self.assertEqual(result, [])
        self.collect.assert_called_once()


    def test_failed_current_service_does_not_block_other_services(self):
        self.collect.side_effect = lambda **kwargs: evidence(
            kwargs["service"],
            conclusion=(
                "failure" if kwargs["service"] == "demo-api" else "success"
            ),
        )
        self.assertEqual(self.notify(), [evidence("other-api")])

    def test_service_without_current_runs_does_not_block_other_services(self):
        self.collect.side_effect = lambda **kwargs: (
            None if kwargs["service"] == "demo-api"
            else evidence(kwargs["service"])
        )
        self.assertEqual(self.notify(), [evidence("other-api")])

class TestLoadManifests(unittest.TestCase):
    def test_reads_json_manifests_and_ignores_readme(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = manifest("demo-api")
            (root / "demo-api.json").write_text(
                json.dumps(expected), encoding="utf-8"
            )
            (root / "README.md").write_text(
                "Documentation", encoding="utf-8"
            )

            self.assertEqual(
                receiver.load_manifests(root),
                {"demo-api": expected},
            )

    def test_missing_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                receiver.load_manifests(Path(directory) / "missing")

    def test_invalid_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "demo-api.json").write_text(
                "{invalid", encoding="utf-8"
            )

            with self.assertRaises(ValueError):
                receiver.load_manifests(root)


if __name__ == "__main__":
    unittest.main()
