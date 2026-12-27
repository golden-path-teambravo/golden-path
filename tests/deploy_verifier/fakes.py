"""Fakes for the deploy-verifier tests: a GitHub API server, kubectl and the two tools.

Nothing here reaches GitHub, a cluster or AWS: the GitHub API is an HTTP server
on 127.0.0.1, kubectl is a script that answers from a JSON state file, and the
GitOps repository is a local git repository cloned through a file:// URL.
"""

import base64
import http.server
import json
import os
import subprocess
import threading
import urllib.parse

APP_ID = "424242"         # linkly-deploy-verifier
ACCESS_APP_ID = "434343"  # linkly-access-verifier
GITOPS = "golden-path-teambravo/golden-path-gitops"
PLATFORM = "golden-path-teambravo/golden-path"


def jwt_issuer(auth):
    """The App ID (iss) of a JWT in an Authorization header; signatures are not checked."""
    try:
        payload = auth.split(" ", 1)[1].split(".")[1]
        return str(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["iss"])
    except (IndexError, ValueError, KeyError):
        return ""


class GitHub:
    """A minimal GitHub API: App installations, check runs and repository contents."""

    def __init__(self, app_id=APP_ID, installed=(GITOPS, PLATFORM), grant=None, files=None, installs=None):
        self.app_id = app_id
        self.installed = set(installed)
        # App ID -> repositories it is installed on (the JWT's iss says which App asks).
        self.installs = installs if installs is not None else {app_id: set(installed), ACCESS_APP_ID: set(installed)}
        self.grant = grant            # override: (repository) -> permissions the token gets
        self.files = files or {}      # platform repo path -> text
        self.latest = {}             # GitOps values path -> latest commit
        self.runs = []                # every check run, any App
        self.tokens = {}              # token -> (repository, permissions)
        self.token_app = {}           # token -> the App ID it was minted for
        self.installation_app = None  # set: every installation lookup names this App instead
        self.calls = []               # (method, path, query, authorization)
        self.lock = threading.Lock()
        handler = self._handler()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def add_run(self, name, head_sha, status="completed", conclusion="success", external_id="", app_id=None,
                started_at="2027-01-15T08:00:00Z"):
        with self.lock:
            run = {"id": len(self.runs) + 1, "name": name, "head_sha": head_sha, "status": status,
                   "conclusion": conclusion if status == "completed" else None, "external_id": external_id,
                   "app": {"id": int(app_id or self.app_id)}, "started_at": started_at, "output": {},
                   "html_url": f"https://github.com/{GITOPS}/runs/{len(self.runs) + 1}"}
            self.runs.append(run)
            return run

    def runs_named(self, name):
        return [r for r in self.runs if r["name"] == name]

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PATCH") and "/check-runs" in c[1]]

    def _handler(self):
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n) or b"{}")

            def handle_any(self, method):
                url = urllib.parse.urlparse(self.path)
                query = dict(urllib.parse.parse_qsl(url.query))
                auth = self.headers.get("Authorization", "")
                with fake.lock:
                    fake.calls.append((method, url.path, query, auth))
                parts = url.path.strip("/").split("/")
                body = self.body() if method in ("POST", "PATCH") else None
                # App endpoints use the JWT.
                issuer = jwt_issuer(auth)
                if method == "GET" and len(parts) == 4 and parts[3] == "installation":
                    repo = f"{parts[1]}/{parts[2]}"
                    if not auth.startswith("Bearer ") or repo not in fake.installs.get(issuer, ()):
                        return self.reply(404, {"message": "Not Found"})
                    owner = int(fake.installation_app or issuer)  # override: an installation of another App
                    return self.reply(200, {"id": int(issuer), "app_id": owner})
                if method == "POST" and len(parts) == 4 and parts[:2] == ["app", "installations"] \
                        and parts[3] == "access_tokens":
                    if not auth.startswith("Bearer ") or parts[2] != issuer:
                        return self.reply(401, {"message": "Bad credentials"})
                    (name,) = body["repositories"]
                    repo = next(r for r in fake.installs.get(issuer, ()) if r.endswith("/" + name))
                    perms = fake.grant(repo) if fake.grant else dict(body["permissions"], metadata="read")
                    token = f"ghs_fake{len(fake.tokens):04d}{name.replace('-', '')}"
                    with fake.lock:
                        fake.tokens[token] = (repo, perms)
                        fake.token_app[token] = issuer
                    return self.reply(201, {"token": token, "permissions": perms,
                                            "repositories": [{"full_name": repo}]})
                # Everything else needs an installation token for that repository.
                token = auth.split(" ", 1)[1] if auth.startswith("token ") else ""
                if token not in fake.tokens:
                    return self.reply(401, {"message": "Bad credentials"})
                repo, perms = fake.tokens[token]
                if parts[:3] != ["repos"] + repo.split("/"):
                    return self.reply(404, {"message": "Not Found"})
                rest = parts[3:]
                if rest == ["commits"] and method == "GET":
                    if perms.get("contents") not in ("read", "write"):
                        return self.reply(403, {"message": "Resource not accessible by integration"})
                    sha = fake.latest.get(query.get("path"))
                    return self.reply(200, [{"sha": sha}] if sha else [])
                if rest[:1] == ["commits"] and rest[2:] == ["check-runs"] and method == "GET":
                    if perms.get("checks") not in ("read", "write"):
                        return self.reply(403, {"message": "Resource not accessible by integration"})
                    runs = [r for r in fake.runs if r["head_sha"] == rest[1]
                            and r["name"] == query.get("check_name", r["name"])
                            and str(r["app"]["id"]) == query.get("app_id", str(r["app"]["id"]))]
                    page, per = int(query.get("page", 1)), int(query.get("per_page", 30))
                    return self.reply(200, {"total_count": len(runs), "check_runs": runs[(page - 1) * per:page * per]})
                if rest == ["check-runs"] and method == "POST":
                    if perms.get("checks") != "write":
                        return self.reply(403, {"message": "Resource not accessible by integration"})
                    run = fake.add_run(body["name"], body["head_sha"], status=body.get("status", "queued"),
                                       conclusion=body.get("conclusion"), external_id=body.get("external_id", ""),
                                       started_at=body.get("started_at", "2027-01-15T08:00:00Z"),
                                       app_id=fake.token_app[token])
                    run["output"] = body.get("output") or {}
                    return self.reply(201, run)
                if rest[:1] == ["check-runs"] and len(rest) == 2 and method == "PATCH":
                    if perms.get("checks") != "write":
                        return self.reply(403, {"message": "Resource not accessible by integration"})
                    run = next(r for r in fake.runs if r["id"] == int(rest[1]))
                    if str(run["app"]["id"]) != fake.token_app[token]:
                        return self.reply(403, {"message": "Invalid app_id"})
                    for k in ("status", "conclusion", "external_id", "output", "started_at"):
                        if k in body:
                            run[k] = body[k]
                    return self.reply(200, run)
                if rest[:1] == ["contents"] and method == "GET":
                    if perms.get("contents") not in ("read", "write") or query.get("ref") != "main":
                        return self.reply(403, {"message": "Resource not accessible by integration"})
                    path = "/".join(rest[1:])
                    if path in fake.files:
                        return self.reply(200, {"type": "file", "name": path.rsplit("/", 1)[1],
                                                "content": base64.b64encode(fake.files[path].encode()).decode()})
                    entries = [{"type": "file", "name": p[len(path) + 1:]} for p in sorted(fake.files)
                               if p.startswith(path + "/") and "/" not in p[len(path) + 1:]]
                    if entries:
                        return self.reply(200, entries)
                    return self.reply(404, {"message": "Not Found"})
                return self.reply(404, {"message": "Not Found"})

            def do_GET(self):
                self.handle_any("GET")

            def do_POST(self):
                self.handle_any("POST")

            def do_PATCH(self):
                self.handle_any("PATCH")

        return Handler


