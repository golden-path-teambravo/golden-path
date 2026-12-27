#!/usr/bin/env python3
"""Renders the deploy-verifier manifests (TEAMBRAVO-116, 117) as one JSON List.

  python3 scripts/deploy-verifier/render.py --commit <golden-path commit> --installed-at <epoch seconds> \
      --deploy-app-id <linkly-deploy-verifier ID> --access-app-id <linkly-access-verifier ID>

Used by scripts/bootstrap-deploy-verifier.sh; see
kubernetes/platform/deploy-verifier/README.md. The code the runner executes is
read from Git at --commit (never from the working tree) and shipped in a
ConfigMap, so what runs in the cluster is exactly a reviewed commit.

The output has no Secret: the bootstrap creates one Secret per GitHub App
(deploy-verifier-app, access-verifier-app) from key files outside every
repository, and each CronJob mounts only its own. It has no progress ConfigMap
either: the bootstrap creates that once, so a new install never resets it.
"""

import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import verify_service_access as vsa  # noqa: E402

NAMESPACE = "deploy-verifier"
SQUADS = ("accounts", "analytics", "growth", "integrations", "links", "mobile")
SQUAD_NAMESPACES = [f"{s}-{e}" for s in SQUADS for e in ("dev", "prod")]
GITOPS_REPO = "golden-path-teambravo/golden-path-gitops"
PLATFORM_REPO = "golden-path-teambravo/golden-path"
# Official Python image (Debian bookworm, includes git), pinned by index digest.
RUNNER_IMAGE = "python:3.12-bookworm@sha256:1881c05f01b230414fa4b1fc23f0ac4890a34d1ebdfddbf8e06324dc0bf02ff3"
DEPLOY_SA, ACCESS_SA = "deploy-verifier", "access-verifier"
JOB_LABEL = ("app.kubernetes.io/managed-by", "verify-service-access")
FIELD = {"app.kubernetes.io/part-of": "deploy-verifier", "platform.linkly.internal/managed-by": "bootstrap-deploy-verifier"}

# Files the runner needs, as (path in the repository). Mounted at /opt/gp/<path>.
CODE = [
    "scripts/deploy-verifier/run.py",
    "scripts/deploy-verifier/github_app.py",
    "scripts/deploy-verifier/install_tools.py",
    "scripts/deploy-verifier/requirements.txt",
    "scripts/verify_deployment.py",
    "scripts/verify_service_access.py",
    "scripts/verify_monitoring.py",
    "scripts/access-test/probe.sh",
]

CRONJOBS = {
    # name: (mode, ServiceAccount, schedule, activeDeadlineSeconds, Secret with that runner's App key)
    "deploy-check": ("deploy", DEPLOY_SA, "*/2 * * * *", 240, "deploy-verifier-app"),
    "access-check": ("access", ACCESS_SA, "*/5 * * * *", 840, "access-verifier-app"),
}
PROGRESS = "deploy-verifier-progress"


def meta(name, namespace=None, labels=None):
    m = {"name": name, "labels": {**FIELD, **(labels or {})}}
    if namespace:
        m["namespace"] = namespace
    return m


def read_at(commit, path):
    p = subprocess.run(["git", "-C", REPO, "show", f"{commit}:{path}"], capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"error: cannot read {path} at {commit}: {p.stderr.strip()[-200:]}")
    return p.stdout


def config_key(path):
    return path.replace("/", "__")


