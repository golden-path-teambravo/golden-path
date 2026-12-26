#!/usr/bin/env python3
"""Checks for the trusted Argo CD bootstrap (TEAMBRAVO-41, TEAMBRAVO-82, TEAMBRAVO-81).

Used by scripts/bootstrap-argocd.sh. Standard library only. Every check fails
closed: anything not explicitly allowed stops the bootstrap before it changes
the cluster.

Subcommands (FILE arguments are saved GitHub API responses; nothing here
uses the network):
  read-pin FILE                       print the pinned GitOps commit
  verify-commit REV COMMIT COMPARE PULLS
                                      check REV is a reviewed merge commit on main;
                                      print "<pr number> <author> <head sha>"
  verify-reviews AUTHOR HEAD REVIEWS  check an independent approval of HEAD
  list-dir DIR LISTING                print "<name> <blob sha>" for each manifest
  check-lock LOCK FOUND               check FOUND ("<blob sha> <path>" lines) is
                                      exactly the approved list in LOCK
  last-commit COMMITS                 print the newest commit in a commit list
  merged-prs PULLS                    print "<number> <author> <head> <merge sha>"
                                      for each pull request merged into main
  has-commit SHA COMMITS              check SHA is one of a pull request's commits
  blob-of CONTENTS SHA                check a contents response is a file with blob SHA
  blob-sha FILE SHA                   check FILE has git blob hash SHA
  sha256 FILE SHA                     check FILE has SHA-256 hash SHA
  check KIND REV IN OUT               check the kubectl JSON stream IN and write
                                      the approved objects to OUT as a List
  check-repo-secrets MODE LIST        check the Argo CD repository Secrets in LIST
                                      (kubectl get -o json, "-" for stdin); MODE is
                                      "before" (the bootstrap's Secrets may be absent)
                                      or "after" (both must be present)
KIND is one of: namespaces, applicationsets, projects.
"""

import base64
import hashlib
import json
import re
import sys

GITOPS_URL = "git@github.com:golden-path-teambravo/golden-path-gitops.git"
IN_CLUSTER = "https://kubernetes.default.svc"
SQUADS = ("links", "analytics", "accounts", "growth", "integrations", "mobile")
DEV_NAMESPACES = tuple(f"{s}-dev" for s in SQUADS)
PROD_NAMESPACES = tuple(f"{s}-prod" for s in SQUADS)
SQUAD_NAMESPACES = tuple(f"{s}-{e}" for s in SQUADS for e in ("dev", "prod"))
CHECK_ANNOTATION = "platform.linkly.internal/policy-check"
REVISION_ANNOTATION = "platform.linkly.internal/gitops-revision"
MANAGED_LABEL = "platform.linkly.internal/managed-by"
MANAGED_VALUE = "bootstrap-argocd"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?\.yaml$")
ADMIN_DIRS = ("platform/namespaces", "argocd/applicationsets")
LOCK_RE = re.compile(r"^([0-9a-f]{40}) ((?:%s)/[a-z0-9]([a-z0-9-]*[a-z0-9])?\.yaml)$"
                     % "|".join(re.escape(d) for d in ADMIN_DIRS))

# The squad-developer role may only grant these (group, resource) pairs and verbs.
ROLE_RESOURCES = {
    ("apps", "deployments"), ("apps", "replicasets"), ("apps", "statefulsets"),
    ("apps", "deployments/scale"), ("apps", "replicasets/scale"), ("apps", "statefulsets/scale"),
    ("batch", "jobs"), ("batch", "cronjobs"),
    ("", "services"), ("", "configmaps"), ("", "pods"), ("", "pods/log"),
    ("", "events"), ("", "pods/portforward"),
}
ROLE_VERBS = {"get", "list", "watch", "create", "update", "patch", "delete"}
PSA_KEYS = {f"pod-security.kubernetes.io/{m}{v}" for m in ("enforce", "warn", "audit") for v in ("", "-version")}
PSA_LEVELS = {"baseline", "restricted"}

# The two ApplicationSets and their environments (TEAMBRAVO-81). Each must be
# exactly the shape expected_applicationset_spec() builds for its environment.
APPSET_ENVS = {"dev-services": "dev", "prod-services": "prod"}
APPSET_SYNC_OPTIONS = ["CreateNamespace=false", "FailOnSharedResource=true"]

# Kubernetes and API versions Helm renders prod with (TEAMBRAVO-119). Argo CD
# uses these instead of asking the cluster, and the GitOps approval check
# renders every prod image with the same values, so a chart that chooses its
# image from .Capabilities renders the same image in CI as in prod. Must match
# argocd/applicationsets/prod-services.yaml in golden-path-gitops exactly.
# Update together with the EKS version (terraform/platform kubernetes_version).
PROD_HELM_KUBE_VERSION = "1.36.0"
PROD_HELM_API_VERSIONS = [
    "v1",
    "v1/Service",
    "v1/ServiceAccount",
    "apps/v1",
    "apps/v1/Deployment",
    "networking.k8s.io/v1",
    "networking.k8s.io/v1/Ingress",
]

