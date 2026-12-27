"""Offline tests for publishing a web service's working URL (TEAMBRAVO-121)."""

import contextlib
import datetime
import io
import os
import socket
import ssl
import unittest
import urllib.error
from unittest.mock import patch

from scripts.provisioning import app_url
from scripts.provisioning import record_verification as rv
from scripts.provisioning import request_progress as progress
from scripts.provisioning import request_status as status

from tests.provisioning.test_record_verification import RUNS, FakeGitOps, check_run

DEV_HOST = "orders.mobile.dev.project-hub.click"
PROD_HOST = "orders.mobile.project-hub.click"
DEPLOYED = "2026-12-26T10:00:00Z"
SOON = datetime.datetime(2026, 12, 26, 10, 5, tzinfo=datetime.timezone.utc)
LATE = datetime.datetime(2026, 12, 26, 10, 31, tzinfo=datetime.timezone.utc)


def web_values(host):
    return {"ingress": {"enabled": True, "className": "traefik",
                        "hosts": [{"host": host, "paths": [{"path": "/", "pathType": "Prefix"}]}],
                        "tls": [{"hosts": [host], "secretName": "orders-tls"}]}}


def deployed(n=11, env="dev", conclusion="success"):
    run = check_run(n, env=env, conclusion=conclusion)
    run["completed_at"] = DEPLOYED
    return run


class CheckTest(unittest.TestCase):
    """What the outside-in check reports for each kind of problem."""

    def check(self, fetch, resolve=lambda *a, **k: [("ok",)]):
        return app_url.check(DEV_HOST, resolve=resolve, fetch=fetch)

    def test_working_url(self):
        self.assertIsNone(self.check(lambda url: 200))

    def test_checks_the_health_path_over_https(self):
        asked = []
        self.check(lambda url: asked.append(url) or 200)
        self.assertEqual(asked, [f"https://{DEV_HOST}/healthz"])

    def test_host_that_does_not_resolve(self):
        def resolve(*args, **kwargs):
            raise socket.gaierror("nodename nor servname provided")
        self.assertEqual(self.check(lambda url: self.fail("must not fetch"), resolve=resolve), "dns")

    def test_certificate_problems(self):
        def bad_certificate(url):
            raise urllib.error.URLError(ssl.SSLCertVerificationError("self-signed certificate"))

        def handshake(url):
            raise ssl.SSLError("handshake failure")

        for fetch in (bad_certificate, handshake):
            with self.subTest(fetch=fetch.__name__):
                self.assertEqual(self.check(fetch), "certificate")

    def test_routing_problems(self):
        def http_error(code):
            def fetch(url):
                raise urllib.error.HTTPError(url, code, "error", {}, None)
            return fetch

        def refused(url):
            raise urllib.error.URLError(ConnectionRefusedError())

        def timeout(url):
            raise TimeoutError()

        for fetch in (http_error(404), http_error(503), http_error(302), refused, timeout, lambda url: 301):
            with self.subTest(fetch=fetch):
                self.assertEqual(self.check(fetch), "routing")