# --- RBAC ---------------------------------------------------------------------------
def rbac():
    out = []
    rules_read = [
        {"apiGroups": [""], "resources": ["pods", "services", "events"], "verbs": ["get", "list"]},
        {"apiGroups": [""], "resources": ["services/proxy"], "verbs": ["get"]},
        {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get", "list"]},
        {"apiGroups": ["networking.k8s.io"], "resources": ["ingresses"], "verbs": ["get", "list"]},
    ]
    rules_jobs = [
        {"apiGroups": ["batch"], "resources": ["jobs"], "verbs": ["create", "get", "list", "delete"]},
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]},
        {"apiGroups": [""], "resources": ["pods/log"], "verbs": ["get"]},
        {"apiGroups": [""], "resources": ["serviceaccounts"], "verbs": ["get"]},
        {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get", "list"]},
    ]
    out.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole",
                "metadata": meta("deploy-verifier-read"), "rules": rules_read})
    out.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole",
                "metadata": meta("access-verifier-jobs"), "rules": rules_jobs})
    # Only in the twelve squad namespaces: RoleBindings, never a ClusterRoleBinding.
    for ns in SQUAD_NAMESPACES:
        for role, sa in (("deploy-verifier-read", DEPLOY_SA), ("access-verifier-jobs", ACCESS_SA)):
            out.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
                        "metadata": meta(role, ns),
                        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role},
                        "subjects": [{"kind": "ServiceAccount", "name": sa, "namespace": NAMESPACE}]})
    namespaced = [
        ("access-verifier-monitoring", "monitoring", ACCESS_SA, [
            {"apiGroups": [""], "resources": ["services"],
             "resourceNames": ["monitoring-kube-prometheus-prometheus"],
             "verbs": ["get"]},
            {"apiGroups": [""], "resources": ["services/proxy"],
             "resourceNames": ["http:monitoring-kube-prometheus-prometheus:9090"],
             "verbs": ["get"]},
        ]),
        ("deploy-verifier-applications", "argocd", DEPLOY_SA,
         [{"apiGroups": ["argoproj.io"], "resources": ["applications"], "verbs": ["get", "list"]}]),
        ("deploy-verifier-traefik", "traefik", DEPLOY_SA,
         [{"apiGroups": [""], "resources": ["services"], "resourceNames": ["traefik"], "verbs": ["get"]}]),
    ]
    # The deploy runner records how far every release has a result (created by the bootstrap).
    namespaced.append(("deploy-verifier-progress", NAMESPACE, DEPLOY_SA, [
        {"apiGroups": [""], "resources": ["configmaps"], "resourceNames": [PROGRESS], "verbs": ["get", "update"]}]))
    for lease_name, sa in (("deploy-check", DEPLOY_SA), ("access-check", ACCESS_SA)):
        namespaced.append((f"{sa}-lease", NAMESPACE, sa, [
            # create cannot be limited by name; get and update only touch this runner's Lease.
            {"apiGroups": ["coordination.k8s.io"], "resources": ["leases"], "verbs": ["create"]},
            {"apiGroups": ["coordination.k8s.io"], "resources": ["leases"], "resourceNames": [lease_name],
             "verbs": ["get", "update"]},
        ]))
    for name, ns, sa, rules in namespaced:
        out.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role", "metadata": meta(name, ns),
                    "rules": rules})
        out.append({"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": meta(name, ns),
                    "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name},
                    "subjects": [{"kind": "ServiceAccount", "name": sa, "namespace": NAMESPACE}]})
    return out


# --- admission guard for the access runner's Jobs -------------------------------------------
ENV_NAMES = ["EXPECT", "ROLE", "PREFIX", "QUEUE_URL", "OTHER_QUEUE_URL", "CANARY_QUEUE_URL",
             "BUCKET", "OTHER_BUCKET", "CANARY_BUCKET", "HOME", "AWS_REGION", "AWS_PAGER"]


# Fields the access-test Job may have, after the API server's defaulting.
JOB_SPEC_KEYS = ["template", "backoffLimit", "activeDeadlineSeconds", "ttlSecondsAfterFinished", "completions",
                 "parallelism", "completionMode", "suspend", "podReplacementPolicy", "selector", "manualSelector"]
POD_KEYS = ["restartPolicy", "serviceAccountName", "serviceAccount", "automountServiceAccountToken",
            "securityContext", "containers", "volumes", "dnsPolicy", "schedulerName", "terminationGracePeriodSeconds"]
CONTAINER_KEYS = ["name", "image", "command", "env", "securityContext", "resources", "volumeMounts",
                  "terminationMessagePath", "terminationMessagePolicy", "imagePullPolicy"]
CONTAINER_SECURITY_KEYS = ["allowPrivilegeEscalation", "readOnlyRootFilesystem", "capabilities", "runAsNonRoot",
                           "runAsUser", "runAsGroup"]
