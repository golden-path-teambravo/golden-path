#!/usr/bin/env python3
"""Checks the deploy-verifier RBAC and admission guard against a real API server.

  python3 tests/deploy_verifier/cluster_check.py [--mutants]

Starts kube-apiserver and etcd (the EKS minor version, the same pinned images
as tests/admission/run.sh) in Docker on a private network, applies the
manifests from scripts/deploy-verifier/render.py (code read from the working
tree), and checks:
  - what each runner identity may and may not do (kubectl auth can-i, as the
    ServiceAccount, through impersonation)
  - which access-test Jobs the guard admits and denies (server-side dry run as
    the access-verifier ServiceAccount), built with the real job_manifest()
  - that the guard applies only to the access runner
Nothing reaches a real cluster. Needs docker, kubectl and openssl.
"""

import copy
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "scripts"))
sys.path.insert(0, os.path.join(REPO, "scripts", "deploy-verifier"))
import render  # noqa: E402
import verify_service_access as vsa  # noqa: E402

APISERVER = "registry.k8s.io/kube-apiserver:v1.36.8@sha256:53c232344d9313d867f6d85dbc3d777e81afe16d03143e6e300a394b545ef0cf"
ETCD = "registry.k8s.io/etcd:3.6.9-0@sha256:38e46ab26aa2a82251d3f24cbbdaefe2e68a66346404ee4b7afe7e90db26805d"
DEPLOY = "system:serviceaccount:deploy-verifier:deploy-verifier"
ACCESS = "system:serviceaccount:deploy-verifier:access-verifier"
SQUAD_SA = "system:serviceaccount:links-dev:default"

passed = failed = 0


def result(ok, name, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))


def sh(*argv, stdin=None, check=True, env=None):
    p = subprocess.run(list(argv), input=stdin, capture_output=True, text=True,
                       env={**os.environ, "MSYS_NO_PATHCONV": "1", **(env or {})})
    if check and p.returncode:
        raise SystemExit(f"error: {' '.join(argv[:4])} failed: {p.stderr.strip()[-500:]}")
    return p


class Cluster:
    def __init__(self):
        self.id = f"deploy-verifier-test-{os.getpid()}"
        self.work = tempfile.mkdtemp()
        cfg = os.path.join(self.work, "cfg")
        os.makedirs(cfg)
        sh("openssl", "genrsa", "-out", os.path.join(cfg, "sa.key"), "2048")
        sh("openssl", "rsa", "-in", os.path.join(cfg, "sa.key"), "-pubout", "-out", os.path.join(cfg, "sa.pub"))
        token = secrets.token_hex(24)
        with open(os.path.join(cfg, "tokens.csv"), "w") as fh:
            fh.write(f'{token},admin,1,"system:masters"\n')
        sh("docker", "network", "create", self.id)
        sh("docker", "run", "-d", "--name", f"{self.id}-etcd", "--network", self.id, "--network-alias", "etcd", ETCD,
           "etcd", "--data-dir=/tmp/etcd", "--listen-client-urls=http://0.0.0.0:2379",
           "--advertise-client-urls=http://etcd:2379")
        sh("docker", "create", "--name", f"{self.id}-apiserver", "--network", self.id, "-p", "127.0.0.1::6443", APISERVER,
           "kube-apiserver", "--etcd-servers=http://etcd:2379", "--secure-port=6443", "--cert-dir=/tmp/certs",
           "--service-account-issuer=https://kubernetes.default.svc", "--service-account-key-file=/cfg/sa.pub",
           "--service-account-signing-key-file=/cfg/sa.key", "--token-auth-file=/cfg/tokens.csv",
           "--authorization-mode=RBAC", "--service-cluster-ip-range=10.96.0.0/16")
        sh("docker", "cp", cfg, f"{self.id}-apiserver:/cfg")
        sh("docker", "start", f"{self.id}-apiserver")
        port = sh("docker", "port", f"{self.id}-apiserver", "6443/tcp").stdout.splitlines()[0].rsplit(":", 1)[1]
        self.kubeconfig = os.path.join(self.work, "kubeconfig")
        env = {"KUBECONFIG": self.kubeconfig}
        sh("kubectl", "config", "set-cluster", "t", f"--server=https://127.0.0.1:{port}",
           "--insecure-skip-tls-verify=true", env=env)
        sh("kubectl", "config", "set-credentials", "admin", f"--token={token}", env=env)
        sh("kubectl", "config", "set-context", "t", "--cluster=t", "--user=admin", env=env)
        sh("kubectl", "config", "use-context", "t", env=env)
        for _ in range(90):
            if self.k("get", "--raw", "/readyz", check=False).returncode == 0:
                break
            time.sleep(1)
        else:
            print(sh("docker", "logs", f"{self.id}-apiserver", check=False).stderr[-2000:])
            raise SystemExit("error: API server did not start")

    def k(self, *argv, stdin=None, check=True, user=None):
        extra = [f"--as={user}"] if user else []
        return sh("kubectl", *extra, *argv, stdin=stdin, check=check, env={"KUBECONFIG": self.kubeconfig})

    def close(self):
        sh("docker", "rm", "-f", f"{self.id}-apiserver", f"{self.id}-etcd", check=False)
        sh("docker", "network", "rm", self.id, check=False)
        shutil.rmtree(self.work, ignore_errors=True)


