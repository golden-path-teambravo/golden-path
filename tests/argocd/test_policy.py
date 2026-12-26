"""Positive and adversarial tests for scripts/argocd_admin_policy.py.

Inputs are converted with the real `kubectl annotate --local`, exactly as the
bootstrap does, then checked. Run through tests/argocd/run.sh, or directly:
  python3 test_policy.py REPO_ROOT GITOPS_TREE [PRE81_TREE]
GITOPS_TREE is the golden-path-gitops tree under test (the pinned commit, or a
candidate tree while a pin is pending). PRE81_TREE, if given, is the last pin
before TEAMBRAVO-81, used to show that its dev ApplicationSet is refused.
"""
import base64, copy, json, os, subprocess, sys, tempfile
import yaml

REPO, GITOPS = sys.argv[1:3]
PINNED = sys.argv[3] if len(sys.argv) > 3 else None
NSDIR = os.path.join(GITOPS, "platform", "namespaces")
POLICY = os.path.join(REPO, "scripts", "argocd_admin_policy.py")
TMP = tempfile.mkdtemp()
ENV = dict(os.environ, KUBECONFIG=os.path.join(TMP, "none"))
REV = "a" * 40
results = []


def run(args, stdin=None):
    p = subprocess.run([sys.executable, POLICY] + args, capture_output=True, text=True, input=stdin)
    return p.returncode, (p.stdout + p.stderr).strip()


def convert(docs_by_file):
    out = os.path.join(TMP, "raw.json")
    with open(out, "w", encoding="utf-8") as fo:
        for i, docs in enumerate(docs_by_file):
            f = os.path.join(TMP, f"in{i}.yaml")
            with open(f, "w", encoding="utf-8") as fi:
                yaml.safe_dump_all(docs, fi, sort_keys=False)
            p = subprocess.run(["kubectl", "annotate", "--local", "-f", f, "-o", "json",
                                "platform.linkly.internal/policy-check=1"],
                               capture_output=True, text=True, env=ENV)
            if p.returncode:
                return None, p.stderr.strip()
            fo.write(p.stdout)
    return out, ""


def check(kind, docs_by_file, rev=REV):
    raw, err = convert(docs_by_file)
    if raw is None:
        return 1, "kubectl: " + err
    return run(["check", kind, rev, raw, os.path.join(TMP, "out.json")])


def expect(name, ok, got):
    code, msg = got
    passed = (code == 0) == ok
    results.append(passed)
    print(f"{'PASS' if passed else 'FAIL'}  {'accept' if ok else 'reject'}  {name}" + ("" if passed else f"\n      -> {msg}"))
    if passed and not ok:
        print(f"      ({msg.splitlines()[-1][:150]})")


def load(path):
    with open(path, encoding="utf-8") as f:
        return [d for d in yaml.safe_load_all(f) if d]


# ---------------------------------------------------------------- inputs ---
ns_files = sorted(f for f in os.listdir(NSDIR) if f.endswith(".yaml"))
NS = [load(os.path.join(NSDIR, f)) for f in ns_files]
APPSET = load(os.path.join(GITOPS, "argocd/applicationsets/dev-services.yaml"))
PRODSET = load(os.path.join(GITOPS, "argocd/applicationsets/prod-services.yaml"))
PROJ = [
    load(os.path.join(REPO, "kubernetes/argocd/projects", f))
    for f in ("default.yaml", "dev.yaml", "prod.yaml", "monitoring.yaml")
]

MON_DIR = os.path.join(REPO, "kubernetes/argocd/monitoring")
MON_NS = load(os.path.join(MON_DIR, "namespace.yaml"))
MON_APP = load(os.path.join(MON_DIR, "application.yaml"))

with open(os.path.join(MON_DIR, "gitops-revision"), encoding="utf-8") as f:
    MON_REV = next(
        line.strip() for line in f
        if line.strip() and not line.lstrip().startswith("#")
    )

# --------------------------------------------------------------- positive ---
print("== positive")
expect(f"PR #2 platform/namespaces ({len(ns_files)} files)", True, check("namespaces", NS))
out = json.load(open(os.path.join(TMP, "out.json")))
stamped = all(o["metadata"]["labels"]["platform.linkly.internal/managed-by"] == "bootstrap-argocd"
              and o["metadata"]["annotations"]["platform.linkly.internal/gitops-revision"] == REV
              and "platform.linkly.internal/policy-check" not in o["metadata"]["annotations"]
              for o in out["items"])
expect(f"namespaces output: {len(out['items'])} objects stamped, marker removed", True, (0 if stamped else 1, ""))
expect("dev-services and prod-services ApplicationSets", True, check("applicationsets", [APPSET, PRODSET]))
out = json.load(open(os.path.join(TMP, "out.json")))
expect("ApplicationSet output stamped", True,
       (0 if all(o["metadata"]["annotations"]["platform.linkly.internal/gitops-revision"] == REV for o in out["items"]) else 1, ""))
# TEAMBRAVO-81, from #51: each bad prod set is checked next to the approved dev
# set, so the refusal is for the change and not for a missing ApplicationSet.
for description, mutate in [
    ("automatic prod sync", lambda s: s["template"]["spec"]["syncPolicy"].update(
        {"automated": {"prune": False, "selfHeal": True}})),
    ("wrong project", lambda s: s["template"]["spec"].update({"project": "dev"})),
    ("wrong namespace", lambda s: s["template"]["spec"]["destination"].update(
        {"namespace": "links-dev"})),
    ("unapproved service path", lambda s: s["generators"][0]["git"]["files"].append(
        {"path": "services/*/*/values-prod.yaml"})),
    ("namespace creation", lambda s: s["template"]["spec"]["syncPolicy"]["syncOptions"].append(
        "CreateNamespace=true")),
    ("missing shared-resource protection", lambda s: s["template"]["spec"]["syncPolicy"]["syncOptions"].remove(
        "FailOnSharedResource=true")),
]:
    modified = copy.deepcopy(PRODSET)
    mutate(modified[0]["spec"])
    expect(f"prod: {description}", False, check("applicationsets", [APPSET, modified]))

expect("default, dev, prod and monitoring AppProjects", True,
       check("projects", PROJ, "-"))

proj_out = json.load(open(os.path.join(TMP, "out.json")))

expect("projects output has exactly default, dev, prod and monitoring", True,
       (0 if sorted(o["metadata"]["name"] for o in proj_out["items"])
        == ["default", "dev", "monitoring", "prod"] else 1, ""))

# The prod project, written out independently of the policy's own constants.
GITOPS_URL = "git@github.com:golden-path-teambravo/golden-path-gitops.git"
SQUADS = ["links", "analytics", "accounts", "growth", "integrations", "mobile"]
KINDS = {("apps", "Deployment"), ("", "Service"), ("", "ServiceAccount"), ("networking.k8s.io", "Ingress")}
prod = next(o for o in proj_out["items"] if o["metadata"]["name"] == "prod")["spec"]
expect("prod: only the GitOps repository", True, (0 if prod["sourceRepos"] == [GITOPS_URL] else 1, prod["sourceRepos"]))
expect("prod: only the six <squad>-prod namespaces, in-cluster", True,
       (0 if sorted((d["server"], d["namespace"]) for d in prod["destinations"])
        == sorted(("https://kubernetes.default.svc", f"{s}-prod") for s in SQUADS)
        and all(set(d) == {"server", "namespace"} for d in prod["destinations"]) else 1, prod["destinations"]))
