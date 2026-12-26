"""Tests for scripts/verify_service_access.py and scripts/access-test/probe.sh (TEAMBRAVO-117).

Run from the repository root (Linux or macOS):
  python3 -m unittest tests.access.test_verify_service_access

probe.sh runs with a fake aws that applies a small allow list and records
every call. The driver runs with a fake kubectl that plays a Job's life
cycle. Nothing reaches AWS or a cluster.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PROBE = os.path.join(REPO, "scripts", "access-test", "probe.sh")
DRIVER = os.path.join(REPO, "scripts", "verify_service_access.py")
sys.path.insert(0, os.path.join(REPO, "scripts"))
import verify_service_access as vsa  # noqa: E402

ACCT = "264724983119"
# The approved request the driver reads, in the format of terraform/resources/services/README.md.
REQUEST = {"github_repository": "golden-path-teambravo@363236741/eid-python-demo@1507000001", "team": "growth",
           "environments": ["dev", "prod"], "queue": True, "bucket": True, "request_issue": 94}
Q = f"https://sqs.eu-west-2.amazonaws.com/{ACCT}/linkly-"
PREFIX = "_linkly-access-test/abc123/"

# Fake aws: identity from FAKE_ARN; allowed calls are listed in FAKE_ALLOW as
# "<service> <operation> <target>" lines; everything else is AccessDenied.
FAKE_AWS = r'''#!/bin/sh
echo "$*" >>"$FAKE_CALLS"
target=""
prev=""
for a in "$@"; do
  case "$prev" in --queue-url|--bucket) target="$a" ;; esac
  case "$prev" in --key|--prefix) target="$target/$a" ;; esac
  prev="$a"
done
op="$1 $2"
# FAKE_SLEEP_OP: this call takes a while, so a test can stop the probe during it.
[ "$op $target" != "${FAKE_SLEEP_OP:-}" ] || sleep 3
if [ "$op" = "sts get-caller-identity" ]; then
  [ -z "${FAKE_STS_ERROR:-}" ] || { echo "$FAKE_STS_ERROR" >&2; exit 255; }
  [ -n "$FAKE_ARN" ] || { echo "Unable to locate credentials" >&2; exit 253; }
  echo "$FAKE_ARN"; exit 0
fi
if grep -qxF "$op $target" "$FAKE_ALLOW" 2>/dev/null || grep -qxF "$op ${target%%/*}/*" "$FAKE_ALLOW" 2>/dev/null; then
  case "$op" in
    "s3api get-object") eval "last=\${$#}"; cp "$FAKE_STORE" "$last"; [ -z "${FAKE_CORRUPT:-}" ] || echo x >>"$last" ;;
    "s3api put-object") while [ $# -gt 0 ]; do [ "$1" = --body ] && cp "$2" "$FAKE_STORE"; shift; done
      [ -z "${FAKE_PUT_VERSION:-}" ] || echo "$FAKE_PUT_VERSION" ;;
    "s3api head-object") [ -e "$FAKE_STORE.current" ] || exit 254 ;;
    "s3api list-object-versions") printf '%s\tv1\n%s\tv2\n' "${PREFIX}probe" "${PREFIX}probe"
      [ -z "${FAKE_FOREIGN_VERSION:-}" ] || printf 'app/data.csv\tv9\n' ;;
  esac
  exit 0
fi
[ -z "${FAKE_NOCREDS:-}" ] || { echo "An error occurred (NoCredentials): Unable to locate credentials" >&2; exit 253; }
[ -z "${FAKE_ERROR:-}" ] || { echo "$FAKE_ERROR" >&2; exit 254; }
echo "An error occurred (AccessDenied) when calling the operation: not authorized" >&2
exit 254
'''


class Probe(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "aws"), "w") as fh:
            fh.write(FAKE_AWS)
        os.chmod(os.path.join(bin_dir, "aws"), 0o755)
        self.path = bin_dir + os.pathsep + os.environ["PATH"]
        self.allow = [
            f"sqs get-queue-attributes {Q}orders-dev",
            f"s3api put-object linkly-orders-dev-{ACCT}/*",
            f"s3api get-object linkly-orders-dev-{ACCT}/*",
            f"s3api delete-object linkly-orders-dev-{ACCT}/*",
            f"s3api head-object linkly-orders-dev-{ACCT}/*",
            # s3:ListBucketVersions on the test prefix (TEAMBRAVO-117); the
            # version deletes are delete-object --version-id calls under it.
            f"s3api list-object-versions linkly-orders-dev-{ACCT}/{PREFIX}",
        ]

    def probe_env(self, expect="service", arn=f"arn:aws:sts::{ACCT}:assumed-role/linkly-svc-orders-dev/eks-pod", **extra):
        env = {
            "PATH": self.path, "FAKE_CALLS": os.path.join(self.tmp, "calls"), "FAKE_ARN": arn or "",
            "FAKE_ALLOW": os.path.join(self.tmp, "allow"), "FAKE_STORE": os.path.join(self.tmp, "store"),
            "EXPECT": expect, "ROLE": "linkly-svc-orders-dev", "PREFIX": PREFIX,
            "QUEUE_URL": f"{Q}orders-dev", "OTHER_QUEUE_URL": f"{Q}orders-prod",
            "BUCKET": f"linkly-orders-dev-{ACCT}", "OTHER_BUCKET": f"linkly-orders-prod-{ACCT}",
            "AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://169.254.170.23/v1/credentials",
        }
        if expect == "service":
            env.update(CANARY_QUEUE_URL=f"{Q}access-test-dev", CANARY_BUCKET=f"linkly-access-test-dev-{ACCT}")
        env.update(extra)
        env = {k: v for k, v in env.items() if v is not None}
        with open(env["FAKE_ALLOW"], "w") as fh:
            fh.write("\n".join(self.allow) + "\n")
        open(env["FAKE_CALLS"], "w").close()
        return env

    def run_probe(self, expect="service", arn=f"arn:aws:sts::{ACCT}:assumed-role/linkly-svc-orders-dev/eks-pod", **extra):
        env = self.probe_env(expect, arn, **extra)
        p = subprocess.run(["sh", PROBE], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(env["FAKE_CALLS"]) as fh:
            self.calls = fh.read()
        self.results = {}
        for line in p.stdout.splitlines():
            parts = line.split(" ", 3)
            if parts[0] == "RESULT":
                self.results[parts[1]] = (parts[2], parts[3])
        return self.results

    def failed(self):
        return sorted(k for k, (r, _) in self.results.items() if r == "fail")

    def test_service_pass(self):
        r = self.run_probe()
        self.assertEqual(self.failed(), [], r)
        for check in ("static-keys", "identity", "pod-identity", "sqs-own", "sqs-other-environment", "sqs-other-service",
                      "s3-write", "s3-read", "s3-delete", "s3-other-environment", "s3-other-service", "s3-cleanup"):
            self.assertIn(check, r)
        self.assertEqual(r["s3-cleanup"][0], "pass", r)

    def test_cleanup_without_version_permissions_fails(self):
        # The lifecycle rule is only a backstop: a role that cannot list the
        # test prefix's versions leaves them behind, and that is a failure.
        self.allow.remove(f"s3api list-object-versions linkly-orders-dev-{ACCT}/{PREFIX}")
        r = self.run_probe()
        self.assertEqual(r["s3-cleanup"][0], "fail", r)

    def test_cleanup_runs_when_the_job_is_stopped(self):
        # Kubernetes sends SIGTERM to the probe at the Job's deadline or when
        # the Job is deleted; the versions it created must still be removed.
        env = self.probe_env(FAKE_SLEEP_OP=f"s3api put-object linkly-access-test-dev-{ACCT}/{PREFIX}probe")
        p = subprocess.Popen(["sh", PROBE], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        for _ in range(100):
            with open(env["FAKE_CALLS"]) as fh:
                if f"put-object --bucket linkly-access-test-dev-{ACCT}" in fh.read():
                    break
            time.sleep(0.05)
        p.send_signal(signal.SIGTERM)
        out, _ = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 143)
        with open(env["FAKE_CALLS"]) as fh:
            calls = fh.read()
        self.assertIn(f"--key {PREFIX}probe --version-id v1", calls)
        self.assertIn("RESULT s3-cleanup pass", out)

    def test_never_sends_receives_or_deletes_messages(self):
        self.run_probe()
        for op in ("send-message", "receive-message", "delete-message", "purge-queue", "change-message-visibility"):
            self.assertNotIn(op, self.calls)
        self.assertNotIn("sqs list-queues", self.calls)

    def test_s3_only_uses_the_run_prefix(self):
        self.run_probe()
        for line in self.calls.splitlines():
            if line.startswith("s3api"):
                self.assertTrue(f"--key {PREFIX}" in line or f"--prefix {PREFIX}" in line, line)
        self.assertNotIn("s3 ls", self.calls)
        self.assertNotIn("list-objects ", self.calls)

    def test_version_cleanup_when_permitted(self):
        # With s3:ListBucketVersions (and DeleteObjectVersion, via delete-object --version-id) on the prefix.
        self.allow += [f"s3api list-object-versions linkly-orders-dev-{ACCT}/{PREFIX}"]
        r = self.run_probe()
        self.assertEqual(r["s3-cleanup"][0], "pass", r)
        self.assertIn(f"--key {PREFIX}probe --version-id v1", self.calls)
        self.assertIn(f"--key {PREFIX}probe --version-id v2", self.calls)

    def test_cleanup_never_deletes_outside_the_run_prefix(self):
        self.allow += [f"s3api list-object-versions linkly-orders-dev-{ACCT}/{PREFIX}"]
        self.run_probe(FAKE_FOREIGN_VERSION="1")
        self.assertNotIn("app/data.csv", self.calls)

    def test_object_read_back_with_different_content_fails(self):
        self.run_probe(FAKE_CORRUPT="1")
        self.assertEqual(self.failed(), ["s3-read"])

    def test_node_role_instead_of_the_service_role_fails(self):
        self.run_probe(arn=f"arn:aws:sts::{ACCT}:assumed-role/linkly-eks-node/i-0123")
        self.assertIn("identity", self.failed())

    def test_missing_association_fails_with_a_hint(self):
        r = self.run_probe(arn="", AWS_CONTAINER_CREDENTIALS_FULL_URI=None)
        self.assertIn("Pod Identity association", r["identity"][1])
        self.assertIn("pod-identity", self.failed())

    def test_without_credentials_deny_checks_do_not_pass(self):
        self.run_probe(arn="", AWS_CONTAINER_CREDENTIALS_FULL_URI=None, FAKE_NOCREDS="1")
        for check in ("sqs-other-environment", "s3-other-environment", "s3-other-service"):
            self.assertIn(check, self.failed())

    def test_static_keys_fail(self):
        self.run_probe(AWS_ACCESS_KEY_ID="AKIAEXAMPLEEXAMPLE")
        self.assertIn("static-keys", self.failed())

    def test_own_queue_denied_fails(self):
        self.allow.remove(f"sqs get-queue-attributes {Q}orders-dev")
        self.run_probe()
        self.assertEqual(self.failed(), ["sqs-own"])

    def test_other_environment_allowed_fails(self):
        self.allow += [f"sqs get-queue-attributes {Q}orders-prod", f"s3api put-object linkly-orders-prod-{ACCT}/*"]
        self.run_probe()
        self.assertEqual(self.failed(), ["s3-other-environment", "sqs-other-environment"])

    def test_other_service_allowed_fails(self):
        self.allow += [f"s3api put-object linkly-access-test-dev-{ACCT}/*"]
        self.run_probe()
        self.assertEqual(self.failed(), ["s3-other-service"])

    # --- an unexpectedly allowed write is undone, version by version ---------
    def test_unexpected_write_in_a_versioned_bucket_is_removed(self):
        canary = f"linkly-access-test-dev-{ACCT}"
        self.allow += [f"s3api put-object {canary}/*", f"s3api delete-object {canary}/*"]
        r = self.run_probe(FAKE_PUT_VERSION="v7")
        self.assertEqual(self.failed(), ["s3-other-service"])
        self.assertIn("removed again", r["s3-other-service"][1])
        self.assertIn(f"s3api delete-object --bucket {canary} --key {PREFIX}probe --version-id v7", self.calls)

    def test_unexpected_write_in_an_unversioned_bucket_is_removed(self):
        other = f"linkly-orders-prod-{ACCT}"
        self.allow += [f"s3api put-object {other}/*", f"s3api delete-object {other}/*"]
        r = self.run_probe()
        self.assertEqual(self.failed(), ["s3-other-environment"])
        self.assertIn("removed again", r["s3-other-environment"][1])
        self.assertIn(f"s3api delete-object --bucket {other} --key {PREFIX}probe\n", self.calls)

    def test_unexpected_write_that_cannot_be_removed_says_so(self):
        self.allow += [f"s3api put-object linkly-access-test-dev-{ACCT}/*"]
        r = self.run_probe(FAKE_PUT_VERSION="v7")
        self.assertEqual(self.failed(), ["s3-other-service"])
        self.assertIn("could not be removed", r["s3-other-service"][1])

    def test_impostor_unexpected_write_is_removed(self):
        bucket = f"linkly-orders-dev-{ACCT}"
        self.allow = [f"s3api put-object {bucket}/*", f"s3api delete-object {bucket}/*"]
        r = self.run_probe(expect="none", arn=f"arn:aws:sts::{ACCT}:assumed-role/linkly-eks-node/i-0123",
                           FAKE_PUT_VERSION="v3")
        self.assertEqual(r["s3-write"][0], "fail")
        self.assertIn(f"s3api delete-object --bucket {bucket} --key {PREFIX}probe --version-id v3", self.calls)
        self.assertNotIn("s3-cleanup", r)

    def test_object_read_back_mismatch_fails(self):
        self.allow.remove(f"s3api get-object linkly-orders-dev-{ACCT}/*")
        self.run_probe()
        self.assertEqual(self.failed(), ["s3-read"])

    def test_impostor_pass(self):
        self.allow = []  # the node role has no access to the service's queue or bucket
        r = self.run_probe(expect="none", arn=f"arn:aws:sts::{ACCT}:assumed-role/linkly-eks-node/i-0123")
        self.assertEqual(self.failed(), [], r)
        self.assertEqual(r["sqs-own"][0], "pass")
        self.assertEqual(r["s3-write"][0], "pass")
        self.assertNotIn("s3-cleanup", r)

    # --- a denial must be an authorization error (Eid's review of PR #105) --
    def test_missing_resources_are_not_denials(self):
        for error in ("An error occurred (NoSuchBucket) when calling the PutObject operation: The specified bucket does not exist",
                      "An error occurred (AWS.SimpleQueueService.NonExistentQueue) when calling the GetQueueAttributes operation: "
                      "The specified queue does not exist or you do not have access to it."):
            self.run_probe(FAKE_ERROR=error)
            for check in ("sqs-other-environment", "sqs-other-service", "s3-other-environment", "s3-other-service"):
                self.assertIn(check, self.failed(), error)

    def test_connectivity_failures_are_not_denials(self):
        error = 'Could not connect to the endpoint URL: "https://sqs.eu-west-2.amazonaws.com/" (not authorized proxy)'
        self.run_probe(FAKE_ERROR=error)
        for check in ("sqs-other-environment", "sqs-other-service", "s3-other-environment", "s3-other-service"):
            self.assertIn(check, self.failed())
        self.allow = []
        self.run_probe(expect="none", arn=f"arn:aws:sts::{ACCT}:assumed-role/linkly-eks-node/i-0123", FAKE_ERROR=error)
        for check in ("sqs-own", "s3-write", "sqs-other-environment", "s3-other-environment"):
            self.assertIn(check, self.failed())

    def test_impostor_identity_unknown_is_not_a_pass(self):
        self.allow = []
        self.run_probe(expect="none", FAKE_STS_ERROR='Could not connect to the endpoint URL: "https://sts.eu-west-2.amazonaws.com/"')
        self.assertIn("identity", self.failed())

    def test_impostor_without_credentials_passes(self):
        self.allow = []
        r = self.run_probe(expect="none", arn="", AWS_CONTAINER_CREDENTIALS_FULL_URI=None, FAKE_NOCREDS="1")
        self.assertEqual(self.failed(), [], r)

    def test_impostor_with_the_service_role_fails(self):
        self.run_probe(expect="none")
        self.assertIn("identity", self.failed())
        self.assertIn("sqs-own", self.failed())
        self.assertIn("s3-write", self.failed())


FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
if argv[:1] == ["--context"]:
    argv = argv[2:]
state_file = os.environ["FAKE_STATE"]
state = json.load(open(state_file))
state["calls"].append(" ".join(argv))
mode = state["mode"]
out = ""
rc = 0
if argv[:3] == ["create", "-f", "-"]:
    job = json.load(sys.stdin)
    state["jobs"][job["metadata"]["name"]] = job
elif argv[2:4] == ["get", "serviceaccount"]:
    rc = 1 if mode == "no-sa" else 0
elif argv[2:4] == ["get", "job"]:
    name = argv[4]
    n = state["polls"].get(name, 0)
    state["polls"][name] = n + 1
    uid = "uid-" + name if not (mode == "replaced" and n >= 1) else "other"
    status = {"conditions": []}
    if n >= 2 and mode != "hang":
        terminal = {"failed": ["Failed"], "deadline": ["Failed"], "contradictory": ["Complete", "Failed"]}.get(mode, ["Complete"])
        status["conditions"] = [{"type": t, "status": "True", "reason": "DeadlineExceeded" if mode == "deadline" else
                                 "BackoffLimitExceeded"} for t in terminal]
        if mode in ("failed", "deadline"):
            status["failed"] = 1
        elif mode == "contradictory":
            status.update(succeeded=1, failed=1)
        elif mode != "no-succeeded":
            status["succeeded"] = 1
    out = json.dumps({"metadata": {"uid": uid}, "status": status})
elif argv[2:4] == ["get", "pods"]:
    name = argv[5].split("=", 1)[1]
    phase = "Failed" if mode in ("failed", "pod-failed") else "Succeeded"
    pods = [{"metadata": {"name": name + "-x", "ownerReferences": [{"uid": "uid-" + name}]}, "status": {"phase": phase}},
            {"metadata": {"name": name + "-lookalike", "ownerReferences": [{"uid": "someone-else"}]},
             "status": {"phase": "Succeeded"}}]
    out = json.dumps({"items": pods})
elif argv[2] == "logs":
    role = "service" if "-service-" in argv[3] else "impostor"
    out = state["logs"][role]
elif argv[2:4] == ["delete", "job"]:
    state["jobs"].pop(argv[4], None)
json.dump(state, open(state_file, "w"))
print(out)
sys.exit(rc)
'''

# Every check eid-python-demo (dev and prod, queue and bucket) needs in dev.
SERVICE_CHECKS = ("static-keys", "identity", "pod-identity", "sqs-own", "sqs-other-environment", "sqs-other-service",
                  "s3-write", "s3-read", "s3-delete", "s3-other-environment", "s3-other-service", "s3-cleanup")
IMPOSTOR_CHECKS = ("static-keys", "identity", "sqs-own", "sqs-other-environment", "s3-write", "s3-other-environment")
SERVICE_OK = "\n".join(f"RESULT {c} pass ok" for c in SERVICE_CHECKS) + "\n"
IMPOSTOR_OK = "\n".join(f"RESULT {c} pass denied" for c in IMPOSTOR_CHECKS) + "\n"


def without(logs, check):
    return "".join(line + "\n" for line in logs.splitlines() if not line.startswith(f"RESULT {check} "))


class Driver(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.kubectl = os.path.join(self.tmp, "kubectl")
        with open(self.kubectl, "w") as fh:
            fh.write(FAKE_KUBECTL)
        os.chmod(self.kubectl, 0o755)
        # A copy of the scripts in a repository layout with its own request file,
        # so the tests do not depend on which services are requested in main.
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "scripts", "access-test"))
        os.makedirs(os.path.join(self.repo, "terraform", "resources", "services"))
        shutil.copy(DRIVER, os.path.join(self.repo, "scripts"))
        shutil.copy(PROBE, os.path.join(self.repo, "scripts", "access-test"))
        self.driver = os.path.join(self.repo, "scripts", "verify_service_access.py")
        self.write_request("eid-python-demo", REQUEST)

    def write_request(self, service, request):
        with open(os.path.join(self.repo, "terraform", "resources", "services", f"{service}.json"), "w") as fh:
            json.dump(request, fh)

    def run_driver(self, mode="ok", logs=None, service="eid-python-demo", env="dev", extra=()):
        self.state_file = os.path.join(self.tmp, "state.json")
        with open(self.state_file, "w") as fh:
            json.dump({"mode": mode, "calls": [], "jobs": {}, "polls": {},
                       "logs": logs or {"service": SERVICE_OK, "impostor": IMPOSTOR_OK}}, fh)
        md = os.path.join(self.tmp, "comment.md")
        p = subprocess.run([sys.executable, self.driver, "--service", service, "--env", env, "--kubectl", self.kubectl,
                            "--timeout", "1", "--poll-interval", "0", "--markdown", md, *extra],
                           capture_output=True, text=True, env={**os.environ, "FAKE_STATE": self.state_file})
        with open(self.state_file) as fh:
            self.state = json.load(fh)
        self.rc, self.stderr = p.returncode, p.stderr
        self.report = json.loads(p.stdout) if p.stdout.strip().startswith("{") else None
        self.markdown = ""
        if os.path.exists(md):
            with open(md) as fh:
                self.markdown = fh.read()
        return self.report

    def test_pass_and_jobs_deleted(self):
        r = self.run_driver()
        self.assertEqual(self.rc, 0, r)
        self.assertEqual(self.state["jobs"], {})
        self.assertEqual(r["request_issue"], 94)
        self.assertIn("**PASS**", self.markdown)
        self.assertIn("no messages were sent, received or deleted", self.markdown)

    def test_jobs_use_the_right_service_accounts_and_namespace(self):
        self.run_driver()
        created = [c for c in self.state["calls"] if c.startswith("create")]
        self.assertEqual(len(created), 2)
        deletes = [c for c in self.state["calls"] if c.startswith("-n growth-dev delete job")]
        self.assertEqual(len(deletes), 2)
        self.assertIn("-n growth-dev get serviceaccount eid-python-demo-service -o name", self.state["calls"])

    def test_reads_only_its_own_pod(self):
        self.run_driver()
        logs = [c for c in self.state["calls"] if " logs " in c]
        self.assertEqual(len(logs), 2)
        self.assertTrue(all("-lookalike" not in c for c in logs))

    def test_a_failed_check_fails_and_still_cleans_up(self):
        self.run_driver(logs={"service": SERVICE_OK.replace("sqs-own pass", "sqs-own fail"), "impostor": IMPOSTOR_OK})
        self.assertEqual(self.rc, 1)
        self.assertEqual(self.state["jobs"], {})

    def test_missing_checks_fail(self):
        self.run_driver(logs={"service": "RESULT identity pass ok\n", "impostor": IMPOSTOR_OK})
        self.assertEqual(self.rc, 1)
        self.assertIn("did not report", self.report["error"])

    def assert_fails_cleanly(self, text):
        self.assertEqual(self.rc, 1, self.report)
        self.assertEqual(self.report["result"], "fail")
        self.assertIn(text, self.report["error"])
        self.assertEqual(self.state["jobs"], {})
        self.assertIn("**FAIL**", self.markdown)

    # --- Job outcome (Eid's review of PR #105, first defect) ---------------
    def test_failed_job_with_passing_logs_fails(self):
        self.run_driver(mode="failed")
        self.assert_fails_cleanly("failed")
        self.assertIn("BackoffLimitExceeded", self.report["error"])
        self.assertEqual(len(self.report["jobs"]["service"]), len(SERVICE_CHECKS))  # results kept for the report

    def test_deadline_exceeded_job_fails(self):
        self.run_driver(mode="deadline")
        self.assert_fails_cleanly("DeadlineExceeded")

    def test_contradictory_job_conditions_fail(self):
        self.run_driver(mode="contradictory")
        self.assert_fails_cleanly("both Complete and Failed")

    def test_complete_without_a_succeeded_pod_count_fails(self):
        self.run_driver(mode="no-succeeded")
        self.assert_fails_cleanly("no completion evidence")

    def test_failed_pod_fails(self):
        self.run_driver(mode="pod-failed")
        self.assert_fails_cleanly("phase Failed")

    # --- required checks (Eid's review of PR #105, second defect) ----------
    def test_impostor_that_only_reports_identity_fails(self):
        self.run_driver(logs={"service": SERVICE_OK, "impostor": "RESULT identity pass ok\n"})
        self.assert_fails_cleanly("impostor Job did not report")
        for check in ("sqs-own", "s3-write", "sqs-other-environment", "s3-other-environment", "static-keys"):
            self.assertIn(check, self.report["error"])

    def test_every_required_check_is_needed(self):
        for role, logs, checks in (("service", SERVICE_OK, SERVICE_CHECKS), ("impostor", IMPOSTOR_OK, IMPOSTOR_CHECKS)):
            for check in checks:
                both = {"service": SERVICE_OK, "impostor": IMPOSTOR_OK, role: without(logs, check)}
                self.run_driver(logs=both)
                self.assertEqual(self.rc, 1, f"{role} without {check}")
                self.assertIn(f"{role} Job did not report ['{check}']", self.report["error"])

    def test_a_note_does_not_count_as_a_pass(self):
        self.run_driver(logs={"service": SERVICE_OK.replace("RESULT sqs-other-service pass", "RESULT sqs-other-service note"),
                              "impostor": IMPOSTOR_OK})
        self.assert_fails_cleanly("sqs-other-service")

    def test_failed_impostor_check_fails(self):
        self.run_driver(logs={"service": SERVICE_OK, "impostor": IMPOSTOR_OK.replace("s3-write pass", "s3-write fail")})
        self.assert_fails_cleanly("s3-write")

    def test_duplicate_or_contradictory_results_fail(self):
        for extra in ("RESULT sqs-own pass ok\n", "RESULT sqs-own fail allowed\n"):
            self.run_driver(logs={"service": SERVICE_OK, "impostor": IMPOSTOR_OK + extra})
            self.assert_fails_cleanly("more than once")

    def test_malformed_result_line_fails(self):
        self.run_driver(logs={"service": SERVICE_OK + "RESULT sqs-own maybe\n", "impostor": IMPOSTOR_OK})
        self.assert_fails_cleanly("malformed")

    def test_unexpected_check_fails(self):
        self.run_driver(logs={"service": SERVICE_OK, "impostor": IMPOSTOR_OK + "RESULT s3-read pass ok\n"})
        self.assert_fails_cleanly("unexpected")

    def test_cleanup_result_is_required(self):
        # TEAMBRAVO-117: object versions and delete markers must be removed by
        # the test itself; the lifecycle rule is only a backstop.
        self.run_driver(logs={"service": without(SERVICE_OK, "s3-cleanup"), "impostor": IMPOSTOR_OK})
        self.assert_fails_cleanly("did not report ['s3-cleanup']")

    def test_cleanup_failure_or_note_fails(self):
        for outcome in ("fail", "note"):
            self.run_driver(logs={"service": SERVICE_OK.replace("s3-cleanup pass", f"s3-cleanup {outcome}"),
                                  "impostor": IMPOSTOR_OK})
            self.assert_fails_cleanly("s3-cleanup")

    def test_queue_only_request_needs_no_cleanup_check(self):
        required, _ = vsa.required_checks(dict(REQUEST, bucket=False), "eid-python-demo", "dev")
        self.assertNotIn("s3-cleanup", required["service"])
        required, _ = vsa.required_checks(REQUEST, "eid-python-demo", "dev")
        self.assertIn("s3-cleanup", required["service"])
        self.assertNotIn("s3-cleanup", required["impostor"])

    def test_report_lists_the_required_matrix(self):
        r = self.run_driver()
        self.assertEqual(sorted(r["required"]["service"]), sorted(SERVICE_CHECKS))
        self.assertEqual(sorted(r["required"]["impostor"]), sorted(IMPOSTOR_CHECKS))
        self.assertEqual(r["not_applicable"], [])

    def test_required_matrix_comes_from_the_request(self):
        req = {"team": "growth", "environments": ["dev"], "queue": True, "bucket": False}
        required, skipped = vsa.required_checks(req, "orders", "dev")
        self.assertEqual(sorted(required["service"]), ["identity", "pod-identity", "s3-other-service", "sqs-other-service",
                                                       "sqs-own", "static-keys"])
        self.assertEqual(sorted(required["impostor"]), ["identity", "sqs-own", "static-keys"])
        self.assertTrue(any("sqs-other-environment" in s and "prod" in s for s in skipped), skipped)
        # The probe is given an input for every required check.
        for role, expect in (("service", "service"), ("impostor", "none")):
            env = vsa.probe_env(req, "orders", "dev", expect, PREFIX)
            for check in required[role]:
                needs = vsa.CHECK_INPUT.get(check)
                self.assertTrue(needs is None or needs in env, (role, check))

    def test_malformed_requests_create_nothing(self):
        for change in ({"environments": ["prod"]}, {"environments": "dev"}, {"queue": "true"}, {"bucket": None},
                       {"team": "Growth"}):
            self.write_request("eid-python-demo", {**REQUEST, **change})
            self.run_driver()
            self.assertEqual(self.rc, 2, change)
            self.assertFalse(any(c.startswith("create") for c in self.state["calls"]), change)

    def test_single_environment_request_lists_what_does_not_apply(self):
        self.write_request("eid-python-demo", {**REQUEST, "environments": ["dev"]})
        service = without(without(SERVICE_OK, "sqs-other-environment"), "s3-other-environment")
        impostor = without(without(IMPOSTOR_OK, "sqs-other-environment"), "s3-other-environment")
        r = self.run_driver(logs={"service": service, "impostor": impostor})
        self.assertEqual(self.rc, 0, r)
        self.assertEqual(len(r["not_applicable"]), 2)
        self.assertIn("Not applicable", self.markdown)

    def test_the_canary_service_cannot_be_verified_against_itself(self):
        self.run_driver(service="access-test")
        self.assertEqual(self.rc, 2)
        self.assertIn("cross-service canary", self.stderr)

    def test_job_timeout_fails_and_cleans_up(self):
        self.run_driver(mode="hang")
        self.assertEqual(self.rc, 1)
        self.assertIn("did not finish", self.report["error"])
        self.assertEqual(self.state["jobs"], {})

    def test_replaced_job_fails_and_cleans_up(self):
        self.run_driver(mode="replaced")
        self.assertEqual(self.rc, 1)
        self.assertIn("was replaced", self.report["error"])
        self.assertEqual(self.state["jobs"], {})

    def test_missing_service_account_creates_nothing(self):
        self.run_driver(mode="no-sa")
        self.assertEqual(self.rc, 1)
        self.assertFalse(any(c.startswith("create") for c in self.state["calls"]))

    def test_environment_not_in_the_request(self):
        self.run_driver(env="dev", service="no-such-service")
        self.assertEqual(self.rc, 2)

    def test_manifest_is_locked_down(self):
        env = vsa.probe_env({"team": "growth", "environments": ["dev", "prod"], "queue": True, "bucket": True},
                            "eid-python-demo", "dev", "service", PREFIX)
        self.assertEqual(env["OTHER_QUEUE_URL"], f"{Q}eid-python-demo-prod")
        self.assertEqual(env["CANARY_BUCKET"], f"linkly-access-test-dev-{ACCT}")
        job = vsa.job_manifest("j", "growth-dev", "default", env, "true")
        spec = job["spec"]["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertTrue(spec["securityContext"]["runAsNonRoot"])
        c = spec["containers"][0]
        self.assertFalse(c["securityContext"]["allowPrivilegeEscalation"])
        self.assertTrue(c["securityContext"]["readOnlyRootFilesystem"])
        self.assertIn("@sha256:", c["image"])
        self.assertEqual(job["spec"]["backoffLimit"], 0)
        self.assertLessEqual(job["spec"]["activeDeadlineSeconds"], 300)
        self.assertIn("ttlSecondsAfterFinished", job["spec"])



if __name__ == "__main__":
    unittest.main()