# Exactly what the dev and prod projects may deploy: the kinds the shared chart creates.
SERVICE_KINDS = [
    {"group": "", "kind": "Service"},
    {"group": "", "kind": "ServiceAccount"},
    {"group": "apps", "kind": "Deployment"},
    {"group": "networking.k8s.io", "kind": "Ingress"},
]

# Shared platform monitoring configuration.
MONITORING_HELM_REPO = "https://prometheus-community.github.io/helm-charts"
MONITORING_CHART = "kube-prometheus-stack"
MONITORING_CHART_VERSION = "96.9.1"
MONITORING_VALUES_PATH = "platform/monitoring/values.yaml"

MONITORING_NAMESPACES = ("monitoring", "kube-system")

MONITORING_CLUSTER_KINDS = [
    {"group": "apiextensions.k8s.io", "kind": "CustomResourceDefinition"},
    {"group": "rbac.authorization.k8s.io", "kind": "ClusterRole"},
    {"group": "rbac.authorization.k8s.io", "kind": "ClusterRoleBinding"},
    {"group": "admissionregistration.k8s.io", "kind": "MutatingWebhookConfiguration"},
    {"group": "admissionregistration.k8s.io", "kind": "ValidatingWebhookConfiguration"},
]

MONITORING_NAMESPACE_KINDS = [
    {"group": "", "kind": "ConfigMap"},
    {"group": "", "kind": "Secret"},
    {"group": "", "kind": "Service"},
    {"group": "", "kind": "ServiceAccount"},
    {"group": "apps", "kind": "Deployment"},
    {"group": "apps", "kind": "DaemonSet"},
    {"group": "batch", "kind": "Job"},
    {"group": "rbac.authorization.k8s.io", "kind": "Role"},
    {"group": "rbac.authorization.k8s.io", "kind": "RoleBinding"},
    {"group": "monitoring.coreos.com", "kind": "Prometheus"},
    {"group": "monitoring.coreos.com", "kind": "Alertmanager"},
    {"group": "monitoring.coreos.com", "kind": "PrometheusRule"},
    {"group": "monitoring.coreos.com", "kind": "ServiceMonitor"},
]


class PolicyError(Exception):
    pass


def fail(msg):
    raise PolicyError(msg)


def need(cond, msg):
    if not cond:
        fail(msg)


def only_keys(obj, allowed, where):
    need(isinstance(obj, dict), f"{where}: must be a mapping")
    extra = sorted(set(obj) - set(allowed))
    need(not extra, f"{where}: field(s) not allowed: {', '.join(extra)}")


def json_values(text):
    """Every JSON value in text: one document, or several back to back."""
    dec, pos, values = json.JSONDecoder(), 0, []
    while True:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            return values
        value, pos = dec.raw_decode(text, pos)
        values.append(value)


def load_json(path):
    """Load a GitHub API response; pages from gh api --paginate are joined."""
    with open(path, encoding="utf-8") as f:
        values = json_values(f.read())
    need(values, f"{path}: empty response")
    if len(values) == 1:
        return values[0]
    need(all(isinstance(v, list) for v in values), f"{path}: unexpected response")
    return [item for v in values for item in v]


# ---------------------------------------------------------------- revision ---

def content_lines(path):
    """Non-empty lines that are not # comments."""
    with open(path, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]


def read_pin(path):
    lines = content_lines(path)
    need(len(lines) == 1, f"{path}: expected exactly one pinned commit, found {len(lines)}")
    need(SHA_RE.match(lines[0]), f"{path}: the pin must be a full 40-character lowercase commit SHA")
    print(lines[0])


def read_monitoring_lock(path):
    """Read the approved Git blob SHA for monitoring values."""
    lines = content_lines(path)

    need(
        len(lines) == 1,
        f"{path}: expected exactly one monitoring manifest",
    )

    fields = lines[0].split()

    need(
        len(fields) == 2,
        f"{path}: expected a Git blob SHA and file path",
    )

    blob, manifest = fields

    need(SHA_RE.fullmatch(blob), f"{path}: invalid Git blob SHA")
    need(
        manifest == MONITORING_VALUES_PATH,
        f"{path}: only {MONITORING_VALUES_PATH} is permitted",
    )

    print(blob)


def verify_commit(rev, commit_file, compare_file, pulls_file):
    need(SHA_RE.match(rev), "revision must be a full 40-character lowercase commit SHA")
    commit = load_json(commit_file)
    need(commit.get("sha") == rev, "GitHub does not know this exact commit")
    compare = load_json(compare_file)
    # compare/<rev>...main: "identical" or "ahead" means rev is on main.
    need(compare.get("status") in ("identical", "ahead"), "the commit is not on the GitOps main branch")
    merged = [
        p for p in load_json(pulls_file)
        if p.get("merged_at") and p.get("base", {}).get("ref") == "main"
        and p.get("merge_commit_sha") == rev
    ]
    need(len(merged) == 1, "the commit must be the merge commit of exactly one merged pull request into main")
    pr = merged[0]
    author, head = pr["user"]["login"], pr["head"]["sha"]
    need(SHA_RE.match(head), "pull request head is not a commit SHA")
    print(pr["number"], author, head)