# kubectl: answers from $FAKE_K8S (JSON) and appends each call to $FAKE_K8S.calls.
KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
state_path = os.environ["FAKE_K8S"]
argv = sys.argv[1:]
with open(state_path + ".calls", "a") as fh:
    fh.write(json.dumps(argv) + "\n")
with open(state_path) as fh:
    state = json.load(fh)
def save():
    with open(state_path, "w") as fh:
        json.dump(state, fh)
ns = None
if argv[:1] == ["-n"]:
    ns, argv = argv[1], argv[2:]
stores = {"lease": state.setdefault("leases", {}), "configmap": state.setdefault("configmaps", {})}
if argv[:1] == ["get"] and argv[1:2] and argv[1] in stores:
    obj = stores[argv[1]].get(argv[2])
    if obj is None:
        sys.stderr.write('Error from server (NotFound): %s "%s" not found\n' % (argv[1], argv[2]))
        sys.exit(1)
    print(json.dumps(obj)); sys.exit(0)
if argv[:2] in (["create", "-f"], ["replace", "-f"]):
    obj = json.load(sys.stdin)
    name = obj["metadata"]["name"]
    leases = stores[obj.get("kind", "Lease").lower()]
    cur = leases.get(name)
    if argv[0] == "create" and cur is not None:
        sys.stderr.write("AlreadyExists\n"); sys.exit(1)
    if argv[0] == "replace" and (cur is None or obj["metadata"].get("resourceVersion") != cur["metadata"]["resourceVersion"]):
        sys.stderr.write("Conflict\n"); sys.exit(1)
    obj["metadata"]["resourceVersion"] = str(int((cur or {"metadata": {"resourceVersion": "0"}})["metadata"]["resourceVersion"]) + 1)
    leases[name] = obj
    save(); sys.exit(0)
if argv[:2] == ["get", "applications.argoproj.io"]:
    print(json.dumps({"items": state.get("applications", [])})); sys.exit(0)
if argv[:2] == ["get", "jobs"]:
    print(json.dumps({"items": state.get("jobs", {}).get(ns, [])})); sys.exit(0)