expect("prod: only the four namespaced kinds, nothing cluster-scoped", True,
       (0 if {(k["group"], k["kind"]) for k in prod["namespaceResourceWhitelist"]} == KINDS
        and len(prod["namespaceResourceWhitelist"]) == 4 and prod["clusterResourceWhitelist"] == [] else 1, ""))
expect("prod: no other settings (roles, windows, blacklists...)", True,
       (0 if set(prod) == {"description", "sourceRepos", "destinations", "clusterResourceWhitelist", "namespaceResourceWhitelist"} else 1, sorted(prod)))
expect("projects output has no revision annotation", True,
       (0 if all("platform.linkly.internal/gitops-revision" not in (o["metadata"].get("annotations") or {}) for o in proj_out["items"]) else 1, ""))


# --------------------------------------------------------- ApplicationSet ---
def aset(mut):
    d = copy.deepcopy(APPSET)
    mut(d[0])
    return check("applicationsets", [d, PRODSET])


def setp(path, value):
    def m(o):
        cur = o
        for k in path[:-1]:
            cur = cur[k]
        cur[path[-1]] = value
    return m


def delp(path):
    def m(o):
        cur = o
        for k in path[:-1]:
            cur = cur[k]
        del cur[path[-1]]
    return m


T = ["spec", "template", "spec"]
SRC0 = T + ["sources", 0]
print("== ApplicationSet adversarial")
gen = lambda g: setp(["spec", "generators"], [g])
for name, mut in [
    ("scmProvider generator", gen({"scmProvider": {"github": {"organization": "x"}}})),
    ("pullRequest generator", gen({"pullRequest": {"github": {"owner": "x", "repo": "y"}}})),
    ("plugin generator", gen({"plugin": {"configMapRef": {"name": "x"}}})),
    ("list generator", gen({"list": {"elements": [{"a": "b"}]}})),
    ("cluster generator", gen({"clusters": {}})),
    ("matrix generator", gen({"matrix": {"generators": [{"list": {"elements": []}}]}})),
    ("git generator plus a second key", gen({"git": APPSET[0]["spec"]["generators"][0]["git"], "list": {"elements": []}})),
    ("git generator with its own template", setp(["spec", "generators", 0, "git", "template"], {"spec": {"project": "default"}})),
    ("git generator with values", setp(["spec", "generators", 0, "git", "values"], {"x": "y"})),
    ("git generator directories", setp(["spec", "generators", 0, "git"], {"repoURL": APPSET[0]["spec"]["generators"][0]["git"]["repoURL"], "revision": "main", "directories": [{"path": "*"}]})),
    ("git generator on another repository", setp(["spec", "generators", 0, "git", "repoURL"], "https://github.com/evil/repo.git")),
    ("git generator on a branch", setp(["spec", "generators", 0, "git", "revision"], "feature")),
    ("git generator path outside services/", setp(["spec", "generators", 0, "git", "files"], [{"path": "argocd/**"}])),
    ("git generator path with ..", setp(["spec", "generators", 0, "git", "files"], [{"path": "services/../platform/*.yaml"}])),
    ("templatePatch", setp(["spec", "templatePatch"], "spec: {project: default}")),
    ("strategy (progressive sync)", setp(["spec", "strategy"], {"type": "RollingSync"})),
    ("ignoreApplicationDifferences", setp(["spec", "ignoreApplicationDifferences"], [{"jsonPointers": ["/spec"]}])),
    ("goTemplate off", setp(["spec", "goTemplate"], False)),
    ("missingkey=error removed", setp(["spec", "goTemplateOptions"], [])),
    ("syncPolicy removed", delp(["spec", "syncPolicy"])),
    ("applicationsSync sync", setp(["spec", "syncPolicy", "applicationsSync"], "sync")),
    ("applicationsSync create-delete", setp(["spec", "syncPolicy", "applicationsSync"], "create-delete")),
    ("preserveResourcesOnDeletion false", setp(["spec", "syncPolicy", "preserveResourcesOnDeletion"], False)),
    ("preserveResourcesOnDeletion missing", delp(["spec", "syncPolicy", "preserveResourcesOnDeletion"])),
    ("finalizer on the ApplicationSet", setp(["metadata", "finalizers"], ["resources-finalizer.argocd.argoproj.io"])),
    ("finalizer in the template", setp(["spec", "template", "metadata", "finalizers"], ["resources-finalizer.argocd.argoproj.io"])),
    ("project default", setp(T + ["project"], "default")),
    ("project templated", setp(T + ["project"], "{{ index .path.segments 1 }}")),
    ("dev set with project prod", setp(T + ["project"], "prod")),
    ("destination a -prod namespace", setp(T + ["destination", "namespace"], "{{ index .path.segments 1 }}-prod")),
    ("prune true", setp(T + ["syncPolicy", "automated", "prune"], True)),
    ("prune missing", delp(T + ["syncPolicy", "automated", "prune"])),
    ("selfHeal false", setp(T + ["syncPolicy", "automated", "selfHeal"], False)),
    ("automated sync disabled", setp(T + ["syncPolicy", "automated", "enabled"], False)),
    ("allowEmpty", setp(T + ["syncPolicy", "automated", "allowEmpty"], True)),
    ("missing shared-resource protection", setp(T + ["syncPolicy", "syncOptions"], ["CreateNamespace=false"])),
    ("missing namespace protection", setp(T + ["syncPolicy", "syncOptions"], ["FailOnSharedResource=true"])),
    ("shared-resource protection disabled", setp(T + ["syncPolicy", "syncOptions"], ["CreateNamespace=false", "FailOnSharedResource=false"])),
    ("CreateNamespace=true", setp(T + ["syncPolicy", "syncOptions"], ["CreateNamespace=true"])),
    ("ServerSideApply/Replace sync options", setp(T + ["syncPolicy", "syncOptions"], ["Replace=true"])),
    ("managedNamespaceMetadata", setp(T + ["syncPolicy", "managedNamespaceMetadata"], {"labels": {"pod-security.kubernetes.io/enforce": "privileged"}})),
    ("retry/other syncPolicy field", setp(T + ["syncPolicy", "retry"], {"limit": 1})),
    ("ignoreDifferences", setp(T + ["ignoreDifferences"], [{"kind": "Deployment", "jsonPointers": ["/spec"]}])),
    ("destination kube-system", setp(T + ["destination", "namespace"], "kube-system")),
    ("destination remote cluster", setp(T + ["destination", "server"], "https://evil.example")),
    ("destination by name", setp(T + ["destination", "name"], "in-cluster")),
    ("source from another repository", setp(SRC0 + ["repoURL"], "https://github.com/evil/charts.git")),
    ("source on a branch", setp(SRC0 + ["targetRevision"], "feature")),
    ("source chart path changed", setp(SRC0 + ["path"], "charts/other")),
    ("Helm chart from a Helm repository", setp(SRC0, {"repoURL": "https://charts.example", "chart": "x", "targetRevision": "1.0.0"})),
    ("inline Helm valuesObject", setp(SRC0 + ["helm", "valuesObject"], {"securityContext": {"privileged": True}})),
    ("inline Helm values", setp(SRC0 + ["helm", "values"], "x: 1")),
    ("Helm parameters", setp(SRC0 + ["helm", "parameters"], [{"name": "image.repository", "value": "evil"}])),
    ("remote value file", setp(SRC0 + ["helm", "valueFiles"], ["https://evil.example/values.yaml"])),
    ("value file outside services/", setp(SRC0 + ["helm", "valueFiles"], ["$values/platform/x.yaml"])),
    ("value file with ..", setp(SRC0 + ["helm", "valueFiles"], ["$values/services/../platform/x.yaml"])),
    ("kustomize/plugin source", setp(SRC0 + ["plugin"], {"name": "x"})),
    ("source and sources both", setp(T + ["source"], APPSET[0]["spec"]["template"]["spec"]["sources"][1])),
    ("Application kind in folder", setp(["kind"], "Application")),
    ("namespace other than argocd", setp(["metadata", "namespace"], "links-dev")),
]:
    expect(name, False, aset(mut))

