"""Tests for scripts/bootstrap-deploy-verifier.sh (TEAMBRAVO-116, 117).

Run from the repository root (Linux; needs bash, git and openssl):
  python3 -m unittest discover -s tests/deploy_verifier -t .

aws and kubectl are stubs that record every call; the script runs in a copy
of the repository whose origin is a local bare repository. The App key is a
throwaway key generated for the test.
"""

import base64
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

from tests.deploy_verifier import fakes
from tests.deploy_verifier.test_run import REPO

FILES = [".gitignore", "scripts/bootstrap-deploy-verifier.sh", "scripts/verify_deployment.py", "scripts/verify_service_access.py",
         "scripts/verify_monitoring.py", "scripts/access-test/probe.sh"] + \
        [f"scripts/deploy-verifier/{f}" for f in ("run.py", "github_app.py", "install_tools.py", "render.py",
                                                  "requirements.txt", "key_exposure.py")]

AWS = r'''#!/usr/bin/env bash
echo "aws $*" >> "$CALLS"
case "$*" in
  "sts get-caller-identity --query Account --output text") echo 264724983119 ;;
  *"describe-cluster"*) echo ACTIVE ;;
  *"update-kubeconfig"*) : ;;
  *) echo "unexpected aws $*" >&2; exit 3 ;;
esac
'''

KUBECTL = r'''#!/usr/bin/env python3
import base64, json, os, sys
argv = sys.argv[1:]
with open(os.environ["CALLS"], "a") as fh:
    fh.write("kubectl " + json.dumps(argv) + "\n")
if argv[:1] == ["--context"]:
    argv = argv[2:]
ns = None
if argv[:1] == ["-n"]:
    ns, argv = argv[1], argv[2:]
if argv[:2] == ["get", "namespace"]:
    sys.exit(0 if argv[2] not in os.environ.get("MISSING_NS", "").split() else 1)
if argv[:3] == ["get", "configmap", "deploy-verifier-settings"]:
    if os.environ.get("INSTALLED_AT_EXISTING"):
        print(os.environ["INSTALLED_AT_EXISTING"]); sys.exit(0)
    sys.stderr.write("NotFound\n"); sys.exit(1)
if argv[:3] == ["get", "configmap", "deploy-verifier-progress"]:
    if os.environ.get("PROGRESS_EXISTS"):
        print("configmap/deploy-verifier-progress"); sys.exit(0)
    sys.stderr.write("NotFound\n"); sys.exit(1)
if argv[:3] == ["create", "configmap", "deploy-verifier-progress"]:
    sys.exit(0)
if argv[:2] == ["get", "clusterroles,clusterrolebindings"]:
    print(os.environ.get("FAKE_RBAC", '{"items": []}')); sys.exit(0)
if argv[:2] == ["get", "roles,rolebindings"]:
    print('{"items": []}'); sys.exit(0)
if argv[:2] == ["get", "appprojects.argoproj.io"]:
    print(os.environ.get("FAKE_PROJECTS", '{"items": []}')); sys.exit(0)
if argv[:3] == ["create", "secret", "generic"]:
    data = {}
    for a in argv:
        if a.startswith("--from-literal="):
            k, v = a.split("=", 2)[1:]
            data[k] = base64.b64encode(v.encode()).decode()
        if a.startswith("--from-file="):
            k, path = a.split("=", 2)[1:]
            data[k] = base64.b64encode(open(path, "rb").read()).decode()
    print(json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": argv[3], "namespace": ns}, "data": data}))
    sys.exit(0)
if argv[:1] == ["apply"]:
    path = argv[argv.index("-f") + 1]
    text = sys.stdin.read() if path == "-" else open(path).read()
    with open(os.environ["CALLS"] + ".applied", "a") as fh:
        fh.write(json.dumps(json.loads(text)) + "\n")
    sys.exit(0)
if argv[:2] == ["auth", "can-i"]:
    user = argv[2].split("=", 1)[1].rsplit(":", 1)[1]
    rest = " ".join(argv[3:])
    allowed = {("deploy-verifier", "list applications.argoproj.io -n argocd"), ("deploy-verifier", "get pods -n links-dev"),
               ("access-verifier", "create jobs.batch -n links-dev"),
               ("access-verifier", "list deployments.apps -n links-dev"),
               ("access-verifier", "get services/monitoring-kube-prometheus-prometheus -n monitoring"),
               ("access-verifier", "get services/http:monitoring-kube-prometheus-prometheus:9090 -n monitoring --subresource proxy"),
               ("deploy-verifier", "update configmap/deploy-verifier-progress -n deploy-verifier")}
    if os.environ.get("CAN_I_BROKEN"):
        allowed.add(("access-verifier", "get secrets -n deploy-verifier"))
    print("yes" if (user, rest) in allowed else "no")
    sys.exit(0 if (user, rest) in allowed else 1)
if argv[:2] == ["get", "validatingadmissionpolicybinding"]:
    sys.exit(0)
sys.stderr.write("unexpected kubectl %s\n" % argv)
sys.exit(3)
'''


class BootstrapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.mkdtemp()
        cls.key = os.path.join(cls.keys, "deploy.pem")
        cls.access_key = os.path.join(cls.keys, "access.pem")
        cls.pems = []
        for path in (cls.key, cls.access_key):
            subprocess.run(["openssl", "genrsa", "-out", path, "2048"], check=True, capture_output=True)
            os.chmod(path, 0o600)
            with open(path) as fh:
                cls.pems.append(fh.read())
        cls.pem, cls.access_pem = cls.pems

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.keys)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = os.path.join(self.tmp, "golden-path")
        for f in FILES:
            os.makedirs(os.path.dirname(os.path.join(self.repo, f)), exist_ok=True)
            shutil.copy(os.path.join(REPO, f), os.path.join(self.repo, f))
        fakes.git(self.repo, "init", "-q", "-b", "main")
        fakes.git(self.repo, "add", "-A")
        fakes.git(self.repo, "commit", "-q", "-m", "verifier")
        self.origin = os.path.join(self.tmp, "origin.git")
        fakes.git(self.tmp, "clone", "-q", "--bare", self.repo, self.origin)
        fakes.git(self.repo, "remote", "add", "origin", self.origin)
        self.bin = os.path.join(self.tmp, "bin")
        fakes.write_exec(os.path.join(self.bin, "aws"), AWS)
        fakes.write_exec(os.path.join(self.bin, "kubectl"), KUBECTL)
        self.calls = os.path.join(self.tmp, "calls")
        self.env = {"PATH": self.bin + os.pathsep + os.environ["PATH"], "HOME": self.tmp, "CALLS": self.calls,
                    "AWS_ACCOUNT_ID": "264724983119", "CLUSTER_NAME": "linkly-eks", "AWS_REGION": "eu-west-2",
                    "DEPLOY_VERIFIER_APP_ID": "424242", "DEPLOY_VERIFIER_KEY_FILE": self.key,
                    "ACCESS_VERIFIER_APP_ID": "434343", "ACCESS_VERIFIER_KEY_FILE": self.access_key}

    def run_script(self, **env):
        p = subprocess.run(["bash", os.path.join(self.repo, "scripts", "bootstrap-deploy-verifier.sh")],
                           capture_output=True, text=True, env={**self.env, **env}, cwd=self.tmp)
        out = p.stdout + p.stderr
        # The keys never reach the output or any command line.
        for pem in self.pems:
            body = "".join(pem.splitlines()[1:-1])
            for chunk in (body[:40], body[-40:], base64.b64encode(pem.encode()).decode()[:40]):
                self.assertNotIn(chunk, out)
                self.assertNotIn(chunk, self.read_calls())
        return p.returncode, out

    def read_calls(self):
        if not os.path.exists(self.calls):
            return ""
        with open(self.calls) as fh:
            return fh.read()

    def applied(self):
        with open(self.calls + ".applied") as fh:
            return [json.loads(line) for line in fh]

    def test_installs_and_stores_the_key(self):
        rc, out = self.run_script()
        self.assertEqual(rc, 0, out)
        manifests, deploy, access = self.applied()
        self.assertEqual(manifests["kind"], "List")
        commit = fakes.git(self.repo, "rev-parse", "HEAD")
        settings = next(o for o in manifests["items"] if o["metadata"]["name"] == "deploy-verifier-settings")
        self.assertEqual(settings["data"]["GOLDEN_PATH_COMMIT"], commit)
        self.assertEqual((settings["data"]["DEPLOY_VERIFIER_APP_ID"], settings["data"]["ACCESS_VERIFIER_APP_ID"]),
                         ("424242", "434343"))
        # One Secret per App, each with only that App's key.
        for secret, name, pem in ((deploy, "deploy-verifier-app", self.pem), (access, "access-verifier-app", self.access_pem)):
            self.assertEqual(secret["metadata"], {"name": name, "namespace": "deploy-verifier"})
            self.assertEqual(set(secret["data"]), {"private-key.pem"})
            self.assertEqual(base64.b64decode(secret["data"]["private-key.pem"]).decode(), pem)
        # The progress record is created once: never when it exists already.
        self.assertIn('"create", "configmap", "deploy-verifier-progress"', self.read_calls())
        # Server-side apply (no last-applied annotation), with the private kubeconfig and context.
        applies = [json.loads(line[len("kubectl "):]) for line in self.read_calls().splitlines()
                   if line.startswith("kubectl ") and '"apply"' in line]
        self.assertTrue(all("--server-side" in a and a[:2] == ["--context", "linkly-eks"] for a in applies))
        self.assertIn("--kubeconfig", self.read_calls())
        self.assertNotIn(os.path.join(self.tmp, ".kube"), self.read_calls())

    def test_keeps_the_first_installation_time(self):
        rc, out = self.run_script(INSTALLED_AT_EXISTING="1700000000")
        self.assertEqual(rc, 0, out)
        settings = next(o for o in self.applied()[0]["items"] if o["metadata"]["name"] == "deploy-verifier-settings")
        self.assertEqual(settings["data"]["INSTALLED_AT"], "1700000000")

    def assert_refused(self, message, **env):
        rc, out = self.run_script(**env)
        self.assertNotEqual(rc, 0)
        self.assertIn(message, out)
        return out

    def test_key_inside_a_repository_is_refused(self):
        inside = os.path.join(self.repo, "..", "golden-path", "app.pem")
        shutil.copy(self.key, inside)
        os.chmod(inside, 0o600)
        self.assert_refused("inside a Git working tree", DEPLOY_VERIFIER_KEY_FILE=inside)
        self.assertNotIn("aws ", self.read_calls())

    def test_readable_key_is_refused(self):
        loose = os.path.join(self.keys, "loose.pem")
        shutil.copy(self.key, loose)
        os.chmod(loose, 0o644)
        self.addCleanup(os.remove, loose)
        self.assert_refused("chmod 600", DEPLOY_VERIFIER_KEY_FILE=loose)
        self.assertEqual(self.read_calls(), "")

    def test_bad_key_is_refused_without_echo(self):
        bad = os.path.join(self.keys, "bad.pem")
        with open(bad, "w") as fh:
            fh.write("-----BEGIN PRIVATE KEY-----\nTUlTU0lOR0tFWU1BVEVSSUFMU0VDUkVU\n-----END PRIVATE KEY-----\n")
        os.chmod(bad, 0o600)
        self.addCleanup(os.remove, bad)
        out = self.assert_refused("not a usable RSA private key", DEPLOY_VERIFIER_KEY_FILE=bad)
        self.assertNotIn("TUlTU0lOR0tFWU1BVEVSSUFMU0VDUkVU", out)
        self.assertEqual(self.read_calls(), "")

    def test_progress_record_is_never_reset(self):
        rc, out = self.run_script(PROGRESS_EXISTS="1")
        self.assertEqual(rc, 0, out)
        self.assertNotIn('"create", "configmap"', self.read_calls())

    def test_one_app_for_both_runners_is_refused(self):
        self.assert_refused("must be separate GitHub Apps", ACCESS_VERIFIER_APP_ID="424242")
        self.assertEqual(self.read_calls(), "")
        copy = os.path.join(self.keys, "copy.pem")
        shutil.copy(self.key, copy)
        os.chmod(copy, 0o600)
        self.addCleanup(os.remove, copy)
        self.assert_refused("hold the same key", ACCESS_VERIFIER_KEY_FILE=copy)
        self.assertEqual(self.read_calls(), "")

    def test_others_who_could_obtain_the_keys_stop_the_install(self):
        rbac = json.dumps({"items": [
            {"kind": "ClusterRole", "metadata": {"name": "ksm"},
             "rules": [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["list", "watch"]}]},
            {"kind": "ClusterRoleBinding", "metadata": {"name": "ksm"},
             "roleRef": {"kind": "ClusterRole", "name": "ksm"},
             "subjects": [{"kind": "ServiceAccount", "name": "kube-state-metrics", "namespace": "monitoring"}]}]})
        projects = json.dumps({"items": [{"metadata": {"name": "monitoring"}, "spec": {
            "clusterResourceWhitelist": [{"group": "rbac.authorization.k8s.io", "kind": "ClusterRoleBinding"}],
            "destinations": [{"namespace": "kube-system"}]}}]})
        out = self.assert_refused("others could obtain the App keys", FAKE_RBAC=rbac, FAKE_PROJECTS=projects)
        self.assertIn("ServiceAccount:monitoring/kube-state-metrics: NOT ACCEPTED", out)
        self.assertIn("AppProject:monitoring: NOT ACCEPTED", out)
        self.assertFalse(os.path.exists(self.calls + ".applied"))  # nothing installed, no key stored
        # Accepting only one finding is not enough.
        self.assert_refused("others could obtain the App keys", FAKE_RBAC=rbac, FAKE_PROJECTS=projects,
                            DEPLOY_VERIFIER_ACCEPTED_EXPOSURE="AppProject:monitoring")
        rc, out = self.run_script(FAKE_RBAC=rbac, FAKE_PROJECTS=projects, DEPLOY_VERIFIER_ACCEPTED_EXPOSURE=
                                  "AppProject:monitoring,ServiceAccount:monitoring/kube-state-metrics")
        self.assertEqual(rc, 0, out)
        self.assertIn("ServiceAccount:monitoring/kube-state-metrics: accepted by the platform owner", out)

    def test_missing_settings_are_refused(self):
        for name in ("DEPLOY_VERIFIER_APP_ID", "DEPLOY_VERIFIER_KEY_FILE", "ACCESS_VERIFIER_APP_ID",
                     "ACCESS_VERIFIER_KEY_FILE", "AWS_ACCOUNT_ID"):
            env = dict(self.env)
            del env[name]
            p = subprocess.run(["bash", os.path.join(self.repo, "scripts", "bootstrap-deploy-verifier.sh")],
                               capture_output=True, text=True, env=env)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(name, p.stderr)
        self.assert_refused("must be a number", DEPLOY_VERIFIER_APP_ID="12ab")
        self.assert_refused("must be a number", ACCESS_VERIFIER_APP_ID="0x1")

    def test_uncommitted_code_is_refused(self):
        with open(os.path.join(self.repo, "scripts", "deploy-verifier", "run.py"), "a") as fh:
            fh.write("# local change\n")
        self.assert_refused("uncommitted changes")
        self.assertNotIn("aws ", self.read_calls())

    def test_unreviewed_commit_is_refused(self):
        with open(os.path.join(self.repo, "notes.txt"), "w") as fh:
            fh.write("x\n")
        fakes.git(self.repo, "add", "notes.txt")
        fakes.git(self.repo, "commit", "-q", "-m", "local only")
        self.assert_refused("is not on origin/main")
        self.assertNotIn("aws ", self.read_calls())

    def test_wrong_account_or_missing_namespaces_change_nothing(self):
        self.assert_refused("expected 111111111111", AWS_ACCOUNT_ID="111111111111")
        self.assert_refused("namespace growth-prod does not exist", MISSING_NS="growth-prod")
        self.assertFalse(os.path.exists(self.calls + ".applied"))

    def test_unexpected_access_stops(self):
        self.assert_refused("expected 'no' for access-verifier can-i get secrets", CAN_I_BROKEN="1")


if __name__ == "__main__":
    unittest.main()