POD_SECURITY_KEYS = ["runAsNonRoot", "runAsUser", "runAsGroup", "seccompProfile"]


def cel(value):
    """A CEL string or list literal (JSON string escapes are valid CEL)."""
    return json.dumps(value)


def guard(probe):
    """ValidatingAdmissionPolicies: the access runner may only create the exact access-test Job.

    Every value the Job can carry is fixed or derived from the one service name
    in ROLE, so the Job can only run probe.sh, as that service's ServiceAccount
    (or the namespace's default one), against that service's own resources.
    """
    user = f"system:serviceaccount:{NAMESPACE}:{ACCESS_SA}"
    q = f"https://sqs.{vsa.REGION}.amazonaws.com/{vsa.ACCOUNT}/{vsa.PROJECT}-"
    variables = [
        {"name": "pod", "expression": "object.spec.template.spec"},
        {"name": "c", "expression": "variables.pod.containers[0]"},
        {"name": "env", "expression": "has(variables.c.env) ? variables.c.env : []"},
        {"name": "names", "expression": "variables.env.map(e, e.name)"},
        {"name": "nsEnv", "expression": "request.namespace.endsWith('-prod') ? 'prod' : 'dev'"},
        {"name": "otherEnv", "expression": "variables.nsEnv == 'prod' ? 'dev' : 'prod'"},
    ]
    for n in ENV_NAMES:
        variables.append({"name": f"v_{n}", "expression":
                          f"variables.env.exists(e, e.name == {cel(n)}) ? "
                          f"(has(variables.env.filter(e, e.name == {cel(n)})[0].value) ? "
                          f"variables.env.filter(e, e.name == {cel(n)})[0].value : '') : ''"})
    role_prefix = f"{vsa.PROJECT}-svc-"
    variables += [
        {"name": "svc", "expression":
         f"variables.v_ROLE.matches('^{role_prefix}[a-z0-9]([-a-z0-9]*[a-z0-9])?-(dev|prod)$') && "
         f"variables.v_ROLE.endsWith('-' + variables.nsEnv) ? "
         f"variables.v_ROLE.substring({len(role_prefix)}, size(variables.v_ROLE) - size(variables.nsEnv) - 1) : ''"},
        {"name": "fullname", "expression":
         "variables.svc.contains('service') ? variables.svc : variables.svc + '-service'"},
    ]

    def has_env(n):
        return f"{cel(n)} in variables.names"

    def env_is(n, expr):
        return f"!({has_env(n)}) || variables.v_{n} == {expr}"

    checks = [
        (f"request.namespace in {cel(SQUAD_NAMESPACES)}", "only in a squad namespace"),
        (f"has(object.metadata.labels) && {cel(JOB_LABEL[0])} in object.metadata.labels && "
         f"object.metadata.labels[{cel(JOB_LABEL[0])}] == {cel(JOB_LABEL[1])}", "the access-test label is required"),
        ("has(object.metadata.name) && object.metadata.name.matches('^access-test-(service|impostor)-[0-9a-f]{12}$')",
         "the name must be access-test-<role>-<run id>"),
        ("has(object.spec.backoffLimit) && object.spec.backoffLimit == 0", "backoffLimit must be 0"),
        ("has(object.spec.activeDeadlineSeconds) && object.spec.activeDeadlineSeconds <= 180",
         "activeDeadlineSeconds must be at most 180"),
        ("has(object.spec.ttlSecondsAfterFinished) && object.spec.ttlSecondsAfterFinished <= 600",
         "ttlSecondsAfterFinished must be at most 600"),
        ("(!has(object.spec.parallelism) || object.spec.parallelism == 1) && "
         "(!has(object.spec.completions) || object.spec.completions == 1) && "
         "(!has(object.spec.manualSelector) || !object.spec.manualSelector)", "one pod, generated selector"),
        ("variables.pod.restartPolicy == 'Never'", "restartPolicy must be Never"),
        ("!has(variables.pod.initContainers) && !has(variables.pod.ephemeralContainers) && "
         "size(variables.pod.containers) == 1 && variables.c.name == 'probe'", "exactly one container, probe"),
        (f"variables.c.image == {cel(vsa.IMAGE)}", "only the pinned AWS CLI image"),
        (f"has(variables.c.command) && variables.c.command == {cel(['/bin/sh', '-c', probe])}",
         "only the reviewed probe script"),
        (f"variables.env.all(e, e.name in {cel(ENV_NAMES)} && !has(e.valueFrom))",
         "only the probe's settings, as plain values"),
        ("variables.names.all(n, variables.names.filter(m, m == n).size() == 1)", "each setting once"),
        (" && ".join(has_env(n) for n in ("EXPECT", "ROLE", "PREFIX", "HOME", "AWS_REGION", "AWS_PAGER")),
         "EXPECT, ROLE, PREFIX, HOME, AWS_REGION and AWS_PAGER are required"),
        ("variables.svc != '' && variables.svc != " + cel(vsa.CANARY),
         "ROLE must be linkly-svc-<service>-<this namespace's environment>"),
        ("has(variables.pod.serviceAccountName) && (!has(variables.pod.serviceAccount) || "
         "variables.pod.serviceAccount == variables.pod.serviceAccountName) && ("
         "(variables.pod.serviceAccountName == variables.fullname && variables.v_EXPECT == 'service') || "
         "(variables.pod.serviceAccountName == 'default' && variables.v_EXPECT == 'none' && "
         "has(variables.pod.automountServiceAccountToken) && !variables.pod.automountServiceAccountToken))",
         "the service's own ServiceAccount (EXPECT=service) or default without a token (EXPECT=none)"),
        (env_is("QUEUE_URL", f"{cel(q)} + variables.svc + '-' + variables.nsEnv"), "QUEUE_URL must be the service's queue"),
        (env_is("OTHER_QUEUE_URL", f"{cel(q)} + variables.svc + '-' + variables.otherEnv"),
         "OTHER_QUEUE_URL must be the service's other-environment queue"),
        (env_is("CANARY_QUEUE_URL", f"{cel(q + vsa.CANARY + '-')} + variables.nsEnv"),
         "CANARY_QUEUE_URL must be the access-test queue"),
        (env_is("BUCKET", f"{cel(vsa.PROJECT + '-')} + variables.svc + '-' + variables.nsEnv + {cel('-' + vsa.ACCOUNT)}"),
         "BUCKET must be the service's bucket"),
        (env_is("OTHER_BUCKET",
                f"{cel(vsa.PROJECT + '-')} + variables.svc + '-' + variables.otherEnv + {cel('-' + vsa.ACCOUNT)}"),
         "OTHER_BUCKET must be the service's other-environment bucket"),
        (env_is("CANARY_BUCKET", cel(vsa.bucket(vsa.CANARY, "dev"))), "CANARY_BUCKET must be the access-test bucket"),
        ("variables.v_PREFIX.matches('^_linkly-access-test/[0-9a-f]{12}/$')", "PREFIX must be a run's test prefix"),
        (f"variables.v_HOME == '/tmp' && variables.v_AWS_REGION == {cel(vsa.REGION)} && variables.v_AWS_PAGER == ''",
         "HOME, AWS_REGION and AWS_PAGER are fixed"),
        ("has(variables.pod.volumes) && size(variables.pod.volumes) == 1 && "
         "variables.pod.volumes[0].name == 'tmp' && has(variables.pod.volumes[0].emptyDir)", "only the tmp emptyDir"),
        ("has(variables.c.volumeMounts) && variables.c.volumeMounts.all(m, m.name == 'tmp' && m.mountPath == '/tmp')",
         "only /tmp is mounted"),
        ("has(variables.c.securityContext) && "
         "(!has(variables.c.securityContext.privileged) || !variables.c.securityContext.privileged) && "
         "has(variables.c.securityContext.allowPrivilegeEscalation) && "
         "!variables.c.securityContext.allowPrivilegeEscalation && "
         "has(variables.c.securityContext.readOnlyRootFilesystem) && variables.c.securityContext.readOnlyRootFilesystem && "
         "has(variables.c.securityContext.capabilities) && has(variables.c.securityContext.capabilities.drop) && "
         "'ALL' in variables.c.securityContext.capabilities.drop && "
         "!has(variables.c.securityContext.capabilities.add)", "locked-down container security context"),
        ("(has(variables.pod.securityContext) && has(variables.pod.securityContext.runAsNonRoot) && "
         "variables.pod.securityContext.runAsNonRoot) || (has(variables.c.securityContext.runAsNonRoot) && "
         "variables.c.securityContext.runAsNonRoot)", "must run as non-root"),
        # Allowlists: any other field (args, envFrom, ports, lifecycle hooks, exec
        # probes, host namespaces, DNS, node or runtime settings, finalizers...)
        # could run code or change the pod.
        (f"dyn(object.spec).all(k, k in {cel(JOB_SPEC_KEYS)}) && "
         "(!has(object.spec.suspend) || !object.spec.suspend)", "no other Job fields, not suspended"),
        ("!has(object.metadata.finalizers) && (!has(object.spec.template.metadata) || ("
         f"dyn(object.spec.template.metadata).all(k, k in {cel(['labels', 'creationTimestamp'])}) && "
         "!has(object.spec.template.metadata.finalizers)))", "no finalizers or pod annotations"),
        (f"dyn(variables.pod).all(k, k in {cel(POD_KEYS)}) && "
         "(!has(variables.pod.dnsPolicy) || variables.pod.dnsPolicy == 'ClusterFirst') && "
         "(!has(variables.pod.schedulerName) || variables.pod.schedulerName == 'default-scheduler') && "
         "(!has(variables.pod.terminationGracePeriodSeconds) || variables.pod.terminationGracePeriodSeconds <= 30)",
         "no other pod fields"),
        (f"dyn(variables.c).all(k, k in {cel(CONTAINER_KEYS)})",
         "no other container fields (no lifecycle hooks or probes)"),
        (f"dyn(variables.c.securityContext).all(k, k in {cel(CONTAINER_SECURITY_KEYS)}) && "
         f"(!has(variables.pod.securityContext) || dyn(variables.pod.securityContext).all(k, k in {cel(POD_SECURITY_KEYS)})) && "
         "(!has(variables.pod.securityContext.seccompProfile) || variables.pod.securityContext.seccompProfile.type == 'RuntimeDefault')",
         "no other security settings"),
        ("variables.env.all(e, dyn(e).all(k, k in ['name', 'value'])) && "
         "variables.c.volumeMounts.all(m, dyn(m).all(k, k in ['name', 'mountPath'])) && "
         "variables.pod.volumes.all(v, dyn(v).all(k, k in ['name', 'emptyDir']) && "
         "(!has(v.emptyDir) || dyn(v.emptyDir).all(k, k == 'sizeLimit')))",
         "plain settings, mounts and volumes only"),
    ]
    create = {
        "apiVersion": "admissionregistration.k8s.io/v1", "kind": "ValidatingAdmissionPolicy",
        "metadata": meta("access-verifier-jobs"),
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {"resourceRules": [{"apiGroups": ["batch"], "apiVersions": ["v1"],
                                                    "operations": ["CREATE", "UPDATE"], "resources": ["jobs"]}]},
            "matchConditions": [{"name": "access-verifier", "expression": f"request.userInfo.username == {cel(user)}"}],
            "variables": variables,
            "validations": [{"expression": e, "message": f"access-verifier Jobs: {m}"} for e, m in checks],
        },
    }
    delete = {
        "apiVersion": "admissionregistration.k8s.io/v1", "kind": "ValidatingAdmissionPolicy",
        "metadata": meta("access-verifier-job-deletes"),
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {"resourceRules": [{"apiGroups": ["batch"], "apiVersions": ["v1"],
                                                    "operations": ["DELETE"], "resources": ["jobs"]}]},
            "matchConditions": [{"name": "access-verifier", "expression": f"request.userInfo.username == {cel(user)}"}],
            "validations": [{
                "expression": f"has(oldObject.metadata.labels) && {cel(JOB_LABEL[0])} in oldObject.metadata.labels && "
                              f"oldObject.metadata.labels[{cel(JOB_LABEL[0])}] == {cel(JOB_LABEL[1])}",
                "message": "access-verifier may only delete its own access-test Jobs"}],
        },
    }
    # Only the access runner may create a Job with the access-test label, and nobody
    # may add it later, so the label (which the runner's deletes and stale-Job
    # clean-up rely on) always means "created by the access runner".
    label = f"{cel(JOB_LABEL[0])} in {{0}}.metadata.labels && {{0}}.metadata.labels[{cel(JOB_LABEL[0])}] == {cel(JOB_LABEL[1])}"
    has_label = "(has({0}.metadata.labels) && " + label + ")"
    reserved = {
        "apiVersion": "admissionregistration.k8s.io/v1", "kind": "ValidatingAdmissionPolicy",
        "metadata": meta("access-test-label-reserved"),
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {"resourceRules": [{"apiGroups": ["batch"], "apiVersions": ["v1"],
                                                    "operations": ["CREATE", "UPDATE"], "resources": ["jobs"]}]},
            "matchConditions": [{"name": "not-access-verifier",
                                 "expression": f"request.userInfo.username != {cel(user)}"}],
            "validations": [{
                "expression": f"!{has_label.format('object')} || "
                              f"(request.operation == 'UPDATE' && {has_label.format('oldObject')})",
                "message": f"the label {JOB_LABEL[0]}={JOB_LABEL[1]} is reserved for the access verifier's Jobs"}],
        },
    }
    out = []
    for policy in (create, delete, reserved):
        out.append(policy)
        out.append({"apiVersion": "admissionregistration.k8s.io/v1", "kind": "ValidatingAdmissionPolicyBinding",
                    "metadata": meta(policy["metadata"]["name"]),
                    "spec": {"policyName": policy["metadata"]["name"], "validationActions": ["Deny"]}})
    return out


