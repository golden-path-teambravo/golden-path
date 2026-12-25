"""Tests for scripts/deploy-verifier/key_exposure.py: who else could obtain the App keys."""

import contextlib
import io
import json
import os
import tempfile
import unittest

from tests.deploy_verifier.test_run import load

ke = load("key_exposure")


def role(name, *rules, kind="ClusterRole"):
    return {"kind": kind, "metadata": {"name": name}, "rules": list(rules)}


def binding(name, role_name, *subjects, kind="ClusterRoleBinding", role_kind="ClusterRole"):
    return {"kind": kind, "metadata": {"name": name}, "roleRef": {"kind": role_kind, "name": role_name},
            "subjects": list(subjects)}


def sa(ns, name):
    return {"kind": "ServiceAccount", "namespace": ns, "name": name}


def rule(groups, resources, verbs, names=None):
    r = {"apiGroups": groups, "resources": resources, "verbs": verbs}
    if names:
        r["resourceNames"] = names
    return r


class RulesTest(unittest.TestCase):
    def test_what_reaches_the_keys(self):
        for r in (rule([""], ["secrets"], ["get"]), rule([""], ["secrets"], ["list"]), rule(["*"], ["*"], ["get"]),
                  rule([""], ["secrets"], ["get"], ["deploy-verifier-app"]), rule([""], ["pods"], ["create"]),
                  rule(["apps"], ["deployments"], ["create"]), rule(["batch"], ["cronjobs"], ["*"]),
                  rule([""], ["pods/exec"], ["create"]), rule([""], ["users"], ["impersonate"]),
                  rule(["rbac.authorization.k8s.io"], ["clusterroles"], ["escalate"]), rule(["*"], ["*"], ["*"])):
            self.assertIsNotNone(ke.risky(r), r)

    def test_what_does_not(self):
        for r in (rule([""], ["pods", "services"], ["get", "list"]), rule([""], ["secrets"], ["create"]),
                  rule([""], ["secrets"], ["get"], ["grafana-admin"]), rule(["apps"], ["deployments"], ["get", "patch"]),
                  rule(["monitoring.coreos.com"], ["*"], ["*"])):
            self.assertIsNone(ke.risky(r), r)

    def test_trusted_subjects(self):
        for s in (sa("kube-system", "replicaset-controller"), sa("argocd", "argocd-application-controller"),
                  {"kind": "User", "name": "system:kube-controller-manager"}, {"kind": "Group", "name": "system:masters"},
                  {"kind": "User", "name": "eks:addon-manager"}):
            self.assertTrue(ke.trusted(s), s)
        for s in (sa("monitoring", "kube-state-metrics"), sa("links-dev", "default"),
                  {"kind": "Group", "name": "system:authenticated"}, {"kind": "Group", "name": "system:serviceaccounts"},
                  {"kind": "Group", "name": "system:serviceaccounts:monitoring"}, {"kind": "User", "name": "alice"}):
            self.assertFalse(ke.trusted(s), s)


class FindingsTest(unittest.TestCase):
    def run_main(self, cluster, namespaced=(), projects=(), accept=""):
        d = tempfile.mkdtemp()
        paths = []
        for n, items in (("rbac", cluster), ("ns", namespaced), ("projects", projects)):
            paths.append(os.path.join(d, n + ".json"))
            with open(paths[-1], "w") as fh:
                json.dump({"items": list(items)}, fh)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ke.main(["key_exposure.py", *paths, "--accept", accept])
        return rc, out.getvalue()

    def test_cluster_wide_secret_reader_is_found(self):
        cluster = [role("ksm", rule([""], ["secrets"], ["list", "watch"])),
                   binding("ksm", "ksm", sa("monitoring", "kube-state-metrics"), sa("kube-system", "x"))]
        rc, out = self.run_main(cluster)
        self.assertEqual(rc, 1)
        self.assertIn("ServiceAccount:monitoring/kube-state-metrics: NOT ACCEPTED", out)
        self.assertIn("can read the Secrets (ClusterRoleBinding ksm -> ClusterRole ksm)", out)
        self.assertNotIn("kube-system/x", out)

    def test_namespaced_grants_in_deploy_verifier_count(self):
        ns = [role("debug", rule([""], ["pods/exec"], ["create"]), kind="Role"),
              binding("debug", "debug", {"kind": "User", "name": "alice"}, kind="RoleBinding", role_kind="Role"),
              binding("edit", "edit", {"kind": "Group", "name": "developers"}, kind="RoleBinding")]
        cluster = [role("edit", rule(["apps"], ["deployments"], ["create", "update"]))]
        rc, out = self.run_main(cluster, ns)
        self.assertEqual(rc, 1)
        self.assertIn("User:alice: NOT ACCEPTED", out)
        self.assertIn("Group:developers: NOT ACCEPTED", out)

    def test_projects_that_can_reach_the_keys(self):
        projects = [
            {"metadata": {"name": "monitoring"}, "spec": {
                "clusterResourceWhitelist": [{"group": "rbac.authorization.k8s.io", "kind": "ClusterRoleBinding"}],
                "destinations": [{"namespace": "monitoring"}, {"namespace": "kube-system"}]}},
            {"metadata": {"name": "dev"}, "spec": {"destinations": [{"namespace": "links-dev"}]}},
            {"metadata": {"name": "wide"}, "spec": {"destinations": [{"namespace": "*"}]}},
            {"metadata": {"name": "default"}, "spec": {}},
        ]
        rc, out = self.run_main([], projects=projects)
        self.assertIn("AppProject:monitoring: NOT ACCEPTED", out)
        self.assertIn("may create cluster-scoped ClusterRoleBinding", out)
        self.assertIn("may deploy into namespace kube-system", out)
        self.assertIn("AppProject:wide: NOT ACCEPTED", out)
        self.assertNotIn("AppProject:dev", out)
        self.assertNotIn("AppProject:default", out)

    def test_every_finding_must_be_accepted(self):
        cluster = [role("ksm", rule([""], ["secrets"], ["list"])), binding("ksm", "ksm", sa("monitoring", "ksm"))]
        projects = [{"metadata": {"name": "monitoring"}, "spec": {"destinations": [{"namespace": "kube-system"}]}}]
        self.assertEqual(self.run_main(cluster, projects=projects, accept="AppProject:monitoring")[0], 1)
        rc, out = self.run_main(cluster, projects=projects, accept="AppProject:monitoring, ServiceAccount:monitoring/ksm")
        self.assertEqual(rc, 0, out)
        self.assertIn("accepted by the platform owner", out)
        rc, out = self.run_main([], accept="AppProject:gone")
        self.assertEqual(rc, 0)
        self.assertIn("no longer found", out)

    def test_nothing_found(self):
        self.assertEqual(self.run_main([role("view", rule([""], ["pods"], ["get"])),
                                        binding("view", "view", sa("monitoring", "prometheus"))])[0], 0)


if __name__ == "__main__":
    unittest.main()
