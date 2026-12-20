import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


UPDATER = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "update-gitops-image.py"
)

OLD_DIGEST = "sha256:" + "a" * 64
NEW_DIGEST = "sha256:" + "b" * 64

REPOSITORY = (
    "264724983119.dkr.ecr.eu-west-2.amazonaws.com/linkly/test-service"
)


class TestGitOpsImageUpdater(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.root = Path(self.temp_dir.name)
        self.service = self.root / "services/links/test-service"
        self.service.mkdir(parents=True)

        self.dev = self.service / "values-dev.yaml"
        self.prod = self.service / "values-prod.yaml"

        self.original = (
            "# Service configuration\n"
            "image:\n"
            f"  repository: {REPOSITORY}\n"
            f'  digest: "{OLD_DIGEST}" # image reference\n'
            "\n"
            "replicaCount: 2\n"
            "podLabels:\n"
            "  team: links\n"
            "  environment: dev\n"
        )

        self.dev.write_text(self.original)
        self.prod.write_text(self.original)

        self.other = (
            self.root / "services/links/other-service/values-dev.yaml"
        )
        self.other.parent.mkdir(parents=True)
        self.other.write_text(self.original)

    def run_updater(
        self, team="links", service="test-service", digest=NEW_DIGEST
    ):
        return subprocess.run(
            [
                sys.executable,
                str(UPDATER),
                "--gitops-dir", str(self.root),
                "--team", team,
                "--service", service,
                "--digest", digest,
                "--repository", REPOSITORY,
            ],
            capture_output=True,
            text=True,
        )

    def test_successful_update_preserves_configuration(self):
        result = self.run_updater()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.dev.read_text(),
            self.original.replace(OLD_DIGEST, NEW_DIGEST),
        )

        # Production and other services must remain unchanged.
        self.assertEqual(self.prod.read_text(), self.original)
        self.assertEqual(self.other.read_text(), self.original)

    def test_idempotent_update(self):
        result = self.run_updater(digest=OLD_DIGEST)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.dev.read_text(), self.original)

    def test_invalid_inputs(self):
        cases = [
            {"team": "../links"},
            {"service": "invalid/service"},
            {"digest": "latest"},
        ]

        for case in cases:
            with self.subTest(case=case):
                result = self.run_updater(**case)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.dev.read_text(), self.original)

    def test_missing_values_file(self):
        self.dev.unlink()

        result = self.run_updater()

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.dev.exists())

    def test_incorrect_repository(self):
        incorrect = self.original.replace(
            "/linkly/test-service",
            "/linkly/another-service",
        )
        self.dev.write_text(incorrect)

        result = self.run_updater()

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.dev.read_text(), incorrect)

    def test_duplicate_digest_fields(self):
        duplicate = self.original.replace(
            "replicaCount: 2",
            f'  digest: "{OLD_DIGEST}"\nreplicaCount: 2',
        )
        self.dev.write_text(duplicate)

        result = self.run_updater()

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.dev.read_text(), duplicate)


if __name__ == "__main__":
    unittest.main()
