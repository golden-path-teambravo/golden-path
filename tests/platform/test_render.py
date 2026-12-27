"""Render checks for the platform controllers (TEAMBRAVO-83).

Renders the pinned charts with the values in kubernetes/platform/ using real
`helm template`, then checks what Kubernetes would receive.
Usage: test_render.py REPO_ROOT CHART_DIR
"""
import os
import re
import subprocess
import sys
import tarfile

import yaml

REPO, CHARTS = sys.argv[1:3]
PLATFORM = os.path.join(REPO, "kubernetes", "platform")
passed = failed = 0


def expect(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}" + (f"  -> {detail}" if detail else ""))


def lock():
    entries = {}
    for line in open(os.path.join(PLATFORM, "charts.lock"), encoding="utf-8"):
        if line.strip() and not line.startswith("#"):
            release, namespace, chart, version, repo, sha = line.split()
            entries[release] = dict(namespace=namespace, chart=chart, version=version, repo=repo, sha=sha)
    return entries


LOCK = lock()


def render(release, *extra):
    e = LOCK[release]
    out = subprocess.run(
        ["helm", "template", release, os.path.join(CHARTS, f"{e['chart']}-{e['version']}.tgz"),
         "--namespace", e["namespace"], "--values", os.path.join(PLATFORM, release, "values.yaml"), *extra],
        check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind):
    found = [d for d in docs if d["kind"] == kind]
    return found[0] if len(found) == 1 else None


def kinds(docs):
    return sorted({d["kind"] for d in docs})


def restricted(pod_spec):
    pod = pod_spec.get("securityContext") or {}
    for c in pod_spec["containers"]:
        sc = c.get("securityContext") or {}
        seccomp = (sc.get("seccompProfile") or pod.get("seccompProfile") or {}).get("type")
        if not (sc.get("allowPrivilegeEscalation") is False and "ALL" in (sc.get("capabilities") or {}).get("drop", [])
                and (sc.get("runAsNonRoot") or pod.get("runAsNonRoot")) and seccomp == "RuntimeDefault"
                and not sc.get("privileged")):
            return False
    return not pod_spec.get("hostNetwork") and not any("hostPath" in v for v in pod_spec.get("volumes", []))


print("== charts.lock")
expect("three charts: controller, Traefik, cert-manager", list(LOCK) == ["aws-load-balancer-controller", "traefik", "cert-manager"], list(LOCK))
for release, e in LOCK.items():
    path = os.path.join(CHARTS, f"{e['chart']}-{e['version']}.tgz")
    with tarfile.open(path) as t:
        meta = yaml.safe_load(t.extractfile(f"{e['chart']}/Chart.yaml"))
    expect(f"{release}: chart file is {e['chart']} {e['version']}", meta["name"] == e["chart"] and meta["version"] == e["version"])
    expect(f"{release}: https repository", e["repo"].startswith("https://"))
    expect(f"{release}: release namespace has its own values folder", os.path.isfile(os.path.join(PLATFORM, release, "values.yaml")))

print("== namespaces")
ns = {d["metadata"]["name"]: d for d in yaml.safe_load_all(open(os.path.join(PLATFORM, "namespaces.yaml"), encoding="utf-8")) if d}
expect("namespaces for both releases", set(ns) == {e["namespace"] for e in LOCK.values()}, sorted(ns))
for name, d in ns.items():
    labels = d["metadata"].get("labels", {})
    expect(f"{name}: Pod Security restricted (enforce, audit, warn)",
           all(labels.get(f"pod-security.kubernetes.io/{m}") == "restricted" for m in ("enforce", "audit", "warn")))

print("== Traefik")
t = render("traefik")
expect("only the expected kinds (no CRD routes, Gateway, dashboard route, Secret or chart RBAC)",
       kinds(t) == ["Deployment", "IngressClass", "PodDisruptionBudget", "Service", "ServiceAccount"], kinds(t))
svc = one(t, "Service")
dep = one(t, "Deployment")
pod = dep["spec"]["template"]["spec"]
c = pod["containers"][0]
args = c["args"]
ann = svc["metadata"].get("annotations", {})
expect("one Service, type LoadBalancer", svc is not None and svc["spec"]["type"] == "LoadBalancer")
expect("Service is handled by the AWS Load Balancer Controller (NLB class)",
       svc["spec"].get("loadBalancerClass") == "service.k8s.aws/nlb")