def verify_reviews(author, head, reviews_file):
    latest = {}
    for r in load_json(reviews_file):
        user = (r.get("user") or {}).get("login")
        if user and r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user] = r  # the API lists reviews oldest first
    blocking = [u for u, r in latest.items() if r["state"] == "CHANGES_REQUESTED"]
    need(not blocking, f"changes are still requested by: {', '.join(sorted(blocking))}")
    approvers = [
        u for u, r in latest.items()
        if r["state"] == "APPROVED" and u != author and r.get("commit_id") == head
    ]
    need(approvers, "no approval of the final pull request commit by someone other than its author")
    print(" ".join(sorted(approvers)))


def merged_prs(pulls_file):
    found = 0
    for p in load_json(pulls_file):
        if p.get("merged_at") and (p.get("base") or {}).get("ref") == "main":
            head, merge = (p.get("head") or {}).get("sha", ""), p.get("merge_commit_sha") or ""
            need(SHA_RE.match(head) and SHA_RE.match(merge), f"pull request #{p.get('number')}: missing commit SHAs")
            print(int(p["number"]), p["user"]["login"], head, merge)
            found += 1
    need(found, "the commit is not part of any pull request merged into main")


def last_commit(commits_file):
    commits = load_json(commits_file)
    need(isinstance(commits, list) and commits, "no commit has changed this file")
    sha = commits[0].get("sha", "")
    need(SHA_RE.match(sha), "commit list has no SHA")
    print(sha)


def has_commit(sha, commits_file):
    need(any(c.get("sha") == sha for c in load_json(commits_file)),
         f"{sha} is not one of the pull request's commits")


def blob_of(contents_file, expected):
    c = load_json(contents_file)
    need(isinstance(c, dict) and c.get("type") == "file", "not a single file")
    need(c.get("sha") == expected, "the file differs from the version in the approved pull request")


# --------------------------------------------------------------- downloads ---

def list_dir(directory, listing_file):
    listing = load_json(listing_file)
    need(isinstance(listing, list), f"{directory}: not a directory")
    names = []
    for e in listing:
        name, etype = e.get("name", ""), e.get("type")
        need(e.get("path") == f"{directory}/{name}", f"{directory}: unexpected path {e.get('path')!r}")
        if name == "README.md" and etype == "file":
            continue
        need(etype == "file", f"{directory}/{name}: only plain files are allowed (found {etype})")
        need(NAME_RE.match(name), f"{directory}/{name}: only lowercase *.yaml files are allowed")
        need(SHA_RE.match(e.get("sha", "")), f"{directory}/{name}: missing blob SHA")
        names.append((name, e["sha"]))
    need(names, f"{directory}: no manifests found")
    for name, sha in sorted(names):
        print(name, sha)


def check_lock(lock_file, found_file):
    def parse(path, what):
        entries = {}
        for line in content_lines(path):
            m = LOCK_RE.match(line)
            need(m, f"{what}: malformed line {line!r}")
            need(m.group(2) not in entries, f"{what}: {m.group(2)} is listed twice")
            entries[m.group(2)] = m.group(1)
        return entries
    approved, found = parse(lock_file, "approved list"), parse(found_file, "pinned commit")
    need(approved, "no approved admin manifests are listed in kubernetes/argocd/gitops-admin-manifests")
    problems = [f"not approved: {p}" for p in sorted(set(found) - set(approved))]
    problems += [f"missing: {p}" for p in sorted(set(approved) - set(found))]
    problems += [f"content differs: {p}" for p in sorted(set(found) & set(approved)) if found[p] != approved[p]]
    need(not problems, "the pinned commit does not match the approved list: " + "; ".join(problems))
    print(f"{len(found)} admin manifest(s) match the approved list")


def blob_sha(path, expected):
    with open(path, "rb") as f:
        data = f.read()
    got = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    need(got == expected, f"{path}: content does not match the reviewed commit")


def sha256(path, expected):
    with open(path, "rb") as f:
        got = hashlib.sha256(f.read()).hexdigest()
    need(got == expected, f"{path}: SHA-256 {got} does not match the pinned {expected}")


# ------------------------------------------------------------------ policy ---

def read_objects(path):
    """Read kubectl's JSON output: one or more objects, or a List."""
    with open(path, encoding="utf-8") as f:
        objs = []
        for obj in json_values(f.read()):
            need(isinstance(obj, dict), "unexpected document")
            objs.extend(obj.get("items", []) if obj.get("kind") == "List" else [obj])
    need(objs, "no objects found")
    for o in objs:
        ann = o.get("metadata", {}).get("annotations") or {}
        need(ann.pop(CHECK_ANNOTATION, None) == "1", "object was not converted by the bootstrap")
        if not ann:
            o["metadata"].pop("annotations", None)
    return objs


