"""Chart render, CRD schema and Argo CD simulation checks.

Run through tests/argocd/run.sh, which prepares WORK, or directly:
  python3 test_render.py REPO_ROOT WORK
WORK holds render.yaml, hello-web.yaml, hello-web-prod.yaml and the policy
outputs applicationsets.json and projects.json.

The "simulation" sections re-implement Argo CD v3.6.6 rules in Python and run
them on our objects. They show what Argo CD should decide; they are not Argo CD
enforcing anything. The live acceptance tests check the real behaviour.
"""
import base64, fnmatch, json, os, re, subprocess, sys
import yaml, jsonschema

REPO, W = sys.argv[1:3]
POLICY = os.path.join(REPO, "scripts", "argocd_admin_policy.py")
results = []


def expect(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + ("" if cond else f"  -> {detail}"))


render = [d for d in yaml.safe_load_all(open(os.path.join(W, "render.yaml"), encoding="utf-8")) if d]
by = {(d["kind"], d["metadata"]["name"]): d for d in render}
params = by[("ConfigMap", "argocd-cmd-params-cm")]["data"]
print("== Argo CD chart 10.20.9 render (Kubernetes 1.36)")
for k, v in {"applicationsetcontroller.enable.scm.providers": "false",
             "applicationsetcontroller.enable.tokenref.strict.mode": "true",
             "applicationsetcontroller.policy": "create-update",
             "applicationsetcontroller.enable.policy.override": "false"}.items():
    expect(f"argocd-cmd-params-cm {k} = {v}", params.get(k) == v, params.get(k))