print("== ApplicationSet folder contents")
other = lambda kind, extra: [{"apiVersion": "argoproj.io/v1alpha1" if kind in ("AppProject", "Application") else "v1", "kind": kind,
                              "metadata": {"name": "x", "namespace": "argocd"}, **extra}]
expect("AppProject in applicationsets", False, check("applicationsets", [APPSET, PRODSET, other("AppProject", {"spec": {}})]))
expect("Secret in applicationsets", False, check("applicationsets", [APPSET, PRODSET, other("Secret", {"stringData": {"a": "b"}})]))
expect("Application in applicationsets", False, check("applicationsets", [APPSET, PRODSET, other("Application", {"spec": {}})]))
expect("ClusterRoleBinding in applicationsets", False, check("applicationsets", [APPSET, PRODSET, [{"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding", "metadata": {"name": "x"}, "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cluster-admin"}, "subjects": []}]]))
expect("duplicate ApplicationSet name", False, check("applicationsets", [APPSET, APPSET, PRODSET]))
gn = copy.deepcopy(APPSET); del gn[0]["metadata"]["name"]; gn[0]["metadata"]["generateName"] = "x-"
expect("generateName", False, check("applicationsets", [gn]))
expect("invalid revision argument", False, check("applicationsets", [APPSET], "main"))
bad = os.path.join(TMP, "unmarked.json")
json.dump({"apiVersion": "v1", "kind": "List", "items": APPSET}, open(bad, "w"))
expect("input not converted by the bootstrap (no marker)", False, run(["check", "applicationsets", REV, bad, os.path.join(TMP, "o.json")]))
with open(os.path.join(TMP, "badyaml.yaml"), "w") as f:
    f.write("kind: ApplicationSet\nmetadata: [unclosed\n")
p = subprocess.run(["kubectl", "annotate", "--local", "-f", os.path.join(TMP, "badyaml.yaml"), "-o", "json", "a=1"], capture_output=True, text=True, env=ENV)
expect("malformed YAML stops kubectl", False, (p.returncode, p.stderr))


# ------------------------------------------ TEAMBRAVO-81: dev and prod sets ---
print("== TEAMBRAVO-81 ApplicationSet profiles")
SQUAD_LIST = ["links", "analytics", "accounts", "growth", "integrations", "mobile"]
expect("prod-services listed before dev-services", True, check("applicationsets", [PRODSET, APPSET]))
out = {o["metadata"]["name"]: o["spec"] for o in json.load(open(os.path.join(TMP, "out.json")))["items"]}
P_T = out["prod-services"]["template"]
D_T = out["dev-services"]["template"]
expect("prod: Applications <squad>-<service>-prod in project prod and <squad>-prod", True,
       (0 if P_T["metadata"]["name"] == "{{ index .path.segments 1 }}-{{ .path.basename }}-prod" and P_T["spec"]["project"] == "prod"
        and P_T["spec"]["destination"]["namespace"] == "{{ index .path.segments 1 }}-prod" else 1, ""))
expect("prod: reads only values-prod.yaml in the six squad folders", True,
       (0 if [f["path"] for f in out["prod-services"]["generators"][0]["git"]["files"]] == [f"services/{q}/*/values-prod.yaml" for q in SQUAD_LIST]
        and P_T["spec"]["sources"][0]["helm"]["valueFiles"] == ["$values/{{ .path.path }}/values-prod.yaml"] else 1, ""))
expect("prod: automatic sync without self-heal, FailOnSharedResource, no pruning (TEAMBRAVO-119)", True,
       (0 if P_T["spec"]["syncPolicy"] == {"automated": {"enabled": True, "selfHeal": False, "prune": False},
                                           "syncOptions": ["CreateNamespace=false", "FailOnSharedResource=true"]} else 1, P_T["spec"]["syncPolicy"]))
expect("prod: Helm renders with the pinned Kubernetes and API versions (TEAMBRAVO-119)", True,
       (0 if P_T["spec"]["sources"][0]["helm"].get("kubeVersion") == "1.36.0"
        and "apps/v1/Deployment" in P_T["spec"]["sources"][0]["helm"].get("apiVersions", []) else 1,
        P_T["spec"]["sources"][0]["helm"]))
expect("dev: names, release, namespace and values file as before TEAMBRAVO-81", True,
       (0 if D_T["metadata"]["name"] == "{{ index .path.segments 1 }}-{{ .path.basename }}-dev"
        and D_T["spec"]["sources"][0]["helm"] == {"releaseName": "{{ .path.basename }}", "valueFiles": ["$values/{{ .path.path }}/values-dev.yaml"]}
        and D_T["spec"]["destination"]["namespace"] == "{{ index .path.segments 1 }}-dev" else 1, ""))
expect("dev: automatic sync with self-heal, FailOnSharedResource, no pruning", True,
       (0 if D_T["spec"]["syncPolicy"] == {"automated": {"enabled": True, "selfHeal": True, "prune": False},
                                           "syncOptions": ["CreateNamespace=false", "FailOnSharedResource=true"]} else 1, ""))


def pset(mut):
    d = copy.deepcopy(PRODSET)
    mut(d[0])
    return check("applicationsets", [APPSET, d])


files_of = lambda env, squads: [{"path": f"services/{q}/*/values-{env}.yaml"} for q in squads]
G = ["spec", "generators", 0, "git", "files"]
PSRC = T + ["sources", 0, "helm"]
renamed = lambda doc, name: (doc.__setitem__("metadata", dict(doc["metadata"], name=name)), doc)[1]
for name, docs in [
    ("only dev-services (prod missing)", [APPSET]),
    ("only prod-services (dev missing)", [PRODSET]),
    ("a third ApplicationSet", [APPSET, PRODSET, [renamed(copy.deepcopy(APPSET[0]), "extra-services")]]),
    ("unknown ApplicationSet name instead of prod-services", [APPSET, [renamed(copy.deepcopy(PRODSET[0]), "prod")]]),
    ("dev spec under the name prod-services", [APPSET, [renamed(copy.deepcopy(APPSET[0]), "prod-services")]]),
    ("prod spec under the name dev-services", [[renamed(copy.deepcopy(PRODSET[0]), "dev-services")], PRODSET]),
]:
    expect(name, False, check("applicationsets", docs))