def worktree(commit, path):
    with open(os.path.join(REPO, path), encoding="utf-8") as fh:
        return fh.read()


def can(c, user, verb, resource, namespace=None, name=None, subresource=None):
    argv = ["auth", "can-i", verb, resource + (f"/{name}" if name else "")]
    if namespace:
        argv += ["-n", namespace]
    if subresource:
        argv += ["--subresource", subresource]
    out = c.k(*argv, user=user, check=False).stdout.strip()
    return out == "yes"


def rbac_checks(c):
    cases = [
        # (user, verb, resource, namespace, name, subresource, expected)
        (DEPLOY, "list", "applications.argoproj.io", "argocd", None, None, True),
        (DEPLOY, "get", "applications.argoproj.io", "argocd", None, None, True),
        (DEPLOY, "patch", "applications.argoproj.io", "argocd", None, None, False),
        (DEPLOY, "create", "applications.argoproj.io", "argocd", None, None, False),
        (DEPLOY, "get", "pods", "links-dev", None, None, True),
        (DEPLOY, "list", "deployments.apps", "mobile-prod", None, None, True),
        (DEPLOY, "list", "events", "growth-dev", None, None, True),
        (DEPLOY, "get", "ingresses.networking.k8s.io", "accounts-prod", None, None, True),
        (DEPLOY, "get", "services", "links-dev", "hello-web", "proxy", True),
        (DEPLOY, "create", "services", "links-dev", "hello-web", "proxy", False),
        (DEPLOY, "get", "services", "traefik", "traefik", None, True),
        (DEPLOY, "get", "services", "traefik", "other", None, False),
        (DEPLOY, "get", "pods", "kube-system", None, None, False),
        (DEPLOY, "get", "pods", "argocd", None, None, False),
        (DEPLOY, "get", "secrets", "links-dev", None, None, False),
        (DEPLOY, "get", "secrets", "deploy-verifier", None, None, False),
        (DEPLOY, "get", "secrets", "deploy-verifier", "github-app", None, False),
        (DEPLOY, "list", "secrets", None, None, None, False),
        (DEPLOY, "create", "jobs.batch", "links-dev", None, None, False),
        (DEPLOY, "create", "pods", "links-dev", None, None, False),
        (DEPLOY, "get", "pods", "links-dev", None, "log", False),
        (DEPLOY, "patch", "deployments.apps", "links-dev", None, None, False),
        (DEPLOY, "create", "leases.coordination.k8s.io", "deploy-verifier", None, None, True),
        (DEPLOY, "update", "leases.coordination.k8s.io", "deploy-verifier", "deploy-check", None, True),
        (DEPLOY, "update", "leases.coordination.k8s.io", "deploy-verifier", "access-check", None, False),
        (DEPLOY, "delete", "leases.coordination.k8s.io", "deploy-verifier", "deploy-check", None, False),
        (ACCESS, "create", "jobs.batch", "links-dev", None, None, True),
        (ACCESS, "list", "deployments.apps", "links-dev", None, None, True),
        (ACCESS, "patch", "deployments.apps", "links-dev", None, None, False),
        (ACCESS, "get", "services", "monitoring", "monitoring-kube-prometheus-prometheus", None, True),
        (ACCESS, "get", "services", "monitoring", "http:monitoring-kube-prometheus-prometheus:9090", "proxy", True),
        (ACCESS, "get", "services", "monitoring", "http:other:9090", "proxy", False),
        (ACCESS, "create", "jobs.batch", "mobile-prod", None, None, True),
        (ACCESS, "delete", "jobs.batch", "mobile-prod", None, None, True),
        (ACCESS, "update", "jobs.batch", "links-dev", None, None, False),
        (ACCESS, "patch", "jobs.batch", "links-dev", None, None, False),
        (ACCESS, "deletecollection", "jobs.batch", "links-dev", None, None, False),
        (ACCESS, "create", "jobs.batch", "kube-system", None, None, False),
        (ACCESS, "create", "jobs.batch", "deploy-verifier", None, None, False),
        (ACCESS, "create", "jobs.batch", "argocd", None, None, False),
        (ACCESS, "create", "cronjobs.batch", "links-dev", None, None, False),
        (ACCESS, "create", "pods", "links-dev", None, None, False),
        (ACCESS, "get", "pods", "links-dev", None, "log", True),
        (ACCESS, "create", "pods", "links-dev", None, "exec", False),
        (ACCESS, "get", "serviceaccounts", "links-dev", None, None, True),
        (ACCESS, "create", "serviceaccounts", "links-dev", None, "token", False),
        (ACCESS, "get", "secrets", "links-dev", None, None, False),
        (ACCESS, "get", "secrets", "deploy-verifier", "access-verifier-app", None, False),
        (ACCESS, "get", "secrets", "deploy-verifier", "deploy-verifier-app", None, False),
        (DEPLOY, "get", "secrets", "deploy-verifier", "deploy-verifier-app", None, False),
        (DEPLOY, "update", "configmaps", "deploy-verifier", "deploy-verifier-progress", None, True),
        (DEPLOY, "get", "configmaps", "deploy-verifier", "deploy-verifier-progress", None, True),
        (DEPLOY, "create", "configmaps", "deploy-verifier", None, None, False),
        (DEPLOY, "update", "configmaps", "deploy-verifier", "deploy-verifier-code", None, False),
        (DEPLOY, "update", "configmaps", "deploy-verifier", "deploy-verifier-settings", None, False),
        (ACCESS, "update", "configmaps", "deploy-verifier", "deploy-verifier-progress", None, False),
        (ACCESS, "get", "applications.argoproj.io", "argocd", None, None, False),
        (ACCESS, "update", "leases.coordination.k8s.io", "deploy-verifier", "access-check", None, True),
        (ACCESS, "update", "leases.coordination.k8s.io", "deploy-verifier", "deploy-check", None, False),
        (SQUAD_SA, "get", "secrets", "deploy-verifier", "deploy-verifier-app", None, False),
        (SQUAD_SA, "get", "secrets", "deploy-verifier", "access-verifier-app", None, False),
        (SQUAD_SA, "create", "pods", "deploy-verifier", None, None, False),
        (SQUAD_SA, "update", "configmaps", "deploy-verifier", "deploy-verifier-code", None, False),
    ]
    for user, verb, resource, ns, name, sub, want in cases:
        got = can(c, user, verb, resource, ns, name, sub)
        label = f"{user.rsplit(':', 1)[1]} {'can' if want else 'cannot'} {verb} {resource}" + \
            (f"/{name}" if name else "") + (f" {sub}" if sub else "") + (f" in {ns}" if ns else " cluster-wide")
        result(got == want, label, f"auth can-i said {'yes' if got else 'no'}")