dep = by[("Deployment", "argocd-applicationset-controller")]
env = {e["name"]: e.get("valueFrom", {}).get("configMapKeyRef", {}).get("key")
       for c in dep["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
for var, key in {"ARGOCD_APPLICATIONSET_CONTROLLER_ENABLE_SCM_PROVIDERS": "applicationsetcontroller.enable.scm.providers",
                 "ARGOCD_APPLICATIONSET_CONTROLLER_TOKENREF_STRICT_MODE": "applicationsetcontroller.enable.tokenref.strict.mode",
                 "ARGOCD_APPLICATIONSET_CONTROLLER_POLICY": "applicationsetcontroller.policy",
                 "ARGOCD_APPLICATIONSET_CONTROLLER_ENABLE_POLICY_OVERRIDE": "applicationsetcontroller.enable.policy.override"}.items():
    expect(f"controller reads {var} from {key}", env.get(var) == key, env.get(var))
images = {c["image"] for d in render if d["kind"] in ("Deployment", "StatefulSet")
          for c in d["spec"]["template"]["spec"]["containers"] if "argocd" in c["image"]}
expect("Argo CD image is v3.6.6", images == {"quay.io/argoproj/argocd:v3.6.6"}, images)
expect("all Services are ClusterIP", all(d["spec"].get("type", "ClusterIP") == "ClusterIP" for d in render if d["kind"] == "Service"))
expect("no dex or notifications", not any("dex" in d["metadata"]["name"] or "notifications" in d["metadata"]["name"] for d in render if d["kind"] == "Deployment"))
cm = by[("ConfigMap", "argocd-cm")]["data"]
expect("exec disabled, anonymous off, admin on", cm.get("exec.enabled") == "false" and cm.get("users.anonymous.enabled") == "false" and cm.get("admin.enabled") == "true")
expect("impersonation left at default (off) - follow-up", params.get("application.sync.impersonation.enabled", "false") == "false")

print("== CRD schema validation (chart 10.20.9 CRDs)")
crds = {d["spec"]["names"]["kind"]: d for d in render if d["kind"] == "CustomResourceDefinition"}
def validate(obj):
    crd = crds[obj["kind"]]
    ver = next(v for v in crd["spec"]["versions"] if crd["spec"]["group"] + "/" + v["name"] == obj["apiVersion"])
    jsonschema.validate(obj, ver["schema"]["openAPIV3Schema"])
for f in ("applicationsets.json", "projects.json"):
    for o in json.load(open(os.path.join(W, f)))["items"]:
        try:
            validate(o); expect(f"{o['kind']} {o['metadata']['name']} matches the CRD schema", True)
        except jsonschema.ValidationError as e:
            expect(f"{o['kind']} {o['metadata']['name']} matches the CRD schema", False, e.message)
aset = json.load(open(os.path.join(W, "applicationsets.json")))["items"][0]
app = {"apiVersion": "argoproj.io/v1alpha1", "kind": "Application",
       "metadata": {"name": "links-hello-web-dev", "namespace": "argocd"}, "spec": json.loads(
           json.dumps(aset["spec"]["template"]["spec"]).replace("{{ index .path.segments 1 }}", "links")
           .replace("{{ .path.basename }}", "hello-web").replace("{{ .path.path }}", "services/links/hello-web"))}
try:
    validate(app); expect("generated Application links-hello-web-dev matches the CRD schema", True)
except jsonschema.ValidationError as e:
    expect("generated Application matches the CRD schema", False, e.message)
for bad, path, val in [("prune as string", ("syncPolicy", "automated", "prune"), "no"),
                       ("unknown applicationsSync", None, None)]:
    o = json.loads(json.dumps(aset))
    if path:
        o["spec"]["template"]["spec"]["syncPolicy"]["automated"]["prune"] = val
    else:
        o["spec"]["syncPolicy"]["applicationsSync"] = "delete-everything"
    try:
        validate(o); expect(f"schema rejects {bad}", False, "accepted")
    except jsonschema.ValidationError:
        expect(f"schema rejects {bad}", True)

print("== AppProject dev simulation: hello-web from the pinned GitOps commit")
proj = next(o for o in json.load(open(os.path.join(W, "projects.json")))["items"] if o["metadata"]["name"] == "dev")["spec"]
dest_ns = app["spec"]["destination"]["namespace"]
expect(f"Application destination {dest_ns} is a project destination",
       any(d["namespace"] == dest_ns and d["server"] == app["spec"]["destination"]["server"] for d in proj["destinations"]))
for s in app["spec"]["sources"]:
    expect(f"source {s.get('path', 'ref:' + s.get('ref', ''))} repo in sourceRepos", s["repoURL"] in proj["sourceRepos"])
hw = [d for d in yaml.safe_load_all(open(os.path.join(W, "hello-web.yaml"), encoding="utf-8")) if d]
allowed = {(k["group"], k["kind"]) for k in proj["namespaceResourceWhitelist"]}
for d in hw:
    g = d["apiVersion"].split("/")[0] if "/" in d["apiVersion"] else ""
    ok = (g, d["kind"]) in allowed and d["metadata"].get("namespace", dest_ns) == dest_ns
    expect(f"rendered {d['kind']}/{d['metadata']['name']} permitted by dev project", ok, (g, d["kind"], d["metadata"].get("namespace")))
expect("hello-web renders at least a Deployment and Service", {"Deployment", "Service"} <= {d["kind"] for d in hw})
expect("hello-web image pinned by digest", all("@sha256:" in c["image"] for d in hw if d["kind"] == "Deployment"
                                                for c in d["spec"]["template"]["spec"]["containers"]))

print("== Admin changes stay separate from automatic discovery")
pattern = aset["spec"]["generators"][0]["git"]["files"][0]["path"]
def glob_match(pat, path):  # Argo CD file globs: * never crosses a "/"
    rx = "^" + "/".join(re.escape(seg).replace(r"\*", "[^/]*") for seg in pat.split("/")) + "$"
    return re.match(rx, path) is not None
for path, want in [("services/links/hello-web/values-dev.yaml", True),
                   ("services/links/hello-web/values-prod.yaml", False),
                   ("argocd/applicationsets/dev-services.yaml", False),
                   ("platform/namespaces/links.yaml", False),
                   ("services/x/../../argocd/applicationsets/values-dev.yaml", False),
                   ("services/links/a/b/values-dev.yaml", False)]:
    expect(f"generator {'matches' if want else 'ignores'} {path}", glob_match(pattern, path) == want)
expect("generator only reads services/ on main", pattern.startswith("services/")
       and aset["spec"]["generators"][0]["git"]["revision"] == "main")
vfs = [vf for s in app["spec"]["sources"] for vf in (s.get("helm") or {}).get("valueFiles", [])]
expect("generated Application value files are under services/", all(v.startswith("$values/services/") for v in vfs), vfs)
for g, k in [("", "Namespace"), ("rbac.authorization.k8s.io", "Role"), ("rbac.authorization.k8s.io", "RoleBinding"),
             ("rbac.authorization.k8s.io", "ClusterRole"), ("rbac.authorization.k8s.io", "ClusterRoleBinding"),
             ("argoproj.io", "Application"), ("argoproj.io", "ApplicationSet"), ("argoproj.io", "AppProject"),
             ("", "Secret"), ("", "ConfigMap"), ("networking.k8s.io", "NetworkPolicy"), ("", "ResourceQuota")]:
    expect(f"dev project cannot deploy {k}", (g, k) not in allowed and not proj["clusterResourceWhitelist"])
expect("dev project cannot deploy to argocd, kube-system or prod",
       not any(d["namespace"] in ("argocd", "kube-system") or d["namespace"].endswith("-prod") or "*" in d["namespace"] for d in proj["destinations"]))

print("== Project-scoped repository credentials and the Git generator")
# Argo CD v3.6.6: resolveProjectName passes a literal project through and turns a
# templated one into ""; getRepositorySecret then needs project == Secret.project.
def resolve(project): return "" if "{{" in project else project
def finds_secret(project, secret_project="dev"): return project == secret_project
gen_project = resolve(aset["spec"]["template"]["spec"]["project"])
expect("Git generator looks up credentials with project 'dev'", gen_project == "dev")
expect("project-scoped Secret (project=dev) is found for the generator", finds_secret(gen_project))
expect("generated Applications (project dev) find the same Secret", finds_secret(app["spec"]["project"]))
expect("a templated project would not find it (policy forbids templating)", not finds_secret(resolve("{{ .squad }}")))
expect("generator and sources use the Secret's exact repository URL",
       {aset["spec"]["generators"][0]["git"]["repoURL"]} | {s["repoURL"] for s in app["spec"]["sources"]}
       == {"git@github.com:golden-path-teambravo/golden-path-gitops.git"})

# ------------------------------------------------- TEAMBRAVO-82 additions ---
GITOPS_URL = "git@github.com:golden-path-teambravo/golden-path-gitops.git"
IN = "https://kubernetes.default.svc"
projects = {o["metadata"]["name"]: o["spec"] for o in json.load(open(os.path.join(W, "projects.json")))["items"]}
expect("projects.json holds default, dev, monitoring and prod",
       sorted(projects) == ["default", "dev", "monitoring", "prod"], sorted(projects))


def norm_git(url):  # util/git NormalizeGitURL, for the URL forms used here
    u = url.strip().lower()
    if re.match(r"^[^/@:]+@[^/:]+:", u) and "://" not in u:
        u = "ssh://" + u.replace(":", "/", 1)
    return u[:-4] if u.endswith(".git") else u


def glob(pattern, value, sep=None):  # globMatch with negation; literal patterns only need equality
    if pattern.startswith("!"):
        return not glob(pattern[1:], value, sep)
    if pattern == "*":
        return True
    if sep and "*" in pattern:  # * does not cross the separator
        return re.match("^" + re.escape(pattern).replace(r"\*", f"[^{sep}]*") + "$", value) is not None
    return fnmatch.fnmatchcase(value, pattern)


def source_ok(proj, url):  # AppProject.IsSourcePermitted
    matched = False
    for r in proj.get("sourceRepos") or []:
        n = "!" + norm_git(r[1:]) if r.startswith("!") else norm_git(r)
        if glob(n, norm_git(url), "/"):
            matched = True
        elif n.startswith("!"):
            return False
    return matched


def dest_ok(proj, server, namespace, name=""):  # AppProject.isDestinationMatched (no project-scoped clusters)
    any_match = False
    for d in proj.get("destinations") or []:
        name_m = bool(name) and glob(d.get("name", ""), name)
        server_m = bool(server) and glob(d.get("server", ""), server)
        ns_m = glob(d.get("namespace", ""), namespace)
        if (server_m or name_m) and ns_m:
            any_match = True
        elif ns_m and ((not name_m and d.get("name", "").startswith("!")) or (not server_m and d.get("server", "").startswith("!"))):
            return False
        elif not ns_m and d.get("namespace", "").startswith("!") and (server_m or name_m):
            return False
    return any_match


def kind_ok(proj, group, kind, namespaced):  # AppProject.IsGroupKindNamePermitted
    inlist = lambda lst: any(fnmatch.fnmatchcase(kind, i["kind"]) and fnmatch.fnmatchcase(group, i["group"]) for i in lst)
    if namespaced:
        wl, bl = proj.get("namespaceResourceWhitelist"), proj.get("namespaceResourceBlacklist") or []
        return (wl is None or (len(wl) != 0 and inlist(wl))) and not (bl and inlist(bl))
    wl, bl = proj.get("clusterResourceWhitelist") or [], proj.get("clusterResourceBlacklist") or []
    return bool(wl) and inlist(wl) and not (bl and inlist(bl))


def objects_ok(proj, objs, server, namespace):
    for d in objs:
        g = d["apiVersion"].split("/")[0] if "/" in d["apiVersion"] else ""
        if not kind_ok(proj, g, d["kind"], True) or not dest_ok(proj, server, d["metadata"].get("namespace", namespace)):
            return False
    return True


def app_ok(proj, url, server, namespace, objs=(), name=""):
    return source_ok(proj, url) and dest_ok(proj, server, namespace, name) and objects_ok(proj, objs, server, namespace)


print("== Simulation self-check: the rules are not vacuous")
open_proj = {"sourceRepos": ["*"], "destinations": [{"server": "*", "namespace": "*"}],
             "clusterResourceWhitelist": [{"group": "*", "kind": "*"}]}
expect("an open project permits any repo, cluster, namespace and kind",
       app_ok(open_proj, "https://example.invalid/x.git", "https://10.0.0.1", "kube-system")
       and kind_ok(open_proj, "", "Secret", True) and kind_ok(open_proj, "", "Namespace", False))
expect("a nil namespaceResourceWhitelist allows every namespaced kind (why the policy forbids it)",
       kind_ok({}, "", "Secret", True))
expect("a negated namespace entry denies", not dest_ok({"destinations": [{"server": IN, "namespace": "*"}, {"server": IN, "namespace": "!kube-system"}]}, IN, "kube-system"))

hw_dev = hw
hw_prod = [d for d in yaml.safe_load_all(open(os.path.join(W, "hello-web-prod.yaml"), encoding="utf-8")) if d]
dev, prod, default = projects["dev"], projects["prod"], projects["default"]
print("== AppProject simulation: approved dev and prod Applications")
expect("dev Application (hello-web, links-dev) permitted by dev", app_ok(dev, GITOPS_URL, IN, "links-dev", hw_dev))
expect("hello-web prod render has a Deployment and Service", {"Deployment", "Service"} <= {d["kind"] for d in hw_prod})
expect("temporary prod test Application (hello-web prod values, links-prod) permitted by prod",
       app_ok(prod, GITOPS_URL, IN, "links-prod", hw_prod))
expect("in-cluster by name is the same cluster (permitted by prod)", app_ok(prod, GITOPS_URL, IN, "links-prod", hw_prod, "in-cluster"))
for sq in ("links", "analytics", "accounts", "growth", "integrations", "mobile"):
    expect(f"prod permits {sq}-prod and dev permits {sq}-dev only",
           dest_ok(prod, IN, f"{sq}-prod") and not dest_ok(prod, IN, f"{sq}-dev")
           and dest_ok(dev, IN, f"{sq}-dev") and not dest_ok(dev, IN, f"{sq}-prod"))

print("== AppProject simulation: rejected")
OTHER = "https://github.com/argoproj/argocd-example-apps.git"
for pname, proj, ns in (("dev", dev, "links-dev"), ("prod", prod, "links-prod")):
    other_env = "links-prod" if pname == "dev" else "links-dev"
    for label, url in (("an unapproved repository", OTHER),
                       ("the GitOps repository over https", "https://github.com/golden-path-teambravo/golden-path-gitops.git"),
                       ("another repository in the organisation", "git@github.com:golden-path-teambravo/golden-path.git")):
        expect(f"{pname}: {label} rejected", not app_ok(proj, url, IN, ns))
    expect(f"{pname}: cross-environment namespace {other_env} rejected", not app_ok(proj, GITOPS_URL, IN, other_env))
    for bad_ns in ("kube-system", "argocd", "default", "monitoring", ""):
        expect(f"{pname}: namespace {bad_ns or '(none)'} rejected", not app_ok(proj, GITOPS_URL, IN, bad_ns))
    expect(f"{pname}: external cluster by server rejected", not app_ok(proj, GITOPS_URL, "https://203.0.113.10", ns))
    expect(f"{pname}: external cluster by name rejected", not app_ok(proj, GITOPS_URL, "https://203.0.113.10", ns, name="prod-cluster"))
    for g, k in (("", "Secret"), ("", "ConfigMap"), ("", "Pod"), ("batch", "CronJob"), ("apps", "DaemonSet"),
                 ("rbac.authorization.k8s.io", "Role"), ("rbac.authorization.k8s.io", "RoleBinding"),
                 ("networking.k8s.io", "NetworkPolicy"), ("", "ResourceQuota"), ("argoproj.io", "Application")):
        expect(f"{pname}: namespaced {k} rejected", not kind_ok(proj, g, k, True))
    for g, k in (("", "Namespace"), ("rbac.authorization.k8s.io", "ClusterRole"),
                 ("rbac.authorization.k8s.io", "ClusterRoleBinding"), ("apiextensions.k8s.io", "CustomResourceDefinition"),
                 ("admissionregistration.k8s.io", "ValidatingWebhookConfiguration"), ("argoproj.io", "AppProject")):
        expect(f"{pname}: cluster-scoped {k} rejected", not kind_ok(proj, g, k, False))
    for g, k in (("apps", "Deployment"), ("", "Service"), ("", "ServiceAccount"), ("networking.k8s.io", "Ingress")):
        expect(f"{pname}: approved kind {k} permitted", kind_ok(proj, g, k, True))
expect("dev hello-web objects aimed at links-prod rejected by prod (dev values in prod)",
       not objects_ok(prod, [dict(d, metadata=dict(d["metadata"], namespace="links-dev")) for d in hw_dev], IN, "links-prod"))
expect("default project: GitOps repository rejected", not source_ok(default, GITOPS_URL))
expect("default project: every destination rejected", not any(dest_ok(default, IN, ns) for ns in ("links-dev", "links-prod", "argocd", "default")))
expect("default project: every kind rejected", not any(kind_ok(default, g, k, n) for g, k, n in
       (("apps", "Deployment", True), ("", "Service", True), ("", "Namespace", False))))

print("== Credential lookup simulation (v3.6.6 getRepositorySecret and repo-creds)")
# The Secret whose project matches exactly wins; an unscoped Secret is the
# fallback; with neither, a repo-creds template whose URL is a prefix applies.
def lookup(secrets, project, url=GITOPS_URL):
    same = [s for s in secrets if s["type"] == "repository" and norm_git(s["url"]) == norm_git(url)]
    exact = [s for s in same if s.get("project") == project and project]
    if exact:
        return exact[0]["name"]
    unscoped = [s for s in same if not s.get("project")]
    if unscoped:
        return unscoped[0]["name"]
    tmpl = [s for s in secrets if s["type"] == "repo-creds" and norm_git(url).startswith(norm_git(s["url"]))]
    return tmpl[0]["name"] if tmpl else None

BOOT = [{"name": "gitops-repo", "type": "repository", "url": GITOPS_URL, "project": "dev"},
        {"name": "gitops-repo-prod", "type": "repository", "url": GITOPS_URL, "project": "prod"},
        {"name": "gitops-repo-monitoring", "type": "repository", "url": GITOPS_URL, "project": "monitoring"}]
expect("dev uses gitops-repo", lookup(BOOT, "dev") == "gitops-repo")
expect("prod uses gitops-repo-prod", lookup(BOOT, "prod") == "gitops-repo-prod")
expect("monitoring uses gitops-repo-monitoring", lookup(BOOT, "monitoring") == "gitops-repo-monitoring")
expect("default finds no credentials", lookup(BOOT, "default") is None)
expect("a templated project (\"\") finds no credentials", lookup(BOOT, "") is None)
expect("another project name finds no credentials", lookup(BOOT, "platform") is None)
expect("prod's Secret is never returned to dev, nor dev's to prod",
       lookup(BOOT, "dev") != "gitops-repo-prod" and lookup(BOOT, "prod") != "gitops-repo")

def k8s(items):  # the same states as kubectl would list them, for the real policy check
    b = lambda v: base64.b64encode(v.encode()).decode()
    out = []
    for s in items:
        data = {"type": b("git"), "url": b(s["url"]), "sshPrivateKey": b("TEST-ONLY")}
        if s.get("project"):
            data["project"] = b(s["project"])
        labels = {"argocd.argoproj.io/secret-type": s["type"]}
        if s["name"] in ("gitops-repo", "gitops-repo-prod", "gitops-repo-monitoring"):
            labels["platform.linkly.internal/managed-by"] = "bootstrap-argocd"
        out.append({"kind": "Secret", "metadata": {"name": s["name"], "labels": labels}, "data": data})
    return json.dumps({"kind": "List", "items": out})

def policy_accepts(items):
    return subprocess.run([sys.executable, POLICY, "check-repo-secrets", "after", "-"], input=k8s(items),
                          capture_output=True, text=True).returncode == 0

expect("the bootstrap's own state passes the policy", policy_accepts(BOOT))
for label, extra in (("an unscoped Secret", {"name": "old", "type": "repository", "url": GITOPS_URL}),
                     ("a repo-creds template for the organisation", {"name": "org", "type": "repo-creds", "url": "git@github.com:golden-path-teambravo"})):
    state = BOOT + [extra]
    expect(f"threat: {label} would give the default project the deploy key", lookup(state, "default") == extra["name"])
    expect(f"threat: {label} is refused by the bootstrap's policy check", not policy_accepts(state))

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
