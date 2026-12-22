import threading
import unittest
import urllib.error
import urllib.request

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

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base_url + path, timeout=TIMEOUT_SECONDS) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def test_healthz(self):
        self.assertEqual(self.get("/healthz"), (200, "ok\n"))

    def test_root_names_the_service(self):
        self.assertEqual(self.get("/"), (200, f"Hello from {app.SERVICE_NAME}\n"))

    def test_unknown_path_returns_404(self):
        self.assertEqual(self.get("/missing")[0], 404)


if __name__ == "__main__":
    unittest.main()