def check_namespace(o):
    md = o["metadata"]
    name = md.get("name")
    need(name in SQUAD_NAMESPACES, f"Namespace {name!r} is not one of the 12 agreed squad namespaces")
    need("namespace" not in md, f"Namespace {name}: metadata.namespace is not allowed")
    squad, env = name.rsplit("-", 1)
    labels = md.get("labels") or {}
    need(labels.get("team") == squad and labels.get("environment") == env,
         f"Namespace {name}: labels team={squad} and environment={env} are required")
    for k, v in labels.items():
        if k.startswith("pod-security.kubernetes.io/"):
            need(k in PSA_KEYS, f"Namespace {name}: unknown Pod Security label {k}")
            if not k.endswith("-version"):
                need(v in PSA_LEVELS, f"Namespace {name}: {k} must be baseline or restricted")
    need(labels.get("pod-security.kubernetes.io/enforce") in PSA_LEVELS,
         f"Namespace {name}: pod-security.kubernetes.io/enforce must be baseline or restricted")
    only_keys(o, {"apiVersion", "kind", "metadata"}, f"Namespace {name}")


def check_cluster_role(o):
    md = o["metadata"]
    need(md.get("name") == "squad-developer", f"ClusterRole {md.get('name')!r}: only squad-developer is allowed")
    need("aggregationRule" not in o, "ClusterRole squad-developer: aggregationRule is not allowed")
    for k in (md.get("labels") or {}):
        need(not k.startswith("rbac.authorization.k8s.io/aggregate-to-"),
             f"ClusterRole squad-developer: label {k} would merge it into a built-in role")
    only_keys(o, {"apiVersion", "kind", "metadata", "rules"}, "ClusterRole squad-developer")
    for i, rule in enumerate(o.get("rules") or []):
        where = f"ClusterRole squad-developer rule {i + 1}"
        only_keys(rule, {"apiGroups", "resources", "verbs"}, where)
        need(rule.get("apiGroups") and rule.get("resources"), f"{where}: apiGroups and resources are required")
        verbs = set(rule.get("verbs") or [])
        need(verbs and verbs <= ROLE_VERBS, f"{where}: verbs must be a subset of {sorted(ROLE_VERBS)}")
        for g in rule.get("apiGroups") or []:
            for r in rule.get("resources") or []:
                need((g, r) in ROLE_RESOURCES, f"{where}: {r!r} in group {g!r} is not allowed")


def check_role_binding(o):
    md = o["metadata"]
    ns = md.get("namespace")
    need(ns in DEV_NAMESPACES, f"RoleBinding {md.get('name')!r}: namespace {ns!r} is not a squad dev namespace")
    squad = ns[: -len("-dev")]
    where = f"RoleBinding {ns}/{md.get('name')}"
    only_keys(o, {"apiVersion", "kind", "metadata", "roleRef", "subjects"}, where)
    need(o.get("roleRef") == {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "squad-developer"},
         f"{where}: roleRef must be ClusterRole squad-developer")
    need(o.get("subjects") == [{"kind": "Group", "name": f"{squad}-developers", "apiGroup": "rbac.authorization.k8s.io"}],
         f"{where}: the only subject must be Group {squad}-developers")


def check_namespaces(objs):
    seen = set()
    for o in objs:
        kind = o.get("kind")
        key = (kind, o["metadata"].get("namespace"), o["metadata"].get("name"))
        need(key not in seen, f"duplicate object {key}")
        seen.add(key)
        if kind == "Namespace" and o.get("apiVersion") == "v1":
            check_namespace(o)
        elif kind == "ClusterRole" and o.get("apiVersion") == "rbac.authorization.k8s.io/v1":
            check_cluster_role(o)
        elif kind == "RoleBinding" and o.get("apiVersion") == "rbac.authorization.k8s.io/v1":
            check_role_binding(o)
        else:
            fail(f"{kind} {o['metadata'].get('name')!r}: only Namespaces, the squad-developer ClusterRole and squad RoleBindings are allowed")


def check_source(src, where):
    need(src.get("repoURL") == GITOPS_URL, f"{where}: repoURL must be the GitOps repository")
    need(src.get("targetRevision") == "main", f"{where}: targetRevision must be main")
    if "ref" in src:
        only_keys(src, {"repoURL", "targetRevision", "ref"}, where)
        return
    only_keys(src, {"repoURL", "targetRevision", "path", "helm"}, where)
    need(src.get("path") == "charts/service", f"{where}: path must be charts/service")
    helm = src.get("helm") or {}
    # kubeVersion and apiVersions are allowed only with the exact pinned prod
    # values; expected_applicationset_spec() checks that below.
    only_keys(helm, {"releaseName", "valueFiles", "kubeVersion", "apiVersions"}, f"{where}.helm")
    for vf in helm.get("valueFiles") or []:
        # .path.path is the generator's directory, which is always under services/.
        need(vf.startswith(("$values/services/", "$values/{{ .path.path }}/"))
             and "://" not in vf and ".." not in vf,
             f"{where}: value file {vf!r} must come from services/ in the GitOps repository")


