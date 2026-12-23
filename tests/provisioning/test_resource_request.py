"""Offline tests for the Terraform resource manifest generator."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.provisioning import request_progress as progress
from scripts.provisioning import resource_request as rr

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "terraform" / "resources" / "tests" / "fixtures"


def repo(service="orders", repository_id=1):
    return f"golden-path-teambravo@363236741/{service}@{repository_id}"


def config(service="orders", team="links", language="go", service_type="web",
           environments=("dev",), resources=("queue",)):
    return {
        "service": service,
        "team": team,
        "language": language,
        "type": service_type,
        "public": False,
        "environments": list(environments),
        "namespaces": [f"{team}-{env}" for env in environments],
        "size": "small",
        "resources": {},
        "aws_resources": list(resources),
        "requested_by": "someone",
    }


class TestBuildManifest(unittest.TestCase):

    def test_queue_only_dev(self):
        service, manifest = rr.build_manifest(config(), 101)
        self.assertEqual(service, "orders")
        self.assertEqual(manifest, {
            "team": "links", "environments": ["dev"],
            "queue": True, "bucket": False, "request_issue": 101,
        })

    def test_bucket_only_dev_and_prod(self):
        _, manifest = rr.build_manifest(
            config("reports", "analytics", environments=("dev", "prod"),
                   resources=("bucket",)), 102)
        self.assertEqual(manifest["environments"], ["dev", "prod"])
        self.assertEqual((manifest["queue"], manifest["bucket"]), (False, True))

    def test_combined(self):
        _, manifest = rr.build_manifest(
            config("billing-service", "accounts", environments=("dev", "prod"),
                   resources=("queue", "bucket")), 103)
        self.assertEqual((manifest["queue"], manifest["bucket"]), (True, True))

    def test_manifest_fields_are_exactly_the_terraform_schema(self):
        _, manifest = rr.build_manifest(config(), 101, repo())
        self.assertEqual(sorted(manifest),
                         ["bucket", "environments", "github_repository", "queue",
                          "request_issue", "team"])
        self.assertEqual(manifest["github_repository"], repo())

    def test_only_the_services_own_repository_may_publish(self):
        for repository in (
            repo("payments"),
            "someone-else@111111111/orders@1",
            "golden-path-teambravo@363236741/orders@0",
            "golden-path-teambravo@363236741/orders",
            "golden-path-teambravo/orders@1",
            repo() + "\n",
            "",
            7,
        ):
            with self.subTest(repository=repository):
                with self.assertRaisesRegex(ValueError, "repository"):
                    rr.build_manifest(config(), 101, repository)

    def test_requester_is_not_copied_into_the_manifest(self):
        _, manifest = rr.build_manifest(config(), 101)
        self.assertNotIn("someone", json.dumps(manifest))

    def test_no_resources_still_produces_a_manifest(self):
        # Every service gets its ECR repository and publishing role.
        _, manifest = rr.build_manifest(config(resources=()), 101, repo())
        self.assertEqual((manifest["queue"], manifest["bucket"]), (False, False))

    def test_bucket_name_lengths(self):
        name38 = "bucket-name-limit-is-thirty-eight-char"
        self.assertEqual(len(name38), 38)
        rr.build_manifest(config(name38, resources=("bucket",)), 1)
        for name in (name38 + "s", name38 + "xx"):
            with self.subTest(length=len(name)):
                with self.assertRaisesRegex(ValueError, "at most 38"):
                    rr.build_manifest(config(name, resources=("bucket",)), 1)

    def test_queue_only_allows_forty_characters(self):
        name40 = "queue-only-names-can-use-forty-character"
        self.assertEqual(len(name40), 40)
        rr.build_manifest(config(name40), 1)
        with self.assertRaisesRegex(ValueError, "Invalid service name"):
            rr.build_manifest(config(name40 + "s"), 1)

    def test_names_are_never_truncated(self):
        name = "bucket-name-limit-is-thirty-eight-chars"
        with self.assertRaises(ValueError):
            rr.build_manifest(config(name, resources=("queue", "bucket")), 1)

    def test_reserved_and_invalid_names(self):
        for name in ("access-test", "hello-worker", "golden-path", "golden-path-gitops",
                     "argocd", "default", "platform", "linkly", "linkly-orders",
                     "kube-orders", "aws-orders", "Orders", "ab", "orders-",
                     "order--s", "1orders", None, 7):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "Invalid service name"):
                    rr.build_manifest(config(name), 1)

    def test_reserved_service_accounts(self):
        with self.assertRaisesRegex(ValueError, "already in use"):
            rr.build_manifest(config("hello-worker-service"), 1)
        with self.assertRaisesRegex(ValueError, "already in use"):
            rr.build_manifest(config("access-test-service", environments=("dev", "prod")), 1)
        # The same name in another squad's namespace does not collide.
        rr.build_manifest(config("hello-worker-service", team="accounts"), 1)

    def test_invalid_fields(self):
        cases = {
            "team": config(team="platform"),
            "environments": config(environments=("prod",)),
            "duplicate environments": config(environments=("dev", "dev")),
            "unknown resource": config(resources=("queue", "table")),
            "duplicate resource": config(resources=("queue", "queue")),
        }
        for label, value in cases.items():
            with self.subTest(label):
                with self.assertRaises(ValueError):
                    rr.build_manifest(value, 1)
        with self.assertRaises(ValueError):
            rr.build_manifest("not a dict", 1)
        bad = config()
        bad["aws_resources"] = "queue"
        with self.assertRaises(ValueError):
            rr.build_manifest(bad, 1)

    def test_invalid_issue(self):
        for issue in (0, -1, True, "101", 1.0, None):
            with self.subTest(issue=issue):
                with self.assertRaisesRegex(ValueError, "issue"):
                    rr.build_manifest(config(), issue)

    def test_current_worker_template_needs_a_queue(self):
        for resources in ((), ("bucket",)):
            with self.subTest(resources=resources):
                with self.assertRaisesRegex(ValueError, "needs an SQS queue"):
                    rr.build_manifest(config(service_type="worker", resources=resources), 1)
        rr.build_manifest(config(service_type="worker", resources=("queue", "bucket")), 1)

    def test_other_worker_types_are_not_assumed_to_need_sqs(self):
        _, manifest = rr.build_manifest(
            config(language="python", service_type="worker", resources=()), 1)
        self.assertFalse(manifest["queue"])

    def test_web_services_may_request_nothing(self):
        _, manifest = rr.build_manifest(config(resources=()), 1)
        self.assertEqual((manifest["queue"], manifest["bucket"]), (False, False))


class TestServiceAccountName(unittest.TestCase):

    def test_matches_the_shared_chart_fullname_rule(self):
        cases = {
            "orders": "orders-service",
            "hello-worker": "hello-worker-service",
            "billing-service": "billing-service",
            "service-desk": "service-desk",
            "myservicex": "myservicex",
            "servic": "servic-service",
        }
        for service, expected in cases.items():
            with self.subTest(service=service):
                self.assertEqual(rr.service_account_name(service), expected)


    def test_matches_the_shared_expectations_file(self):
        # The Terraform tests and the Helm rendering test use the same file.
        expected = json.loads((FIXTURES / "service-account-names.json").read_text())
        for service, account in expected.items():
            with self.subTest(service=service):
                self.assertEqual(rr.service_account_name(service), account)


class TestWriteManifest(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def test_writes_canonical_json(self):
        path = rr.write_manifest(self.directory, config(), 101, repo())
        self.assertEqual(path.name, "orders.json")
        self.assertEqual(path.read_bytes(), (
            b'{\n  "github_repository": "golden-path-teambravo@363236741/orders@1",\n'
            b'  "team": "links",\n  "environments": [\n    "dev"\n  ],\n'
            b'  "queue": true,\n  "bucket": false,\n  "request_issue": 101\n}\n'
        ))

    def test_no_resources_writes_an_image_only_manifest(self):
        path = rr.write_manifest(self.directory, config(resources=()), 101, repo())
        self.assertEqual(json.loads(path.read_text())["github_repository"], repo())

    def test_a_repository_is_required_to_write(self):
        with self.assertRaisesRegex(ValueError, "repository"):
            rr.write_manifest(self.directory, config(), 101, None)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_identical_manifest_is_reused(self):
        first = rr.write_manifest(self.directory, config(), 101, repo())
        content = first.read_bytes()
        self.assertEqual(rr.write_manifest(self.directory, config(), 101, repo()), first)
        self.assertEqual(first.read_bytes(), content)

    def test_manifest_from_another_request_is_never_overwritten(self):
        path = rr.write_manifest(self.directory, config(), 101, repo())
        content = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "different request"):
            rr.write_manifest(self.directory, config(), 202, repo())
        with self.assertRaisesRegex(ValueError, "different request"):
            rr.write_manifest(self.directory, config(resources=("queue", "bucket")), 101, repo())
        self.assertEqual(path.read_bytes(), content)

    def test_symlinks_are_refused(self):
        target = self.directory / "elsewhere.json"
        target.write_text("{}")
        link = self.directory / "orders.json"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symbolic links are not available")
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            rr.write_manifest(self.directory, config(), 101, repo())
        self.assertEqual(target.read_text(), "{}")

    def test_symlinked_directory_is_refused(self):
        link = self.directory / "services"
        try:
            link.symlink_to(self.directory, target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links are not available")
        with self.assertRaisesRegex(ValueError, "directory"):
            rr.write_manifest(link, config(), 101, repo())

    def test_missing_directory_is_refused(self):
        with self.assertRaisesRegex(ValueError, "directory"):
            rr.write_manifest(self.directory / "missing", config(), 101, repo())

    def test_service_account_collision_in_one_team_is_refused(self):
        rr.write_manifest(self.directory, config("payments"), 101, repo("payments"))
        with self.assertRaisesRegex(ValueError, "payments-service is already used"):
            rr.write_manifest(self.directory, config("payments-service"), 102, repo("payments-service"))
        self.assertFalse((self.directory / "payments-service.json").exists())

    def test_same_service_account_in_another_team_is_allowed(self):
        rr.write_manifest(self.directory, config("payments"), 101, repo("payments"))
        rr.write_manifest(self.directory, config("payments-service", team="accounts"), 102,
                          repo("payments-service"))


class TestTerraformFixtures(unittest.TestCase):
    """The generator and the Terraform tests use the same manifests."""

    def test_example_fixtures_are_generator_output(self):
        requests = {
            "orders": (config("orders"), 101),
            "reports": (config("reports", "analytics", environments=("dev", "prod"),
                               resources=("bucket",)), 102),
            "billing-service": (config("billing-service", "accounts",
                                       environments=("dev", "prod"),
                                       resources=("queue", "bucket")), 103),
        }
        for service, (request, issue) in requests.items():
            with self.subTest(service=service):
                generated_service, manifest = rr.build_manifest(request, issue, repo(service))
                self.assertEqual(generated_service, service)
                fixture = FIXTURES / "examples" / f"{service}.json"
                self.assertEqual(fixture.read_text(encoding="utf-8"), rr.render(manifest))

    def test_repository_manifest_directory_holds_only_valid_files(self):
        directory = ROOT / "terraform" / "resources" / "services"
        for path in directory.iterdir():
            with self.subTest(path=path.name):
                self.assertTrue(path.name == "README.md" or path.suffix == ".json")


class TestCommandLine(unittest.TestCase):

    def run_cli(self, request, directory, issue="101", repository=repo()):
        config_file = Path(directory) / "config.json"
        config_file.write_text(json.dumps(request))
        output = Path(directory) / "out"
        output.mkdir(exist_ok=True)
        result = subprocess.run(
            [sys.executable, "-m", "scripts.provisioning.resource_request",
             "--config", str(config_file), "--issue", issue,
             "--repository", repository, "--directory", str(output)],
            cwd=ROOT, capture_output=True, text=True, check=False,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        return result, output

    def test_cli_writes_and_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            result, output = self.run_cli(config(), directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("orders.json", result.stdout)
            self.assertTrue((output / "orders.json").is_file())

    def test_cli_without_resources_writes_an_image_only_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            result, output = self.run_cli(config(resources=()), directory)
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads((output / "orders.json").read_text())
            self.assertEqual((manifest["queue"], manifest["bucket"]), (False, False))

    def test_cli_rejects_another_services_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            result, output = self.run_cli(config(), directory, repository=repo("payments"))
            self.assertEqual(result.returncode, 1)
            self.assertIn("repository", result.stderr)
            self.assertEqual(list(output.iterdir()), [])

    def test_cli_rejects_invalid_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            result, output = self.run_cli(config(team="platform"), directory)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Error:", result.stderr)
            self.assertEqual(list(output.iterdir()), [])


class TestProgressStep(unittest.TestCase):

    def test_resource_pr_reference_is_accepted(self):
        progress.validate_reference(
            "resource_request_created",
            "https://github.com/golden-path-teambravo/golden-path/pull/12",
        )

    def test_other_references_are_rejected(self):
        for reference in (
            "https://github.com/golden-path-teambravo/golden-path/issues/12",
            "https://github.com/golden-path-teambravo/golden-path-gitops/pull/12",
            "https://github.com/someone/golden-path/pull/12",
            "https://github.com/golden-path-teambravo/golden-path/pull/0",
        ):
            with self.subTest(reference=reference):
                with self.assertRaises(ValueError):
                    progress.validate_reference("resource_request_created", reference)


if __name__ == "__main__":
    unittest.main()