for name, mut in [
    ("prod: self-heal on", setp(T + ["syncPolicy", "automated", "selfHeal"], True)),
    ("prod: self-heal missing", delp(T + ["syncPolicy", "automated", "selfHeal"])),
    ("prod: automatic sync disabled", setp(T + ["syncPolicy", "automated", "enabled"], False)),
    ("prod: automated prune", setp(T + ["syncPolicy", "automated", "prune"], True)),
    ("prod: prune missing", delp(T + ["syncPolicy", "automated", "prune"])),
    ("prod: manual sync (no automated block)", delp(T + ["syncPolicy", "automated"])),
    ("prod: allowEmpty", setp(T + ["syncPolicy", "automated", "allowEmpty"], True)),
    ("prod: project dev", setp(T + ["project"], "dev")),
    ("prod: project default", setp(T + ["project"], "default")),
    ("prod: templated project", setp(T + ["project"], "{{ index .path.segments 1 }}")),
    ("prod: a -dev namespace", setp(T + ["destination", "namespace"], "{{ index .path.segments 1 }}-dev")),
    ("prod: one fixed namespace for every squad", setp(T + ["destination", "namespace"], "links-prod")),
    ("prod: namespace from the service folder", setp(T + ["destination", "namespace"], "{{ .path.basename }}-prod")),
    ("prod: reads dev values", setp(PSRC + ["valueFiles"], ["$values/{{ .path.path }}/values-dev.yaml"])),
    ("prod: reads dev and prod values", setp(PSRC + ["valueFiles"], ["$values/{{ .path.path }}/values-dev.yaml", "$values/{{ .path.path }}/values-prod.yaml"])),
    ("prod: generator reads values-dev.yaml", setp(G, files_of("dev", SQUAD_LIST))),
    ("prod: generator reads every folder (services/*/*)", setp(G, [{"path": "services/*/*/values-prod.yaml"}])),
    ("prod: generator recursive (**)", setp(G, [{"path": "services/links/**/values-prod.yaml"}])),
    ("prod: generator missing a squad", setp(G, files_of("prod", SQUAD_LIST[:-1]))),
    ("prod: generator with an extra squad", setp(G, files_of("prod", SQUAD_LIST + ["payments"]))),
    ("prod: generator exclude entry", setp(G, files_of("prod", SQUAD_LIST) + [{"path": "services/links/x/values-prod.yaml", "exclude": True}])),
    ("prod: Application name without -prod", setp(["spec", "template", "metadata", "name"], "{{ index .path.segments 1 }}-{{ .path.basename }}")),
    ("prod: Application name with -dev", setp(["spec", "template", "metadata", "name"], "{{ index .path.segments 1 }}-{{ .path.basename }}-dev")),
    ("prod: Application name from the whole path", setp(["spec", "template", "metadata", "name"], "{{ .path.path }}")),
    ("prod: environment label dev", setp(["spec", "template", "metadata", "labels", "environment"], "dev")),
    ("prod: release name changed", setp(PSRC + ["releaseName"], "{{ index .path.segments 1 }}-{{ .path.basename }}")),
    ("prod: pinned kubeVersion missing (Argo CD would ask the cluster)", delp(PSRC + ["kubeVersion"])),
    ("prod: pinned apiVersions missing (Argo CD would ask the cluster)", delp(PSRC + ["apiVersions"])),
    ("prod: a different kubeVersion", setp(PSRC + ["kubeVersion"], "1.30.0")),
    ("prod: templated kubeVersion", setp(PSRC + ["kubeVersion"], "{{ .cluster.version }}")),
    ("prod: an extra API version", setp(PSRC + ["apiVersions"], ["v1", "v1/Service", "v1/ServiceAccount", "apps/v1",
                                                                  "apps/v1/Deployment", "networking.k8s.io/v1",
                                                                  "networking.k8s.io/v1/Ingress", "batch/v1/CronJob"])),
    ("prod: an API version removed", setp(PSRC + ["apiVersions"], ["v1", "v1/Service", "v1/ServiceAccount", "apps/v1",
                                                                    "networking.k8s.io/v1", "networking.k8s.io/v1/Ingress"])),
    ("prod: FailOnSharedResource missing", setp(T + ["syncPolicy", "syncOptions"], ["CreateNamespace=false"])),
    ("prod: FailOnSharedResource=false", setp(T + ["syncPolicy", "syncOptions"], ["CreateNamespace=false", "FailOnSharedResource=false"])),
    ("prod: extra sync option Prune=true", setp(T + ["syncPolicy", "syncOptions"], ["CreateNamespace=false", "FailOnSharedResource=true", "Prune=true"])),
    ("prod: sync retry added", setp(T + ["syncPolicy", "retry"], {"limit": 5})),
    ("prod: preserveResourcesOnDeletion false", setp(["spec", "syncPolicy", "preserveResourcesOnDeletion"], False)),
    ("prod: applicationsSync sync", setp(["spec", "syncPolicy", "applicationsSync"], "sync")),
    ("prod: chart from a branch", setp(T + ["sources", 0, "targetRevision"], "release")),
    ("prod: values from a branch", setp(T + ["sources", 1, "targetRevision"], "release")),
    ("prod: finalizer in the template", setp(["spec", "template", "metadata", "finalizers"], ["resources-finalizer.argocd.argoproj.io"])),
    ("prod: ownerReferences on the ApplicationSet", setp(["metadata", "ownerReferences"], [{"apiVersion": "v1", "kind": "ConfigMap", "name": "x", "uid": "1"}])),
]:
    expect(name, False, pset(mut))
for name, mut in [
    ("dev: FailOnSharedResource missing (the pre-81 shape)", setp(T + ["syncPolicy", "syncOptions"], ["CreateNamespace=false"])),
    ("dev: generator reads every folder (the pre-81 shape)", setp(G, [{"path": "services/*/*/values-dev.yaml"}])),
    ("dev: generator reads values-prod.yaml", setp(G, files_of("prod", SQUAD_LIST))),
    ("dev: reads prod values", setp(PSRC + ["valueFiles"], ["$values/{{ .path.path }}/values-prod.yaml"])),
    ("dev: Application name without -dev", setp(["spec", "template", "metadata", "name"], "{{ index .path.segments 1 }}-{{ .path.basename }}")),
    ("dev: release name changed (would rename existing resources)", setp(PSRC + ["releaseName"], "{{ index .path.segments 1 }}-{{ .path.basename }}")),
    ("dev: pinned kubeVersion added (only prod pins it)", setp(PSRC + ["kubeVersion"], "1.36.0")),
    ("dev: squad paths in another order", setp(G, files_of("dev", list(reversed(SQUAD_LIST))))),
    ("dev: team label from the service folder", setp(["spec", "template", "metadata", "labels", "team"], "{{ .path.basename }}")),
]:
    expect(name, False, aset(mut))
code, msg = pset(setp(T + ["syncPolicy", "automated", "selfHeal"], True))
expect("prod self-heal refused with a clear reason", True, (0 if code and "self-healing must stay off in prod" in msg else 1, msg))
code, msg = pset(setp(PSRC + ["kubeVersion"], "1.30.0"))
expect("a different prod kubeVersion refused with the field named", True,
       (0 if code and "spec.template.spec.sources[0].helm.kubeVersion" in msg else 1, msg))