def expected_applicationset_spec(env):
    """The approved ApplicationSet spec for env (dev or prod).

    Applications are named <squad>-<service>-<env>, in project <env> and
    namespace <squad>-<env>, with the service folder as the Helm release name
    and only that environment's values file. The generator lists the six squad
    folders, so no other folder name can become a namespace or an Application
    name. Dev syncs automatically with self-heal. Prod syncs automatically
    without self-heal (TEAMBRAVO-119): the gate is the required independent
    approval check before merge, and a manual fix in prod is reported as drift,
    not reverted. Pruning is never automatic, and FailOnSharedResource stops a
    sync that would take over another Application's resource. Prod renders
    with the pinned Kubernetes and API versions (PROD_HELM_KUBE_VERSION,
    PROD_HELM_API_VERSIONS); dev asks the cluster as before.
    """
    squad, basename, path = "{{ index .path.segments 1 }}", "{{ .path.basename }}", "{{ .path.path }}"
    source = {"repoURL": GITOPS_URL, "targetRevision": "main"}
    sync = {"syncOptions": list(APPSET_SYNC_OPTIONS)}
    sync["automated"] = {"enabled": True, "selfHeal": env == "dev", "prune": False}
    helm = {"releaseName": basename, "valueFiles": [f"$values/{path}/values-{env}.yaml"]}
    if env == "prod":
        helm["kubeVersion"] = PROD_HELM_KUBE_VERSION
        helm["apiVersions"] = list(PROD_HELM_API_VERSIONS)
    return {
        "goTemplate": True,
        "goTemplateOptions": ["missingkey=error"],
        "generators": [{"git": {
            "repoURL": GITOPS_URL, "revision": "main",
            "files": [{"path": f"services/{s}/*/values-{env}.yaml"} for s in SQUADS],
        }}],
        "syncPolicy": {"applicationsSync": "create-update", "preserveResourcesOnDeletion": True},
        "template": {
            "metadata": {"name": f"{squad}-{basename}-{env}", "labels": {"team": squad, "environment": env}},
            "spec": {
                "project": env,
                "sources": [
                    dict(source, path="charts/service", helm=helm),
                    dict(source, ref="values"),
                ],
                "destination": {"server": IN_CLUSTER, "namespace": f"{squad}-{env}"},
                "syncPolicy": sync,
            },
        },
    }


def differences(got, want, where=""):
    """Paths at which got differs from want, for a readable refusal."""
    if isinstance(got, dict) and isinstance(want, dict):
        out = []
        for k in sorted(set(got) | set(want), key=str):
            if k not in got or k not in want:
                out.append(f"{where}.{k}")
            else:
                out += differences(got[k], want[k], f"{where}.{k}")
        return out
    if isinstance(got, list) and isinstance(want, list) and len(got) == len(want):
        return [d for i, (g, w) in enumerate(zip(got, want)) for d in differences(g, w, f"{where}[{i}]")]
    return [] if got == want else [where or "."]


