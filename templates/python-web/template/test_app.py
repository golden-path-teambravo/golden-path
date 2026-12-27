import io
import json
import socket
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import app

TIMEOUT_SECONDS = 5


class GetPortTest(unittest.TestCase):
    def test_default_port_when_unset(self):
        self.assertEqual(app.get_port({}), app.DEFAULT_PORT)

    def test_default_port_when_empty(self):
        self.assertEqual(app.get_port({"PORT": ""}), app.DEFAULT_PORT)

    def test_port_override(self):
        self.assertEqual(app.get_port({"PORT": "1024"}), 1024)
        self.assertEqual(app.get_port({"PORT": "65535"}), 65535)

    def test_invalid_port_fails_clearly(self):
        for value in ["abc", "80", "1023", "65536", "-1", " 8080", "8080.0"]:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "PORT must be"):
                    app.get_port({"PORT": value})


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Port 0 lets the OS pick a free port, so the tests never clash with
        # the service's configured port.
        cls.server = app.make_server(0, host="127.0.0.1")
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(TIMEOUT_SECONDS)

    def get(self, path, headers=None):
        request = urllib.request.Request(self.base_url + path, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def logged(self, path, headers=None):
        """Make a request and return the JSON log lines it wrote."""
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.get(path, headers)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_healthz(self):
        self.assertEqual(self.get("/healthz"), (200, "ok\n"))

    def test_root_names_the_service(self):
        self.assertEqual(self.get("/"), (200, f"Hello from {app.SERVICE_NAME}\n"))

    def test_unknown_path_returns_404(self):
        self.assertEqual(self.get("/missing")[0], 404)


class LoggingTest(ServerTest):
    """Logs are JSON with the fields on-call engineers search by, and no secrets."""

    def test_request_is_logged_as_json_with_owner_fields(self):
        [line] = self.logged("/")
        self.assertEqual(line["msg"], "request")
        self.assertEqual(line["level"], "INFO")
        self.assertEqual(line["service"], app.SERVICE_NAME)
        self.assertEqual(line["environment"], app.ENVIRONMENT)
        self.assertEqual((line["method"], line["path"], line["status"]), ("GET", "/", 200))
        self.assertRegex(line["request_id"], r"^[0-9a-f]{32}$")
        self.assertIn("time", line)
        self.assertIn("duration_ms", line)

    def test_query_string_is_never_logged(self):
        [line] = self.logged("/?token=secret-value")
        self.assertEqual(line["path"], "/")
        self.assertNotIn("secret-value", json.dumps(line))

    def test_caller_request_id_is_kept(self):
        [line] = self.logged("/", {"X-Request-Id": "abc-123"})
        self.assertEqual(line["request_id"], "abc-123")

    def test_unsafe_request_id_is_replaced(self):
        [line] = self.logged("/", {"X-Request-Id": "x" * 65})
        self.assertRegex(line["request_id"], r"^[0-9a-f]{32}$")

    def test_request_id_is_returned_to_the_caller(self):
        request = urllib.request.Request(self.base_url + "/", headers={"X-Request-Id": "abc-123"})
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                self.assertEqual(response.headers["X-Request-Id"], "abc-123")

    def test_successful_health_checks_are_not_logged(self):
        self.assertEqual(self.logged("/healthz"), [])

    def test_not_found_is_logged(self):
        [line] = self.logged("/missing")
        self.assertEqual(line["status"], 404)


class ErrorResponseLoggingTest(ServerTest):
    """Imad's #137 review: responses http.server sends itself are logged too."""

    def send(self, method):
        request = urllib.request.Request(self.base_url + "/?token=secret-value", method=method)
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                    status, headers = response.status, response.headers
            except urllib.error.HTTPError as error:
                with error:
                    status, headers = error.code, error.headers
        return status, headers, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_unsupported_methods_are_logged_with_a_request_id(self):
        for method in ("POST", "HEAD", "DELETE"):
            with self.subTest(method=method):
                status, headers, lines = self.send(method)
                self.assertEqual(status, 501)
                [line] = lines
                self.assertEqual((line["method"], line["path"], line["status"]), (method, "/", 501))
                self.assertEqual(line["level"], "ERROR")
                self.assertRegex(line["request_id"], r"^[0-9a-f]{32}$")
                self.assertEqual(headers["X-Request-Id"], line["request_id"])
                self.assertNotIn("secret-value", json.dumps(line))

    def test_malformed_request_is_logged(self):
        host, port = self.server.server_address[:2]
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            with socket.create_connection((host, port), timeout=TIMEOUT_SECONDS) as conn:
                conn.sendall(b"GET / extra HTTP/1.0\r\n\r\n")
                reply = conn.recv(4096).decode("latin-1")
        self.assertTrue(reply.startswith("HTTP/1.0 400"), reply)
        [line] = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual((line["status"], line["path"], line["method"]), (400, "", None))
        self.assertRegex(line["request_id"], r"^[0-9a-f]{32}$")
        self.assertIn(f"X-Request-Id: {line['request_id']}", reply)


class LogFunctionTest(unittest.TestCase):
    def test_environment_comes_from_the_platform(self):
        out = io.StringIO()
        with mock.patch.object(app, "ENVIRONMENT", "dev"):
            app.log("INFO", "listening", stream=out, port=8080)
        line = json.loads(out.getvalue())
        self.assertEqual(line["environment"], "dev")
        self.assertEqual(line["port"], 8080)

    def test_each_record_is_one_line(self):
        out = io.StringIO()
        app.log("ERROR", "failed", stream=out, error="line one\nline two")
        self.assertEqual(len(out.getvalue().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