expect("internet-facing NLB with IP targets",
       ann.get("service.beta.kubernetes.io/aws-load-balancer-scheme") == "internet-facing"
       and ann.get("service.beta.kubernetes.io/aws-load-balancer-nlb-target-type") == "ip")
ports = {p["port"]: p for p in svc["spec"]["ports"]}
expect("Service exposes exactly 80 (web) and 443 (websecure), TCP",
       sorted(ports) == [80, 443] and ports[80]["targetPort"] == "web" and ports[443]["targetPort"] == "websecure"
       and all(p.get("protocol", "TCP") == "TCP" for p in ports.values()), sorted(ports))
cports = {p["name"]: p["containerPort"] for p in c["ports"]}
expect("web and websecure target container ports 8000 and 8443",
       cports.get("web") == 8000 and cports.get("websecure") == 8443, cports)
expect("entry points listen on the container ports",
       "--entryPoints.web.address=:8000/tcp" in args and "--entryPoints.websecure.address=:8443/tcp" in args)
# Health check: the NLB calls the same endpoint as the pod's readiness probe
hc_port = ann.get("service.beta.kubernetes.io/aws-load-balancer-healthcheck-port")
hc_path = ann.get("service.beta.kubernetes.io/aws-load-balancer-healthcheck-path")
expect("NLB health check is HTTP",
       ann.get("service.beta.kubernetes.io/aws-load-balancer-healthcheck-protocol") == "HTTP")
expect("health check port is the traefik entry point's container port",
       hc_port is not None and int(hc_port) == cports.get("traefik") and f"--entryPoints.traefik.address=:{hc_port}/tcp" in args,
       (hc_port, cports.get("traefik")))
expect("ping is enabled and served on the traefik entry point (the default)",
       "--ping=true" in args and not any(a.startswith("--ping.entrypoint") for a in args))
rp = c["readinessProbe"]["httpGet"]
expect("health check path and port match the readiness probe (/ping)",
       hc_path == "/ping" and rp["path"] == hc_path and str(rp["port"]) == str(hc_port), (hc_path, rp))
expect("the health check port is not exposed on the NLB", int(hc_port) not in [p["port"] for p in svc["spec"]["ports"]]
       and "traefik" not in [p["targetPort"] for p in svc["spec"]["ports"]])
expect("no dashboard or insecure API",
       "--api.dashboard=false" in args and not any(a.startswith("--api.insecure") for a in args)
       and not any(a.startswith("--api.debug") for a in args))
expect("Kubernetes Ingress provider only (no CRD or Gateway provider)",
       "--providers.kubernetesingress" in args
       and not any(a.startswith(("--providers.kubernetescrd", "--providers.kubernetesgateway")) for a in args))
expect("ExternalName Services not allowed",
       not any(a.startswith("--providers.kubernetesingress.allowexternalnameservices") for a in args))
expect("Ingress status publishes the Traefik Service address",
       "--providers.kubernetesingress.ingressendpoint.publishedservice=traefik/traefik" in args)
expect("no HTTP to HTTPS redirect (keeps port 80 open for HTTP-01)",
       not any("redirect" in a.lower() for a in args))
expect("no version check or usage reporting",
       "--global.checkNewVersion=false" in args and not any(a.startswith("--global.sendanonymoususage=true") for a in args))
ic = one(t, "IngressClass")
expect("IngressClass traefik, not the default class",
       ic["metadata"]["name"] == "traefik" and ic["spec"]["controller"] == "traefik.io/ingress-controller"
       and ic["metadata"].get("annotations", {}).get("ingressclass.kubernetes.io/is-default-class") == "false")
expect("two replicas with a disruption budget",
       dep["spec"]["replicas"] == 2 and one(t, "PodDisruptionBudget")["spec"].get("maxUnavailable") == 1)
expect("pods meet Pod Security restricted", restricted(pod))
expect("resource requests set", bool((c.get("resources") or {}).get("requests")))

