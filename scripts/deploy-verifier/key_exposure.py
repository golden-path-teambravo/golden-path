#!/usr/bin/env python3
"""Who else could obtain the verifier App keys? Run by the bootstrap before it
stores them (TEAMBRAVO-116, 117).

  python3 key_exposure.py RBAC.json NAMESPACED.json PROJECTS.json [--accept ID,ID...]

RBAC.json        kubectl get clusterroles,clusterrolebindings -o json
NAMESPACED.json  kubectl -n deploy-verifier get roles,rolebindings -o json
PROJECTS.json    kubectl -n argocd get appprojects.argoproj.io -o json

A key can be obtained by anyone who can read Secrets in deploy-verifier, start
a workload there (and mount the Secret), exec or attach into its pods,
impersonate, or grant themselves those rights; and by any Argo CD AppProject
that can deploy cluster-wide RBAC or admission webhooks, or deploy into
deploy-verifier or kube-system. Each such finding has an ID. The bootstrap
stops unless every finding is either trusted by design (the Kubernetes and EKS
control plane, kube-system controllers, Argo CD itself) or accepted by the
platform owner with --accept. Exit 0 if nothing is left, 1 otherwise.
"""

import argparse
import json
import sys

NAMESPACE = "deploy-verifier"
SECRETS = {"deploy-verifier-app", "access-verifier-app"}
READ = {"get", "list", "watch", "*"}
WORKLOADS = {"pods", "deployments", "replicasets", "statefulsets", "daemonsets", "jobs", "cronjobs",
             "replicationcontrollers", "*"}
POD_ACCESS = {"pods/exec", "pods/attach", "pods/ephemeralcontainers", "*"}
DANGEROUS_VERBS = {"impersonate", "escalate", "bind"}
PRIVILEGED_GROUPS = {"", "*", "rbac.authorization.k8s.io", "authentication.k8s.io"}
CLUSTER_KINDS = {("rbac.authorization.k8s.io", "ClusterRoleBinding"), ("rbac.authorization.k8s.io", "ClusterRole"),
                 ("admissionregistration.k8s.io", "MutatingWebhookConfiguration"),
                 ("admissionregistration.k8s.io", "ValidatingWebhookConfiguration")}


def trusted(subject):
    """The control plane and Argo CD can already do anything in the cluster."""
    kind, name, ns = subject.get("kind"), subject.get("name", ""), subject.get("namespace", "")
    if kind == "ServiceAccount":
        return ns in ("kube-system", "argocd")
    if kind in ("User", "Group"):
        broad = name in ("system:authenticated", "system:unauthenticated") or name.startswith("system:serviceaccounts")
        return not broad and (name.startswith("system:") or name.startswith("eks:"))
    return False


def subject_id(subject):
    if subject.get("kind") == "ServiceAccount":
        return f"ServiceAccount:{subject.get('namespace', '')}/{subject.get('name', '')}"
    return f"{subject.get('kind')}:{subject.get('name', '')}"


def risky(rule):
    """What a rule lets someone do to the keys, or None."""
    groups, resources, verbs = set(rule.get("apiGroups") or []), set(rule.get("resources") or []), set(rule.get("verbs") or [])
    names = set(rule.get("resourceNames") or [])
    # impersonate, escalate and bind exist only in these groups; "*" includes them there.
    if verbs & DANGEROUS_VERBS or ("*" in verbs and "*" in resources and groups & PRIVILEGED_GROUPS):
        return "can impersonate, escalate or bind roles"
    core = groups & {"", "*"}
    if core and resources & {"secrets", "*"} and verbs & READ and (not names or names & SECRETS):
        return "can read the Secrets"
    if groups & {"", "apps", "batch", "*"} and resources & WORKLOADS and verbs & {"create", "*"}:
        return "can start a workload that mounts the Secrets"
    if core and resources & POD_ACCESS and verbs & {"create", "get", "*"}:
        return "can exec or attach into the runners' pods"
    return None


def rbac_findings(cluster, namespaced):
    roles = {("ClusterRole", o["metadata"]["name"]): o for o in cluster if o.get("kind") == "ClusterRole"}
    roles.update({("Role", o["metadata"]["name"]): o for o in namespaced if o.get("kind") == "Role"})
    bindings = [o for o in cluster if o.get("kind") == "ClusterRoleBinding"] + \
               [o for o in namespaced if o.get("kind") == "RoleBinding"]
    found = {}
    for b in bindings:
        ref = b.get("roleRef") or {}
        role = roles.get((ref.get("kind"), ref.get("name")))
        reasons = sorted({r for r in (risky(rule) for rule in (role or {}).get("rules") or []) if r})
        if not reasons:
            continue
        for subject in b.get("subjects") or []:
            if trusted(subject):
                continue
            where = f"{b['kind']} {b['metadata']['name']} -> {ref.get('kind')} {ref.get('name')}"
            found.setdefault(subject_id(subject), set()).add(f"{', '.join(reasons)} ({where})")
    return found


def project_findings(projects):
    found = {}
    for p in projects:
        name = p["metadata"]["name"]
        spec = p.get("spec") or {}
        reasons = set()
        for item in spec.get("clusterResourceWhitelist") or []:
            group, kind = item.get("group", ""), item.get("kind", "")
            if group == "*" or kind == "*" or (group, kind) in CLUSTER_KINDS:
                reasons.add(f"may create cluster-scoped {kind} ({group or 'core'})")
        for d in spec.get("destinations") or []:
            ns = d.get("namespace", "")
            if ns in ("*", NAMESPACE, "kube-system") or ns.endswith("*"):
                reasons.add(f"may deploy into namespace {ns}")
        if reasons:
            found[f"AppProject:{name}"] = reasons
    return found


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("rbac")
    ap.add_argument("namespaced")
    ap.add_argument("projects")
    ap.add_argument("--accept", default="", help="comma-separated finding IDs the platform owner has accepted")
    args = ap.parse_args(argv[1:])

    def items(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("items") or []
    found = rbac_findings(items(args.rbac), items(args.namespaced))
    found.update(project_findings(items(args.projects)))
    accepted = {a.strip() for a in args.accept.split(",") if a.strip()}
    open_findings = 0
    for fid in sorted(found):
        status = "accepted by the platform owner" if fid in accepted else "NOT ACCEPTED"
        open_findings += fid not in accepted
        print(f"{fid}: {status}")
        for reason in sorted(found[fid]):
            print(f"    {reason}")
    for fid in sorted(accepted - set(found)):
        print(f"{fid}: accepted, but no longer found (remove it from the acceptance list)")
    return 1 if open_findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