# --- workloads ----------------------------------------------------------------------
def cronjob(name, mode, sa, schedule, deadline, secret):
    code_items = [{"key": config_key(p), "path": p, **({"mode": 0o555} if p.endswith((".py", ".sh")) else {})}
                  for p in CODE]
    restricted = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                  "capabilities": {"drop": ["ALL"]}}
    tools_env = [{"name": "HOME", "value": "/tools/home"}, {"name": "TMPDIR", "value": "/tools/tmp"},
                 {"name": "PIP_NO_CACHE_DIR", "value": "1"}, {"name": "PIP_DISABLE_PIP_VERSION_CHECK", "value": "1"}]
    return {
        "apiVersion": "batch/v1", "kind": "CronJob", "metadata": meta(name, NAMESPACE),
        "spec": {
            "schedule": schedule, "concurrencyPolicy": "Forbid", "startingDeadlineSeconds": 60,
            "successfulJobsHistoryLimit": 1, "failedJobsHistoryLimit": 3,
            "jobTemplate": {"spec": {
                "backoffLimit": 0, "activeDeadlineSeconds": deadline, "ttlSecondsAfterFinished": 3600,
                "template": {
                    "metadata": {"labels": {"app.kubernetes.io/name": name, **FIELD}},
                    "spec": {
                        "serviceAccountName": sa, "automountServiceAccountToken": True, "restartPolicy": "Never",
                        "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534,
                                            "fsGroup": 65534, "seccompProfile": {"type": "RuntimeDefault"}},
                        "initContainers": [{
                            "name": "tools", "image": RUNNER_IMAGE,
                            "command": ["python3", "/opt/gp/scripts/deploy-verifier/install_tools.py", "/tools"],
                            "env": tools_env, "securityContext": restricted,
                            "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                                          "limits": {"cpu": "1", "memory": "512Mi"}},
                            "volumeMounts": [{"name": "code", "mountPath": "/opt/gp", "readOnly": True},
                                             {"name": "tools", "mountPath": "/tools"}],
                        }],
                        "containers": [{
                            "name": "runner", "image": RUNNER_IMAGE,
                            "command": ["python3", "/opt/gp/scripts/deploy-verifier/run.py", mode],
                            "env": [
                                {"name": "POD_NAME", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}},
                                {"name": "KUBECTL", "value": "/tools/bin/kubectl"},
                                {"name": "PYTHONPATH", "value": "/tools/pylib"},
                                {"name": "HOME", "value": "/work"}, {"name": "WORK_DIR", "value": "/work"},
                                {"name": "TMPDIR", "value": "/work"},
                                {"name": "CODE_DIR", "value": "/opt/gp"},
                                {"name": "GITHUB_APP_DIR", "value": "/secrets/github-app"},
                            ],
                            "envFrom": [{"configMapRef": {"name": "deploy-verifier-settings"}}],
                            "securityContext": restricted,
                            "resources": {"requests": {"cpu": "100m", "memory": "256Mi"},
                                          "limits": {"cpu": "1", "memory": "1Gi"}},
                            "volumeMounts": [{"name": "code", "mountPath": "/opt/gp", "readOnly": True},
                                             {"name": "tools", "mountPath": "/tools", "readOnly": True},
                                             {"name": "work", "mountPath": "/work"},
                                             {"name": "github-app", "mountPath": "/secrets/github-app",
                                              "readOnly": True}],
                        }],
                        "volumes": [
                            {"name": "code", "configMap": {"name": "deploy-verifier-code", "items": code_items}},
                            {"name": "tools", "emptyDir": {"sizeLimit": "256Mi"}},
                            {"name": "work", "emptyDir": {"sizeLimit": "1Gi"}},
                            # This runner's own App key only.
                            {"name": "github-app", "secret": {"secretName": secret, "defaultMode": 0o440,
                                                              "items": [{"key": "private-key.pem",
                                                                         "path": "private-key.pem"}]}},
                        ],
                    },
                },
            }},
        },
    }


