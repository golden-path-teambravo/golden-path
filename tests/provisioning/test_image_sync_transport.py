"""Exercise workflow shell steps with file-backed evidence larger than 128 KiB."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/sync-service-images.yml"


def workflow_text():
    return WORKFLOW.read_text(encoding="utf-8")


def step_script(name):
    """Extract a named step's literal shell body without evaluating expressions."""
    lines = workflow_text().splitlines()
    start = next(
        i for i, line in enumerate(lines)
        if line.strip() == f"- name: {name}"
    )
    step_indent = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line.strip() and len(line) - len(line.lstrip()) <= step_indent:
            end = i
            break
    run = next(
        i for i in range(start + 1, end)
        if lines[i].strip() == "run: |"
    )
    body_indent = len(lines[run]) - len(lines[run].lstrip()) + 2
    return "\n".join(line[body_indent:] for line in lines[run + 1:end])


class TestEvidenceTransport(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runner = self.root / "runner"
        self.runner.mkdir()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.output = self.root / "output"
        self.fixture = self.root / "evidence.json"
        self.images = self.root / "images.json"
        self.arguments = self.root / "arguments"
        self.python = self.tools / "python3"
        self.python.write_text(
            '#!/bin/sh\nset -eu\ncat "$TEST_EVIDENCE_FILE"\n',
            encoding="utf-8",
        )
        self.python.chmod(0o755)
        self.env = {
            "PATH": f"{self.tools}{os.pathsep}{os.defpath}",
            "RUNNER_TEMP": str(self.runner),
            "GITHUB_OUTPUT": str(self.output),
            "SERVICE_REPOSITORIES": "demo-api",
            "SOURCE_REPOSITORY": "golden-path-teambravo/demo-api",
            "SOURCE_RUN_ID": "400",
            "SOURCE_RUN_ATTEMPT": "2",
            "TEST_EVIDENCE_FILE": str(self.fixture),
            "TEST_IMAGES_FILE": str(self.images),
            "TEST_ARGUMENTS_FILE": str(self.arguments),
        }

    def run_step(self, name):
        self.output.write_text("", encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", step_script(name)],
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.output.read_text(encoding="utf-8")

    def large_evidence(self):
        return [{"service": "demo-api", "padding": "x" * 300_000}]

    def test_large_evidence_is_written_to_file_with_only_a_small_flag(self):
        value = self.large_evidence()
        self.fixture.write_text(json.dumps(value), encoding="utf-8")
        output = self.run_step("Collect Publishing Evidence")
        saved = self.runner / "publish-evidence.json"
        self.assertGreater(saved.stat().st_size, 131_072)
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), value)
        self.assertEqual(output, "has_evidence=true\n")

    def test_empty_evidence_sets_false(self):
        self.fixture.write_text("[]", encoding="utf-8")
        self.assertEqual(
            self.run_step("Collect Publishing Evidence"),
            "has_evidence=false\n",
        )

    def test_empty_registry_does_not_invoke_collector(self):
        self.env["SERVICE_REPOSITORIES"] = ""
        self.python.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        self.assertEqual(
            self.run_step("Collect Publishing Evidence"),
            "has_evidence=false\n",
        )
        saved = self.runner / "publish-evidence.json"
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), [])

    def test_verification_step_reads_the_downloaded_file(self):
        value = self.large_evidence()
        self.fixture.write_text(json.dumps(value), encoding="utf-8")
        self.run_step("Collect Publishing Evidence")
        downloaded = self.runner / "publish-evidence"
        downloaded.mkdir()
        evidence_file = downloaded / "publish-evidence.json"
        shutil.copyfile(self.runner / "publish-evidence.json", evidence_file)
        self.images.write_text("[]", encoding="utf-8")
        self.python.write_text(
            '#!/bin/sh\nset -eu\n'
            'test "$#" -eq 4\n'
            'test "$1" = "-B"\n'
            'test "$2" = "-m"\n'
            'test "$3" = "scripts.provisioning.verify_image_candidates"\n'
            'test -s "$4"\n'
            'printf "%s\\n" "$4" > "$TEST_ARGUMENTS_FILE"\n'
            'cat "$TEST_IMAGES_FILE"\n',
            encoding="utf-8",
        )
        self.assertNotIn("PUBLISH_EVIDENCE", self.env)
        self.assertEqual(
            self.run_step("Verify Exact Published Images"),
            "images=[]\n",
        )
        self.assertEqual(
            self.arguments.read_text(encoding="utf-8").strip(),
            str(evidence_file),
        )


if __name__ == "__main__":
    unittest.main()