print("== Traefik RBAC (TEAMBRAVO-116, 117: no Secrets outside the namespaces it watches)")
sys.path.insert(0, os.path.join(REPO, "scripts", "deploy-verifier"))
import key_exposure  # noqa: E402  the verifier's own, unchanged exposure check

script = open(os.path.join(REPO, "scripts", "bootstrap-deploy-verifier.sh"), encoding="utf-8").read()
squads = re.search(r"SQUAD_NAMESPACES=\(([^)]*)\)", script).group(1).split()
traefik_rbac = [d for d in yaml.safe_load_all(open(os.path.join(PLATFORM, "traefik", "rbac.yaml"), encoding="utf-8")) if d]
tls_access = [d for d in yaml.safe_load_all(open(os.path.join(PLATFORM, "traefik", "tls-secret-access.yaml"),
                                                  encoding="utf-8")) if d]
watched = [a.split("=", 1)[1].split(",") for a in args if a.startswith("--providers.kubernetesingress.namespaces=")]
expect("Traefik watches exactly its own namespace and the 12 squad namespaces",
       len(squads) == 12 and watched == [["traefik"] + squads], watched)
expect("deploy-verifier is never watched", "deploy-verifier" not in sum(watched, []))
expect("not the chart's namespaced RBAC mode (it turns IngressClass lookup off)",
       not any("disableClusterScopeResources" in a or "disableingressclasslookup" in a.lower() for a in args))


def grants(rules):
    return {(g, r, v) for rule in rules for g in rule.get("apiGroups", []) for r in rule.get("resources", [])
            for v in rule.get("verbs", [])}


def secret_grants(rules):
    return {x for x in grants(rules) if x[0] == "" and x[1] in ("secrets", "*")}


ours = {(d["kind"], d["metadata"]["name"], d["metadata"].get("namespace")): d for d in traefik_rbac}
chart_rbac = render("traefik", "--set", "rbac.enabled=true")
chart_cr, chart_role = one(chart_rbac, "ClusterRole"), one(chart_rbac, "Role")
our_cr = ours.get(("ClusterRole", "linkly-traefik", None))
our_role = ours.get(("Role", "linkly-traefik", "traefik"))
expect("ClusterRole: exactly the chart's rules without Secrets",
       our_cr is not None and chart_cr is not None and secret_grants(chart_cr["rules"])
       and grants(our_cr["rules"]) == grants(chart_cr["rules"]) - secret_grants(chart_cr["rules"]))
expect("Role in traefik: the chart's Role plus Secret read there only",
       our_role is not None and chart_role is not None
       and grants(our_role["rules"]) == grants(chart_role["rules"]) | {("", "secrets", v) for v in ("get", "list", "watch")})
tls_roles = [d for d in tls_access if d["kind"] == "Role"]
tls_bindings = [d for d in tls_access if d["kind"] == "RoleBinding"]
expect("TLS Secret access: one Role and RoleBinding in each squad namespace, nowhere else",
       sorted(d["metadata"]["namespace"] for d in tls_roles) == sorted(squads)
       and sorted(d["metadata"]["namespace"] for d in tls_bindings) == sorted(squads) and len(tls_access) == 24)
expect("TLS Roles allow only get, list and watch on Secrets",
       all(grants(d["rules"]) == {("", "secrets", v) for v in ("get", "list", "watch")} for d in tls_roles))
bindings = [d for d in traefik_rbac + tls_access if d["kind"].endswith("Binding")]
expect("every binding is for ServiceAccount traefik/traefik only",
       bindings and all(d["subjects"] == [{"kind": "ServiceAccount", "name": "traefik", "namespace": "traefik"}]
                        for d in bindings))
expect("each binding refers to its own role in the same file",
       all((d["roleRef"]["kind"], d["roleRef"]["name"],
            d["metadata"].get("namespace") if d["roleRef"]["kind"] == "Role" else None) in
           {(k, n, ns) for (k, n, ns) in ours} | {("Role", "linkly-traefik-tls", r["metadata"]["namespace"]) for r in tls_roles}
           for d in bindings))