def render(commit, installed_at, deploy_app_id, access_app_id, reader=read_at):
    """The manifests; reader(commit, path) gives each code file (tests read the working tree)."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SystemExit("error: --commit must be a full commit id")
    for value in (deploy_app_id, access_app_id):
        if not re.fullmatch(r"[1-9][0-9]*", str(value)):
            raise SystemExit("error: the App IDs must be numbers")
    if str(deploy_app_id) == str(access_app_id):
        raise SystemExit("error: the deploy and access verifiers must be separate GitHub Apps")
    files = {p: reader(commit, p) for p in CODE}
    items = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": meta(NAMESPACE, labels={
            "pod-security.kubernetes.io/enforce": "restricted", "pod-security.kubernetes.io/audit": "restricted",
            "pod-security.kubernetes.io/warn": "restricted"})},
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": meta(DEPLOY_SA, NAMESPACE)},
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": meta(ACCESS_SA, NAMESPACE)},
    ]
    items += rbac()
    # The guard is rendered from the committed probe, the same text the runner sends.
    items += guard(files["scripts/access-test/probe.sh"])
    items.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta("deploy-verifier-settings", NAMESPACE),
                  "data": {"INSTALLED_AT": str(int(installed_at)), "GOLDEN_PATH_COMMIT": commit,
                           "GITOPS_REPO": GITOPS_REPO, "PLATFORM_REPO": PLATFORM_REPO,
                           "DEPLOY_VERIFIER_APP_ID": str(deploy_app_id),
                           "ACCESS_VERIFIER_APP_ID": str(access_app_id)}})
    items.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta("deploy-verifier-code", NAMESPACE),
                  "data": {config_key(p): text for p, text in files.items()}})
    for name, (mode, sa, schedule, deadline, secret) in CRONJOBS.items():
        items.append(cronjob(name, mode, sa, schedule, deadline, secret))
    return {"apiVersion": "v1", "kind": "List", "items": items}


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--commit", required=True)
    ap.add_argument("--installed-at", required=True, type=int)
    ap.add_argument("--deploy-app-id", required=True)
    ap.add_argument("--access-app-id", required=True)
    args = ap.parse_args(argv[1:])
    # The guard's probe text must be the committed one, or every access Job would be refused.
    with open(vsa.PROBE, encoding="utf-8") as fh:
        if fh.read() != read_at(args.commit, "scripts/access-test/probe.sh"):
            raise SystemExit("error: scripts/access-test/probe.sh differs from the commit")
    json.dump(render(args.commit, args.installed_at, args.deploy_app_id, args.access_app_id), sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
