"""Chart render, CRD schema and Argo CD simulation checks.

Run through tests/argocd/run.sh, which prepares WORK, or directly:
  python3 test_render.py REPO_ROOT WORK
WORK holds render.yaml, hello-web.yaml, hello-web-prod.yaml, the policy
outputs applicationsets.json and projects.json, and the GitOps trees gitops/
(under test), pinned/ (the pinned commit), pre81/ (the last pin before
TEAMBRAVO-81, whose dev ApplicationSet clusters ran before it) and baseline/
(what the cluster's dev Applications track), with compat/ renders of every
existing dev service.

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
             "applicationsetcontroller.enable.policy.override": "false",
             "applicationsetcontroller.enable.new.git.file.globbing": "true"}.items():
    expect(f"argocd-cmd-params-cm {k} = {v}", params.get(k) == v, params.get(k))
dep = by[("Deployment", "argocd-applicationset-controller")]
env = {e["name"]: e.get("valueFrom", {}).get("configMapKeyRef", {}).get("key")
       for c in dep["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
for var, key in {"ARGOCD_APPLICATIONSET_CONTROLLER_ENABLE_SCM_PROVIDERS": "applicationsetcontroller.enable.scm.providers",
                 "ARGOCD_APPLICATIONSET_CONTROLLER_TOKENREF_STRICT_MODE": "applicationsetcontroller.enable.tokenref.strict.mode",
                 "ARGOCD_APPLICATIONSET_CONTROLLER_POLICY": "applicationsetcontroller.policy",
                 "ARGOCD_APPLICATIONSET_CONTROLLER_ENABLE_POLICY_OVERRIDE": "applicationsetcontroller.enable.policy.override",
                 "ARGOCD_APPLICATIONSET_CONTROLLER_ENABLE_NEW_GIT_FILE_GLOBBING": "applicationsetcontroller.enable.new.git.file.globbing"}.items():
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
aset = next(o for o in json.load(open(os.path.join(W, "applicationsets.json")))["items"] if o["metadata"]["name"] == "dev-services")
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

# ------------------------------------------------- TEAMBRAVO-81 additions ---
print("== TEAMBRAVO-81: Argo CD settings (chart render)")
expect("argocd-cm leaves application.resourceTrackingMethod unset, so v3.6.6 tracks by annotation",
       "application.resourceTrackingMethod" not in cm, cm.get("application.resourceTrackingMethod"))
srv = by[("Deployment", "argocd-server")]
srv_env = {e["name"]: e.get("valueFrom", {}).get("configMapKeyRef", {}).get("key")
           for c in srv["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
expect("argocd-server reads the same file matching setting",
       srv_env.get("ARGOCD_APPLICATIONSET_CONTROLLER_ENABLE_NEW_GIT_FILE_GLOBBING") == "applicationsetcontroller.enable.new.git.file.globbing")

SETS = {o["metadata"]["name"]: o for o in json.load(open(os.path.join(W, "applicationsets.json")))["items"]}
DSET, PSET = SETS["dev-services"], SETS["prod-services"]
OLD_DEV = yaml.safe_load(open(os.path.join(W, "pre81", "argocd", "applicationsets", "dev-services.yaml"), encoding="utf-8"))


def match_default(pat, path):  # default: git ls-files pathspec, "*" also matches "/"
    return fnmatch.fnmatchcase(path, pat)


def match_strict(pat, path):  # new globbing (doublestar): "*" is one folder
    a, b = pat.split("/"), path.split("/")
    return len(a) == len(b) and all(fnmatch.fnmatchcase(y, x) for x, y in zip(a, b))


def generate(appset, files, match):
    """Port of the Git file generator plus validateGeneratedApplications (v3.6.6).

    Returns ({name: Application}, duplicate names). Params: path = folder of the
    file, basename = last folder, segments = folder split on "/". Applications
    whose name is generated more than once are all dropped, not overwritten.
    """
    spec = appset["spec"]
    pats = [f["path"] for g in spec["generators"] for f in g["git"]["files"]]
    out, seen, dups = [], set(), set()
    for fp in sorted({f for f in files for p in pats if match(p, f)}):
        d = fp.rsplit("/", 1)[0]
        segs = d.split("/")
        text = json.dumps(spec["template"])
        text = re.sub(r"\{\{ index \.path\.segments (\d+) \}\}", lambda m: segs[int(m.group(1))], text)
        text = text.replace("{{ .path.basename }}", segs[-1]).replace("{{ .path.path }}", d)
        app = json.loads(text)
        if app["metadata"]["name"] in seen:
            dups.add(app["metadata"]["name"])
        seen.add(app["metadata"]["name"])
        out.append(app)
    return {a["metadata"]["name"]: a for a in out if a["metadata"]["name"] not in dups}, dups


def tree_files(root):
    base = os.path.join(root, "services")
    return sorted(os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/")
                  for dp, _, fs in os.walk(base) for f in fs)


print("== TEAMBRAVO-81 simulation: which files the ApplicationSets read")
for path, want_dev, want_prod, want_dev_default in [
    ("services/links/hello-web/values-dev.yaml", "links-hello-web-dev", None, "links-hello-web-dev"),
    ("services/links/hello-web/values-prod.yaml", None, "links-hello-web-prod", None),
    ("services/integrations/payment-webhook/values-dev.yaml", "integrations-payment-webhook-dev", None, "integrations-payment-webhook-dev"),
    ("services/links/team/web/values-dev.yaml", None, None, "links-web-dev"),
    ("services/payments/web/values-dev.yaml", None, None, None),
    ("services/links-a/web/values-dev.yaml", None, None, None),
    ("services/links/web/values-staging.yaml", None, None, None),
    ("services/values-dev.yaml", None, None, None),
    ("argocd/applicationsets/values-dev.yaml", None, None, None),
]:
    got_dev = list(generate(DSET, [path], match_strict)[0]) or [None]
    got_prod = list(generate(PSET, [path], match_strict)[0]) or [None]
    expect(f"strict matching: {path} -> dev {want_dev}, prod {want_prod}", got_dev == [want_dev] and got_prod == [want_prod], (got_dev, got_prod))
    got_default = list(generate(DSET, [path], match_default)[0]) or [None]
    expect(f"default matching would give dev {want_dev_default} for {path}", got_default == [want_dev_default], got_default)

print("== TEAMBRAVO-81 simulation: discovery from the tested GitOps tree")
FILES = tree_files(os.path.join(W, "gitops"))
dev_apps, dev_dups = generate(DSET, FILES, match_strict)
prod_apps, prod_dups = generate(PSET, FILES, match_strict)
# One Application per services/<squad>/<service>/values-<env>.yaml in the six
# squad folders, whatever services the tree has now (it was only hello-web
# when TEAMBRAVO-81 was written).
SQUAD_FOLDERS = ("links", "analytics", "accounts", "growth", "integrations", "mobile")
def expected_apps(env):
    out = []
    for p in FILES:
        parts = p.split("/")
        if len(parts) == 4 and parts[1] in SQUAD_FOLDERS and parts[3] == f"values-{env}.yaml":
            out.append(f"{parts[1]}-{parts[2]}-{env}")
    return sorted(out)
expect("dev Applications from the tree: one per values-dev.yaml, including links-hello-web-dev",
       sorted(dev_apps) == expected_apps("dev") and "links-hello-web-dev" in dev_apps and not dev_dups, sorted(dev_apps))
# links/test-service is the prod example that stays in the tree (hello-web
# prod was removed in golden-path-gitops #45, TEAMBRAVO-103).
PROD_APP, PROD_SERVICE = "links-test-service-prod", "test-service"
expect(f"prod Applications from the tree: one per values-prod.yaml, including {PROD_APP}",
       sorted(prod_apps) == expected_apps("prod") and PROD_APP in prod_apps and not prod_dups, sorted(prod_apps))
pa = prod_apps.get(PROD_APP, {"spec": {}})
expect(f"{PROD_APP}: project prod, namespace links-prod, in-cluster",
       pa["spec"].get("project") == "prod" and pa["spec"].get("destination") == {"server": IN, "namespace": "links-prod"})
helm = (pa["spec"].get("sources") or [{}])[0].get("helm", {})
expect(f"{PROD_APP}: release {PROD_SERVICE}, only values-prod.yaml",
       {k: helm.get(k) for k in ("releaseName", "valueFiles")}
       == {"releaseName": PROD_SERVICE, "valueFiles": [f"$values/services/links/{PROD_SERVICE}/values-prod.yaml"]})
expect(f"{PROD_APP}: Helm renders with the pinned kubeVersion and apiVersions (TEAMBRAVO-119)",
       helm.get("kubeVersion") == "1.36.0" and "apps/v1/Deployment" in (helm.get("apiVersions") or []), helm)
expect(f"{PROD_APP}: automatic sync, no self-heal, no pruning (TEAMBRAVO-119)",
       pa["spec"].get("syncPolicy", {}).get("automated") == {"enabled": True, "selfHeal": False, "prune": False})
try:
    validate(dict(pa, apiVersion="argoproj.io/v1alpha1", kind="Application", metadata=dict(pa["metadata"], namespace="argocd")))
    expect(f"generated Application {PROD_APP} matches the CRD schema", True)
except jsonschema.ValidationError as e:
    expect(f"generated Application {PROD_APP} matches the CRD schema", False, e.message)
expect("prod Application permitted by the prod project (simulation)", app_ok(prod, pa["spec"]["sources"][0]["repoURL"], IN, "links-prod", hw_prod))
expect("prod Application refused by the dev project (simulation)", not dest_ok(dev, IN, pa["spec"]["destination"]["namespace"]))
expect("prod generator finds gitops-repo-prod, not dev's Secret", lookup(BOOT, resolve(PSET["spec"]["template"]["spec"]["project"])) == "gitops-repo-prod")

new_files = FILES + ["services/growth/new-api/values-dev.yaml", "services/growth/new-api/values-prod.yaml"]
dev2, _ = generate(DSET, new_files, match_strict)
prod2, _ = generate(PSET, new_files, match_strict)
expect("a new approved service gets growth-new-api-dev and growth-new-api-prod, without a bootstrap run",
       set(dev2) - set(dev_apps) == {"growth-new-api-dev"} and set(prod2) - set(prod_apps) == {"growth-new-api-prod"})
expect("the new service deploys only to growth-dev (project dev) and growth-prod (project prod)",
       dev2["growth-new-api-dev"]["spec"]["destination"]["namespace"] == "growth-dev" and dev2["growth-new-api-dev"]["spec"]["project"] == "dev"
       and prod2["growth-new-api-prod"]["spec"]["destination"]["namespace"] == "growth-prod" and prod2["growth-new-api-prod"]["spec"]["project"] == "prod")
expect("adding a service leaves every existing Application byte-identical",
       all(json.dumps(dev2[n], sort_keys=True) == json.dumps(dev_apps[n], sort_keys=True) for n in dev_apps)
       and all(json.dumps(prod2[n], sort_keys=True) == json.dumps(prod_apps[n], sort_keys=True) for n in prod_apps))
coll = FILES + ["services/links/extra/hello-web/values-dev.yaml"]
apps_d, dups_d = generate(DSET, coll, match_default)
apps_s, dups_s = generate(DSET, coll, match_strict)
expect("default matching: a nested hello-web folder collides and Argo CD drops both (existing app frozen, not overwritten)",
       dups_d == {"links-hello-web-dev"} and "links-hello-web-dev" not in apps_d)
expect("strict matching (the bootstrap's setting): the nested folder is ignored, no collision",
       not dups_s and "links-hello-web-dev" in apps_s and json.dumps(apps_s["links-hello-web-dev"], sort_keys=True) == json.dumps(dev_apps["links-hello-web-dev"], sort_keys=True))

print("== TEAMBRAVO-81: existing dev Applications are unchanged")
BASE_FILES = tree_files(os.path.join(W, "baseline"))
before, b_dups = generate(OLD_DEV, BASE_FILES, match_default)   # before TEAMBRAVO-81: pre-81 set, default matching
after, a_dups = generate(DSET, BASE_FILES, match_strict)         # after: new set, strict matching
expect(f"same dev Application names before and after ({', '.join(sorted(before)) or 'none'})", sorted(before) == sorted(after) and before and not b_dups and not a_dups, (sorted(before), sorted(after)))
for n in sorted(before):
    b, a = json.loads(json.dumps(before[n])), json.loads(json.dumps(after[n]))
    bo, ao = b["spec"]["syncPolicy"].pop("syncOptions"), a["spec"]["syncPolicy"].pop("syncOptions")
    expect(f"{n}: name, labels, project, sources, Helm release, values file, destination and automated sync unchanged", a == b)
    expect(f"{n}: the only change is FailOnSharedResource=true added to the sync options", ao == bo + ["FailOnSharedResource=true"], (bo, ao))
# Merging the GitOps PR, before any new pin: the ApplicationSet running before
# TEAMBRAVO-81 (pre-81 pin, default matching) reads the merged tree. It must generate exactly
# what it generates from the baseline, so the merge alone changes nothing.
merged, m_dups = generate(OLD_DEV, FILES, match_default)
expect("merging the GitOps changes alone: the running (pre-81) dev ApplicationSet generates the same Applications",
       not m_dups and json.dumps(merged, sort_keys=True) == json.dumps(before, sort_keys=True), sorted(merged))
expect("merging the GitOps changes alone: no prod Application exists until the new pin is bootstrapped",
       not any(n.endswith("-prod") for n in merged))
compat = sorted(f for f in os.listdir(os.path.join(W, "compat")) if f.endswith(".before.yaml"))
expect(f"existing dev services rendered before and after: {len(compat)}", len(compat) >= 1 and len(compat) == len(before))
for f in compat:
    svc = f[:-len(".before.yaml")]
    load_docs = lambda name: sorted((d for d in yaml.safe_load_all(open(os.path.join(W, "compat", name), encoding="utf-8")) if d), key=lambda d: (d["kind"], d["metadata"]["name"]))
    after_name = svc + ".after.yaml"
    ok = os.path.exists(os.path.join(W, "compat", after_name)) and load_docs(f) == load_docs(after_name)
    expect(f"{svc}: rendered Deployment, Service and ServiceAccount identical (real helm template, baseline vs tested tree)", ok)

print("== TEAMBRAVO-81: dev and prod configuration (real helm template)")
img = lambda docs: sorted(c["image"] for d in docs if d["kind"] == "Deployment" for c in d["spec"]["template"]["spec"]["containers"])
res = lambda docs: [c.get("resources") for d in docs if d["kind"] == "Deployment" for c in d["spec"]["template"]["spec"]["containers"]]
expect("hello-web uses the same immutable image digest in dev and prod", img(hw_dev) == img(hw_prod) and all("@sha256:" in i for i in img(hw_prod)), (img(hw_dev), img(hw_prod)))
expect("dev and prod are configured independently (prod has its own resources)", res(hw_dev) != res(hw_prod), (res(hw_dev), res(hw_prod)))
label = lambda docs, k: {d["spec"]["template"]["metadata"]["labels"].get(k) for d in docs if d["kind"] == "Deployment"}
# hello-web prod was removed in golden-path-gitops #45 (TEAMBRAVO-103), so run.sh
# renders the chart's prod example instead, whose team label is "platform".
expect("environment labels: dev in dev, prod in prod; team links in dev, one team label in prod",
       label(hw_dev, "environment") == {"dev"} and label(hw_prod, "environment") == {"prod"}
       and label(hw_dev, "team") == {"links"} and len(label(hw_prod, "team") - {None}) == 1,
       (label(hw_dev, "team"), label(hw_prod, "team")))
expect("prod resources carry no namespace of their own (Argo CD sets links-prod)", all("namespace" not in d["metadata"] for d in hw_prod))

print("== TEAMBRAVO-81 simulation: FailOnSharedResource (v3.6.6 controller/sync.go and state.go)")
# The controller raises SharedResourceWarning when a live object's tracking
# annotation (argocd.argoproj.io/tracking-id, "<app>:<group>/<kind>:<ns>/<name>")
# names another Application; with FailOnSharedResource=true the sync then fails.
def tracked(docs, app):
    out = []
    for d in docs:
        g = d["apiVersion"].rpartition("/")[0]
        d = json.loads(json.dumps(d))
        d["metadata"].setdefault("annotations", {})["argocd.argoproj.io/tracking-id"] = f"{app}:{g}/{d['kind']}:links-dev/{d['metadata']['name']}"
        out.append(d)
    return out


def sync_allowed(app_name, sync_options, desired, live):
    live_by = {(d["kind"], d["metadata"]["name"]): d for d in live}
    for d in desired:
        l = live_by.get((d["kind"], d["metadata"]["name"]))
        owner = ((l or {}).get("metadata", {}).get("annotations") or {}).get("argocd.argoproj.io/tracking-id", "").split(":")[0]
        if owner and owner != app_name and "FailOnSharedResource=true" in sync_options:
            return False
    return True


live = tracked(hw_dev, "links-hello-web-dev")
opts = DSET["spec"]["template"]["spec"]["syncPolicy"]["syncOptions"]
expect("links-hello-web-dev may keep syncing its own resources", sync_allowed("links-hello-web-dev", opts, hw_dev, live))
expect("another Application rendering the same names cannot sync over them", not sync_allowed("links-hello-web-service-dev", opts, hw_dev, live))
expect("without FailOnSharedResource (pre-81) it could take them over", sync_allowed("links-hello-web-service-dev", ["CreateNamespace=false"], hw_dev, live))
expect("limitation: an object no Application tracks yet is not detected", sync_allowed("links-hello-web-service-dev", opts, hw_dev, hw_dev))


print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