code, msg = pset(delp(T + ["syncPolicy", "automated"]))
expect("manual prod sync refused with a clear reason (TEAMBRAVO-119)", True, (0 if code and "automatic sync is required" in msg else 1, msg))
if PINNED and os.path.exists(os.path.join(PINNED, "argocd/applicationsets/dev-services.yaml")):
    old = load(os.path.join(PINNED, "argocd/applicationsets/dev-services.yaml"))
    expect("the previously pinned (pre-81) dev ApplicationSet, with the new prod one", False, check("applicationsets", [old, PRODSET]))
    expect("the previously pinned (pre-81) dev ApplicationSet on its own", False, check("applicationsets", [old]))
with tempfile.TemporaryDirectory() as d:
    src = open(POLICY, encoding="utf-8").read()
    bad = os.path.join(d, "policy.py")
    open(bad, "w", encoding="utf-8").write(src.replace('"integrations", "mobile")', '"integrations", "mobile-apps")', 1))
    raw, _ = convert([APPSET, PRODSET])
    p = subprocess.run([sys.executable, bad, "check", "applicationsets", REV, raw, os.path.join(d, "o.json")], capture_output=True, text=True)
    expect("a squad name with a hyphen in the policy is refused for that reason", True,
           (0 if p.returncode and "must not contain hyphens" in p.stderr else 1, p.stderr.strip()))


# ------------------------------------------------------------ namespaces ---
def nsfile(fname):
    return ns_files.index(fname)


def ns(mut, fname="links.yaml"):
    d = copy.deepcopy(NS)
    mut(d[nsfile(fname)])
    return check("namespaces", d)