class PublishTest(unittest.TestCase):
    """How the request issue shows the URL, a wait or a failure."""

    def setUp(self):
        self.issue = 108
        self.comments = []
        for module in (progress, status, rv):
            p = patch.object(module, "github_api", side_effect=self.fake_api)
            p.start()
            self.addCleanup(p.stop)
        self.gitops = FakeGitOps()
        self.gitops.runs[("deploy-check", "dev")] = deployed()
        self.gitops.service_values["dev"] = web_values(DEV_HOST)
        self.requests = {"orders": ("mobile", ["dev", "prod"], self.issue)}
        self.checked = []
        self.result = None

    def fake_api(self, endpoint, method="GET", payload=None):
        if method == "GET" and "page=" not in endpoint:
            return {"user": {"login": "priya-dev", "type": "User"}}  # the request issue's author
        if method == "GET":
            page = int(endpoint.rsplit("page=", 1)[1])
            return self.comments[(page - 1) * 100:page * 100]
        if method == "POST":
            comment = {"id": len(self.comments) + 1, "user": {"login": progress.BOT_LOGIN}, "body": payload["body"]}
            self.comments.append(comment)
            return comment
        cid = int(endpoint.rsplit("/", 1)[1])
        for c in self.comments:
            if c["id"] == cid:
                c["body"] = payload["body"]
                return c
        raise AssertionError("unexpected API call")

    def check_url(self, host):
        self.checked.append(host)
        return self.result

    def record(self, now=SOON):
        with contextlib.redirect_stdout(io.StringIO()):
            return rv.record(self.gitops, self.requests, "777", check_url=self.check_url, now=now)

    def steps(self):
        return {s: e["reference"] for s, e in progress.read_progress(self.issue)["steps"].items()
                if e["status"] == "succeeded"}

    def status_body(self):
        (comment,) = [c for c in self.comments if c["body"].startswith(status.MARKER)]
        return comment["body"]

    def test_working_url_is_published_once(self):
        self.record()
        self.assertEqual(self.checked, [DEV_HOST])
        self.assertEqual(self.steps()["dev_url_ready"], f"https://{DEV_HOST}/")
        body = self.status_body()
        self.assertIn(f"| App URL (dev) | Recorded | [https://{DEV_HOST}/](https://{DEV_HOST}/) |", body)
        self.assertNotIn("App URL (prod)", body)
        self.record()
        self.assertEqual(self.checked, [DEV_HOST])  # never checked again once recorded
        # TEAMBRAVO-123: the requester is told once that the service is live.
        notices = [c["body"] for c in self.comments if c["body"].startswith(status.NOTICE_MARKER)]
        self.assertEqual(len(notices), 1)
        self.assertIn(f"@priya-dev your service is live in dev: https://{DEV_HOST}/", notices[0])

    def test_verification_keeps_the_shared_grafana_link(self):
        # Imad, #153: verification rebuilt the status with a localhost Grafana link.
        progress.record_success(self.issue, "repository_created", "https://github.com/golden-path-teambravo/orders")
        progress.record_success(self.issue, "team_recorded", "team:mobile")
        with patch.dict(os.environ, {"GRAFANA_DASHBOARD_URL": "https://grafana.example.net"}):
            self.record()
        body = self.status_body()
        self.assertIn("(https://grafana.example.net/d/linkly-service-overview?var-team=mobile&var-environment=dev", body)
        self.assertNotIn("localhost:3000", body)

    def test_next_action_gives_the_live_urls(self):
        self.gitops.releases["prod"] = "d" * 40
        self.gitops.runs[("deploy-check", "prod")] = deployed(12, env="prod")
        self.gitops.service_values["prod"] = web_values(PROD_HOST)
        self.record()
        done = status.verified_steps(progress.read_progress(self.issue))
        # Earlier setup steps as a completed request would have them.
        done.update({step: "x" for step in ("request_validated", "repository_created", "source_published",
                                            "team_recorded", "image_published", "gitops_pr_created")})
        self.assertEqual(status.next_action(done),
                         f"Your service is live in dev at https://{DEV_HOST}/ and in prod at https://{PROD_HOST}/.")

    def test_waiting_is_shown_with_its_cause(self):
        for problem, words in (("dns", "DNS record"), ("certificate", "HTTPS certificate"),
                               ("routing", "health check")):
            with self.subTest(problem=problem):
                self.comments.clear()
                self.result = problem
                self.record()
                body = self.status_body()
                self.assertIn("**Status:** In progress", body)
                self.assertIn(words, body)
                self.assertNotIn("dev_url_ready", self.steps())

    def test_still_not_working_after_the_wait_is_a_failure(self):
        self.result = "certificate"
        self.record(now=LATE)
        body = self.status_body()
        self.assertIn("**Status:** Action required", body)
        self.assertIn("The service's HTTPS certificate is not valid.", body)
        self.assertIn("ClusterIssuer", body)

    def test_url_is_checked_only_after_a_passing_deploy_check(self):
        self.gitops.runs[("deploy-check", "dev")] = deployed(conclusion="failure")
        self.record()
        self.assertEqual(self.checked, [])
        del self.gitops.runs[("deploy-check", "dev")]
        self.record()
        self.assertEqual(self.checked, [])

    def test_workers_and_unowned_hosts_are_skipped(self):
        for values in ({"ingress": {"enabled": False}}, {},
                       web_values("orders.links.dev.project-hub.click"),
                       web_values("evil.example.com"),
                       {"ingress": {"enabled": True, "hosts": [{"host": DEV_HOST}, {"host": "x.mobile.dev.project-hub.click"}]}}):
            with self.subTest(values=values):
                self.gitops.service_values["dev"] = values
                self.record()
                self.assertEqual(self.checked, [])
                self.assertNotIn("dev_url_ready", self.steps())

    def test_unreadable_values_skip_the_check_without_failing_the_run(self):
        def broken(*args):
            raise RuntimeError("GitHub /contents returned 404")
        self.gitops.values = broken
        self.record()
        self.assertEqual(self.checked, [])
        self.assertEqual(self.steps(), {"deployment_verified": RUNS + "11"})


class ReferenceTest(unittest.TestCase):
    def test_only_the_services_own_https_host_can_be_recorded(self):
        progress.validate_reference("dev_url_ready", f"https://{DEV_HOST}/")
        progress.validate_reference("prod_url_ready", f"https://{PROD_HOST}/")
        for step, reference in (
            ("dev_url_ready", f"https://{PROD_HOST}/"),
            ("prod_url_ready", f"https://{DEV_HOST}/"),
            ("dev_url_ready", f"http://{DEV_HOST}/"),
            ("dev_url_ready", "https://orders.platform.dev.project-hub.click/"),
            ("dev_url_ready", f"https://{DEV_HOST}/admin"),
            ("dev_url_ready", f"https://{DEV_HOST}.evil.example/"),
            ("dev_url_ready", f"https://user@{DEV_HOST}/"),
        ):
            with self.subTest(step=step, reference=reference):
                with self.assertRaises(ValueError):
                    progress.validate_reference(step, reference)


if __name__ == "__main__":
    unittest.main()
