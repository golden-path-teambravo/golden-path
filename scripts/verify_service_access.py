#!/usr/bin/env python3
"""Checks a service's AWS access from inside the cluster (TEAMBRAVO-117).

Usage:
  python3 scripts/verify_service_access.py --service eid-python-demo --env dev \
      [--context linkly-eks] [--report report.json] [--markdown comment.md]

Reads the original resource request, terraform/resources/services/<service>.json,
and runs two disposable Jobs in <team>-<env> with scripts/access-test/probe.sh:

  service   with the service's own ServiceAccount, so it gets the service's
            Pod Identity role exactly as the service's pods do. It must have
            that role and no static keys, read its own queue's attributes, and
            write, read back and delete one object in its own bucket, then
            remove every object version and delete marker it left under its
            test prefix (s3-cleanup). Access to the other environment's and the
            access-test service's queue and bucket must be denied.
  impostor  with the namespace's default ServiceAccount (no Pod Identity
            association, no token mounted). It must not get the service's role
            or reach the service's queue or bucket.

The checks each Job must report are worked out here from the request, not from
the Job's output (see required_checks). A pass needs both Jobs to complete
successfully (Complete, not Failed, one succeeded pod in phase Succeeded) and
every required check to be reported exactly once with the result pass. A
missing, repeated, unexpected, malformed or failed result fails the run, and so
does a "note". A denial only counts when AWS answers with an authorization error;
a missing queue or bucket, or a connection failure, is a failure, not a denial.
Checks that do not apply, such as the other environment when the request has
only one, are listed in the report with the reason.

Messages and application data are never touched: SQS calls only read queue
attributes, and S3 calls only use keys under _linkly-access-test/<run id>/.
Both Jobs are deleted when the run ends, also after a failure or Ctrl-C; a
ttlSecondsAfterFinished removes them if this script is killed. The --markdown
output is a summary for the original request issue (request_issue in the
JSON file); post it yourself, for example with gh issue comment.

Exit codes: 0 pass, 1 fail, 2 could not run.
"""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
PROBE = os.path.join(REPO, "scripts", "access-test", "probe.sh")
ACCOUNT = "264724983119"
REGION = "eu-west-2"
PROJECT = "linkly"
CANARY = "access-test"   # the access-test service in terraform/resources/main.tf
# Official AWS CLI image, pinned by digest (multi-platform index for 2.44.7).
IMAGE = "public.ecr.aws/aws-cli/aws-cli:2.44.7@sha256:fb403a66a6ff9d8b166a20c18e6904b04aa25fcf8f27ce748752dcffece394f7"
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
RESULT_RE = re.compile(r"^RESULT (\S+) (pass|fail|note) (.*)$")
# The probe input each check needs (None: always run).
CHECK_INPUT = {
    "static-keys": None, "identity": None, "pod-identity": None,
    "sqs-own": "QUEUE_URL", "sqs-other-environment": "OTHER_QUEUE_URL", "sqs-other-service": "CANARY_QUEUE_URL",
    "s3-write": "BUCKET", "s3-read": "BUCKET", "s3-delete": "BUCKET",
    "s3-other-environment": "OTHER_BUCKET", "s3-other-service": "CANARY_BUCKET",
    "s3-cleanup": "BUCKET",
}


class Error(Exception):
    pass


def queue_url(service, env):
    return f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{PROJECT}-{service}-{env}"


def bucket(service, env):
    return f"{PROJECT}-{service}-{env}-{ACCOUNT}"


def chart_fullname(service):
    """The shared chart's fullname: the release name, plus -service unless it already contains it."""
    return service if "service" in service else f"{service}-service"


def load_request(service):
    path = os.path.join(REPO, "terraform", "resources", "services", f"{service}.json")
    try:
        with open(path, encoding="utf-8") as fh:
            request = json.load(fh)
    except (OSError, ValueError) as e:
        raise Error(f"cannot read the resource request {os.path.relpath(path, REPO)}: {e}")
    # The checks are worked out from these fields, so a malformed request stops the run.
    if not isinstance(request, dict) or not NAME_RE.match(str(request.get("team", ""))):
        raise Error(f"{path} has no valid team")
    if request.get("environments") not in (["dev"], ["dev", "prod"]):
        raise Error(f"{path}: environments must be [\"dev\"] or [\"dev\", \"prod\"]")
    if not all(isinstance(request.get(k), bool) for k in ("queue", "bucket")):
        raise Error(f"{path}: queue and bucket must be true or false")
    return request