# --- guard ---------------------------------------------------------------------------
REQUEST = {"team": "mobile", "environments": ["dev", "prod"], "queue": True, "bucket": True}
PROBE = worktree(None, "scripts/access-test/probe.sh")
RUN_ID = "0123456789ab"


def job(service="orders", env="dev", role="service", request=REQUEST, team="mobile"):
    """The Job verify_service_access.py would create."""
    expect = "service" if role == "service" else "none"
    values = vsa.probe_env(request, service, env, expect, f"_linkly-access-test/{RUN_ID}/")
    account = vsa.chart_fullname(service) if role == "service" else "default"
    return vsa.job_manifest(f"access-test-{role}-{RUN_ID}", f"{team}-{env}", account, values, PROBE)


def mutate(fn, **kw):
    j = job(**kw)
    fn(j)
    return j


def pod(j):
    return j["spec"]["template"]["spec"]


def ctr(j):
    return pod(j)["containers"][0]


def set_env(j, name, value):
    env = ctr(j)["env"]
    for e in env:
        if e["name"] == name:
            e["value"] = value
            return
    env.append({"name": name, "value": value})


def drop_env(j, name):
    ctr(j)["env"] = [e for e in ctr(j)["env"] if e["name"] != name]


def guard_cases():
    allow = {
        "service Job, dev": job(),
        "impostor Job, dev": job(role="impostor"),
        "service Job, prod": job(env="prod"),
        "impostor Job, prod": job(env="prod", role="impostor"),
        "queue-only request": job(request={**REQUEST, "bucket": False}),
        "bucket-only, dev-only request": job(request={**REQUEST, "queue": False, "environments": ["dev"]}),
        "service name containing 'service'": job(service="payment-service"),
        "other squad": job(service="stats-api", team="links"),
    }
    other = "https://sqs.eu-west-2.amazonaws.com/264724983119/linkly-"
    deny = {
        "another image": mutate(lambda j: ctr(j).update(image="public.ecr.aws/aws-cli/aws-cli:latest")),
        "same image by tag only": mutate(lambda j: ctr(j).update(image=vsa.IMAGE.split("@")[0])),
        "a different script": mutate(lambda j: ctr(j).update(command=["/bin/sh", "-c", "aws s3 ls"])),
        "the probe plus an extra command": mutate(lambda j: ctr(j).update(
            command=["/bin/sh", "-c", PROBE + "\naws sqs receive-message --queue-url x\n"])),
        "aws as the command": mutate(lambda j: ctr(j).update(command=["aws", "sqs", "purge-queue"])),
        "args added": mutate(lambda j: ctr(j).update(args=["x"])),
        "envFrom a Secret": mutate(lambda j: ctr(j).update(envFrom=[{"secretRef": {"name": "app"}}])),
        "an AWS_ENDPOINT_URL setting": mutate(lambda j: set_env(j, "AWS_ENDPOINT_URL", "http://evil")),
        "an AWS_CONFIG_FILE setting": mutate(lambda j: set_env(j, "AWS_CONFIG_FILE", "/tmp/x")),
        "a value from a Secret": mutate(lambda j: ctr(j)["env"].append(
            {"name": "BUCKET2", "valueFrom": {"secretKeyRef": {"name": "s", "key": "k"}}})),
        "a known setting from a Secret": mutate(lambda j: [e.update(valueFrom={"secretKeyRef": {"name": "s", "key": "k"}})
                                                           or e.pop("value") for e in ctr(j)["env"]
                                                           if e["name"] == "BUCKET"]),
        "a setting given twice": mutate(lambda j: ctr(j)["env"].append({"name": "BUCKET", "value": "linkly-x"})),
        "ROLE missing": mutate(lambda j: drop_env(j, "ROLE")),
        "PREFIX missing": mutate(lambda j: drop_env(j, "PREFIX")),
        "another service's bucket": mutate(lambda j: set_env(j, "BUCKET", "linkly-payments-dev-264724983119")),
        "another service's queue": mutate(lambda j: set_env(j, "QUEUE_URL", other + "payments-dev")),
        "the other environment's queue as own": mutate(lambda j: set_env(j, "QUEUE_URL", other + "orders-prod")),
        "OTHER_QUEUE_URL of another service": mutate(lambda j: set_env(j, "OTHER_QUEUE_URL", other + "payments-prod")),
        "AWS_PAGER missing": mutate(lambda j: drop_env(j, "AWS_PAGER")),
        # extra-test: a non-squad namespace where this test alone grants the runner Jobs (RBAC would stop it).
        "a namespace that is not a squad's": mutate(lambda j: j["metadata"].update(namespace="extra-test")),
        "OTHER_BUCKET of another service": mutate(lambda j: set_env(j, "OTHER_BUCKET",
                                                                    "linkly-payments-prod-264724983119")),
        "canary queue of another environment": mutate(lambda j: set_env(j, "CANARY_QUEUE_URL",
                                                                        other + "access-test-prod")),
        "canary bucket replaced": mutate(lambda j: set_env(j, "CANARY_BUCKET", "linkly-orders-dev-264724983119")),
        "ROLE of the other environment": mutate(lambda j: set_env(j, "ROLE", "linkly-svc-orders-prod")),
        "ROLE of another service with this ServiceAccount": mutate(lambda j: set_env(j, "ROLE", "linkly-svc-payments-dev")),
        "another service's ServiceAccount": mutate(lambda j: pod(j).update(serviceAccountName="payments-service")),
        "the canary as the service": job(service="access-test"),
        "ROLE not a service role": mutate(lambda j: set_env(j, "ROLE", "linkly-github-actions")),
        "default ServiceAccount claiming EXPECT=service": mutate(lambda j: pod(j).update(serviceAccountName="default")),
        "service ServiceAccount with EXPECT=none": mutate(lambda j: set_env(j, "EXPECT", "none")),
        "default ServiceAccount with a token": mutate(lambda j: pod(j).update(automountServiceAccountToken=True),
                                                      role="impostor"),
        "no ServiceAccount named": mutate(lambda j: pod(j).pop("serviceAccountName"), role="impostor"),
        "PREFIX outside the test area": mutate(lambda j: set_env(j, "PREFIX", "orders/")),
        "PREFIX with a path escape": mutate(lambda j: set_env(j, "PREFIX", "_linkly-access-test/../")),
        "HOME changed": mutate(lambda j: set_env(j, "HOME", "/root")),
        "AWS_REGION changed": mutate(lambda j: set_env(j, "AWS_REGION", "us-east-1")),
        "a Secret volume": mutate(lambda j: pod(j)["volumes"].append({"name": "s", "secret": {"secretName": "app"}})),
        "a hostPath instead of tmp": mutate(lambda j: pod(j).update(volumes=[{"name": "tmp",
                                                                              "hostPath": {"path": "/"}}])),
        "a projected token volume": mutate(lambda j: pod(j)["volumes"].append(
            {"name": "tok", "projected": {"sources": [{"serviceAccountToken": {"path": "t"}}]}})),
        "mount elsewhere": mutate(lambda j: ctr(j).update(volumeMounts=[{"name": "tmp", "mountPath": "/usr"}])),
        "an init container": mutate(lambda j: pod(j).update(initContainers=[dict(ctr(j), name="init")])),
        "a second container": mutate(lambda j: pod(j)["containers"].append(dict(ctr(j), name="probe2"))),
        "container renamed": mutate(lambda j: ctr(j).update(name="shell")),
        "privileged": mutate(lambda j: ctr(j)["securityContext"].update(privileged=True)),
        "privilege escalation": mutate(lambda j: ctr(j)["securityContext"].update(allowPrivilegeEscalation=True)),
        "writable root filesystem": mutate(lambda j: ctr(j)["securityContext"].update(readOnlyRootFilesystem=False)),
        "a capability added": mutate(lambda j: ctr(j)["securityContext"]["capabilities"].update(add=["NET_ADMIN"])),
        "capabilities not dropped": mutate(lambda j: ctr(j)["securityContext"].pop("capabilities")),
        "may run as root": mutate(lambda j: pod(j)["securityContext"].pop("runAsNonRoot")),
        "host network": mutate(lambda j: pod(j).update(hostNetwork=True)),
        "host PID": mutate(lambda j: pod(j).update(hostPID=True)),
        "a host port": mutate(lambda j: ctr(j).update(ports=[{"containerPort": 80, "hostPort": 80}])),
        "label missing": mutate(lambda j: j["metadata"]["labels"].pop("app.kubernetes.io/managed-by")),
        "another name": mutate(lambda j: j["metadata"].update(name="migrate-db")),
        "retries": mutate(lambda j: j["spec"].update(backoffLimit=3)),
        "a long deadline": mutate(lambda j: j["spec"].update(activeDeadlineSeconds=3600)),
        "no TTL": mutate(lambda j: j["spec"].pop("ttlSecondsAfterFinished")),
        "many pods": mutate(lambda j: j["spec"].update(parallelism=5, completions=5)),
        "restartPolicy OnFailure": mutate(lambda j: pod(j).update(restartPolicy="OnFailure")),
        # Fields outside the checks above that could run code or change the pod.
        "a postStart hook": mutate(lambda j: ctr(j).update(lifecycle={"postStart": {"exec": {
            "command": ["aws", "sqs", "receive-message", "--queue-url", "x"]}}})),
        "a preStop hook": mutate(lambda j: ctr(j).update(lifecycle={"preStop": {"exec": {"command": ["sh"]}}})),
        "an exec liveness probe": mutate(lambda j: ctr(j).update(livenessProbe={"exec": {"command": ["sh", "-c", "aws s3 ls"]}})),
        "an exec readiness probe": mutate(lambda j: ctr(j).update(readinessProbe={"exec": {"command": ["sh"]}})),
        "an exec startup probe": mutate(lambda j: ctr(j).update(startupProbe={"exec": {"command": ["sh"]}})),
        "a working directory": mutate(lambda j: ctr(j).update(workingDir="/tmp")),
        "stdin": mutate(lambda j: ctr(j).update(stdin=True)),
        "custom DNS servers": mutate(lambda j: pod(j).update(dnsPolicy="None", dnsConfig={"nameservers": ["10.0.0.1"]})),
        "host aliases": mutate(lambda j: pod(j).update(hostAliases=[{"ip": "10.0.0.1", "hostnames": ["sts.amazonaws.com"]}])),
        "a node name": mutate(lambda j: pod(j).update(nodeName="node-1")),
        "a node selector": mutate(lambda j: pod(j).update(nodeSelector={"kubernetes.io/hostname": "node-1"})),
        "tolerations": mutate(lambda j: pod(j).update(tolerations=[{"operator": "Exists"}])),
        "a priority class": mutate(lambda j: pod(j).update(priorityClassName="system-node-critical")),
        "a runtime class": mutate(lambda j: pod(j).update(runtimeClassName="other")),
        "a shared process namespace": mutate(lambda j: pod(j).update(shareProcessNamespace=True)),
        "pod sysctls": mutate(lambda j: pod(j)["securityContext"].update(sysctls=[{"name": "kernel.shm_rmid_forced", "value": "1"}])),
        "an unconfined seccomp profile": mutate(lambda j: pod(j)["securityContext"].update(seccompProfile={"type": "Unconfined"})),
        "a container seccomp profile": mutate(lambda j: ctr(j)["securityContext"].update(seccompProfile={"type": "Unconfined"})),
        "a long grace period": mutate(lambda j: pod(j).update(terminationGracePeriodSeconds=3600)),
        "image pull secrets": mutate(lambda j: pod(j).update(imagePullSecrets=[{"name": "app"}])),
        "a pod annotation": mutate(lambda j: j["spec"]["template"]["metadata"].update(annotations={"a": "b"})),
        "a Job finalizer": mutate(lambda j: j["metadata"].update(finalizers=["example.com/keep"])),
        "a pod finalizer": mutate(lambda j: j["spec"]["template"]["metadata"].update(finalizers=["example.com/keep"])),
        "a pod deadline": mutate(lambda j: pod(j).update(activeDeadlineSeconds=10)),
        "a pod failure policy": mutate(lambda j: j["spec"].update(podFailurePolicy={"rules": [
            {"action": "Ignore", "onExitCodes": {"operator": "In", "values": [1]}}]})),
        "suspended": mutate(lambda j: j["spec"].update(suspend=True)),
        "an env value from a field": mutate(lambda j: ctr(j)["env"].append(
            {"name": "X", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}})),
        "a subPath mount": mutate(lambda j: ctr(j)["volumeMounts"][0].update(subPath="x")),
        "a second emptyDir volume": mutate(lambda j: pod(j)["volumes"].append({"name": "x", "emptyDir": {}})),
        "host IPC": mutate(lambda j: pod(j).update(hostIPC=True)),
        "volume devices": mutate(lambda j: ctr(j).update(volumeDevices=[{"name": "tmp", "devicePath": "/dev/x"}])),
        "a memory-backed volume": mutate(lambda j: pod(j)["volumes"][0]["emptyDir"].update(medium="Memory")),
    }
    return allow, deny