def check_applicationset(o, rev):
    md = o["metadata"]
    name = md.get("name")
    where = f"ApplicationSet {name}"
    need(o.get("apiVersion") == "argoproj.io/v1alpha1", f"{where}: unexpected apiVersion")
    need(md.get("namespace") == "argocd", f"{where}: must be in namespace argocd")
    need(not md.get("finalizers"), f"{where}: finalizers are not allowed")
    only_keys(md, {"name", "namespace", "labels", "annotations"}, f"{where}.metadata")
    only_keys(o, {"apiVersion", "kind", "metadata", "spec"}, where)
    spec = o.get("spec") or {}
    only_keys(spec, {"goTemplate", "goTemplateOptions", "generators", "template", "syncPolicy"}, f"{where}.spec")
    need(spec.get("goTemplate") is True and "missingkey=error" in (spec.get("goTemplateOptions") or []),
         f"{where}: goTemplate with missingkey=error is required")
    need(spec.get("syncPolicy") == {"applicationsSync": "create-update", "preserveResourcesOnDeletion": True},
         f"{where}: syncPolicy must be applicationsSync create-update and preserveResourcesOnDeletion true")
    gens = spec.get("generators") or []
    need(gens, f"{where}: at least one generator is required")
    for i, g in enumerate(gens):
        gw = f"{where} generator {i + 1}"
        need(isinstance(g, dict) and list(g) == ["git"], f"{gw}: only the Git generator is allowed")
        git = g["git"]
        only_keys(git, {"repoURL", "revision", "files"}, gw)
        need(git.get("repoURL") == GITOPS_URL and git.get("revision") == "main",
             f"{gw}: must read the GitOps repository at main")
        files = git.get("files") or []
        need(files, f"{gw}: files are required")
        for f in files:
            only_keys(f, {"path"}, gw)
            need(f["path"].startswith("services/") and ".." not in f["path"], f"{gw}: paths must be under services/")
    tmpl = spec.get("template") or {}
    only_keys(tmpl, {"metadata", "spec"}, f"{where}.template")
    tmd = tmpl.get("metadata") or {}
    only_keys(tmd, {"name", "labels", "annotations"}, f"{where}.template.metadata")
    ts = tmpl.get("spec") or {}
    only_keys(ts, {"project", "source", "sources", "destination", "syncPolicy", "revisionHistoryLimit"},
              f"{where}.template.spec")
    # The environment comes from the ApplicationSet's fixed name, never from
    # anything a service author controls.
    env = APPSET_ENVS.get(name)
    need(env, f"{where}: only the ApplicationSets {', '.join(sorted(APPSET_ENVS))} are allowed")
    need(ts.get("project") == env, f"{where}: template project must be the fixed name {env}")
    sources = ts.get("sources") or ([ts["source"]] if "source" in ts else [])
    need(sources and not ("source" in ts and "sources" in ts), f"{where}: use either source or sources")
    for j, src in enumerate(sources):
        check_source(src, f"{where} source {j + 1}")
    dest = ts.get("destination") or {}
    only_keys(dest, {"server", "namespace"}, f"{where}.destination")
    need(dest.get("server") == IN_CLUSTER, f"{where}: destination must be the in-cluster server")
    need(str(dest.get("namespace", "")).endswith(f"-{env}"), f"{where}: destination namespace must be a -{env} namespace")
    sp = ts.get("syncPolicy") or {}
    only_keys(sp, {"automated", "syncOptions"}, f"{where}.syncPolicy")
    need("automated" in sp, f"{where}: automatic sync is required")
    auto = sp.get("automated") or {}
    only_keys(auto, {"enabled", "prune", "selfHeal"}, f"{where}.automated")
    need(auto.get("enabled", True) is True, f"{where}: automatic sync is required")
    need(auto.get("prune") is False, f"{where}: automatic pruning must stay disabled")
    if env == "dev":
        need(auto.get("selfHeal") is True, f"{where}: self-healing is required in dev")
    else:
        need(auto.get("selfHeal") is False,
             f"{where}: self-healing must stay off in prod, so a manual fix is reported and not overwritten")
    need(sp.get("syncOptions") == APPSET_SYNC_OPTIONS,
         f"{where}: sync options must be exactly {', '.join(APPSET_SYNC_OPTIONS)}")
    # Finally the whole spec must be exactly the approved shape, so nothing the
    # checks above do not name (paths, names, value files...) can differ.
    diff = differences(spec, expected_applicationset_spec(env), "spec")
    need(not diff, f"{where}: differs from the approved {env} ApplicationSet at {', '.join(diff[:5])}")
    stamp(o, rev)


def check_applicationsets(objs, rev):
    # Application names are <squad>-<service>-<env>; with no hyphen in a squad
    # name, two folders can never produce the same name.
    need(all(re.fullmatch(r"[a-z0-9]+", s) for s in SQUADS), "squad names must not contain hyphens")
    names = set()
    for o in objs:
        need(o.get("kind") == "ApplicationSet", f"{o.get('kind')} {o['metadata'].get('name')!r}: only ApplicationSets are allowed")
        need(o["metadata"].get("name") not in names, f"duplicate ApplicationSet {o['metadata'].get('name')}")
        names.add(o["metadata"].get("name"))
        check_applicationset(o, rev)
    need(names == set(APPSET_ENVS), f"the ApplicationSets {' and '.join(sorted(APPSET_ENVS))} are both required")


def check_projects(objs):
    want = {
        "default": {"sourceRepos": [], "destinations": [], "clusterResourceWhitelist": [], "namespaceResourceWhitelist": []},
        "dev": {
            "sourceRepos": [GITOPS_URL],
            "destinations": [{"server": IN_CLUSTER, "namespace": ns} for ns in DEV_NAMESPACES],
            "clusterResourceWhitelist": [],
            "namespaceResourceWhitelist": SERVICE_KINDS,
        },
        "prod": {
            "sourceRepos": [GITOPS_URL],
            "destinations": [{"server": IN_CLUSTER, "namespace": ns} for ns in PROD_NAMESPACES],
            "clusterResourceWhitelist": [],
            "namespaceResourceWhitelist": SERVICE_KINDS,
        },
        "monitoring": {
            "sourceRepos": [MONITORING_HELM_REPO, GITOPS_URL],
            "destinations": [
                {"server": IN_CLUSTER, "namespace": ns}
                for ns in MONITORING_NAMESPACES
            ],
            "clusterResourceWhitelist": MONITORING_CLUSTER_KINDS,
            "namespaceResourceWhitelist": MONITORING_NAMESPACE_KINDS,
        },
    }
    got = {}
    for o in objs:
        need(o.get("kind") == "AppProject" and o.get("apiVersion") == "argoproj.io/v1alpha1",
             f"{o.get('kind')}: only AppProjects are allowed here")
        md = o["metadata"]
        need(md.get("namespace") == "argocd", f"AppProject {md.get('name')}: must be in namespace argocd")
        name = md.get("name")
        need(
            name in want and name not in got,
            f"AppProject {name!r}: only default, dev, prod and monitoring are allowed",
        )
        spec = dict(o.get("spec") or {})
        spec.pop("description", None)
        norm = lambda v: sorted(json.dumps(x, sort_keys=True) for x in v)
        need(set(spec) == set(want[name]), f"AppProject {name}: unexpected fields {sorted(set(spec) ^ set(want[name]))}")
        for k, v in want[name].items():
            need(norm(spec[k]) == norm(v), f"AppProject {name}: {k} differs from the approved value")
        got[name] = o
    need(
        set(got) == set(want),
        "the default, dev, prod and monitoring AppProjects are all required",
    )