cluster_objs = [d for d in t + traefik_rbac if d["kind"] in ("ClusterRole", "ClusterRoleBinding")]
exposure = key_exposure.rbac_findings(cluster_objs, [])
expect("key_exposure.py finds nothing for Traefik", "ServiceAccount:traefik/traefik" not in exposure, exposure)
chart_exposure = key_exposure.rbac_findings([d for d in chart_rbac if d["kind"] in ("ClusterRole", "ClusterRoleBinding")], [])
expect("control: the chart's own RBAC is a finding", "ServiceAccount:traefik/traefik" in chart_exposure, chart_exposure)

print("== AWS Load Balancer Controller")
lbc = render("aws-load-balancer-controller", "--set-string", "clusterName=linkly-eks",
             "--set-string", "region=eu-west-2", "--set-string", "vpcId=vpc-0123456789abcdef0")
ld = one(lbc, "Deployment")
lpod = ld["spec"]["template"]["spec"]
largs = lpod["containers"][0]["args"]
expect("cluster, region and VPC come from the bootstrap",
       {"--cluster-name=linkly-eks", "--aws-region=eu-west-2", "--aws-vpc-id=vpc-0123456789abcdef0"} <= set(largs))
expect("only watches the traefik namespace", "--watch-namespace=traefik" in largs)
expect("ignores the ingress class annotation", "--disable-ingress-class-annotation=true" in largs)
expect("no IngressClass or IngressClassParams created",
       not any(d["kind"] in ("IngressClass", "IngressClassParams") for d in lbc))
hooks = [h["name"] for d in lbc if d["kind"].endswith("WebhookConfiguration") for h in d["webhooks"]]
expect("no Service mutator webhook (never claims other LoadBalancer Services)",
       not any(h.startswith("mservice") for h in hooks), hooks)
expect("no Ingress validation webhook (Ingress changes never depend on the controller)",
       "vingress.elbv2.k8s.aws" not in hooks, hooks)
expect("default scheme for unannotated Services is internal", "--default-load-balancer-scheme=internal" in largs)
expect("Shield and WAF calls are off",
       {"--enable-shield=false", "--enable-waf=false", "--enable-wafv2=false"} <= set(largs))
tags = next((a.split("=", 1)[1] for a in largs if a.startswith("--default-tags=")), "")
expect("the four mandatory tags on everything it creates",
       {kv.split("=")[0] for kv in tags.split(",") if kv} >= {"team", "service", "environment", "cost-centre"}, tags)
sa = one(lbc, "ServiceAccount")
expect("service account aws-load-balancer-controller, Pod Identity (no IRSA annotation)",
       sa["metadata"]["name"] == "aws-load-balancer-controller"
       and "eks.amazonaws.com/role-arn" not in (sa["metadata"].get("annotations") or {}))
expect("pods meet Pod Security restricted", restricted(lpod))

print("== ExternalDNS (installed only by scripts/enable-external-dns.sh)")
EDNS_DIR = os.path.join(PLATFORM, "external-dns")
edns_lock = [l.split() for l in open(os.path.join(EDNS_DIR, "chart.lock"), encoding="utf-8") if l.strip() and not l.startswith("#")]
expect("chart.lock pins external-dns 1.24.0 over https",
       len(edns_lock) == 1 and edns_lock[0][:4] == ["external-dns", "external-dns", "external-dns", "1.24.0"]
       and edns_lock[0][4].startswith("https://"))
expect("not installed by the platform bootstrap", "external-dns" not in LOCK)
with tarfile.open(os.path.join(CHARTS, "external-dns-1.24.0.tgz")) as t:
    meta = yaml.safe_load(t.extractfile("external-dns/Chart.yaml"))
expect("chart file is external-dns 1.24.0 (app 0.24.0)", meta["version"] == "1.24.0" and meta["appVersion"] == "0.24.0")
edns = [d for d in yaml.safe_load_all(subprocess.run(
    ["helm", "template", "external-dns", os.path.join(CHARTS, "external-dns-1.24.0.tgz"), "--namespace", "external-dns",
     "--values", os.path.join(EDNS_DIR, "values.yaml"), "--set-string", "domainFilters[0]=linkly.test",
     "--set-string", "extraArgs.zone-id-filter=Z0123456789ABCDEFGHIJ"],
    check=True, capture_output=True, text=True).stdout) if d]
