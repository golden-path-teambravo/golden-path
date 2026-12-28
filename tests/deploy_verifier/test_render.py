"""Tests for scripts/deploy-verifier/render.py and install_tools.py (TEAMBRAVO-116, 117).

Run from the repository root:
  python3 -m unittest discover -s tests/deploy_verifier -t .

The rendered RBAC and admission guard are also checked against a real API
server by tests/deploy_verifier/cluster_check.py.
"""

import hashlib
import io
import json
import os
import re
import tempfile
import unittest
from unittest import mock

from tests.deploy_verifier.test_run import REPO, load

render = load("render")
install_tools = load("install_tools")
COMMIT = "0" * 40


def worktree(commit, path):
    with open(os.path.join(REPO, path), encoding="utf-8") as fh:
        return fh.read()


DEPLOY_APP, ACCESS_APP = "111111", "222222"


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = render.render(COMMIT, 1_800_000_000, DEPLOY_APP, ACCESS_APP, reader=worktree)["items"]

    def kind(self, kind):
        return [o for o in self.items if o["kind"] == kind]

    def one(self, kind, name):
        (o,) = [o for o in self.kind(kind) if o["metadata"]["name"] == name]
        return o

    def test_no_secret_and_no_cluster_wide_grant(self):
        self.assertEqual(self.kind("Secret"), [])
        self.assertEqual(self.kind("ClusterRoleBinding"), [])

    def test_rbac_never_reaches_secrets_or_wildcards(self):
        for o in self.kind("ClusterRole") + self.kind("Role"):
            for rule in o["rules"]:
                self.assertNotIn("secrets", rule["resources"], o["metadata"]["name"])
                self.assertNotIn("*", rule["resources"] + rule["verbs"] + rule["apiGroups"], o["metadata"]["name"])
                self.assertFalse({"escalate", "bind", "impersonate"} & set(rule["verbs"]))

    def bindings_for(self, sa):
        return [b for b in self.kind("RoleBinding")
                if b["subjects"] == [{"kind": "ServiceAccount", "name": sa, "namespace": "deploy-verifier"}]]

    def rules_of(self, binding):
        ref = binding["roleRef"]
        if ref["kind"] == "ClusterRole":
            return self.one("ClusterRole", ref["name"])["rules"]
        return self.one("Role", ref["name"])["rules"]

    def test_deploy_runner_is_read_only(self):
        squads = set(render.SQUAD_NAMESPACES)
        bindings = self.bindings_for("deploy-verifier")
        self.assertEqual({b["metadata"]["namespace"] for b in bindings}, squads | {"argocd", "traefik", "deploy-verifier"})
        for b in bindings:
            for rule in self.rules_of(b):
                writes = set(rule["verbs"]) - {"get", "list"}
                if writes:
                    self.assertEqual(b["metadata"]["namespace"], "deploy-verifier")
                    self.assertIn(rule["resources"], (["leases"], ["configmaps"]))
                if rule["resources"] == ["configmaps"]:
                    # Only its progress record, by name; never the code or settings.
                    self.assertEqual((rule["resourceNames"], rule["verbs"]), ([render.PROGRESS], ["get", "update"]))

    def test_access_runner_only_runs_jobs_in_squad_namespaces(self):
        bindings = self.bindings_for("access-verifier")
        jobs = [b for b in bindings if b["roleRef"]["name"] == "access-verifier-jobs"]
        self.assertEqual(sorted(b["metadata"]["namespace"] for b in jobs), sorted(render.SQUAD_NAMESPACES))
        self.assertEqual({b["metadata"]["namespace"] for b in bindings} - set(render.SQUAD_NAMESPACES),
                         {"deploy-verifier", "monitoring"})
        rules = self.one("ClusterRole", "access-verifier-jobs")["rules"]
        self.assertEqual(rules[0], {"apiGroups": ["batch"], "resources": ["jobs"],
                                    "verbs": ["create", "get", "list", "delete"]})
        for rule in rules[1:]:
            self.assertEqual(set(rule["verbs"]) - {"get", "list"}, set())

    def test_access_runner_can_read_deployments(self):
        rules = self.one("ClusterRole", "access-verifier-jobs")["rules"]
        self.assertIn(
            {"apiGroups": ["apps"], "resources": ["deployments"],
             "verbs": ["get", "list"]},
            rules,
        )

    def test_monitoring_access_is_read_only_and_named(self):
        role = self.one("Role", "access-verifier-monitoring")
        self.assertEqual(role["metadata"]["namespace"], "monitoring")
        self.assertEqual(role["rules"], [
            {"apiGroups": [""], "resources": ["services"],
             "resourceNames": ["monitoring-kube-prometheus-prometheus"],
             "verbs": ["get"]},
            {"apiGroups": [""], "resources": ["services/proxy"],
             "resourceNames": ["http:monitoring-kube-prometheus-prometheus:9090"],
             "verbs": ["get"]},
        ])

    def test_leases_by_name(self):
        for sa, lease in (("deploy-verifier", "deploy-check"), ("access-verifier", "access-check")):
            rules = self.one("Role", f"{sa}-lease")["rules"]
            self.assertEqual(rules[1]["resourceNames"], [lease])
            self.assertEqual(rules[0]["verbs"], ["create"])

    def test_namespace_is_restricted(self):
        ns = self.one("Namespace", "deploy-verifier")
        self.assertEqual(ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")

    def test_cronjobs(self):
        for name, sa, deadline, key in (("deploy-check", "deploy-verifier", 240, "deploy-verifier-app"),
                                        ("access-check", "access-verifier", 840, "access-verifier-app")):
            cj = self.one("CronJob", name)
            self.assertEqual(cj["spec"]["concurrencyPolicy"], "Forbid")
            job = cj["spec"]["jobTemplate"]["spec"]
            self.assertEqual((job["backoffLimit"], job["activeDeadlineSeconds"]), (0, deadline))
            pod = job["template"]["spec"]
            self.assertEqual(pod["serviceAccountName"], sa)
            for c in pod["containers"] + pod["initContainers"]:
                self.assertRegex(c["image"], r"@sha256:[0-9a-f]{64}$")
                self.assertEqual(c["securityContext"]["readOnlyRootFilesystem"], True)
                self.assertEqual(c["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertEqual(pod["securityContext"]["runAsNonRoot"], True)
            # Each runner mounts its own App's key and nothing else.
            (secret,) = [v for v in pod["volumes"] if "secret" in v or "projected" in v]
            self.assertEqual((secret["secret"]["secretName"], secret["secret"]["defaultMode"]), (key, 0o440))
            self.assertEqual(secret["secret"]["items"], [{"key": "private-key.pem", "path": "private-key.pem"}])
            # Only the runner mounts the key; the init container that downloads tools does not.
            self.assertFalse(any(m["name"] == "github-app" for m in pod["initContainers"][0]["volumeMounts"]))
            self.assertFalse(any("hostPath" in v for v in pod["volumes"]))

    def test_access_check_waits_longer_than_its_jobs(self):
        run = load("run")
        self.assertGreater(840, run.ACCESS_START_BUDGET + 2 * run.ACCESS_TIMEOUT + 60)
        self.assertGreaterEqual(run.LEASE_SECONDS["access"], 840)
        self.assertGreaterEqual(run.LEASE_SECONDS["deploy"], 240)
        self.assertGreater(240, run.RUN_BUDGET + 45)
        self.assertGreater(run.RUN_BUDGET - run.LOOKUP_BUDGET, run.MIN_ATTEMPT)

    def test_code_comes_from_the_commit(self):
        cm = self.one("ConfigMap", "deploy-verifier-code")
        self.assertEqual(set(cm["data"]), {p.replace("/", "__") for p in render.CODE})
        for p in render.CODE:
            self.assertEqual(cm["data"][p.replace("/", "__")], worktree(COMMIT, p))
        settings = self.one("ConfigMap", "deploy-verifier-settings")["data"]
        self.assertEqual(settings, {"INSTALLED_AT": "1800000000", "GOLDEN_PATH_COMMIT": COMMIT,
                                    "GITOPS_REPO": render.GITOPS_REPO, "PLATFORM_REPO": render.PLATFORM_REPO,
                                    "DEPLOY_VERIFIER_APP_ID": DEPLOY_APP, "ACCESS_VERIFIER_APP_ID": ACCESS_APP})
        # The runner imports nothing else from the repository.
        for p in render.CODE:
            if p.endswith(".py"):
                for m in re.findall(r"^(?:import|from) (\w+)", worktree(COMMIT, p), re.M):
                    self.assertIn(m, {"argparse", "base64", "datetime", "hashlib", "json", "math", "os", "pathlib", "re", "secrets",
                                      "shutil", "subprocess", "sys", "tempfile", "time", "urllib", "yaml",
                                      "github_app"}, f"{p} imports {m}")

    def test_guard_uses_the_runner_constants(self):
        vsa = render.vsa
        policy = self.one("ValidatingAdmissionPolicy", "access-verifier-jobs")
        text = str(policy)
        self.assertIn(vsa.IMAGE, text)
        self.assertEqual(policy["spec"]["failurePolicy"], "Fail")
        (cond,) = policy["spec"]["matchConditions"]
        self.assertEqual(cond["expression"],
                         'request.userInfo.username == "system:serviceaccount:deploy-verifier:access-verifier"')
        for name in ("access-verifier-jobs", "access-verifier-job-deletes", "access-test-label-reserved"):
            binding = self.one("ValidatingAdmissionPolicyBinding", name)
            self.assertEqual(binding["spec"], {"policyName": name, "validationActions": ["Deny"]})
        # The exact committed script, as a CEL list literal, with every $ doubled: Kubernetes turns
        # $$ back into $ when it runs the command, so the shell gets the committed script unchanged.
        probe = worktree(COMMIT, "scripts/access-test/probe.sh").replace("$", "$$")
        commands = [v["expression"] for v in policy["spec"]["validations"] if "variables.c.command ==" in v["expression"]]
        self.assertEqual(commands, ["has(variables.c.command) && variables.c.command == "
                                    + json.dumps(["/bin/sh", "-c", probe])])


    def test_separate_apps_are_required(self):
        for deploy, access in ((DEPLOY_APP, DEPLOY_APP), ("", ACCESS_APP), (DEPLOY_APP, "12a"), ("0", ACCESS_APP)):
            with self.assertRaises(SystemExit):
                render.render(COMMIT, 1_800_000_000, deploy, access, reader=worktree)

    def test_label_is_reserved_for_the_access_runner(self):
        policy = self.one("ValidatingAdmissionPolicy", "access-test-label-reserved")
        self.assertEqual(policy["spec"]["failurePolicy"], "Fail")
        (cond,) = policy["spec"]["matchConditions"]
        self.assertEqual(cond["expression"],
                         'request.userInfo.username != "system:serviceaccount:deploy-verifier:access-verifier"')
        self.assertEqual(policy["spec"]["matchConstraints"]["resourceRules"][0]["operations"], ["CREATE", "UPDATE"])


class InstallToolsTest(unittest.TestCase):
    def opener(self, data):
        return lambda url, timeout: io.BytesIO(data)

    def test_installs_only_a_matching_download(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "kubectl")
            install_tools.fetch("https://x", hashlib.sha256(b"ok").hexdigest(), dest, opener=self.opener(b"ok"))
            with open(dest, "rb") as fh:
                self.assertEqual(fh.read(), b"ok")
            self.assertEqual(os.stat(dest).st_mode & 0o777, 0o555)
            other = os.path.join(d, "other")
            with self.assertRaises(SystemExit):
                install_tools.fetch("https://x", hashlib.sha256(b"ok").hexdigest(), other, opener=self.opener(b"bad"))
            self.assertEqual(sorted(os.listdir(d)), ["kubectl"])

    def test_pip_needs_hashes_and_failures_stop(self):
        with tempfile.TemporaryDirectory() as d:
            good = hashlib.sha256(b"k").hexdigest()
            calls = []
            with mock.patch.object(install_tools, "KUBECTL_SHA256", good):
                rc = install_tools.main(["x", d], opener=self.opener(b"k"),
                                        run=lambda argv: calls.append(argv) or mock.Mock(returncode=1))
            self.assertEqual(rc, 1)
            (argv,) = calls
            for flag in ("--require-hashes", "--no-deps", "--only-binary"):
                self.assertIn(flag, argv)

    def test_pins(self):
        self.assertRegex(install_tools.KUBECTL_SHA256, r"^[0-9a-f]{64}$")
        self.assertIn("/v1.36.8/bin/linux/amd64/kubectl", install_tools.KUBECTL_URL)
        with open(install_tools.REQUIREMENTS) as fh:
            lines = [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
        self.assertEqual(lines[0], "pyyaml==6.0.3 \\")
        self.assertRegex(lines[1], r"^--hash=sha256:[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
