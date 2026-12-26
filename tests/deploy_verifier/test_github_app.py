"""Tests for scripts/deploy-verifier/github_app.py (TEAMBRAVO-116, 117).

Run from the repository root (needs openssl):
  python3 -m unittest discover -s tests/deploy_verifier -t .

Keys are generated for the test with openssl and signatures are checked with
openssl; the GitHub API is the local fake server. No real key or token is used.
"""

import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from tests.deploy_verifier import fakes
from tests.deploy_verifier.test_run import load

github_app = load("github_app")


def openssl(*argv, stdin=None):
    return subprocess.run(["openssl", *argv], input=stdin, check=True, capture_output=True).stdout


class KeyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.pkcs8 = os.path.join(cls.tmp, "pkcs8.pem")
        openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", cls.pkcs8)
        cls.pkcs1 = os.path.join(cls.tmp, "pkcs1.pem")
        openssl("pkey", "-in", cls.pkcs8, "-traditional", "-out", cls.pkcs1)
        cls.public = os.path.join(cls.tmp, "public.pem")
        openssl("pkey", "-in", cls.pkcs8, "-pubout", "-out", cls.public)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def read(self, path):
        with open(path) as fh:
            return fh.read()

    def verify(self, message, signature):
        sig = os.path.join(self.tmp, "sig")
        with open(sig, "wb") as fh:
            fh.write(signature)
        return subprocess.run(["openssl", "dgst", "-sha256", "-verify", self.public, "-signature", sig],
                              input=message, capture_output=True).returncode == 0

    def test_both_pem_forms_load_to_the_same_key(self):
        self.assertIn("BEGIN PRIVATE KEY", self.read(self.pkcs8))
        self.assertIn("BEGIN RSA PRIVATE KEY", self.read(self.pkcs1))
        self.assertEqual(github_app.load_private_key(self.read(self.pkcs8)),
                         github_app.load_private_key(self.read(self.pkcs1)))

    def test_signature_verifies_with_openssl(self):
        key = github_app.load_private_key(self.read(self.pkcs8))
        self.assertTrue(self.verify(b"hello", github_app.rs256(key, b"hello")))
        self.assertFalse(self.verify(b"hellp", github_app.rs256(key, b"hello")))

    def test_jwt(self):
        key = github_app.load_private_key(self.read(self.pkcs1))
        token = github_app.app_jwt("123", key, now=1_800_000_000)
        header, payload, signature = token.split(".")
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
        self.assertEqual(json.loads(pad(header)), {"alg": "RS256", "typ": "JWT"})
        claims = json.loads(pad(payload))
        self.assertEqual(claims, {"iat": 1_800_000_000 - 60, "exp": 1_800_000_000 + 540, "iss": "123"})
        self.assertLessEqual(claims["exp"] - claims["iat"], 600)         # GitHub's 10-minute limit
        self.assertTrue(self.verify(f"{header}.{payload}".encode(), pad(signature)))

    def test_rejects_other_keys(self):
        short = os.path.join(self.tmp, "short.pem")
        openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:1024", "-out", short)
        ec = os.path.join(self.tmp, "ec.pem")
        openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", ec)
        for text in (self.read(short), self.read(ec), self.read(self.public), "", "not a key",
                     self.read(self.pkcs8).replace("-----END PRIVATE KEY-----", ""),
                     self.read(self.pkcs8)[:400] + "\n-----END PRIVATE KEY-----\n"):
            with self.assertRaises(ValueError):
                github_app.load_private_key(text)

    def test_pkcs8_must_be_rsa_encryption(self):
        text = self.read(self.pkcs8)
        lines = text.strip().splitlines()
        der = base64.b64decode("".join(lines[1:-1]))
        self.assertEqual(der.count(github_app.RSA_OID), 1)
        # Same length OID, 1.2.840.113549.1.1.10 (RSASSA-PSS), with an RSA key inside.
        other = der.replace(github_app.RSA_OID, bytes.fromhex("2a864886f70d01010a"))
        pem = "-----BEGIN PRIVATE KEY-----\n" + base64.encodebytes(other).decode() + "-----END PRIVATE KEY-----\n"
        with self.assertRaisesRegex(ValueError, "not RSA"):
            github_app.load_private_key(pem)

    def test_errors_never_include_key_material(self):
        text = self.read(self.pkcs8)
        broken = text.replace(text.splitlines()[3], text.splitlines()[3][:-4] + "!!!!")
        try:
            github_app.load_private_key(broken)
        except ValueError as e:
            self.assertNotIn(text.splitlines()[3][:20], str(e))


class TokenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        path = os.path.join(cls.tmp, "k.pem")
        openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", path)
        with open(path) as fh:
            cls.key = github_app.load_private_key(fh.read())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def setUp(self):
        self.github = fakes.GitHub()
        self.addCleanup(self.github.close)

    def token(self, repository=fakes.GITOPS, permissions=None, app_id=fakes.APP_ID):
        return github_app.installation_token(app_id, self.key, repository,
                                             permissions or {"checks": "write", "contents": "read"},
                                             api=self.github.url)

    def test_token_for_one_repository_with_exact_permissions(self):
        token = self.token()
        self.assertEqual(self.github.tokens[token][0], fakes.GITOPS)
        (post,) = [c for c in self.github.calls if c[0] == "POST"]
        self.assertTrue(post[3].startswith("Bearer "))

    def test_refuses_another_apps_installation(self):
        self.github.installation_app = "1"
        with self.assertRaisesRegex(github_app.GitHubError, "another App"):
            self.token()

    def test_refuses_missing_or_extra_permissions(self):
        for granted in ({"checks": "read", "contents": "read"}, {"contents": "read"},
                        {"checks": "write", "contents": "read", "issues": "write"},
                        {"checks": "write", "contents": "read", "metadata": "write"}):
            self.github.grant = lambda repo, g=granted: g
            with self.assertRaises(github_app.GitHubError) as ctx:
                self.token()
            for token in self.github.tokens:
                self.assertNotIn(token, str(ctx.exception))

    def test_metadata_read_alone_is_accepted(self):
        self.github.grant = lambda repo: {"checks": "write", "contents": "read"}
        self.token()
        self.github.grant = lambda repo: {"checks": "write", "contents": "read", "metadata": "read"}
        self.token()

    def test_refuses_a_token_for_other_repositories(self):
        handler = self.github.server.RequestHandlerClass  # this server's own class
        reply = handler.reply

        def reply_with_two(h, code, body):
            if isinstance(body, dict) and "token" in body:
                body = dict(body, repositories=[{"full_name": fakes.GITOPS}, {"full_name": fakes.PLATFORM}])
            return reply(h, code, body)
        handler.reply = reply_with_two
        with self.assertRaisesRegex(github_app.GitHubError, "expected only"):
            self.token()

    def test_not_installed(self):
        # The deploy verifier's App is installed on golden-path-gitops only.
        self.github.installs[fakes.APP_ID] = {fakes.GITOPS}
        with self.assertRaisesRegex(github_app.GitHubError, "404"):
            self.token(repository=fakes.PLATFORM, permissions={"contents": "read"})
        # An App that is not installed anywhere gets nothing.
        with self.assertRaisesRegex(github_app.GitHubError, "404"):
            self.token(app_id="1")

    def test_http_errors_carry_no_credentials(self):
        client = github_app.Client("ghs_secretvalue", api=self.github.url)
        with self.assertRaises(github_app.GitHubError) as ctx:
            client.request("GET", "/repos/x/y/commits/abc/check-runs")
        self.assertEqual(ctx.exception.status, 401)
        self.assertNotIn("ghs_secretvalue", str(ctx.exception))

    def test_pagination_is_bounded(self):
        token = self.token()
        for i in range(250):
            self.github.add_run("deploy-check/a/b/dev", "f" * 40)
        client = github_app.Client(token, api=self.github.url)
        runs = client.paginate(f"/repos/{fakes.GITOPS}/commits/{'f' * 40}/check-runs", key="check_runs")
        self.assertEqual(len(runs), 250)
        with self.assertRaisesRegex(github_app.GitHubError, "more than 200"):
            client.paginate(f"/repos/{fakes.GITOPS}/commits/{'f' * 40}/check-runs", key="check_runs", limit=2)


if __name__ == "__main__":
    unittest.main()