def probe_env(request, service, env, expect, prefix):
    """The checks for one Job; only resources the request asked for are tested as allowed."""
    other = "prod" if env == "dev" else "dev"
    values = {"EXPECT": expect, "ROLE": f"{PROJECT}-svc-{service}-{env}", "PREFIX": prefix}
    if request.get("queue"):
        values["QUEUE_URL"] = queue_url(service, env)
        if other in request.get("environments", []):
            values["OTHER_QUEUE_URL"] = queue_url(service, other)
    if request.get("bucket"):
        values["BUCKET"] = bucket(service, env)
        if other in request.get("environments", []):
            values["OTHER_BUCKET"] = bucket(service, other)
    if expect == "service" and service != CANARY:
        values["CANARY_QUEUE_URL"] = queue_url(CANARY, env)
        values["CANARY_BUCKET"] = bucket(CANARY, "dev")
    return values


def required_checks(request, service, env):
    """The checks each Job must pass, from the request alone: ({role: [check]}, [not applicable, with reason])."""
    other = "prod" if env == "dev" else "dev"
    both = other in request.get("environments", [])
    service_checks = ["static-keys", "identity", "pod-identity"]
    impostor_checks = ["static-keys", "identity"]
    skipped = []
    for kind, wanted, own, extra in (("queue", request.get("queue"), ["sqs-own"], "sqs"),
                                     ("bucket", request.get("bucket"), ["s3-write", "s3-read", "s3-delete"], "s3")):
        if not wanted:
            skipped.append(f"{', '.join(own)}, {extra}-other-environment: the request has no {kind}")
            continue
        service_checks += own
        impostor_checks += own[:1]
        if both:
            service_checks.append(f"{extra}-other-environment")
            impostor_checks.append(f"{extra}-other-environment")
        else:
            skipped.append(f"{extra}-other-environment: the request has no {other} environment")
    # Cross-service: the access-test service's queue and bucket, whatever the request.
    service_checks += ["sqs-other-service", "s3-other-service"]
    # The service Job must remove every version and delete marker it created.
    if request.get("bucket"):
        service_checks.append("s3-cleanup")
    return {"service": service_checks, "impostor": impostor_checks}, skipped


def parse_results(text):
    """RESULT lines from a Job's log: (results, malformed lines)."""
    results, malformed = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("RESULT"):
            continue
        m = RESULT_RE.match(line)
        if m:
            results.append({"check": m.group(1), "result": m.group(2), "detail": m.group(3)})
        else:
            malformed.append(line[:200])
    return results, malformed


def evaluate(role, results, malformed, required):
    """Problems with one Job's results; an empty list means every required check passed."""
    problems = [f"the {role} Job printed a malformed result: {line!r}" for line in malformed]
    seen = {}
    for c in results:
        seen.setdefault(c["check"], []).append(c["result"])
    for check, outcomes in sorted(seen.items()):
        if len(outcomes) > 1:
            problems.append(f"the {role} Job reported {check} more than once ({', '.join(outcomes)})")
        elif check not in required:
            problems.append(f"the {role} Job reported an unexpected check {check}")
        elif outcomes[0] != "pass":
            problems.append(f"the {role} Job's {check} is {outcomes[0]}, not pass")
    missing = [c for c in required if c not in seen]
    if missing:
        problems.append(f"the {role} Job did not report {missing}")
    return problems


def job_command(script):
    """The container command that runs script. Kubernetes expands $(VAR) and turns $$ into $ in a
    command; doubling every $ hands the shell the script exactly as written (its $$ file names).
    The admission guard (scripts/deploy-verifier/render.py) pins exactly this command."""
    return ["/bin/sh", "-c", script.replace("$", "$$")]