epod = one(edns, "Deployment")["spec"]["template"]["spec"]
eargs = epod["containers"][0]["args"]
expect("only the Ingress source, Ingresses of class traefik only",
       [a for a in eargs if a.startswith("--source=")] == ["--source=ingress"] and "--ingress-class=traefik" in eargs)
expect("limited to the project zone ID and domain, public zones",
       {"--zone-id-filter=Z0123456789ABCDEFGHIJ", "--domain-filter=linkly.test", "--aws-zone-type=public"} <= set(eargs)
       and len([a for a in eargs if a.startswith(("--zone-id-filter", "--domain-filter"))]) == 2)
expect("TXT registry with a stable owner ID, sync policy",
       {"--registry=txt", "--txt-owner-id=linkly-eks", "--policy=sync", "--provider=aws"} <= set(eargs))
expect("manages only A and AAAA (plus its TXT records), matching the IAM policy",
       [a for a in eargs if a.startswith("--managed-record-types")] == ["--managed-record-types=A", "--managed-record-types=AAAA"])
expect("hosts from spec.rules only: spec.tls hosts ignored",
       "--ignore-ingress-tls-spec" in eargs and not any(a.startswith("--ignore-ingress-rules-spec") for a in eargs))
expect("no --ignore-hostname-annotation or --fqdn-template (0.24.0 refuses the first without the second;"
       " the hostname policy denies external-dns annotations instead)",
       not any(a.startswith(("--ignore-hostname-annotation", "--fqdn-template")) for a in eargs))
expect("no zone tag filter (the IAM policy has no ListTagsForResources)",
       not any(a.startswith("--aws-zone-tags") for a in eargs))
erules = [r for d in edns if d["kind"] == "ClusterRole" for r in d["rules"]]
expect("Kubernetes access is read-only, Ingresses only",
       all(set(r["verbs"]) <= {"get", "list", "watch"} and r["resources"] == ["ingresses"] for r in erules) and erules)
esa = one(edns, "ServiceAccount")
expect("service account external-dns, Pod Identity (no IRSA annotation)",
       esa["metadata"]["name"] == "external-dns" and "eks.amazonaws.com/role-arn" not in (esa["metadata"].get("annotations") or {}))
