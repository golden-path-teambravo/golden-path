#!/usr/bin/env python3
"""Tests for scripts/provisioning/service_request.py.

Run from the repository root: python3 -m unittest tests.provisioning.test_service_request -v
"""
import unittest

from scripts.provisioning.service_request import validate


def form(**overrides):
    """Build an issue body the way GitHub renders the form, with valid defaults."""
    answers = {
        "Service name": "click-worker",
        "Team": "links",
        "Language": "Python",
        "Service type": "Worker",
        "Environment": "dev",
        "Size": "small",
        "AWS resources (optional)": "- [X] SQS queue (with a dead-letter queue)\n- [ ] Private S3 bucket",
    }
    answers.update(overrides)
    return "\n\n".join(f"### {q}\n\n{a}" for q, a in answers.items() if a is not None)


class ValidRequests(unittest.TestCase):
    def test_worker_with_queue(self):
        config, errors = validate(form(), "example-dev")
        self.assertEqual(errors, [])
        self.assertEqual(config["service"], "click-worker")
        self.assertEqual(config["type"], "worker")
        self.assertFalse(config["public"])
        self.assertEqual(config["namespaces"], ["links-dev"])
        self.assertEqual(config["aws_resources"], ["queue"])
        self.assertEqual(config["resources"]["limits"]["memory"], "128Mi")
        self.assertEqual(config["requested_by"], "example-dev")

    def test_web_service_in_dev_and_prod_without_resources(self):
        config, errors = validate(
            form(**{
                "Service type": "Web service",
                "Environment": "dev and prod",
                "Language": "Go",
                "Size": "large",
                "AWS resources (optional)": "- [ ] SQS queue (with a dead-letter queue)\n- [ ] Private S3 bucket",
            }),
            "example-dev",
        )
        self.assertEqual(errors, [])
        self.assertTrue(config["public"])
        self.assertEqual(config["language"], "go")
        self.assertEqual(config["namespaces"], ["links-dev", "links-prod"])
        self.assertEqual(config["aws_resources"], [])
        self.assertEqual(config["resources"]["limits"]["cpu"], "1")


class InvalidRequests(unittest.TestCase):
    def assertRejected(self, body, expected_text):
        config, errors = validate(body, "example-dev")
        self.assertIsNone(config)
        self.assertTrue(
            any(expected_text in e for e in errors),
            f"expected an error containing {expected_text!r}, got {errors}",
        )

    def test_bad_names(self):
        for name in ["Click_Worker", "ab", "a" * 41, "1worker", "worker-", "click--worker", "../../etc"]:
            with self.subTest(name=name):
                self.assertRejected(form(**{"Service name": name}), "Service name must be")

    def test_missing_name(self):
        self.assertRejected(form(**{"Service name": "_No response_"}), "Service name is missing")

    def test_reserved_names(self):
        for name in ["argocd", "kube-proxy", "linkly-admin", "aws-thing"]:
            with self.subTest(name=name):
                self.assertRejected(form(**{"Service name": name}), "reserved")

    def test_unknown_team(self):
        self.assertRejected(form(Team="payments"), "Team must be one of")

    def test_unsupported_language(self):
        self.assertRejected(form(Language="Rust"), "Language must be one of")

    def test_unknown_size(self):
        self.assertRejected(form(Size="huge"), "Size must be one of")

    def test_missing_question(self):
        self.assertRejected(form(Environment=None), "Environment must be one of")

    def test_unknown_aws_resource(self):
        self.assertRejected(
            form(**{"AWS resources (optional)": "- [X] RDS database"}),
            "not supported",
        )

    def test_aws_resources_without_checkboxes(self):
        for answer in [
            "SQS queue (with a dead-letter queue)",
            "- [X] SQS queue (with a dead-letter queue)\nplease also add a bucket",
            "- [Y] SQS queue (with a dead-letter queue)",
            "-[X] SQS queue (with a dead-letter queue)",
        ]:
            with self.subTest(answer=answer):
                self.assertRejected(
                    form(**{"AWS resources (optional)": answer}),
                    "must only contain the form's checkboxes",
                )

    def test_empty_aws_resources_are_allowed(self):
        for answer in ["", "_No response_", None]:
            with self.subTest(answer=answer):
                config, errors = validate(form(**{"AWS resources (optional)": answer}), "example-dev")
                self.assertEqual(errors, [])
                self.assertEqual(config["aws_resources"], [])

    def test_errors_never_repeat_the_input(self):
        config, errors = validate(form(**{"Service name": "@everyone <script>"}), "example-dev")
        self.assertIsNone(config)
        self.assertFalse(any("@everyone" in e or "<script>" in e for e in errors))


if __name__ == "__main__":
    unittest.main(verbosity=2)