def check_monitoring_namespace(objs):
    """Accept only the dedicated platform monitoring namespace."""
    expected = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": "monitoring",
            "labels": {
                "team": "platform",
                "service": "monitoring",
                "environment": "shared",
                "cost-centre": "platform",
                "pod-security.kubernetes.io/enforce": "privileged",
            },
        },
    }

    need(len(objs) == 1, "exactly one monitoring namespace is required")
    need(
        objs[0] == expected,
        "monitoring namespace differs from the approved configuration",
    )

def check_monitoring_application(objs, rev):
    """Accept only the approved, pinned monitoring Application."""
    expected = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {
            "name": "monitoring",
            "namespace": "argocd",
        },
        "spec": {
            "project": "monitoring",
            "sources": [
                {
                    "repoURL": MONITORING_HELM_REPO,
                    "chart": MONITORING_CHART,
                    "targetRevision": MONITORING_CHART_VERSION,
                    "helm": {
                        "releaseName": "monitoring",
                        "skipTests": True,
                        "valueFiles": [
                            f"$values/{MONITORING_VALUES_PATH}",
                        ],
                    },
                },
                {
                    "repoURL": GITOPS_URL,
                    "targetRevision": rev,
                    "ref": "values",
                },
            ],
            "destination": {
                "server": IN_CLUSTER,
                "namespace": "monitoring",
            },
            "syncPolicy": {
                "automated": {
                    "enabled": True,
                    "selfHeal": True,
                    "prune": False,
                },
                "syncOptions": [
                    "CreateNamespace=false",
                    "FailOnSharedResource=true",
                    "ServerSideApply=true",
                ],
            },
        },
    }

    need(len(objs) == 1, "exactly one monitoring Application is required")
    need(
        objs[0] == expected,
        "monitoring Application differs from the approved configuration",
    )

# ------------------------------------------------------ repository Secrets ---

# One Secret per project, all for the GitOps repository and created by the
# bootstrap. Argo CD v3.6.6 picks the Secret whose project matches exactly, and
# falls back to an unscoped one. Credential templates (repo-creds) are matched
# by URL prefix and have no project at all. Either kind of extra Secret for
# the GitOps repository would let other projects use the deploy key, so the
# bootstrap stops instead of deleting it.
REPO_SECRETS = {
    "gitops-repo": "dev",
    "gitops-repo-prod": "prod",
    "gitops-repo-monitoring": "monitoring",
}
REPO_TYPES = ("repository", "repository-write")
CREDS_TYPES = ("repo-creds", "repo-write-creds")
SECRET_TYPE_LABEL = "argocd.argoproj.io/secret-type"


def repo_key(url):
    """Host and path of a Git URL, for comparison: scheme, user, .git and case ignored."""
    u = url.strip().lower()
    m = re.match(r"^[a-z][a-z0-9+.-]*://(.*)$", u)
    if m:
        u = m.group(1)
    elif re.match(r"^[^/@:]+@[^/:]+:", u):
        u = u.replace(":", "/", 1)
    u = u.split("@", 1)[1] if "@" in u.split("/", 1)[0] else u
    u = u.rstrip("/")
    return u[:-4] if u.endswith(".git") else u


def b64(value, where):
    need(isinstance(value, str), f"{where}: field is not a string")
    try:
        return base64.b64decode(value, validate=True).decode("utf-8")
    except ValueError:
        fail(f"{where}: field is not valid base64 text")