expect("pods meet Pod Security restricted", restricted(epod))
ens = yaml.safe_load(open(os.path.join(EDNS_DIR, "namespace.yaml"), encoding="utf-8"))
expect("namespace external-dns is restricted",
       ens["metadata"]["name"] == "external-dns" and ens["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted")
econfig = dict(l.split("=", 1) for l in open(os.path.join(EDNS_DIR, "config.env"), encoding="utf-8").read().splitlines()
               if l and not l.startswith("#"))
expect("config names the hostname policy and binding; approved project domain and zone",
       econfig == {"PROJECT_DOMAIN": "project-hub.click", "ZONE_ID": "Z0252879EK2ZQHSL3BBK", "HOSTNAME_POLICY": "ingress-hostnames",
                   "HOSTNAME_POLICY_BINDING": "ingress-hostnames-squads"}, econfig)
foundation_vars = open(os.path.join(REPO, "terraform", "foundation", "variables.tf"), encoding="utf-8").read()
fdomain = re.search(r'variable\s+"project_domain"\s*\{[^}]*?default\s*=\s*"([^"]+)"', foundation_vars)
expect("config domain is the domain of the foundation zone (project_domain)",
       fdomain is not None and fdomain.group(1) == econfig.get("PROJECT_DOMAIN"), fdomain and fdomain.group(1))
expect("config zone ID is a Route 53 hosted zone ID, as the script requires",
       re.fullmatch(r"Z[A-Z0-9]{1,32}", econfig.get("ZONE_ID", "")) is not None)
hostname_docs = [d for d in yaml.safe_load_all(open(os.path.join(PLATFORM, "admission", "ingress-hostnames.yaml"),
                                                    encoding="utf-8")) if d]
hpolicy = one(hostname_docs, "ValidatingAdmissionPolicy")
hbinding = one(hostname_docs, "ValidatingAdmissionPolicyBinding")
expect("config names the committed admission policy and binding",
       hpolicy["metadata"]["name"] == econfig.get("HOSTNAME_POLICY")
       and hbinding["metadata"]["name"] == econfig.get("HOSTNAME_POLICY_BINDING"))
expect("that binding enforces that policy (Deny) and the policy fails closed, as the gate requires",
       hbinding["spec"]["policyName"] == hpolicy["metadata"]["name"]
       and "Deny" in hbinding["spec"].get("validationActions", [])
       and hpolicy["spec"].get("failurePolicy", "Fail") == "Fail")
expect("the binding exempts the external-dns namespace (ExternalDNS creates no Ingresses)",
       "external-dns" in str(hbinding["spec"].get("matchResources", {})))
print("== cert-manager")
cm = render("cert-manager")
expect("CRDs installed by the chart and kept on uninstall",
       sorted(d["metadata"]["name"].split(".")[0] for d in cm if d["kind"] == "CustomResourceDefinition")
       == ["certificaterequests", "certificates", "challenges", "clusterissuers", "issuers", "orders"]
       and all(d["metadata"].get("annotations", {}).get("helm.sh/resource-policy") == "keep"
               for d in cm if d["kind"] == "CustomResourceDefinition"))
expect("no issuer, certificate or monitoring object in the install",
       not any(d["kind"] in ("ClusterIssuer", "Issuer", "Certificate", "ServiceMonitor", "PodMonitor") for d in cm))
expect("everything namespaced is in cert-manager (no Role in kube-system)",
       {d["metadata"]["namespace"] for d in cm if "namespace" in d["metadata"]} == {"cert-manager"})
cm_deps = {d["metadata"]["name"]: d for d in cm if d["kind"] == "Deployment"}
expect("controller, webhook and cainjector", sorted(cm_deps) == ["cert-manager", "cert-manager-cainjector", "cert-manager-webhook"])
expect("leader election in cert-manager", all(
    "--leader-election-namespace=cert-manager" in cm_deps[n]["spec"]["template"]["spec"]["containers"][0]["args"]
    for n in ("cert-manager", "cert-manager-cainjector")))
expect("all pods (including the startup check job) meet Pod Security restricted",
       all(restricted(d["spec"]["template"]["spec"]) for d in cm if d["kind"] in ("Deployment", "Job")))
cm_hooks = [h for d in cm if d["kind"].endswith("WebhookConfiguration") for h in d["webhooks"]]
expect("webhooks only cover cert-manager's own API groups",
       cm_hooks and all(set(g for r in h["rules"] for g in r["apiGroups"]) <= {"cert-manager.io", "acme.cert-manager.io"}
                        for h in cm_hooks))
expect("no Gateway API support enabled", not any("enableGatewayAPI: true" in str(d) for d in cm))
issuer = yaml.safe_load(open(os.path.join(PLATFORM, "cert-manager", "cluster-issuer.yaml"), encoding="utf-8"))
http01 = issuer["spec"]["acme"]["solvers"][0]["http01"]["ingress"]
expect("issuer template: HTTP-01 through Traefik with a ClusterIP solver Service",
       http01 == {"ingressClassName": "traefik", "serviceType": "ClusterIP"})
expect("issuer template: solver limited to the project domain",
       issuer["spec"]["acme"]["solvers"][0]["selector"] == {"dnsZones": ["PROJECT_DOMAIN"]}
       and len(issuer["spec"]["acme"]["solvers"]) == 1)
config = dict(l.split("=", 1) for l in open(os.path.join(PLATFORM, "cert-manager", "issuer-config.env"), encoding="utf-8").read().splitlines()
              if l and not l.startswith("#"))
expect("issuer config: only the project domain, the same one ExternalDNS and the hostname policy use",
       config == {"PROJECT_DOMAIN": "project-hub.click"} and econfig["PROJECT_DOMAIN"] == config["PROJECT_DOMAIN"]
       and "'.project-hub.click'" in open(os.path.join(PLATFORM, "admission", "ingress-hostnames.yaml"), encoding="utf-8").read(),
       config)
expect("issuer config: no ACME contact email committed (it is supplied at run time)",
       not re.search(r"(?im)^\s*ACME_EMAIL\s*=|@", "".join(l for l in open(os.path.join(PLATFORM, "cert-manager", "issuer-config.env"),
                                                               encoding="utf-8") if not l.lstrip().startswith("#"))))

print()
print(f"{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