if argv[:2] == ["delete", "job"]:
    sys.exit(0)
sys.stderr.write("fake kubectl: unexpected call %s\n" % argv)
sys.exit(3)
'''

# verify_deployment.py stand-in: behaviour from $FAKE_VERIFY ({"<sha>": {...}}), calls to $FAKE_VERIFY.calls.
VERIFY_DEPLOYMENT = r'''#!/usr/bin/env python3
import argparse, json, os, subprocess, sys
ap = argparse.ArgumentParser()
for a in ("--team", "--service", "--env", "--gitops-dir", "--expected-revision", "--timeout", "--report", "--kubectl"):
    ap.add_argument(a)
args = ap.parse_args()
with open(os.environ["FAKE_VERIFY"] + ".calls", "a") as fh:
    fh.write(json.dumps(vars(args)) + "\n")
with open(os.environ["FAKE_VERIFY"]) as fh:
    behaviour = json.load(fh).get(args.expected_revision, {"result": "fail", "detail": "timed out after 1s: waiting"})
# The clone must hold the release and have origin/main, as the real tool needs.
subprocess.run(["git", "-C", args.gitops_dir, "cat-file", "-e", args.expected_revision + "^{commit}"], check=True)
subprocess.run(["git", "-C", args.gitops_dir, "rev-parse", "--verify", "origin/main"], check=True, capture_output=True)
report = {"application": f"{args.team}-{args.service}-{args.env}", "result": behaviour["result"],
          "expected_revision": behaviour.get("expected_revision", args.expected_revision),
          "expected_digest": behaviour.get("expected_digest", "sha256:" + "a" * 64),
          "revision": args.expected_revision,
          "checks": [{"check": "sync", "result": behaviour["result"], "detail": behaviour.get("detail", "ok")}]}
if behaviour.get("no_report"):
    sys.exit(2)
with open(args.report, "w") as fh:
    json.dump(report, fh)
sys.exit(behaviour.get("rc", 0 if behaviour["result"] == "pass" else 1))
'''

# verify_service_access.py stand-in: reads the request the runner fetched, result from $FAKE_ACCESS.
VERIFY_ACCESS = r'''#!/usr/bin/env python3
import argparse, json, os, sys
ap = argparse.ArgumentParser()
for a in ("--service", "--env", "--timeout", "--report", "--markdown", "--kubectl"):
    ap.add_argument(a)
args = ap.parse_args()
repo = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
with open(os.path.join(repo, "terraform", "resources", "services", args.service + ".json")) as fh:
    request = json.load(fh)
with open(os.environ["FAKE_ACCESS"] + ".calls", "a") as fh:
    fh.write(json.dumps(vars(args)) + "\n")
with open(os.environ["FAKE_ACCESS"]) as fh:
    result = json.load(fh).get(f"{args.service}/{args.env}", "pass")
with open(args.report, "w") as fh:
    json.dump({"service": args.service, "environment": args.env, "team": request["team"], "result": result}, fh)
with open(args.markdown, "w") as fh:
    fh.write(f"Access check for {args.service} in {args.env}: {result}\n")
sys.exit(0 if result == "pass" else 1)
'''


# verify_monitoring.py stand-in.
VERIFY_MONITORING = r'''#!/usr/bin/env python3
import argparse, json, os, sys

ap = argparse.ArgumentParser()
for a in (
    "--team", "--service", "--env", "--expected-digest",
    "--timeout", "--report",
    "--markdown", "--kubectl",
):
    ap.add_argument(a)

ap.add_argument("--prometheus-via-kubernetes", action="store_true")
args = ap.parse_args()

with open(os.environ["FAKE_MONITORING"] + ".calls", "a") as fh:
    fh.write(json.dumps(vars(args)) + "\n")

with open(os.environ["FAKE_MONITORING"]) as fh:
    result = json.load(fh).get(
        f"{args.service}/{args.env}", "pass"
    )

identity = {
    "transport": "kubernetes-service-proxy",
    "namespace": "monitoring",
    "service": "monitoring-kube-prometheus-prometheus",
    "service_uid": "fake-service-uid",
    "context": "in-cluster/default",
} if args.prometheus_via_kubernetes else None

report = {
    "cluster_identity": identity,
    "team": args.team,
    "service": args.service,
    "environment": args.env,
    "expected_digest": args.expected_digest,
    "result": result,
    "checks": {
        "metrics": {"pass": result == "pass"},
        "prometheus_cluster_identity": {
            "pass": identity is not None,
            "detail": identity,
        },
    },
}

with open(args.report, "w") as fh:
    json.dump(report, fh)

with open(args.markdown, "w") as fh:
    fh.write(f"Monitoring check: {result}\n")

sys.exit(0 if result == "pass" else 1)
'''


def write_exec(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.chmod(path, 0o755)
    return path


def git(cwd, *argv, when=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    if when is not None:
        env.update(GIT_AUTHOR_DATE=f"@{when} +0000", GIT_COMMITTER_DATE=f"@{when} +0000")
    return subprocess.run(["git", *argv], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()
