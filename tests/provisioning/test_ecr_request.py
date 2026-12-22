import json
import tempfile
import unittest
from pathlib import Path

from scripts.provisioning.ecr_request import write_request

REPOSITORY = "golden-path-teambravo@363236741/example-service@1000"


class TestECRRequest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def test_generates_expected_request(self):
        path = write_request(self.directory, "example-service", "links", 70, REPOSITORY)
        self.assertEqual(path.name, "example-service.json")
        self.assertEqual(json.loads(path.read_text()), {
            "team": "links",
            "cost_centre": "links",
            "force_delete": False,
            "request_issue": 70,
            "github_repository": REPOSITORY,
        })

    def test_reuses_existing_request_without_overwriting(self):
        path = write_request(self.directory, "example-service", "links", 70, REPOSITORY)
        timestamp = path.stat().st_mtime_ns
        self.assertEqual(write_request(self.directory, "example-service", "links", 70, REPOSITORY), path)
        self.assertEqual(path.stat().st_mtime_ns, timestamp)
        self.assertEqual(len(list(self.directory.iterdir())), 1)

    def test_other_request_cannot_overwrite(self):
        path = write_request(self.directory, "example-service", "links", 70, REPOSITORY)
        original = path.read_bytes()
        for team, issue in (("links", 71), ("growth", 70)):
            with self.subTest(team=team, issue=issue), self.assertRaises(ValueError):
                write_request(self.directory, "example-service", team, issue, REPOSITORY)
        self.assertEqual(path.read_bytes(), original)

    def test_invalid_inputs_rejected(self):
        for service, team, issue, repository in (
            ("../example", "links", 70, REPOSITORY),
            ("golden-path", "links", 70, REPOSITORY),
            ("kube-example", "links", 70, REPOSITORY),
            ("example-service", "platform", 70, REPOSITORY),
            ("example-service", "links", 0, REPOSITORY),
            ("example-service", "links", True, REPOSITORY),
            # The repository must be the service's own, in the immutable format.
            ("example-service", "links", 70, "golden-path-teambravo@363236741/golden-path@1477074510"),
            ("example-service", "links", 70, "golden-path-teambravo@363236741/other-service@1000"),
            ("example-service", "links", 70, "another-org@1/example-service@1000"),
            ("example-service", "links", 70, "golden-path-teambravo/example-service"),
            ("example-service", "links", 70, None),
        ):
            with self.subTest(service=service, repository=repository), self.assertRaises(ValueError):
                write_request(self.directory, service, team, issue, repository)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_rejects_symlink(self):
        original = self.directory / "other.json"
        original.write_text("{}\n")
        (self.directory / "example-service.json").symlink_to(original)
        with self.assertRaises(ValueError):
            write_request(self.directory, "example-service", "links", 70, REPOSITORY)
        self.assertEqual(original.read_text(), "{}\n")

    def test_legacy_service_cannot_be_claimed(self):
        path = self.directory / "test-service.json"
        path.write_text('{"team": "platform", "request_issue": null}\n')
        original = path.read_bytes()
        with self.assertRaises(ValueError):
            write_request(
                self.directory, "test-service", "links", 70,
                "golden-path-teambravo@363236741/test-service@1000",
            )
        self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