def job_manifest(name, namespace, service_account, env, script):
    automount = service_account != "default"
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": namespace,
                     "labels": {"app.kubernetes.io/name": "access-test", "app.kubernetes.io/managed-by": "verify-service-access"}},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": 180, "ttlSecondsAfterFinished": 600,
            "template": {
                "metadata": {"labels": {"app.kubernetes.io/name": "access-test"}},
                "spec": {
                    "restartPolicy": "Never",
                    "serviceAccountName": service_account,
                    # The default ServiceAccount needs no Kubernetes token; Pod
                    # Identity does not need one either.
                    "automountServiceAccountToken": automount,
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534,
                                        "seccompProfile": {"type": "RuntimeDefault"}},
                    "containers": [{
                        "name": "probe", "image": IMAGE, "command": job_command(script),
                        "env": [{"name": k, "value": v} for k, v in sorted(env.items())] +
                               [{"name": "HOME", "value": "/tmp"}, {"name": "AWS_REGION", "value": REGION},
                                {"name": "AWS_PAGER", "value": ""}],
                        "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                            "capabilities": {"drop": ["ALL"]}},
                        "resources": {"requests": {"cpu": "50m", "memory": "128Mi"},
                                      "limits": {"cpu": "500m", "memory": "256Mi"}},
                        "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],
                    }],
                    "volumes": [{"name": "tmp", "emptyDir": {"sizeLimit": "16Mi"}}],
                },
            },
        },
    }


class Runner:
    def __init__(self, args):
        self.args = args
        self.base = [args.kubectl] + (["--context", args.context] if args.context else [])
        self.created = []

    def kubectl(self, *argv, stdin=None, check=True):
        p = subprocess.run(self.base + list(argv), input=stdin, capture_output=True, text=True)
        if check and p.returncode:
            last = (p.stderr.strip().splitlines() or ["no output"])[-1]
            raise Error(f"kubectl {' '.join(argv[:3])} failed: {last[:300]}")
        return p

    def run_job(self, namespace, manifest):
        """Runs one Job: (results, malformed result lines, problem or None). Results are kept even if it failed."""
        name = manifest["metadata"]["name"]
        self.kubectl("create", "-f", "-", stdin=json.dumps(manifest))
        self.created.append((namespace, name))
        uid = json.loads(self.kubectl("-n", namespace, "get", "job", name, "-o", "json").stdout)["metadata"]["uid"]
        deadline = time.monotonic() + self.args.timeout
        while True:
            job = json.loads(self.kubectl("-n", namespace, "get", "job", name, "-o", "json").stdout)
            if job["metadata"]["uid"] != uid:
                raise Error(f"Job {name} was replaced while running")
            status = job.get("status") or {}
            terminal = {c["type"]: c for c in status.get("conditions") or [] if c.get("status") == "True"
                        and c.get("type") in ("Complete", "Failed")}
            if terminal:
                break
            if time.monotonic() > deadline:
                raise Error(f"Job {name} did not finish within {self.args.timeout}s")
            time.sleep(self.args.poll_interval)
        # Read only this Job's own pod, checked by its owner reference.
        pods = json.loads(self.kubectl("-n", namespace, "get", "pods", "-l", f"job-name={name}", "-o", "json").stdout)
        owned = [p for p in pods.get("items", [])
                 if any(o.get("uid") == uid for o in p["metadata"].get("ownerReferences") or [])]
        if len(owned) != 1:
            raise Error(f"expected one pod owned by Job {name}, found {len(owned)}")
        out = self.kubectl("-n", namespace, "logs", owned[0]["metadata"]["name"], "-c", "probe").stdout
        results, malformed = parse_results(out)
        # The Job must have completed successfully, whatever its log says.
        phase = (owned[0].get("status") or {}).get("phase")
        if len(terminal) > 1:
            problem = f"Job {name} reports both Complete and Failed"
        elif "Failed" in terminal:
            c = terminal["Failed"]
            problem = f"Job {name} failed ({c.get('reason', 'no reason')}: {str(c.get('message', ''))[:200]})"
        elif status.get("succeeded") != 1 or status.get("failed"):
            problem = (f"Job {name} is Complete but has no completion evidence "
                       f"(succeeded {status.get('succeeded')}, failed {status.get('failed')})")
        elif phase != "Succeeded":
            problem = f"Job {name} is Complete but its pod is in phase {phase}"
        elif not results:
            problem = f"Job {name} printed no results"
        else:
            problem = None
        return results, malformed, problem

    def cleanup(self):
        for namespace, name in reversed(self.created):
            self.kubectl("-n", namespace, "delete", "job", name, "--ignore-not-found", "--wait=true",
                         "--cascade=foreground", "--timeout=60s", check=False)
        self.created = []