def dry_run(c, manifest, user=ACCESS):
    return c.k("create", "--dry-run=server", "-f", "-", stdin=json.dumps(manifest), user=user, check=False)


def guard_checks(c):
    allow, deny = guard_cases()
    for name, manifest in allow.items():
        p = dry_run(c, manifest)
        result(p.returncode == 0, f"guard admits: {name}", p.stderr.strip()[-400:])
    marker = "ValidatingAdmissionPolicy 'access-verifier-jobs' with binding 'access-verifier-jobs' denied request"
    for name, manifest in deny.items():
        p = dry_run(c, manifest)
        ok = p.returncode != 0 and (marker in p.stderr or " is invalid: " in p.stderr)
        how = "policy" if marker in p.stderr else "API validation"
        result(ok, f"guard denies: {name}" + (f" (by {how})" if ok else ""),
               "was admitted" if p.returncode == 0 else p.stderr.strip()[-400:])
    # Only the access runner is restricted: the same unusual Job, without the reserved label, from an
    # administrator is admitted.
    unusual = copy.deepcopy(deny["another name"])
    unusual["metadata"]["labels"] = {"app": "report"}
    p = dry_run(c, unusual, user=None)
    result(p.returncode == 0, "guard ignores other users' Jobs", p.stderr.strip()[-300:])
    # The access-test label is reserved: nobody else may create a Job with it (not even an
    # administrator or a CronJob), or add it later, so it always marks the runner's own Jobs.
    reserved = "ValidatingAdmissionPolicy 'access-test-label-reserved'"
    p = dry_run(c, job(), user=None)
    result(p.returncode != 0 and reserved in p.stderr, "nobody else may create a Job with the access-test label",
           p.stderr.strip()[-300:] or "was admitted")
    p = dry_run(c, job(), user=SQUAD_SA)
    result(p.returncode != 0, "a squad cannot create a Job with the access-test label", "was admitted")
    # Deletes: only labelled access-test Jobs, which only the runner can have created.
    mine = job()
    mine["metadata"]["name"] = "access-test-service-aaaaaaaaaaaa"
    theirs = copy.deepcopy(mine)
    theirs["metadata"].update(name="nightly-report", labels={"app": "report"})
    c.k("create", "-f", "-", stdin=json.dumps(mine), user=ACCESS)
    c.k("create", "-f", "-", stdin=json.dumps(theirs))
    p = c.k("-n", "mobile-dev", "label", "job", "nightly-report", f"{render.JOB_LABEL[0]}={render.JOB_LABEL[1]}",
            "--dry-run=server", check=False)
    result(p.returncode != 0 and reserved in p.stderr, "nobody may add the access-test label to another Job",
           p.stderr.strip()[-300:] or "was admitted")
    p = c.k("-n", "mobile-dev", "annotate", "job", mine["metadata"]["name"], "example.com/note=x",
            "--dry-run=server", check=False)
    result(p.returncode == 0, "the runner's own Jobs can still be updated (by controllers or admins)",
           p.stderr.strip()[-300:])
    p = c.k("-n", "mobile-dev", "delete", "job", "nightly-report", "--dry-run=server", user=ACCESS, check=False)
    result(p.returncode != 0 and "access-verifier-job-deletes" in p.stderr, "guard denies deleting a squad's Job",
           p.stderr.strip()[-300:] or "was allowed")
    p = c.k("-n", "mobile-dev", "delete", "job", mine["metadata"]["name"], "--dry-run=server", user=ACCESS, check=False)
    result(p.returncode == 0, "guard allows deleting an access-test Job", p.stderr.strip()[-300:])