def shown(value):
    """A name or label value safe to print; anything else is not echoed."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?", value) else "(not a valid name)"


def check_repo_secrets(mode, listing):
    """Reads only each Secret's name, two labels, url and project. Other data,
    such as the private key, is never decoded, kept or printed. URLs and
    project values are never printed, and any unexpected error is reported
    without its message, which could quote the input."""
    try:
        _check_repo_secrets(mode, listing)
    except PolicyError:
        raise
    except Exception as e:  # noqa: BLE001 - deliberately broad, see above
        fail(f"could not read the repository Secrets ({e.__class__.__name__})")


def _check_repo_secrets(mode, listing):
    need(mode in ("before", "after"), "mode must be before or after")
    if listing == "-":
        doc = json.loads(sys.stdin.read())
    else:
        with open(listing, encoding="utf-8") as f:
            doc = json.load(f)
    need(isinstance(doc, dict) and doc.get("kind") in ("List", "SecretList")
         and isinstance(doc.get("items"), list), "expected a kubectl list of Secrets")
    gitops = repo_key(GITOPS_URL)
    seen = set()
    for item in doc["items"]:
        need(isinstance(item, dict) and item.get("kind", "Secret") == "Secret", "expected only Secrets")
        md = item.get("metadata") or {}
        need(isinstance(md, dict), "expected Secret metadata to be an object")
        labels = md.get("labels") or {}
        data = item.get("data") or {}
        need(isinstance(labels, dict) and isinstance(data, dict), "expected Secret labels and data to be objects")
        name = md.get("name", "")
        kind, managed = labels.get(SECRET_TYPE_LABEL, ""), labels.get(MANAGED_LABEL, "")
        where = f"Secret argocd/{shown(name)}"
        url, project = b64(data.get("url", ""), where), b64(data.get("project", ""), where)
        key = repo_key(url)
        if name in REPO_SECRETS:
            need(kind == "repository" and managed == MANAGED_VALUE,
                 f"{where} exists but was not created by the bootstrap as a repository Secret")
            need(key == gitops and url == GITOPS_URL, f"{where} is not for the GitOps repository")
            need(project == REPO_SECRETS[name],
                 f"{where} must be scoped to project {REPO_SECRETS[name]}, not {shown(project) if project else 'no project'}")
            seen.add(name)
        elif kind in REPO_TYPES:
            need(key != gitops, f"{where} also holds credentials for the GitOps repository "
                                f"({'no project' if not project else 'project ' + shown(project)}); remove it first")
        elif kind in CREDS_TYPES:
            need(key and not gitops.startswith(key),
                 f"{where} is a credential template that matches the GitOps repository; remove it first")
        else:
            fail(f"{where}: unexpected secret-type {shown(kind)}")
    if mode == "after":
        missing = sorted(set(REPO_SECRETS) - seen)
        need(not missing, f"repository Secret(s) missing after apply: {', '.join(missing)}")
    print(f"repository Secrets: {len(seen)} managed, {len(doc['items']) - len(seen)} other, none undermine project scoping")


def stamp(o, rev):
    md = o["metadata"]
    md.setdefault("labels", {})[MANAGED_LABEL] = MANAGED_VALUE
    if rev:
        md.setdefault("annotations", {})[REVISION_ANNOTATION] = rev


def check(kind, rev, in_file, out_file):
    need(SHA_RE.match(rev) or (kind == "projects" and rev == "-"), "revision must be a full commit SHA")
    objs = read_objects(in_file)
    for o in objs:
        need(isinstance(o.get("metadata"), dict) and o["metadata"].get("name"), "every object needs a name")
        need(not o["metadata"].get("generateName"), "generateName is not allowed")
    if kind == "namespaces":
        check_namespaces(objs)
        for o in objs:
            stamp(o, rev)
    elif kind == "applicationsets":
        check_applicationsets(objs, rev)
    elif kind == "projects":
        check_projects(objs)
        for o in objs:
            stamp(o, None)
    elif kind == "monitoring-namespace":
        check_monitoring_namespace(objs)
        stamp(objs[0], rev)
    elif kind == "monitoring-application":
        check_monitoring_application(objs, rev)
        stamp(objs[0], rev)
    else:
        fail(f"unknown kind {kind}")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump({"apiVersion": "v1", "kind": "List", "items": objs}, f, indent=1, sort_keys=True)
    print(f"{kind}: {len(objs)} object(s) approved")


def main(argv):
    cmds = {
        "read-monitoring-lock": (read_monitoring_lock, 1), "read-pin": (read_pin, 1), "verify-commit": (verify_commit, 4),
        "verify-reviews": (verify_reviews, 3), "list-dir": (list_dir, 2),
        "blob-sha": (blob_sha, 2), "sha256": (sha256, 2), "check": (check, 4),
        "check-lock": (check_lock, 2), "last-commit": (last_commit, 1),
        "merged-prs": (merged_prs, 1), "has-commit": (has_commit, 2), "blob-of": (blob_of, 2),
        "check-repo-secrets": (check_repo_secrets, 2),
    }
    if len(argv) < 2 or argv[1] not in cmds or len(argv) - 2 != cmds[argv[1]][1]:
        print(__doc__, file=sys.stderr)
        return 2
    # Plain \n line endings, so bash on Windows reads clean values.
    sys.stdout.reconfigure(newline="\n")
    try:
        cmds[argv[1]][0](*argv[2:])
    except PolicyError as e:
        print(f"policy: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"policy: could not check input: {e.__class__.__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