def main(argv):
    ap = argparse.ArgumentParser(description="Check a service's AWS access from inside the cluster.")
    ap.add_argument("--service", required=True)
    ap.add_argument("--env", required=True, choices=("dev", "prod"))
    ap.add_argument("--context", help="kubectl context (default: the current one)")
    ap.add_argument("--kubectl", default="kubectl")
    ap.add_argument("--timeout", type=int, default=300, help="seconds each Job may take (default 300)")
    ap.add_argument("--poll-interval", type=int, default=5)
    ap.add_argument("--report", help="also write the JSON report to this file")
    ap.add_argument("--markdown", help="write a summary for the request issue to this file")
    args = ap.parse_args(argv[1:])
    if not NAME_RE.match(args.service):
        print("error: --service must be a DNS label", file=sys.stderr)
        return 2
    if args.service == CANARY:
        print(f"error: {CANARY} is the cross-service canary; it cannot be checked against itself", file=sys.stderr)
        return 2
    try:
        request = load_request(args.service)
    except Error as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.env not in request.get("environments", []):
        print(f"error: the request for {args.service} does not include {args.env}", file=sys.stderr)
        return 2
    if not (request.get("queue") or request.get("bucket")):
        print(f"error: the request for {args.service} has no queue or bucket to check", file=sys.stderr)
        return 2
    with open(PROBE, encoding="utf-8") as fh:
        script = fh.read()
    team = request["team"]
    namespace = f"{team}-{args.env}"
    run_id = secrets.token_hex(6)
    prefix = f"_linkly-access-test/{run_id}/"
    required, skipped = required_checks(request, args.service, args.env)
    report = {"service": args.service, "environment": args.env, "namespace": namespace, "run_id": run_id,
              "request_issue": request.get("request_issue"), "result": "fail", "required": required,
              "not_applicable": skipped, "jobs": {}}
    runner = Runner(args)
    problems = []
    try:
        sa = chart_fullname(args.service)
        runner.kubectl("-n", namespace, "get", "serviceaccount", sa, "-o", "name")
        for role, account in (("service", sa), ("impostor", "default")):
            env = probe_env(request, args.service, args.env, "service" if role == "service" else "none", prefix)
            name = f"access-test-{role}-{run_id}"
            missing_inputs = [c for c in required[role] if CHECK_INPUT.get(c) and CHECK_INPUT[c] not in env]
            if missing_inputs:
                raise Error(f"internal error: no probe input for the {role} checks {missing_inputs}")
            results, malformed, problem = runner.run_job(namespace, job_manifest(name, namespace, account, env, script))
            report["jobs"][role] = results
            if problem:
                raise Error(problem)
            problems += evaluate(role, results, malformed, required[role])
        if problems:
            report["error"] = "; ".join(problems)
        else:
            report["result"] = "pass"
    except Error as e:
        report["error"] = str(e)
    except KeyboardInterrupt:
        report["error"] = "interrupted"
    finally:
        runner.cleanup()
    text = json.dumps(report, indent=2)
    print(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as fh:
            fh.write(markdown(report))
    print(f"\n{report['result'].upper()}: {args.service} {args.env}", file=sys.stderr)
    return 0 if report["result"] == "pass" else 1


def markdown(report):
    lines = [f"### AWS access check: `{report['service']}` in `{report['environment']}`: **{report['result'].upper()}**", "",
             f"Run `{report['run_id']}` in namespace `{report['namespace']}` (TEAMBRAVO-117). "
             "Queue checks only read attributes; no messages were sent, received or deleted.", "",
             "| Job | Check | Result | Detail |", "|---|---|---|---|"]
    for job, results in report["jobs"].items():
        for c in results:
            lines.append(f"| {job} | {c['check']} | {c['result']} | {c['detail'].replace('|', '/')} |")
    if report.get("not_applicable"):
        lines += ["", "Not applicable: " + "; ".join(report["not_applicable"])]
    if report.get("error"):
        lines += ["", f"Error: {report['error']}"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main(sys.argv))
