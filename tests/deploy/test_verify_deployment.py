"""Tests for scripts/verify_deployment.py (TEAMBRAVO-116).

Run from the repository root (Linux or macOS; needs git and PyYAML):
  python3 -m unittest tests.deploy.test_verify_deployment

kubectl is a fake that answers from a scenario file and records every call;
the GitOps values come from a real temporary git repository, and the Traefik
NLB is a local HTTP server. Nothing reaches a cluster or the network.
"""

import contextlib
import http.server
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPT = os.path.join(REPO, "scripts", "verify_deployment.py")
NEW = "sha256:" + "a" * 64
OLD = "sha256:" + "b" * 64
NEWER = "sha256:" + "c" * 64
REPOSITORY = "264724983119.dkr.ecr.eu-west-2.amazonaws.com/hello-web"

FAKE_KUBECTL = r'''#!/usr/bin/env python3
import hashlib, json, os, sys, time
argv = sys.argv[1:]
if argv[:1] == ["--context"]:
    argv = argv[2:]
key = " ".join(argv)
with open(os.environ["FAKE_CALLS"], "a") as fh:
    fh.write(key + "\n")
scenario = json.load(open(os.environ["FAKE_SCENARIO"]))
answer = scenario.get(key)
if isinstance(answer, list):  # successive answers; the last one repeats
    counter = os.environ["FAKE_CALLS"] + "." + hashlib.sha256(key.encode()).hexdigest()[:16]
    n = int(open(counter).read()) if os.path.exists(counter) else 0
    open(counter, "w").write(str(n + 1))
    answer = answer[min(n, len(answer) - 1)]
time.sleep(float(os.environ.get("FAKE_KUBECTL_DELAY", "0")))
if isinstance(answer, dict) and "_sleep" in answer:  # a slow call: {"_sleep": seconds, "answer": ...}
    time.sleep(answer["_sleep"])
    answer = answer.get("answer")
if answer is None:
    print(f"Error from server (NotFound): {key}", file=sys.stderr)
    sys.exit(1)
if isinstance(answer, dict) and "_fail" in answer:
    print(answer["_fail"], file=sys.stderr)
    sys.exit(1)
print(answer if isinstance(answer, str) else json.dumps(answer))
'''