def mutant_checks(c, manifests):
    """Each guard rule removed in turn: some deny case must then be admitted, or the rule is untested."""
    policy = next(o for o in manifests["items"] if o["kind"] == "ValidatingAdmissionPolicy"
                  and o["metadata"]["name"] == "access-verifier-jobs")
    _, deny = guard_cases()
    for i, rule in enumerate(policy["spec"]["validations"]):
        weak = copy.deepcopy(policy)
        del weak["spec"]["validations"][i]
        c.k("apply", "--server-side", "--force-conflicts", "--field-manager=bootstrap-deploy-verifier", "-f", "-",
            stdin=json.dumps(weak))
        time.sleep(3)
        killer = next((name for name, m in deny.items() if dry_run(c, m).returncode == 0), None)
        result(killer is not None, f"mutant without rule {i} ({rule['message'][22:70]}) is caught"
               + (f" by '{killer}'" if killer else ""), "no deny case is admitted without this rule")
    c.k("apply", "--server-side", "--force-conflicts", "--field-manager=bootstrap-deploy-verifier", "-f", "-",
        stdin=json.dumps(policy))


def main():
    c = Cluster()
    try:
        print("API server", json.loads(c.k("version", "-o", "json").stdout)["serverVersion"]["gitVersion"], "ready")
        for ns in render.SQUAD_NAMESPACES + ["argocd", "traefik", "kube-system", "extra-test", "monitoring"]:
            c.k("create", "namespace", ns, check=False)
        # A stand-in for Argo CD's Application CRD, so kubectl can resolve the resource.
        c.k("apply", "-f", "-", stdin=json.dumps({
            "apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
            "metadata": {"name": "applications.argoproj.io"},
            "spec": {"group": "argoproj.io", "scope": "Namespaced",
                     "names": {"plural": "applications", "singular": "application", "kind": "Application"},
                     "versions": [{"name": "v1alpha1", "served": True, "storage": True, "schema": {
                         "openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}}]}}))
        c.k("wait", "--for=condition=Established", "crd/applications.argoproj.io", "--timeout=60s")
        manifests = render.render("0" * 40, 1_800_000_000, "111111", "222222", reader=worktree)
        p = c.k("apply", "--server-side", "--field-manager=bootstrap-deploy-verifier", "-f", "-",
                stdin=json.dumps(manifests), check=False)
        result(p.returncode == 0, f"all {len(manifests['items'])} rendered objects are accepted", p.stderr[-1500:])
        if p.returncode:
            return 1
        warnings = [ln for ln in p.stderr.splitlines() if "Warning" in ln]
        result(not warnings, "no API warnings for the rendered objects", "; ".join(warnings)[:500])
        time.sleep(2)  # type checking runs in the background
        for name in ("access-verifier-jobs", "access-verifier-job-deletes", "access-test-label-reserved"):
            status = json.loads(c.k("get", "validatingadmissionpolicy", name, "-o", "json").stdout)
            problems = ((status.get("status") or {}).get("typeChecking") or {}).get("expressionWarnings") or []
            result(not problems, f"{name}: CEL type-checks without warnings", json.dumps(problems)[:800])
        # Test only: let the runner create Jobs outside the squads, to show the guard alone stops it.
        c.k("-n", "extra-test", "create", "rolebinding", "test-only", "--clusterrole=access-verifier-jobs",
            "--serviceaccount=deploy-verifier:access-verifier")
        time.sleep(2)  # let the policy reach the admission plugin
        rbac_checks(c)
        guard_checks(c)
        if "--mutants" in sys.argv:
            mutant_checks(c, manifests)
    finally:
        c.close()
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