role = lambda rules: (lambda docs: docs[0].__setitem__("rules", rules))
print("== platform/namespaces adversarial")
for name, mut, fname in [
    ("namespace not agreed (kube-system)", lambda d: d[0]["metadata"].__setitem__("name", "kube-system"), "links.yaml"),
    ("extra namespace argocd", lambda d: d.append({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "argocd"}}), "links.yaml"),
    ("PSA enforce privileged", lambda d: d[0]["metadata"]["labels"].__setitem__("pod-security.kubernetes.io/enforce", "privileged"), "links.yaml"),
    ("PSA enforce removed", lambda d: d[0]["metadata"]["labels"].pop("pod-security.kubernetes.io/enforce"), "links.yaml"),
    ("PSA warn privileged", lambda d: d[0]["metadata"]["labels"].__setitem__("pod-security.kubernetes.io/warn", "privileged"), "links.yaml"),
    ("unknown PSA label", lambda d: d[0]["metadata"]["labels"].__setitem__("pod-security.kubernetes.io/exempt", "true"), "links.yaml"),
    ("team label mismatch", lambda d: d[0]["metadata"]["labels"].__setitem__("team", "growth"), "links.yaml"),
    ("namespace spec.finalizers", lambda d: d[0].__setitem__("spec", {"finalizers": ["x"]}), "links.yaml"),
    ("second ClusterRole", lambda d: d.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole", "metadata": {"name": "admin2"}, "rules": []}), "links.yaml"),
    ("ClusterRoleBinding", lambda d: d.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding", "metadata": {"name": "x"}, "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cluster-admin"}, "subjects": [{"kind": "Group", "name": "links-developers", "apiGroup": "rbac.authorization.k8s.io"}]}), "links.yaml"),
    ("Role", lambda d: d.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": {"name": "x", "namespace": "links-dev"}, "rules": []}), "links.yaml"),
    ("ServiceAccount", lambda d: d.append({"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "x", "namespace": "links-dev"}}), "links.yaml"),
    ("RoleBinding in links-prod", lambda d: d[2]["metadata"].__setitem__("namespace", "links-prod"), "links.yaml"),
    ("RoleBinding in kube-system", lambda d: d[2]["metadata"].__setitem__("namespace", "kube-system"), "links.yaml"),
    ("RoleBinding in argocd", lambda d: d[2]["metadata"].__setitem__("namespace", "argocd"), "links.yaml"),
    ("RoleBinding to cluster-admin", lambda d: d[2]["roleRef"].__setitem__("name", "cluster-admin"), "links.yaml"),
    ("RoleBinding to a Role", lambda d: d[2]["roleRef"].__setitem__("kind", "Role"), "links.yaml"),
    ("RoleBinding other squad's group", lambda d: d[2]["subjects"][0].__setitem__("name", "growth-developers"), "links.yaml"),
    ("RoleBinding to a ServiceAccount", lambda d: d[2].__setitem__("subjects", [{"kind": "ServiceAccount", "name": "default", "namespace": "links-dev"}]), "links.yaml"),
    ("RoleBinding extra subject", lambda d: d[2]["subjects"].append({"kind": "Group", "name": "system:authenticated", "apiGroup": "rbac.authorization.k8s.io"}), "links.yaml"),
    ("role grants secrets", role([{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]}]), "squad-developer-clusterrole.yaml"),
    ("role grants *", role([{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}]), "squad-developer-clusterrole.yaml"),
    ("role grants pods/exec", role([{"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["create"]}]), "squad-developer-clusterrole.yaml"),
    ("role grants rolebindings", role([{"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["rolebindings"], "verbs": ["create"]}]), "squad-developer-clusterrole.yaml"),
    ("role grants serviceaccounts/token", role([{"apiGroups": [""], "resources": ["serviceaccounts/token"], "verbs": ["create"]}]), "squad-developer-clusterrole.yaml"),
    ("role verb escalate", role([{"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["escalate"]}]), "squad-developer-clusterrole.yaml"),
    ("role verb impersonate", role([{"apiGroups": [""], "resources": ["pods"], "verbs": ["impersonate"]}]), "squad-developer-clusterrole.yaml"),
    ("role nonResourceURLs", role([{"nonResourceURLs": ["*"], "verbs": ["get"]}]), "squad-developer-clusterrole.yaml"),
    ("role aggregationRule", lambda d: d[0].__setitem__("aggregationRule", {"clusterRoleSelectors": [{"matchLabels": {"a": "b"}}]}), "squad-developer-clusterrole.yaml"),
    ("role aggregate-to-admin label", lambda d: d[0]["metadata"].__setitem__("labels", {"rbac.authorization.k8s.io/aggregate-to-admin": "true"}), "squad-developer-clusterrole.yaml"),
    ("role renamed", lambda d: d[0]["metadata"].__setitem__("name", "admin"), "squad-developer-clusterrole.yaml"),
]:
    expect(name, False, ns(mut, fname))
expect("duplicate Namespace", False, check("namespaces", NS + [NS[nsfile("links.yaml")]]))


# --------------------------------------------------------------- projects ---
def proj(i, mut):
    d = copy.deepcopy(PROJ)
    mut(d[i][0])
    return check("projects", d, "-")


print("== AppProject adversarial")
for name, i, mut in [
    ("default project left open", 0, setp(["spec", "sourceRepos"], ["*"])),
    ("default destination added", 0, setp(["spec", "destinations"], [{"server": "*", "namespace": "*"}])),
    ("dev with roles (tokens)", 1, setp(["spec", "roles"], [{"name": "ci", "policies": ["p, proj:dev:ci, applications, *, dev/*, allow"]}])),
    ("dev wildcard destination", 1, setp(["spec", "destinations"], [{"server": "*", "namespace": "*"}])),
    ("dev negated destination", 1, lambda o: o["spec"]["destinations"].append({"server": "https://kubernetes.default.svc", "namespace": "!kube-system"})),
    ("dev wildcard source", 1, setp(["spec", "sourceRepos"], ["*"])),
    ("dev cluster whitelist", 1, setp(["spec", "clusterResourceWhitelist"], [{"group": "*", "kind": "*"}])),
    ("dev namespace whitelist nil (allow all)", 1, delp(["spec", "namespaceResourceWhitelist"])),
    ("dev allows RoleBinding", 1, lambda o: o["spec"]["namespaceResourceWhitelist"].append({"group": "rbac.authorization.k8s.io", "kind": "RoleBinding"})),
    ("dev sourceNamespaces", 1, setp(["spec", "sourceNamespaces"], ["*"])),
    ("dev syncWindows/signatureKeys field", 1, setp(["spec", "signatureKeys"], [{"keyID": "x"}])),
]:
    expect(name, False, proj(i, mut))
expect("extra AppProject", False, check("projects", PROJ + [[{"apiVersion": "argoproj.io/v1alpha1", "kind": "AppProject", "metadata": {"name": "platform", "namespace": "argocd"}, "spec": {}}]], "-"))
expect("dev project missing", False, check("projects", PROJ[:1], "-"))

IN = "https://kubernetes.default.svc"
add_dest = lambda ns, server=IN: (lambda o: o["spec"]["destinations"].append({"server": server, "namespace": ns}))
add_kind = lambda g, k: (lambda o: o["spec"]["namespaceResourceWhitelist"].append({"group": g, "kind": k}))
print("== AppProject prod adversarial and cross-environment")
for name, i, mut in [
    ("dev project may deploy to links-prod", 1, add_dest("links-prod")),
    ("prod project may deploy to links-dev", 2, add_dest("links-dev")),
    ("prod destinations swapped for the dev ones", 2, setp(["spec", "destinations"], [{"server": IN, "namespace": f"{s}-dev"} for s in SQUADS])),
    ("prod to kube-system", 2, add_dest("kube-system")),
    ("prod to argocd", 2, add_dest("argocd")),
    ("prod to default namespace", 2, add_dest("default")),
    ("prod namespace wildcard", 2, add_dest("*")),
    ("prod namespace glob *-prod", 2, setp(["spec", "destinations"], [{"server": IN, "namespace": "*-prod"}])),
    ("prod negated namespace", 2, add_dest("!kube-system")),
    ("prod external cluster", 2, setp(["spec", "destinations"], [{"server": "https://evil.example", "namespace": f"{s}-prod"} for s in SQUADS])),
    ("prod server wildcard", 2, add_dest("links-prod", "*")),
    ("prod destination by cluster name", 2, setp(["spec", "destinations"], [{"name": "in-cluster", "namespace": f"{s}-prod"} for s in SQUADS])),
    ("prod a destination missing", 2, lambda o: o["spec"]["destinations"].pop()),
    ("prod wildcard source", 2, setp(["spec", "sourceRepos"], ["*"])),
    ("prod second repository", 2, lambda o: o["spec"]["sourceRepos"].append("https://github.com/argoproj/argocd-example-apps.git")),
    ("prod repository in https form", 2, setp(["spec", "sourceRepos"], ["https://github.com/golden-path-teambravo/golden-path-gitops.git"])),
    ("prod repository glob", 2, setp(["spec", "sourceRepos"], ["git@github.com:golden-path-teambravo/*"])),
    ("prod no repositories", 2, setp(["spec", "sourceRepos"], [])),
    ("prod allows Secret", 2, add_kind("", "Secret")),
    ("prod allows ConfigMap", 2, add_kind("", "ConfigMap")),
    ("prod allows Role", 2, add_kind("rbac.authorization.k8s.io", "Role")),
    ("prod allows RoleBinding", 2, add_kind("rbac.authorization.k8s.io", "RoleBinding")),
    ("prod allows every kind", 2, setp(["spec", "namespaceResourceWhitelist"], [{"group": "*", "kind": "*"}])),
    ("prod namespace whitelist nil (allow all)", 2, delp(["spec", "namespaceResourceWhitelist"])),
    ("prod namespace blacklist instead", 2, setp(["spec", "namespaceResourceBlacklist"], [{"group": "", "kind": "Secret"}])),
    ("prod allows Namespace (cluster-scoped)", 2, setp(["spec", "clusterResourceWhitelist"], [{"group": "", "kind": "Namespace"}])),
    ("prod allows ClusterRole (cluster-scoped)", 2, setp(["spec", "clusterResourceWhitelist"], [{"group": "rbac.authorization.k8s.io", "kind": "ClusterRole"}])),
    ("prod allows every cluster-scoped kind", 2, setp(["spec", "clusterResourceWhitelist"], [{"group": "*", "kind": "*"}])),
    ("prod cluster whitelist removed", 2, delp(["spec", "clusterResourceWhitelist"])),
    ("prod clusterResourceBlacklist", 2, setp(["spec", "clusterResourceBlacklist"], [])),
    ("prod with roles (tokens)", 2, setp(["spec", "roles"], [{"name": "ci", "policies": ["p, proj:prod:ci, applications, sync, prod/*, allow"]}])),
    ("prod syncWindows", 2, setp(["spec", "syncWindows"], [{"kind": "allow", "schedule": "* * * * *", "duration": "1h"}])),
    ("prod sourceNamespaces", 2, setp(["spec", "sourceNamespaces"], ["*"])),
    ("prod destinationServiceAccounts", 2, setp(["spec", "destinationServiceAccounts"], [{"server": IN, "namespace": "links-prod", "defaultServiceAccount": "x"}])),
    ("prod orphanedResources", 2, setp(["spec", "orphanedResources"], {"warn": True})),
    ("prod permitOnlyProjectScopedClusters", 2, setp(["spec", "permitOnlyProjectScopedClusters"], True)),
    ("prod in another namespace", 2, setp(["metadata", "namespace"], "links-prod")),
    ("prod renamed to production", 2, setp(["metadata", "name"], "production")),
    ("default project given prod's rules", 0, lambda o: o.__setitem__("spec", copy.deepcopy(PROJ[2][0]["spec"]))),
]:
    expect(name, False, proj(i, mut))
expect("prod project missing", False, check("projects", PROJ[:2], "-"))
expect("prod project twice", False, check("projects", PROJ + [PROJ[2]], "-"))
expect("default project missing", False, check("projects", PROJ[1:], "-"))


# ------------------------------------------------------- monitoring ---

print("== monitoring positive")

expect("monitoring namespace", True,
       check("monitoring-namespace", [MON_NS], MON_REV))

expect("monitoring Application", True,
       check("monitoring-application", [MON_APP], MON_REV))


print("== monitoring AppProject adversarial")

for name, mut in [
    ("monitoring wildcard source",
     setp(["spec", "sourceRepos"], ["*"])),

    ("monitoring wildcard destination",
     add_dest("*")),

    ("monitoring destination argocd",
     add_dest("argocd")),

    ("monitoring destination links-dev",
     add_dest("links-dev")),

    ("monitoring destination links-prod",
     add_dest("links-prod")),

    ("monitoring unrestricted cluster resources",
     setp(["spec", "clusterResourceWhitelist"],
          [{"group": "*", "kind": "*"}])),

    ("monitoring allows Application",
     add_kind("argoproj.io", "Application")),

    ("monitoring allows ApplicationSet",
     add_kind("argoproj.io", "ApplicationSet")),
]:
    expect(name, False, proj(3, mut))

expect("monitoring project missing", False,
       check("projects", PROJ[:3], "-"))

expect("monitoring project duplicated", False,
       check("projects", PROJ + [PROJ[3]], "-"))


print("== monitoring namespace adversarial")

for name, mut in [
    ("monitoring namespace renamed",
     setp(["metadata", "name"], "links-dev")),

    ("monitoring namespace ownership changed",
     setp(["metadata", "labels", "team"], "links")),

    ("monitoring namespace security label removed",
     delp(["metadata", "labels",
           "pod-security.kubernetes.io/enforce"])),
]:
    modified = copy.deepcopy(MON_NS)
    mut(modified[0])
    expect(name, False,
           check("monitoring-namespace", [modified], MON_REV))


print("== monitoring Application adversarial")

for name, mut in [
    ("monitoring Application uses default project",
     setp(["spec", "project"], "default")),

    ("monitoring Application uses prod project",
     setp(["spec", "project"], "prod")),

    ("monitoring Application targets another namespace",
     setp(["spec", "destination", "namespace"], "links-prod")),

    ("monitoring Application uses unapproved Helm repository",
     setp(["spec", "sources", 0, "repoURL"],
          "https://example.invalid/charts")),

    ("monitoring Application uses unapproved chart",
     setp(["spec", "sources", 0, "chart"], "other-chart")),

    ("monitoring Application uses unapproved chart version",
     setp(["spec", "sources", 0, "targetRevision"], "0.0.0")),

    ("monitoring Application tracks main",
     setp(["spec", "sources", 1, "targetRevision"], "main")),

    ("monitoring Application enables pruning",
     setp(["spec", "syncPolicy", "automated", "prune"], True)),

    ("monitoring Application enables namespace creation",
     setp(["spec", "syncPolicy", "syncOptions"],
          ["CreateNamespace=true"])),

    ("monitoring Application references unapproved values",
     setp(["spec", "sources", 0, "helm", "valueFiles"],
          ["$values/platform/other/values.yaml"])),
]:
    modified = copy.deepcopy(MON_APP)
    mut(modified[0])
    expect(name, False,
           check("monitoring-application", [modified], MON_REV))


# --------------------------------------------------- repository Secrets ---
# Lists in the shape of `kubectl get secrets -o json`. The key is a marker
# string, so the tests can prove it is never printed, even on failure.
KEY = "TEST-ONLY-NOT-A-KEY-1b9c"
b = lambda v: base64.b64encode(v.encode()).decode()


def secret(name, url, project=None, kind="repository", managed=True, extra=None):
    data = {"type": b("git"), "url": b(url), "sshPrivateKey": b(KEY)}
    if project is not None:
        data["project"] = b(project)
    labels = {"argocd.argoproj.io/secret-type": kind}
    if managed:
        labels["platform.linkly.internal/managed-by"] = "bootstrap-argocd"
    s = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "data": data,
         "metadata": {"name": name, "namespace": "argocd", "labels": labels}}
    s.update(extra or {})
    return s


DEV = secret("gitops-repo", GITOPS_URL, "dev")
PROD = secret("gitops-repo-prod", GITOPS_URL, "prod")
MON = secret("gitops-repo-monitoring", GITOPS_URL, "monitoring")
results_keysafe = []


def repo_check(mode, items, raw=None):
    code, msg = run(["check-repo-secrets", mode, "-"], raw if raw is not None else json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))
    results_keysafe.append(KEY not in msg and b(KEY) not in msg)
    return code, msg


print("== repository Secrets: accepted")
for name, mode, items in [
    ("fresh cluster, none yet (before)", "before", []),

    ("existing dev Secret only (before, first run after TEAMBRAVO-82)", "before", [DEV]),

    ("existing dev and prod Secrets before monitoring upgrade",
     "before", [DEV, PROD]),

    ("all three bootstrap Secrets before repeated run",
     "before", [DEV, PROD, MON]),

    ("all three bootstrap Secrets (after)", "after", [DEV, PROD, MON]),

    ("unrelated repository, unscoped", "after",
     [DEV, PROD, MON,
      secret("other", "https://github.com/argoproj/argocd-example-apps.git",
             managed=False)]),

    ("unrelated repository with a similar name", "after",
     [DEV, PROD, MON,
      secret("other", "git@github.com:golden-path-teambravo/golden-path-gitops-archive.git",
             managed=False)]),

    ("credential template for another organisation", "after",
     [DEV, PROD, MON,
      secret("tmpl", "https://github.com/another-org", kind="repo-creds",
             managed=False)]),
]:
    expect(name, True, repo_check(mode, items))

print("== repository Secrets: refused")
for name, mode, items, raw in [
    ("dev Secret missing after apply",
     "after", [PROD, MON], None),

    ("prod Secret missing after apply",
     "after", [DEV, MON], None),

    ("monitoring Secret missing after apply",
    "after", [DEV, PROD], None),

    ("all Secrets missing after apply", "after", [], None),


    ("monitoring Secret scoped to dev",
    "before", [secret("gitops-repo-monitoring", GITOPS_URL, "dev")], None),

    ("monitoring Secret scoped to prod",
    "before", [secret("gitops-repo-monitoring", GITOPS_URL, "prod")], None),

    ("monitoring Secret unscoped",
    "before", [secret("gitops-repo-monitoring", GITOPS_URL)], None),

    ("monitoring Secret not created by bootstrap",
    "before", [secret("gitops-repo-monitoring", GITOPS_URL,
                    "monitoring", managed=False)], None),

    ("unscoped Secret for the GitOps repository", "before", [DEV, secret("stray", GITOPS_URL, managed=False)], None),
    ("GitOps Secret scoped to default", "before", [DEV, secret("stray", GITOPS_URL, "default", managed=False)], None),
    ("GitOps Secret scoped to dev under another name", "before", [DEV, secret("copy", GITOPS_URL, "dev", managed=False)], None),
    ("same repository, ssh:// form", "before", [secret("stray", "ssh://git@github.com/golden-path-teambravo/golden-path-gitops.git", managed=False)], None),
    ("same repository, upper case without .git", "before", [secret("stray", "git@GitHub.com:Golden-Path-TeamBravo/golden-path-gitops", managed=False)], None),
    ("same repository, https form", "before", [secret("stray", "https://github.com/golden-path-teambravo/golden-path-gitops", managed=False)], None),
    ("write Secret for the GitOps repository", "before", [secret("w", GITOPS_URL, kind="repository-write", managed=False)], None),
    ("credential template for the organisation", "before", [secret("tmpl", "git@github.com:golden-path-teambravo", kind="repo-creds", managed=False)], None),
    ("credential template for all of github.com", "before", [secret("tmpl", "git@github.com:", kind="repo-creds", managed=False)], None),
    ("credential template with an empty URL", "before", [secret("tmpl", "", kind="repo-creds", managed=False)], None),
    ("credential template, https form of the organisation", "before", [secret("tmpl", "https://github.com/golden-path-teambravo/", kind="repo-creds", managed=False)], None),
    ("write credential template for the organisation", "before", [secret("tmpl", "git@github.com:golden-path-teambravo", kind="repo-write-creds", managed=False)], None),
    ("gitops-repo not created by the bootstrap", "before", [secret("gitops-repo", GITOPS_URL, "dev", managed=False)], None),
    ("gitops-repo scoped to prod", "before", [secret("gitops-repo", GITOPS_URL, "prod")], None),
    ("gitops-repo-prod scoped to dev", "before", [secret("gitops-repo-prod", GITOPS_URL, "dev")], None),
    ("gitops-repo unscoped", "before", [secret("gitops-repo", GITOPS_URL)], None),
    ("gitops-repo for another repository", "before", [secret("gitops-repo", "git@github.com:evil/repo.git", "dev")], None),
    ("gitops-repo as a credential template", "before", [secret("gitops-repo", GITOPS_URL, "dev", kind="repo-creds")], None),
    ("url not valid base64", "before", [dict(DEV, data=dict(DEV["data"], url="%%%"))], None),
    ("unknown secret-type", "before", [secret("x", "https://example.invalid", kind="cluster", managed=False)], None),
    ("not a list", "before", None, json.dumps(DEV)),
    ("not JSON", "before", None, "kind: List"),
]:
    expect(name, False, repo_check(mode, items, raw))
expect("invalid mode", False, repo_check("during", [DEV, PROD]))

print("== repository Secrets: malformed input is refused without echoing data")
marked = lambda **kw: dict(secret("stray", GITOPS_URL, managed=False), **kw)
for name, items, raw in [
    ("data is a list", [marked(data=[KEY])], None),
    ("labels are a list", [dict(DEV, metadata=dict(DEV["metadata"], labels=[KEY]))], None),
    ("metadata is a string", [dict(DEV, metadata=KEY)], None),
    ("url is a number", [dict(DEV, data=dict(DEV["data"], url=12345))], None),
    ("url is base64 of bytes that are not UTF-8", [dict(DEV, data=dict(DEV["data"], url=base64.b64encode(b"\xff\xfe" + KEY.encode()).decode()))], None),
    ("project holds the key marker (unscoped-looking copy)", [secret("stray", GITOPS_URL, KEY, managed=False)], None),
    ("gitops-repo project holds the key marker", [secret("gitops-repo", GITOPS_URL, KEY)], None),
    ("secret-type label holds the key marker", [secret("x", "https://example.invalid", kind=KEY, managed=False)], None),
    ("name holds the key marker", [secret(KEY, GITOPS_URL, managed=False)], None),
    ("item is a string", None, json.dumps({"kind": "List", "items": [KEY]})),
    ("truncated JSON containing the key", None, json.dumps({"kind": "List", "items": [DEV]})[:-40]),
    ("items is an object", None, json.dumps({"kind": "List", "items": {"a": KEY}})),
]:
    expect(name, False, repo_check("before", items, raw))
expect("the private key is never printed, on success or failure", True, (0 if all(results_keysafe) else 1, ""))


# Differential check against Argo CD v3.6.6, ported line by line from
# util/git/git.go (NormalizeGitURL, SameURL) and util/db/repository_secrets.go
# (getRepositorySecret, getRepositoryCredentialIndex). For every URL that the
# ported Argo CD code treats as the GitOps repository, or as a template
# covering it, the policy must refuse the Secret. The policy may refuse more.
print("== repository URL matching vs Argo CD v3.6.6 (ported)")
import re as _re
from urllib.parse import urlsplit
SSH_RX = _re.compile(r"^(ssh://)?([^/:]*?)@[^@]+$")


def argo_normalize(repo):
    repo = repo.strip().lower()
    if SSH_RX.match(repo) and not repo.startswith("ssh://"):
        repo = "ssh://" + repo.replace(":", "/", 1)
    repo = repo[:-4] if repo.endswith(".git") else repo
    try:
        u = urlsplit(repo)
        u.port  # Go's url.Parse also rejects a non-numeric port
    except ValueError:
        return ""
    return repo[len("ssh://"):] if repo.startswith("ssh://") else repo


def argo_same(a, b):
    na, nb = argo_normalize(a) or a, argo_normalize(b) or b
    return bool(na) and bool(nb) and na == nb


def argo_creds_match(template, repo):  # longest-prefix; an empty template never wins
    t, r = argo_normalize(template), argo_normalize(repo)
    return len(t) > 0 and r.startswith(t)


org = "golden-path-teambravo"
corpus = [
    GITOPS_URL, GITOPS_URL[:-4], GITOPS_URL.upper(), " " + GITOPS_URL + " ", GITOPS_URL + "/",
    f"ssh://git@github.com/{org}/golden-path-gitops.git", f"ssh://git@github.com/{org}/golden-path-gitops",
    f"ssh://git@github.com:22/{org}/golden-path-gitops", f"ssh://git@github.com:{org}/golden-path-gitops",
    f"https://github.com/{org}/golden-path-gitops.git", f"https://github.com/{org}/golden-path-gitops",
    f"https://user@github.com/{org}/golden-path-gitops", f"http://github.com/{org}/golden-path-gitops",
    f"other@github.com:{org}/golden-path-gitops.git", f"git@github.com:{org}/golden-path-gitops-archive.git",
    f"git@github.com:{org}/golden-path.git", "https://github.com/argoproj/argocd-example-apps.git",
    f"git@gitlab.com:{org}/golden-path-gitops.git", "",
]
templates = [
    "git@github.com:", "git@github.com:" + org, "git@github.com:" + org + "/", "git@github.com:" + org.upper(),
    f"git@github.com:{org}/golden", f"git@github.com:{org}/golden-path-gitops.git", "ssh://git@github.com/" + org,
    "https://github.com/" + org, "https://github.com/", "git@github.com:" + org + "-other", "git@gitlab.com:" + org,
    "ssh://git@github.com:22/" + org, "",
]
same, covered, extra = 0, 0, []
for u in corpus:
    refused = repo_check("before", [secret("stray", u, managed=False)])[0] != 0
    if argo_same(u, GITOPS_URL):
        same += 1
        expect(f"Argo CD treats {u!r} as the GitOps repository: refused", True, (0 if refused else 1, ""))
    elif refused:
        extra.append(u)
for t in templates:
    refused = repo_check("before", [secret("tmpl", t, kind="repo-creds", managed=False)])[0] != 0
    if argo_creds_match(t, GITOPS_URL):
        covered += 1
        expect(f"Argo CD applies template {t!r} to the GitOps repository: refused", True, (0 if refused else 1, ""))
    elif refused:
        extra.append(t)
expect(f"corpus exercises both directions ({same} same-URL forms, {covered} covering templates)", True,
       (0 if same >= 5 and covered >= 5 else 1, ""))
print(f"      stricter than Argo CD (refused, though Argo CD would not match): {len(extra)}")

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
