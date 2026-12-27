"""Diagnostics must explain API failures without leaking credentials."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from scripts.provisioning.github_error import report


class GitHubErrorTest(unittest.TestCase):
    def output(self, body, env=None, status="403", code="0"):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "response.json"
            path.write_text(body)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                report(path, status, code, env or {})
            return out.getvalue()

    def test_reports_permission_message_and_status(self):
        out = self.output(json.dumps({"message": "Resource not accessible by integration"}))
        self.assertIn('"http_status": "403"', out)
        self.assertIn("Resource not accessible by integration", out)

    def test_reports_validation_fields(self):
        out = self.output(json.dumps({"message": "Validation Failed", "errors": [{"resource": "Repository", "field": "name", "code": "already_exists"}]}), status="422")
        self.assertIn("already_exists", out)

    def test_redacts_tokens_and_excludes_unrelated_fields(self):
        secret = "test-token-123456789"
        out = self.output(json.dumps({"message": secret, "errors": [{"message": secret}], "token": secret}), {"TOKEN": secret})
        self.assertNotIn(secret, out)
        self.assertIn("[REDACTED]", out)
        self.assertNotIn('"token":', out)

    def test_non_json_is_not_dumped(self):
        out = self.output("<html>private response</html>")
        self.assertNotIn("private response", out)
        self.assertIn("raw body omitted", out)

    def test_transport_failure_is_visible(self):
        out = self.output("", status="000", code="28")
        self.assertIn('"curl_exit_code": "28"', out)

    def test_output_is_bounded_and_cannot_inject_commands(self):
        out = self.output(json.dumps({"message": "\n::error::" + "a" * 2000, "errors": ["b" * 2000] * 20}))
        self.assertEqual(len(out.splitlines()), 1)
        self.assertLess(len(out), 6500)

    def test_missing_response_is_safe(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            report("/nonexistent/github-response.json", "000", "7", {})
        self.assertIn("raw body omitted", out.getvalue())