class Route(http.server.BaseHTTPRequestHandler):
    """The Traefik NLB: 200 on /healthz for the expected hosts, 404 otherwise."""
    hosts = set()

    def do_GET(self):
        if self.headers.get("Host") == "slow.links.dev.project-hub.click":
            time.sleep(15)
        if self.headers.get("Host") == "redirect.links.dev.project-hub.click":
            self.send_response(302)
            self.send_header("Location", "http://example.invalid/healthz")
            self.end_headers()
            return
        ok = self.path == "/healthz" and self.headers.get("Host") in Route.hosts
        self.send_response(200 if ok else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


def pod(name, digest, ready=True, restarts=0, uid=None, waiting=None):
    state = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
    return {"metadata": {"name": name, "uid": uid or name},
            "status": {"phase": "Running",
                       "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
                       "containerStatuses": [{"name": "app", "restartCount": restarts, "state": state,
                                              "imageID": f"{REPOSITORY}@{digest}"}]}}


class VerifyDeployment(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Route)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.lb = f"127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.gitops = os.path.join(self.tmp, "gitops")
        self.git("init", "-q", "-b", "main", self.gitops)
        self.write("charts/service/Chart.yaml", "apiVersion: v2\nname: service\nversion: 0.1.0\n")
        self.write("charts/service/templates/deployment.yaml", "kind: Deployment\n")
        self.old_rev = self.commit(OLD)
        self.rev = self.commit(NEW)
        self.kubectl = os.path.join(self.tmp, "kubectl")
        with open(self.kubectl, "w") as fh:
            fh.write(FAKE_KUBECTL)
        os.chmod(self.kubectl, 0o755)
        Route.hosts = {"hello-web.links.dev.project-hub.click"}
        self.web_scenario()

    def git(self, *argv):
        return subprocess.run(["git", *argv], check=True, capture_output=True, text=True,
                              env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}).stdout.strip()

    def write(self, path, text):
        full = os.path.join(self.gitops, *path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(text)

    def commit_files(self, files, message="change"):
        """Commits {path: text} (None deletes the path) and returns the new revision."""
        for path, text in files.items():
            if text is None:
                self.git("-C", self.gitops, "rm", "-rq", path)
            else:
                self.write(path, text)
        self.git("-C", self.gitops, "add", "-A")
        self.git("-C", self.gitops, "commit", "--allow-empty", "-qm", message)
        return self.git("-C", self.gitops, "rev-parse", "HEAD")

    def commit(self, digest, service="hello-web"):
        path = os.path.join(self.gitops, "services", "links", service)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "values-dev.yaml"), "w") as fh:
            fh.write(f"image:\n  repository: {REPOSITORY}\n  digest: \"{digest}\"\n")
        self.git("-C", self.gitops, "add", "-A")
        self.git("-C", self.gitops, "commit", "--allow-empty", "-qm", digest[:12])
        return self.git("-C", self.gitops, "rev-parse", "HEAD")

    # --- scenarios -------------------------------------------------------
    @staticmethod
    def sources(service="hello-web"):
        """The sources dev-services.yaml gives every dev Application (golden-path-gitops)."""
        repo = "git@github.com:golden-path-teambravo/golden-path-gitops.git"
        return [{"repoURL": repo, "targetRevision": "main", "path": "charts/service",
                 "helm": {"releaseName": service,
                          "valueFiles": [f"$values/services/links/{service}/values-dev.yaml"]}},
                {"repoURL": repo, "targetRevision": "main", "ref": "values"}]

    def application(self, rev=None, synced=None, phase="Succeeded", sync="Synced", health="Healthy",
                    resources=("Deployment", "Service", "Ingress"), selected=None, sources=None, used=None):
        """synced is Argo CD's current revision (default rev, the revision of the last sync)."""
        rev = rev or self.rev
        sources = self.sources() if sources is None else sources
        used = sources if used is None else used
        op = {"phase": phase, "syncResult": {"revisions": [rev, rev], "sources": used}, "operation": {"sync": {}}}
        if selected is not None:
            op["operation"]["sync"]["resources"] = [{"kind": k, "name": "hello-web"} for k in selected]
        return {"spec": {"sources": sources},
                "status": {"sync": {"status": sync, "revisions": [synced or rev] * 2},
                           "health": {"status": health}, "operationState": op,
                           "resources": [{"kind": k, "name": "hello-web", "namespace": "links-dev"} for k in resources]}}

    def deployment(self, digest=NEW, replicas=2, web=True):
        container = {"name": "app", "image": f"{REPOSITORY}@{digest}"}
        if web:
            container["readinessProbe"] = {"httpGet": {"path": "/healthz", "port": "http"}}
        return {"metadata": {"name": "hello-web", "generation": 3},
                "spec": {"replicas": replicas, "selector": {"matchLabels": {"app.kubernetes.io/name": "service"}},
                         "template": {"spec": {"containers": [container]}}},
                "status": {"observedGeneration": 3, "replicas": replicas, "updatedReplicas": replicas,
                           "readyReplicas": replicas, "availableReplicas": replicas}}

    def web_scenario(self):
        self.scenario = {
            "-n argocd get application links-hello-web-dev -o json": self.application(),
            "-n links-dev get deployment hello-web -o json": self.deployment(),
            "-n links-dev get pods -l app.kubernetes.io/name=service -o json":
                {"items": [pod("hello-web-1", NEW), pod("hello-web-2", NEW)]},
            "-n links-dev get service hello-web -o json": {"spec": {"ports": [{"name": "http", "port": 80}]}},
            "get --raw /api/v1/namespaces/links-dev/services/http:hello-web:http/proxy/healthz": "ok",
            "-n links-dev get ingress hello-web -o json":
                {"spec": {"rules": [{"host": "hello-web.links.dev.project-hub.click"}]}},
            "-n traefik get service traefik -o json": {"status": {"loadBalancer": {"ingress": [{"hostname": self.lb}]}}},
            "-n links-dev get pods -o json": {"items": [pod("hello-web-1", OLD, ready=False, restarts=4,
                                                            waiting="CrashLoopBackOff")]},
            "-n links-dev get events --field-selector type=Warning -o json":
                {"items": [{"involvedObject": {"name": "hello-web-1"}, "reason": "BackOff",
                            "message": "Back-off restarting failed container app"}]},
        }

    def worker_scenario(self):
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(resources=("Deployment",))
        self.scenario["-n links-dev get deployment hello-web -o json"] = self.deployment(web=False, replicas=1)
        self.scenario["-n links-dev get pods -l app.kubernetes.io/name=service -o json"] = {"items": [pod("hello-web-1", NEW)]}

    def verifier_args(self, *extra, timeout="2", expected=None):
        if expected is None:
            expected = ["--expected-revision", self.rev]
        return ["--team", "links", "--service", "hello-web", "--env", "dev",
                "--gitops-dir", self.gitops, "--kubectl", self.kubectl, "--timeout", timeout,
                "--poll-interval", "0", "--worker-window", "1", "--trusted-ref", "main", *expected, *extra]

    def scenario_env(self, env=None):
        scenario = os.path.join(self.tmp, "scenario.json")
        with open(scenario, "w") as fh:
            json.dump(self.scenario, fh)
        self.calls = os.path.join(self.tmp, "calls")
        open(self.calls, "w").close()
        return {**os.environ, "FAKE_SCENARIO": scenario, "FAKE_CALLS": self.calls, **(env or {})}

    def run_verifier(self, *extra, timeout="2", expected=None, env=None):
        start = time.monotonic()
        p = subprocess.run([sys.executable, SCRIPT, *self.verifier_args(*extra, timeout=timeout, expected=expected)],
                           capture_output=True, text=True, env=self.scenario_env(env))
        self.elapsed = time.monotonic() - start
        self.rc, self.stderr = p.returncode, p.stderr
        self.report = json.loads(p.stdout) if p.stdout.strip().startswith("{") else None
        return self.report

    def slow_git(self, subcommand, seconds):
        """PATH entry for a git whose <subcommand> takes <seconds> before it runs."""
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir, exist_ok=True)
        with open(os.path.join(bindir, "git"), "w") as fh:
            fh.write(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = {subcommand} ] && sleep {seconds}; done\n'
                     f'exec {shutil.which("git")} "$@"\n')
        os.chmod(os.path.join(bindir, "git"), 0o755)
        return {"PATH": bindir + os.pathsep + os.environ["PATH"]}

    def read_calls(self):
        with open(self.calls) as fh:
            return fh.read()

    def assert_fails(self, stage, text):
        self.assertEqual(self.rc, 1, self.stderr)
        self.assertEqual(self.report["result"], "fail")
        self.assertEqual(self.report["checks"][0]["check"], stage)
        self.assertIn(text, self.report["checks"][0]["detail"])

    # --- passing ---------------------------------------------------------
    def test_web_pass(self):
        r = self.run_verifier()
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["expected_digest"], NEW)
        self.assertEqual(r["revision"], self.rev)
        self.assertTrue(r["gitops_commit"].endswith(f"/commit/{self.rev}"))
        names = [c["check"] for c in r["checks"]]
        self.assertEqual(names, ["release", "sync", "digest", "web: Service health", "web: Traefik route"])
        self.assertIn(f"released at {self.rev}", r["checks"][0]["detail"])
        self.assertIn("no DNS or TLS", r["checks"][4]["detail"])

    def test_web_without_ingress_reports_route_not_applicable(self):
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(
            resources=("Deployment", "Service"))
        r = self.run_verifier()
        self.assertEqual(self.rc, 0)
        self.assertEqual(r["checks"][4]["check"], "web: Traefik route")
        self.assertIn("not applicable", r["checks"][4]["detail"])

    def test_worker_pass_is_not_described_as_queue_processing(self):
        self.worker_scenario()
        r = self.run_verifier()
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["checks"][3]["check"], "worker: process stable")
        self.assertIn("not proof that queue messages are processed", r["checks"][3]["detail"])

    def test_waits_for_the_rollout_then_passes(self):
        progressing = self.deployment()
        progressing["status"]["readyReplicas"] = 1
        self.scenario["-n links-dev get deployment hello-web -o json"] = [progressing, progressing, self.deployment()]
        self.run_verifier(timeout="30")
        self.assertEqual(self.rc, 0)

    def test_only_reads(self):
        self.run_verifier()
        calls = self.read_calls()
        for line in calls.splitlines():
            self.assertTrue(line.startswith(("-n ", "get ")), line)
            self.assertRegex(line, r"^(-n \S+ )?get ")
        for word in ("secret", "logs", "exec", "apply", "delete", "patch", "port-forward"):
            self.assertNotIn(word, calls.lower())

    # --- the digest --------------------------------------------------------
    def test_old_healthy_deployment_fails(self):
        self.scenario["-n links-dev get deployment hello-web -o json"] = self.deployment(digest=OLD)
        self.scenario["-n links-dev get pods -l app.kubernetes.io/name=service -o json"] = \
            {"items": [pod("hello-web-1", OLD), pod("hello-web-2", OLD)]}
        self.run_verifier()
        self.assert_fails("digest", "timed out")
        self.assertIn(f"expected {REPOSITORY}@{NEW}", self.report["checks"][0]["detail"])

    def test_old_pod_still_ready_fails(self):
        self.scenario["-n links-dev get pods -l app.kubernetes.io/name=service -o json"] = \
            {"items": [pod("hello-web-1", NEW), pod("hello-web-2", NEW), pod("hello-web-old", OLD)]}
        self.run_verifier()
        self.assert_fails("digest", "hello-web-old")

    def test_fewer_ready_pods_than_replicas_fails(self):
        self.scenario["-n links-dev get pods -l app.kubernetes.io/name=service -o json"] = \
            {"items": [pod("hello-web-1", NEW), pod("hello-web-2", NEW, ready=False)]}
        self.run_verifier()
        self.assert_fails("digest", "1 Ready pods, expected 2")

    def test_mixed_digests_fail(self):
        self.scenario["-n links-dev get pods -l app.kubernetes.io/name=service -o json"] = \
            {"items": [pod("hello-web-1", NEW), pod("hello-web-2", OLD)]}
        self.run_verifier()
        self.assert_fails("digest", "single-platform")

    # --- the expected release (Eid's review of PR #104) --------------------
    def stale_argo(self):
        """A newer release is in Git, but Argo CD has not refreshed: it is still
        Synced/Healthy at self.rev and every pod runs NEW."""
        self.release = self.commit(NEWER)
        return self.release

    def test_stale_argo_fails_for_a_newer_expected_revision(self):
        self.run_verifier(expected=["--expected-revision", self.stale_argo()])
        self.assert_fails("sync", "does not contain the expected release")
        self.assertEqual(self.report["expected_digest"], NEWER)

    def test_stale_argo_fails_for_a_newer_expected_digest(self):
        self.stale_argo()
        self.run_verifier(expected=["--expected-digest", NEWER])
        self.assert_fails("digest", NEWER)

    def test_stale_argo_fails_for_revision_and_digest(self):
        self.run_verifier(expected=["--expected-revision", self.stale_argo(), "--expected-digest", NEWER])
        self.assert_fails("sync", "does not contain the expected release")

    def test_passes_once_argo_catches_up(self):
        release = self.stale_argo()
        newer = self.deployment(digest=NEWER)
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = [
            self.application(), self.application(), self.application(rev=release)]
        self.scenario["-n links-dev get deployment hello-web -o json"] = newer
        self.scenario["-n links-dev get pods -l app.kubernetes.io/name=service -o json"] = \
            {"items": [pod("hello-web-1", NEWER), pod("hello-web-2", NEWER)]}
        r = self.run_verifier(expected=["--expected-revision", release], timeout="30")
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["revision"], release)
        self.assertEqual(r["expected_digest"], NEWER)

    def test_unrelated_later_commit_still_verifies_the_release(self):
        unrelated = self.commit(OLD, service="other-web")
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(rev=unrelated)
        r = self.run_verifier()
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["revision"], unrelated)
        self.assertEqual(r["expected_revision"], self.rev)

    def test_later_release_of_the_same_service_supersedes_the_expected_one(self):
        later = self.commit(NEWER)
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(rev=later)
        self.run_verifier(timeout="600")
        self.assert_fails("digest", "superseded")
        self.assertNotIn("timed out", self.report["checks"][0]["detail"])  # fails at once, no waiting

    def test_older_argo_revision_with_the_same_digest_is_not_accepted(self):
        # A release commit that only re-states the digest still has to be synced.
        same = self.commit(NEW)
        self.run_verifier(expected=["--expected-revision", same])
        self.assert_fails("sync", "does not contain the expected release")

    def test_expected_digest_only_passes(self):
        r = self.run_verifier(expected=["--expected-digest", NEW])
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["expected_digest"], NEW)

    def test_expected_revision_and_digest_must_agree(self):
        self.run_verifier("--expected-digest", OLD, timeout="600")
        self.assert_fails("release", "does not match")

    def test_unknown_expected_revision_fails(self):
        self.run_verifier(expected=["--expected-revision", "0" * 40], timeout="600")
        self.assert_fails("release", "not found")

    def test_expected_revision_must_be_on_the_trusted_ref(self):
        self.git("-C", self.gitops, "checkout", "-qb", "unreviewed")
        side = self.commit(NEWER)
        self.git("-C", self.gitops, "checkout", "-q", "main")
        self.run_verifier(expected=["--expected-revision", side], timeout="600")
        self.assert_fails("release", "not on main")

    def test_argo_revision_must_be_on_the_trusted_ref(self):
        self.git("-C", self.gitops, "checkout", "-qb", "unreviewed")
        side = self.commit(OLD, service="other-web")
        self.git("-C", self.gitops, "checkout", "-q", "main")
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(rev=side)
        self.run_verifier(timeout="600")
        self.assert_fails("sync", "not on main")

    def test_missing_trusted_ref_fails(self):
        for expected in (["--expected-revision", self.rev], ["--expected-digest", NEW]):
            self.run_verifier("--trusted-ref", "origin/nope", timeout="600", expected=expected)
            self.assert_fails("release", "trusted ref origin/nope is not in")
            self.assertNotIn("revision", self.report)  # stopped before reading Argo CD

    def test_expected_release_is_required(self):
        self.run_verifier(expected=[])
        self.assertEqual(self.rc, 2)
        self.assertIn("--expected-revision", self.stderr)

    def test_malformed_expected_release_is_refused(self):
        for bad in (["--expected-revision", "abc123"], ["--expected-revision", "G" * 40],
                    ["--expected-digest", "sha256:abc"], ["--expected-digest", "a" * 64]):
            self.run_verifier(expected=bad)
            self.assertEqual(self.rc, 2, bad)
            self.assertIsNone(self.report)

    def test_invalid_digest_in_values_fails(self):
        bad = self.commit("1.27")
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(rev=bad)
        self.run_verifier()
        self.assert_fails("digest", "no valid image.repository and image.digest")

    # --- the sync ----------------------------------------------------------
    def test_selective_sync_without_the_deployment_is_not_verified(self):
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(selected=["Service"])
        self.run_verifier()
        self.assert_fails("sync", "partial sync, not verified")

    def test_selective_sync_including_the_deployment_passes(self):
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(
            selected=["Deployment", "Service"])
        self.run_verifier()
        self.assertEqual(self.rc, 0)

    def test_failed_sync_fails_immediately(self):
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(phase="Failed")
        self.run_verifier(timeout="600")
        self.assert_fails("sync", "Argo CD sync Failed")

    def test_stale_sync_result_fails(self):
        # The last finished sync is older than the current revision.
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(
            rev=self.old_rev, synced=self.rev)
        self.run_verifier()
        self.assert_fails("sync", "timed out")

    def test_degraded_application_fails(self):
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = self.application(health="Degraded")
        self.run_verifier()
        self.assert_fails("sync", "not Synced/Healthy")

    def test_newer_revision_during_the_check_is_not_reported_as_pass(self):
        newer = self.commit(NEW)
        self.scenario["-n argocd get application links-hello-web-dev -o json"] = [
            self.application(), self.application(rev=newer)]
        r = self.run_verifier(timeout="5")
        # Either it waited and verified the newer revision, or it failed; never a pass for the old one.
        if self.rc == 0:
            self.assertEqual(r["revision"], newer)
        else:
            self.assertEqual(self.rc, 1)
        self.assertGreaterEqual(self.read_calls().count("get application"), 2)

    # --- a current revision later than the last sync ------------------------
    # Argo CD moves its current revision to every commit on main, but starts no sync for a
    # commit that changes nothing for the Application; its last sync result keeps the older
    # revision. That is accepted only when nothing the Application renders from changed.
    APP = "-n argocd get application links-hello-web-dev -o json"

    def synced_at_rev_current(self, current, **kw):
        self.scenario[self.APP] = self.application(rev=self.rev, synced=current, **kw)

    def assert_waits_then_fails(self, text):
        self.assert_fails("sync", "timed out")
        self.assertIn(text, self.report["checks"][0]["detail"])

    def test_unrelated_commit_while_synced_and_healthy_passes(self):
        unrelated = self.commit_files({"services/links/other-web/values-dev.yaml": "image: {}\n",
                                       "platform/monitoring/values.yaml": "x: 1\n", "README.md": "docs\n"})
        self.synced_at_rev_current(unrelated)
        r = self.run_verifier()
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["revision"], self.rev)  # the sync that deployed it, not the later commit
        self.assertEqual(r["current_revision"], unrelated)
        self.assertEqual(r["expected_digest"], NEW)
        detail = r["checks"][1]["detail"]
        self.assertIn(f"the current revision {unrelated} contains that sync and changes none of its inputs", detail)
        self.assertIn("charts/service", detail)
        self.assertIn("services/links/hello-web/values-dev.yaml", detail)

    def test_several_unrelated_commits_pass(self):
        for i in range(3):
            current = self.commit_files({f"services/links/other-{i}/values-dev.yaml": "image: {}\n"})
        self.synced_at_rev_current(current)
        self.run_verifier()
        self.assertEqual(self.rc, 0, self.stderr)

    def test_same_revision_needs_no_input_comparison(self):
        r = self.run_verifier()
        self.assertEqual(self.rc, 0, self.stderr)
        self.assertEqual(r["current_revision"], self.rev)
        self.assertNotIn("changes none of its inputs", r["checks"][1]["detail"])

    def test_change_to_the_service_values_is_not_accepted(self):
        # Even a change that keeps the digest: Argo CD has not synced what is now in Git.
        changed = self.commit_files({"services/links/hello-web/values-dev.yaml":
                                     f"image:\n  repository: {REPOSITORY}\n  digest: \"{NEW}\"\nreplicas: 3\n"})
        self.synced_at_rev_current(changed)
        self.run_verifier()
        self.assert_waits_then_fails("services/links/hello-web/values-dev.yaml, an input of this Application")

    def test_change_to_the_shared_chart_is_not_accepted(self):
        for path in ("charts/service/templates/deployment.yaml", "charts/service/Chart.yaml",
                     "charts/service/values.yaml", "charts/service/.helmignore"):
            with self.subTest(path=path):
                self.setUp()
                text = "apiVersion: v2\nname: service\nversion: 0.2.0\n" if path.endswith("Chart.yaml") \
                    else f"changed {path}\n"
                changed = self.commit_files({path: text})
                self.synced_at_rev_current(changed)
                self.run_verifier()
                self.assert_waits_then_fails(f"{path}, an input of this Application")

    def test_local_chart_dependency_is_an_input(self):
        self.write("charts/common/Chart.yaml", "apiVersion: v2\nname: common\nversion: 0.1.0\n")
        self.rev = self.commit_files({"charts/service/Chart.yaml": "apiVersion: v2\nname: service\nversion: 0.1.0\n"
                                      "dependencies:\n  - name: common\n    version: 0.1.0\n"
                                      "    repository: file://../common\n"})
        unrelated = self.commit_files({"services/links/other-web/values-dev.yaml": "image: {}\n"})
        self.synced_at_rev_current(unrelated)
        r = self.run_verifier(expected=["--expected-digest", NEW])
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertIn("charts/common", r["checks"][1]["detail"])
        changed = self.commit_files({"charts/common/templates/_helpers.tpl": "{{/* changed */}}\n"})
        self.synced_at_rev_current(changed)
        self.run_verifier(expected=["--expected-digest", NEW])
        self.assert_waits_then_fails("charts/common/templates/_helpers.tpl, an input of this Application")

    def test_dependency_added_after_the_sync_is_an_input(self):
        # The dependency exists only at the current revision; the chart at either revision counts.
        self.write("charts/common/Chart.yaml", "apiVersion: v2\nname: common\nversion: 0.1.0\n")
        changed = self.commit_files({"charts/service/Chart.yaml": "apiVersion: v2\nname: service\nversion: 0.1.0\n"
                                     "dependencies:\n  - name: common\n    repository: file://../common\n"})
        self.synced_at_rev_current(changed)
        self.run_verifier()
        self.assert_waits_then_fails("an input of this Application")

    def test_inputs_this_check_cannot_track_fail_closed(self):
        cases = {
            "registry dependency": ({"charts/service/Chart.yaml": "apiVersion: v2\nname: service\nversion: 0.1.0\n"
                                     "dependencies:\n  - name: redis\n    version: 1.0.0\n"
                                     "    repository: https://charts.example.invalid\n"}, "which this check cannot track"),
            "legacy requirements": ({"charts/service/requirements.yaml": "dependencies: []\n"},
                                    "legacy chart dependencies are not supported"),
            "unreadable Chart.yaml": ({"charts/service/Chart.yaml": "- not\n- a map\n"}, "cannot read charts/service/Chart.yaml"),
        }
        for name, (files, text) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.rev = self.commit_files(files)
                unrelated = self.commit_files({"README.md": f"{name}\n"})
                self.synced_at_rev_current(unrelated)
                self.run_verifier(expected=["--expected-digest", NEW])
                self.assert_waits_then_fails(text)

    def test_symlinked_input_fails_closed(self):
        os.symlink("../../services/links/other-web/values-dev.yaml",
                   os.path.join(self.gitops, "charts", "service", "extra.yaml"))
        self.rev = self.commit_files({"services/links/other-web/values-dev.yaml": "a: 1\n"})
        unrelated = self.commit_files({"README.md": "docs\n"})
        self.synced_at_rev_current(unrelated)
        self.run_verifier(expected=["--expected-digest", NEW])
        self.assert_waits_then_fails("is a symlink or submodule")

    def test_sources_this_check_cannot_track_fail_closed(self):
        repo = "git@github.com:golden-path-teambravo/golden-path-gitops.git"
        chart = self.sources()[0]
        cases = {
            "another repository": ([{**chart, "repoURL": "https://github.com/someone/else.git"}], "not the GitOps repository"),
            "chart registry": ([{"repoURL": repo, "chart": "service", "targetRevision": "1.0.0"}], "['chart']"),
            "plugin": ([{**chart, "plugin": {"name": "x"}}], "['plugin']"),
            "kustomize": ([{**chart, "kustomize": {"namePrefix": "x"}}], "['kustomize']"),
            "helm parameters": ([{**chart, "helm": {**chart["helm"], "parameters": [{"name": "a", "value": "b"}]}}],
                                "helm ['parameters']"),
            "inline values": ([{**chart, "helm": {**chart["helm"], "values": "replicas: 9\n"}}], "helm ['values']"),
            "value file glob": ([{**chart, "helm": {"valueFiles": ["$values/services/links/*/values-dev.yaml"]}},
                                 self.sources()[1]], "not a plain path"),
            "value file outside the repository": ([{**chart, "helm": {"valueFiles": ["../../../etc/values.yaml"]}}],
                                                  "leaves the GitOps repository"),
            "remote value file": ([{**chart, "helm": {"valueFiles": ["https://example.invalid/v.yaml"]}}], "not a plain path"),
            "unknown ref": ([{**chart, "helm": {"valueFiles": ["$other/services/links/hello-web/values-dev.yaml"]}}],
                            "unknown source ref"),
            "no sources": ([], "it has no sources"),
        }
        unrelated = self.commit_files({"README.md": "docs\n"})
        for name, (sources, text) in cases.items():
            with self.subTest(name):
                self.synced_at_rev_current(unrelated, sources=sources)
                self.run_verifier()
                self.assert_waits_then_fails(text)

    def test_sources_changed_since_the_sync_fail_closed(self):
        unrelated = self.commit_files({"README.md": "docs\n"})
        before = self.sources()
        before[0]["helm"]["valueFiles"] = ["$values/services/links/hello-web/values-old.yaml"]
        for used in (before, [], None):
            with self.subTest(used=used):
                app = self.application(rev=self.rev, synced=unrelated, used=used or [])
                if used is None:
                    del app["status"]["operationState"]["syncResult"]["sources"]
                self.scenario[self.APP] = app
                self.run_verifier()
                self.assert_waits_then_fails("not the ones its last sync used")

    def test_equivalent_repository_url_forms_are_the_same_source(self):
        unrelated = self.commit_files({"README.md": "docs\n"})
        used = self.sources()
        for s in used:
            s["repoURL"] = "https://github.com/golden-path-teambravo/golden-path-gitops"
        self.synced_at_rev_current(unrelated, used=used)
        self.run_verifier()
        self.assertEqual(self.rc, 0, self.stderr)

    def test_current_revision_that_does_not_contain_the_sync_fails(self):
        self.synced_at_rev_current(self.old_rev)  # Argo CD's current revision is older than its last sync
        self.run_verifier()
        self.assert_waits_then_fails(f"the last sync {self.rev} is not an ancestor of the current revision {self.old_rev}")

    def test_current_revision_off_the_trusted_ref_fails(self):
        self.git("-C", self.gitops, "checkout", "-qb", "side")
        side = self.commit_files({"README.md": "side\n"})
        self.git("-C", self.gitops, "checkout", "-q", "main")
        self.synced_at_rev_current(side)
        self.run_verifier()
        self.assert_waits_then_fails(f"current revision {side} is not on main")

    def test_unknown_current_revision_fails(self):
        self.synced_at_rev_current("d" * 40)
        self.run_verifier()
        self.assert_waits_then_fails("is not on main")

    def test_missing_or_ambiguous_revision_information_fails(self):
        cases = {"no current revision": lambda a: a["status"]["sync"].pop("revisions"),
                 "two current revisions": lambda a: a["status"]["sync"].update(revisions=[self.rev, self.old_rev]),
                 "no sync result revision": lambda a: a["status"]["operationState"]["syncResult"].pop("revisions")}
        for name, change in cases.items():
            with self.subTest(name):
                app = self.application()
                change(app)
                self.scenario[self.APP] = app
                self.run_verifier()
                self.assert_waits_then_fails("last sync was")
        app = self.application()
        app["status"]["sync"]["revisions"] = ["not-a-commit"] * 2
        self.scenario[self.APP] = app
        self.run_verifier(timeout="600")
        self.assert_fails("sync", "unexpected revision 'not-a-commit'")

    def test_out_of_sync_with_a_later_revision_is_not_accepted(self):
        unrelated = self.commit_files({"README.md": "docs\n"})
        self.synced_at_rev_current(unrelated, sync="OutOfSync")
        self.run_verifier()
        self.assert_waits_then_fails("not Synced/Healthy")

    def test_wrong_deployed_digest_after_an_unrelated_commit_fails(self):
        unrelated = self.commit_files({"README.md": "docs\n"})
        self.synced_at_rev_current(unrelated)
        self.scenario["-n links-dev get deployment hello-web -o json"] = self.deployment(digest=OLD)
        self.run_verifier()
        self.assert_fails("digest", f"Deployment runs {REPOSITORY}@{OLD}, expected {REPOSITORY}@{NEW}")
        self.scenario["-n links-dev get deployment hello-web -o json"] = self.deployment()
        self.scenario["-n links-dev get pods -l app.kubernetes.io/name=service -o json"] = \
            {"items": [pod("hello-web-1", NEW), pod("hello-web-2", OLD)]}
        self.run_verifier()
        self.assert_fails("digest", f"runs ['{REPOSITORY}@{OLD}'], not {NEW}")

    def test_later_release_of_the_service_still_supersedes_after_an_unrelated_commit(self):
        later = self.commit(NEWER)
        unrelated = self.commit_files({"README.md": "docs\n"})
        self.scenario[self.APP] = self.application(rev=later, synced=unrelated)
        self.run_verifier(timeout="600")
        self.assert_fails("digest", "superseded")

    def test_pass_then_unrelated_commit_still_passes(self):
        r = self.run_verifier()
        self.assertEqual(self.rc, 0, self.stderr)
        self.assertEqual(r["revision"], self.rev)
        unrelated = self.commit_files({"README.md": "docs\n"})
        self.synced_at_rev_current(unrelated)
        r = self.run_verifier()
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual((r["revision"], r["current_revision"]), (self.rev, unrelated))

    def test_degradation_after_a_pass_and_an_unrelated_commit_fails(self):
        self.run_verifier()
        self.assertEqual(self.rc, 0, self.stderr)
        unrelated = self.commit_files({"README.md": "docs\n"})
        degraded = {
            "application Degraded": (lambda: self.synced_at_rev_current(unrelated, health="Degraded"),
                                     "sync", "not Synced/Healthy"),
            "pod no longer Ready": (lambda: self.scenario.update({
                "-n links-dev get pods -l app.kubernetes.io/name=service -o json":
                    {"items": [pod("hello-web-1", NEW), pod("hello-web-2", NEW, ready=False)]}}),
                "digest", "1 Ready pods, expected 2"),
            "rollout incomplete": (lambda: self.scenario.update({
                "-n links-dev get deployment hello-web -o json": {**self.deployment(),
                    "status": {"observedGeneration": 3, "replicas": 2, "updatedReplicas": 2,
                               "readyReplicas": 1, "availableReplicas": 1}}}), "digest", "rollout not complete"),
            "health endpoint failing": (lambda: self.scenario.update({
                "get --raw /api/v1/namespaces/links-dev/services/http:hello-web:http/proxy/healthz":
                    {"_fail": "Error from server (ServiceUnavailable)"}}), "web", "ServiceUnavailable"),
        }
        for name, (change, stage, text) in degraded.items():
            with self.subTest(name):
                self.web_scenario()
                self.synced_at_rev_current(unrelated)
                change()
                self.run_verifier()
                self.assert_fails(stage, text)

    def test_relevant_change_during_the_check_is_not_a_pass(self):
        unrelated = self.commit_files({"README.md": "docs\n"})
        changed = self.commit_files({"charts/service/templates/deployment.yaml": "kind: Deployment # v2\n"})
        self.scenario[self.APP] = [self.application(rev=self.rev, synced=unrelated),
                                   self.application(rev=self.rev, synced=changed)]
        self.run_verifier()
        self.assert_waits_then_fails("charts/service/templates/deployment.yaml, an input of this Application")

    def test_comparison_only_reads_git(self):
        unrelated = self.commit_files({"README.md": "docs\n"})
        self.synced_at_rev_current(unrelated)
        self.run_verifier()
        self.assertEqual(self.rc, 0, self.stderr)
        calls = self.read_calls()
        self.assertNotRegex(calls, r"\b(apply|patch|delete|create|annotate|label|sync)\b")
        self.assertNotIn("secret", calls.lower())

    @staticmethod
    def prod_sources(service="hello-web"):
        """The sources prod-services.yaml gives every prod Application (golden-path-gitops)."""
        repo = "git@github.com:golden-path-teambravo/golden-path-gitops.git"
        return [{"repoURL": repo, "targetRevision": "main", "path": "charts/service",
                 "helm": {"releaseName": service,
                          "valueFiles": [f"$values/services/links/{service}/values-prod.yaml"],
                          "kubeVersion": "1.36.0",
                          "apiVersions": ["v1", "v1/Service", "v1/ServiceAccount", "apps/v1", "apps/v1/Deployment",
                                          "networking.k8s.io/v1", "networking.k8s.io/v1/Ingress"]}},
                {"repoURL": repo, "targetRevision": "main", "ref": "values"}]

    def prod(self, current, sources=None, used=None):
        """A prod release of hello-web at self.prod_rev, Argo CD's current revision current."""
        app = self.application(rev=self.prod_rev, synced=current, sources=sources or self.prod_sources(),
                               used=used or self.prod_sources())
        for r in app["status"]["resources"]:
            r["namespace"] = "links-prod"
        self.scenario = {k.replace("links-dev", "links-prod"): v for k, v in self.scenario.items()
                         if "get application" not in k}
        self.scenario["-n argocd get application links-hello-web-prod -o json"] = app

    def run_prod(self):
        return self.run_verifier("--env", "prod", expected=["--expected-revision", self.prod_rev])

    def test_prod_sources_unrelated_commit_passes_and_helm_setting_changes_are_refused(self):
        self.prod_rev = self.commit_files({"services/links/hello-web/values-prod.yaml":
                                           f"image:\n  repository: {REPOSITORY}\n  digest: \"{NEW}\"\n"})
        unrelated = self.commit_files({"services/links/other-web/values-prod.yaml": "image: {}\n",
                                       "services/links/hello-web/values-dev.yaml": "image: {}\n"})
        self.prod(unrelated)
        r = self.run_prod()
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual((r["application"], r["revision"], r["current_revision"]),
                         ("links-hello-web-prod", self.prod_rev, unrelated))
        self.assertIn("services/links/hello-web/values-prod.yaml", r["checks"][1]["detail"])
        changes = {"kubeVersion": "1.37.0", "apiVersions": ["v1", "apps/v1", "apps/v1/Deployment"]}
        for key, value in changes.items():
            with self.subTest(changed=key):
                now = self.prod_sources()
                now[0]["helm"][key] = value  # the Application changed; its last sync rendered with the old one
                self.web_scenario()
                self.prod(unrelated, sources=now)
                self.run_prod()
                self.assert_waits_then_fails("not the ones its last sync used")
        prod_values = self.commit_files({"services/links/hello-web/values-prod.yaml":
                                         f"image:\n  repository: {REPOSITORY}\n  digest: \"{NEW}\"\nreplicas: 2\n"})
        self.web_scenario()
        self.prod(prod_values)
        self.run_prod()
        self.assert_waits_then_fails("services/links/hello-web/values-prod.yaml, an input of this Application")

    # --- web and worker ----------------------------------------------------
    def test_service_health_failure(self):
        self.scenario["get --raw /api/v1/namespaces/links-dev/services/http:hello-web:http/proxy/healthz"] = \
            {"_fail": "Error from server (ServiceUnavailable): the server is currently unable to handle the request"}
        self.run_verifier()
        self.assert_fails("web", "ServiceUnavailable")

    def test_traefik_route_failure(self):
        Route.hosts = set()
        self.run_verifier()
        self.assert_fails("web", "through the Traefik NLB returned 404")

    def test_traefik_redirect_is_not_followed(self):
        self.scenario["-n links-dev get ingress hello-web -o json"] = \
            {"spec": {"rules": [{"host": "redirect.links.dev.project-hub.click"}]}}
        self.run_verifier()
        self.assert_fails("web", "returned 302")

    def test_worker_restart_fails(self):
        self.worker_scenario()
        key = "-n links-dev get pods -l app.kubernetes.io/name=service -o json"
        self.scenario[key] = [{"items": [pod("hello-web-1", NEW)]}, {"items": [pod("hello-web-1", NEW, restarts=1)]}]
        self.run_verifier()
        self.assert_fails("worker", "restarted or were replaced")

    def test_failure_diagnostics_have_no_logs_or_secrets(self):
        self.scenario["-n links-dev get deployment hello-web -o json"] = self.deployment(digest=OLD)
        self.run_verifier()
        d = self.report["diagnostics"]
        self.assertEqual(d["pods"][0]["containers"][0]["reason"], "CrashLoopBackOff")
        self.assertEqual(d["pods"][0]["containers"][0]["restarts"], 4)
        self.assertEqual(d["warning_events"][0]["reason"], "BackOff")
        self.assertNotIn("logs", self.read_calls())

    # --- the time limit (Eid's second review of PR #104) ------------------
    def assert_timed_out(self, stage, text, within):
        self.assert_fails(stage, f"timed out after {self.timeout}s")
        self.assertIn(text, self.report["checks"][0]["detail"])
        self.assertEqual(len(self.report["checks"]), 1)
        self.assertIn("diagnostics", self.report)
        self.assertLess(self.elapsed, within, f"took {self.elapsed:.1f}s")

    def test_slow_git_command_is_stopped_at_the_deadline(self):
        self.timeout = 2
        self.run_verifier(timeout="2", env=self.slow_git("fetch", 30))
        self.assert_timed_out("release", "git fetch did not finish", within=10)

    def test_slow_kubectl_command_is_stopped_at_the_deadline(self):
        self.timeout = 2
        key = "-n argocd get application links-hello-web-dev -o json"
        self.scenario[key] = {"_sleep": 30, "answer": self.scenario[key]}
        report_file = os.path.join(self.tmp, "report.json")
        self.run_verifier("--report", report_file, timeout="2")
        self.assert_timed_out("sync", "kubectl -n argocd get application links-hello-web-dev did not finish",
                              within=10)
        self.assertEqual(self.report["diagnostics"]["pods"][0]["containers"][0]["reason"], "CrashLoopBackOff")
        self.assertIn("FAIL: links-hello-web-dev", self.stderr)
        with open(report_file) as fh:
            self.assertEqual(json.load(fh), self.report)

    def test_commands_share_one_time_budget(self):
        # Each call takes 1s; a full web check makes about nine calls. With one shared budget the run
        # stops at the 3s limit (plus two diagnostics calls), not after every call has had its own 3s.
        self.run_verifier(timeout="3", env={"FAKE_KUBECTL_DELAY": "1"})
        self.assertEqual(self.rc, 1, self.stderr)
        self.assertEqual(self.report["result"], "fail")
        self.assertIn("timed out after 3s", self.report["checks"][0]["detail"])
        self.assertLess(self.elapsed, 7, f"took {self.elapsed:.1f}s")
        self.assertLess(self.read_calls().count("\n"), 8)

    def test_slow_traefik_request_gets_only_the_remaining_time(self):
        self.timeout = 3
        self.scenario["-n links-dev get ingress hello-web -o json"] = \
            {"spec": {"rules": [{"host": "slow.links.dev.project-hub.click"}]}}
        self.run_verifier(timeout="3")
        self.assert_timed_out("web", "Traefik NLB request for slow.links.dev.project-hub.click failed", within=8)

    def test_worker_window_longer_than_the_time_left_fails_without_waiting(self):
        self.timeout = 2
        self.worker_scenario()
        self.run_verifier("--worker-window", "30", timeout="2")
        self.assert_timed_out("worker", "not enough time left for the 30s worker window", within=10)

    def test_deadline_expiring_during_the_final_check_is_not_a_pass(self):
        """The clock passes the deadline while the last revision check runs."""
        spec = importlib.util.spec_from_file_location("verify_deployment_under_test", SCRIPT)
        vd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vd)
        offset = [0.0]
        clock = types.SimpleNamespace(monotonic=lambda: time.monotonic() + offset[0], sleep=time.sleep)
        original, calls = vd.Verifier.check_sync, []

        def check_sync(verifier):
            result = original(verifier)
            calls.append(result[0])
            if len(calls) == 2:  # the re-check just before reporting
                offset[0] += 3600
            return result

        out = io.StringIO()
        with mock.patch.object(vd, "time", clock), mock.patch.object(vd.Verifier, "check_sync", check_sync), \
                mock.patch.dict(os.environ, self.scenario_env()), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = vd.main(["verify_deployment.py", *self.verifier_args(timeout="600")])
        report = json.loads(out.getvalue().split("\n\n")[0])
        self.assertEqual(len(calls), 2)
        self.assertEqual(rc, 1)
        self.assertEqual(report["result"], "fail")
        self.assertEqual(report["checks"][0]["check"], "web")
        self.assertIn("timed out after 600s: all checks passed, but too late", report["checks"][0]["detail"])
        self.assertIn("diagnostics", report)

    def test_passes_within_the_deadline_with_slow_commands(self):
        r = self.run_verifier(timeout="20", env={"FAKE_KUBECTL_DELAY": "0.2", **self.slow_git("fetch", 1)})
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["result"], "pass")
        self.assertNotIn("diagnostics", r)
        self.worker_scenario()
        r = self.run_verifier(timeout="10", env={"FAKE_KUBECTL_DELAY": "0.2"})
        self.assertEqual(self.rc, 0, json.dumps(r, indent=1))
        self.assertEqual(r["checks"][3]["check"], "worker: process stable")

    def test_bad_arguments(self):
        p = subprocess.run([sys.executable, SCRIPT, "--team", "Links", "--service", "x", "--env", "dev",
                            "--gitops-dir", "."], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
