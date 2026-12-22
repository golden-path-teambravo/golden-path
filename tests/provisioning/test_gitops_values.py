"""Tests for initial GitOps values generation."""

import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.provisioning.gitops_values import (
    generate_values,
    write_values,
)
from scripts.provisioning.service_request import SIZES


class TestGitOpsValues(unittest.TestCase):

    def setUp(self):
        self.config = {
            "service": "example-service",
            "team": "links",
            "language": "go",
            "type": "web",
            "public": True,
            "environments": ["dev", "prod"],
            "size": "small",
        }

        # Synthetic image details for local tests only.
        self.repository = (
            "123456789012.dkr.ecr.eu-west-2.amazonaws.com/"
            "linkly/example-service"
        )
        self.digest = "sha256:" + "a" * 64

    def generate(self):
        return generate_values(
            self.config,
            self.repository,
            self.digest,
        )

    def test_generates_dev_and_prod(self):
        values = self.generate()

        self.assertEqual(set(values), {"dev", "prod"})

        for environment in ("dev", "prod"):
            self.assertEqual(
                values[environment]["podLabels"],
                {
                    "service": "example-service",
                    "team": "links",
                    "environment": environment,
                },
            )

    def test_generates_dev_only(self):
        self.config["environments"] = ["dev"]

        self.assertEqual(set(self.generate()), {"dev"})

    def test_uses_requested_resource_size(self):
        self.config["size"] = "medium"

        values = self.generate()

        self.assertEqual(
            values["dev"]["resources"],
            SIZES["medium"],
        )

    def test_worker_has_no_ingress_or_http_probes(self):
        self.config["type"] = "worker"
        self.config["public"] = False

        for values in self.generate().values():
            self.assertFalse(values["ingress"]["enabled"])
            self.assertFalse(values["service"]["enabled"])
            self.assertIsNone(values["containerPort"])
            self.assertIsNone(values["livenessProbe"])
            self.assertIsNone(values["readinessProbe"])

    def test_web_service_configuration(self):
        values = self.generate()["dev"]

        self.assertEqual(values["containerPort"], 8080)
        self.assertTrue(values["service"]["enabled"])

        self.assertEqual(
            values["readinessProbe"]["httpGet"]["path"],
            "/healthz",
        )

    def test_invalid_digest_is_rejected(self):
        self.digest = "latest"

        with self.assertRaises(ValueError):
            self.generate()

    def test_wrong_image_repository_is_rejected(self):
        self.repository = self.repository.replace(
            "example-service", "other-service"
        )

        with self.assertRaises(ValueError):
            self.generate()

    def test_invalid_service_name_is_rejected(self):
        self.config["service"] = "../platform"

        with self.assertRaises(ValueError):
            self.generate()

    def test_writes_values_files(self):
        with tempfile.TemporaryDirectory() as directory:
            write_values(
                self.config,
                directory,
                self.repository,
                self.digest,
            )

            service_path = (
                Path(directory)
                / "services"
                / "links"
                / "example-service"
            )

            for environment in ("dev", "prod"):
                path = service_path / f"values-{environment}.yaml"

                self.assertTrue(path.is_file())

                values = yaml.safe_load(path.read_text())

                self.assertEqual(
                    values,
                    self.generate()[environment],
                )

    def test_repeated_generation_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            write_values(
                self.config,
                directory,
                self.repository,
                self.digest,
            )

            path = (
                Path(directory)
                / "services/links/example-service/values-dev.yaml"
            )

            original = path.read_bytes()
            original_mtime = path.stat().st_mtime_ns

            write_values(
                self.config,
                directory,
                self.repository,
                self.digest,
            )

            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(
                path.stat().st_mtime_ns,
                original_mtime,
            )

    def test_existing_values_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            write_values(
                self.config,
                directory,
                self.repository,
                self.digest,
            )

            self.config["size"] = "large"

            with self.assertRaises(ValueError):
                write_values(
                    self.config,
                    directory,
                    self.repository,
                    self.digest,
                )


if __name__ == "__main__":
    unittest.main()