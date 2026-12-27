#!/usr/bin/env python3
"""Checks that an expected release of a service is deployed and healthy (TEAMBRAVO-116).

Usage:
  python3 scripts/verify_deployment.py --team links --service hello-web --env dev \
      --gitops-dir ../golden-path-gitops --expected-revision <gitops commit> \
      [--expected-digest sha256:...] [--context linkly-eks] [--report report.json]

The caller says which release it expects: the GitOps commit that released it
(--expected-revision), the image digest (--expected-digest), or both. The
expected release is never taken from Argo CD, so an older version that is still
Synced/Healthy cannot pass for a newer release Argo CD has not picked up yet.

Run it with your own kubectl access to the cluster, after Argo CD has synced
the change. It only reads: Argo CD Applications, Deployments, Pods, Services,
Ingresses and events, plus one HTTP request to the service through the API
server and one through the public Traefik NLB. It never reads Secrets, pod logs
or environment variables, and changes nothing.

A pass needs all of these:
  release    the expected revision E exists in the GitOps checkout and is on
             --trusted-ref (default origin/main, fetched first); its
             services/<team>/<service>/values-<env>.yaml has a valid image, and
             --expected-digest, if also given, is that image's digest
  sync       the Argo CD Application <team>-<service>-<env> finished a sync
             (phase Succeeded) of one GitOps revision R on --trusted-ref, the
             sync covered the Deployment (a selective sync that left it out does
             not count), and it is Synced and Healthy. With E, R must be E or a
             later commit (E is an ancestor of R); until Argo CD has refreshed,
             the check waits and then fails.
             R must also be the current revision C, or C must be a later commit
             that changes nothing this Application renders from: Argo CD moves C
             to every commit on main but starts no sync for a commit that does not
             change the Application. That needs all of: C is on --trusted-ref and
             contains R; the Application's sources are the ones the sync used;
             every input (each source path, its value files, and the local
             file:// dependencies of a chart, at R and at C) is a plain path in
             the GitOps repository, with no other repository, chart registry,
             plugin, Helm setting other than releaseName, valueFiles, kubeVersion
             and apiVersions, symlink or submodule; and git diff R C
             shows no change to any of them. If any of that cannot be
             established, the check waits and then fails
  digest     the image in the values file at R, read from Git and never from the
             cluster, is the expected image: E's image, or --expected-digest.
             Later commits that did not change this service are fine; a later
             release of the service supersedes E and fails. The Deployment runs
             exactly that image, the rollout is complete, and every Ready pod
             reports that digest (no pod of an older version is Ready)
  web        GET <readiness probe path> on the Service through the API server
             (the Service and pods work), then the same path through the Traefik
             NLB with each Ingress host as the Host header (Traefik routes it).
             This does not cover DNS or TLS
  worker     every pod stays Ready with no restart for --worker-window seconds.
             This shows the process stays up; it is not proof that queue
             messages are processed
Everything must pass within --timeout seconds of starting (the verification
deadline, on a monotonic clock); otherwise it fails with diagnostics (pod
states, exit codes, restart counts, warning events). Every git and kubectl
command is killed if it is still running at the deadline, the HTTP request and
the waits get only the time that is left, and the deadline is checked again
just before a pass is reported, so a pass is never reported after it. The
diagnostics after a failure share one further DIAGNOSTICS_SECONDS budget.

The deadline is not a hard limit on how long the process runs. Each socket
operation of the HTTP request is limited to the time left, but the DNS lookup
of the NLB hostname is not, and a server that sends its reply very slowly can
take longer. A killed git command can leave a helper process (such as the
remote helper of a fetch) running briefly after the verifier has moved on.
To cap the run time, run it under an external limit such as timeout(1).

Exit codes: 0 pass, 1 fail, 2 could not run (bad arguments, missing tools).
"""

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

import yaml

GITOPS_URL = "https://github.com/golden-path-teambravo/golden-path-gitops"
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
REV_RE = re.compile(r"^[0-9a-f]{40}$")
RUNNING_PHASES = ("Running", "Terminating")
DIAGNOSTICS_SECONDS = 10


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is reported as its status code, never followed to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


class Unavailable(Exception):
    """A check cannot pass yet; retried until the timeout."""


class Failed(Exception):
    """A check failed for good; no point waiting."""


class TimedOut(Failed):
    """The time limit ran out while doing <what>."""

    def __init__(self, timeout, what):
        super().__init__(f"timed out after {timeout}s: {what}")
        self.what = what


class Verifier:
    def __init__(self, args):
        self.args = args
        self.app = f"{args.team}-{args.service}-{args.env}"
        self.namespace = f"{args.team}-{args.env}"
        self.kubectl_base = [args.kubectl] + (["--context", args.context] if args.context else [])

    # --- time limit --------------------------------------------------------
    def remaining(self, what):
        """Seconds left before the deadline; TimedOut if none are."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimedOut(self.args.timeout, what)
        return left

    def run_command(self, argv, what):
        """Runs a command with only the time that is left; it is killed if that runs out."""
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=self.remaining(what))
        except subprocess.TimeoutExpired:
            raise TimedOut(self.args.timeout, f"{what} did not finish") from None

    # --- reading -----------------------------------------------------------
    def kubectl(self, *argv, raw=False):
        p = self.run_command(self.kubectl_base + list(argv), f"kubectl {' '.join(argv[:5])}")
        if p.returncode:
            last = (p.stderr.strip().splitlines() or ["no output"])[-1]
            raise Unavailable(f"kubectl {' '.join(argv[:3])} failed: {last[:300]}")
        return p.stdout if raw else json.loads(p.stdout)

    def git(self, *argv):
        return self.run_command(["git", "-C", self.args.gitops_dir, *argv], f"git {argv[0]}")

    def has_commit(self, revision):
        """True if the checkout has the commit, fetching origin once if it does not."""
        if self.git("cat-file", "-e", f"{revision}^{{commit}}").returncode:
            self.git("fetch", "--quiet", "origin")
        return not self.git("cat-file", "-e", f"{revision}^{{commit}}").returncode

    def is_ancestor(self, older, newer):
        """True if older is newer or one of its ancestors."""
        p = self.git("merge-base", "--is-ancestor", older, newer)
        if p.returncode not in (0, 1):
            raise Failed(f"git merge-base failed for {older} and {newer}: {p.stderr.strip()[:200]}")
        return p.returncode == 0

    def on_trusted_ref(self, revision):
        return self.has_commit(revision) and self.is_ancestor(revision, self.args.trusted_ref)

    def resolve_expected(self):
        """The release the caller expects, checked against trusted Git: (repository or None, digest)."""
        self.git("fetch", "--quiet", "origin")  # best effort: an old local ref can only make checks fail
        ref = self.args.trusted_ref
        if self.git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode:
            raise Failed(f"trusted ref {ref} is not in {self.args.gitops_dir}")
        revision, digest = self.args.expected_revision, self.args.expected_digest
        if not revision:
            return None, digest
        if not self.has_commit(revision):
            raise Failed(f"expected revision {revision} not found in {self.args.gitops_dir}")
        if not self.is_ancestor(revision, ref):
            raise Failed(f"expected revision {revision} is not on {ref}")
        repository, release_digest = self.git_values(revision)
        if digest and digest != release_digest:
            raise Failed(f"--expected-digest {digest} does not match {release_digest}, the digest released at {revision}")
        return repository, release_digest

    def git_values(self, revision):
        path = f"services/{self.args.team}/{self.args.service}/values-{self.args.env}.yaml"
        if not self.has_commit(revision):
            raise Failed(f"revision {revision} not found in {self.args.gitops_dir}")
        p = self.git("show", f"{revision}:{path}")
        if p.returncode:
            raise Failed(f"cannot read {path} at {revision} from {self.args.gitops_dir}: {p.stderr.strip()[:200]}")
        values = yaml.safe_load(p.stdout) or {}
        image = values.get("image") or {}
        repository, digest = image.get("repository"), str(image.get("digest", ""))
        if not repository or not DIGEST_RE.match(digest):
            raise Failed(f"{path} at {revision} has no valid image.repository and image.digest")
        return repository, digest

    # --- checks ------------------------------------------------------------
    def check_sync(self):
        app = self.kubectl("-n", "argocd", "get", "application", self.app, "-o", "json")
        status = app.get("status") or {}
        sync, health = status.get("sync") or {}, status.get("health") or {}
        op = status.get("operationState") or {}
        phase = op.get("phase", "")
        if phase in RUNNING_PHASES:
            raise Unavailable(f"Argo CD sync is {phase}")
        result = op.get("syncResult") or {}
        synced_revs = set(result.get("revisions") or [result.get("revision")]) - {None, ""}
        current_revs = set(sync.get("revisions") or [sync.get("revision")]) - {None, ""}
        if phase in ("Failed", "Error"):
            raise Failed(f"Argo CD sync {phase}: {str(op.get('message', ''))[:300]}")
        if phase != "Succeeded":
            raise Unavailable(f"no finished Argo CD sync yet (phase {phase or 'none'})")
        if len(synced_revs) != 1 or len(current_revs) != 1:
            raise Unavailable(f"last sync was {sorted(synced_revs)}, current revision is {sorted(current_revs)}")
        revision, current = next(iter(synced_revs)), next(iter(current_revs))
        for rev in (revision, current):
            if not REV_RE.match(rev):
                raise Failed(f"unexpected revision {rev!r}")
        if not self.on_trusted_ref(revision):
            raise Failed(f"Argo CD synced {revision}, which is not on {self.args.trusted_ref}")
        expected = self.args.expected_revision
        if expected and not self.is_ancestor(expected, revision):
            raise Unavailable(f"Argo CD is at {revision}, which does not contain the expected release {expected} "
                              "(Argo CD has not refreshed or synced it yet)")
        selected = ((op.get("operation") or {}).get("sync") or {}).get("resources") or []
        if selected and not any(r.get("kind") == "Deployment" for r in selected):
            raise Failed("the last sync was a selective sync that did not include the Deployment (partial sync, not verified)")
        if sync.get("status") != "Synced" or health.get("status") != "Healthy":
            raise Unavailable(f"Application is {sync.get('status')}/{health.get('status')}, not Synced/Healthy")
        # Argo CD moves the current revision to every new commit on main, but starts no sync when
        # a commit changes nothing for this Application. The last sync result then names an older
        # revision. That sync is still the deployed one only if nothing it rendered from changed.
        self.current_revision, self.inputs = current, None
        if current != revision:
            self.inputs = self.unchanged_since_sync(app, revision, current)
        resources = {}
        for r in status.get("resources") or []:
            if r.get("namespace") == self.namespace:
                resources.setdefault(r.get("kind"), []).append(r.get("name"))
        if len(resources.get("Deployment", [])) != 1:
            raise Failed(f"expected one Deployment in {self.namespace}, found {resources.get('Deployment', [])}")
        return revision, resources

    # --- a sync older than the current revision ----------------------------
    def unchanged_since_sync(self, app, synced, current):
        """The repository paths the Application renders from, if none changed from synced to current.

        Unavailable (so the check waits, then fails at the deadline) unless all of these are
        established: current is on the trusted ref and contains synced; the Application's sources
        are the ones the last sync used; every input is a path in the GitOps repository that Git
        tracks (no other repository, chart registry, plugin, glob, symlink or submodule); and
        git diff shows no change to any of them between the two revisions.
        """
        if not self.on_trusted_ref(current):
            raise Unavailable(f"current revision {current} is not on {self.args.trusted_ref}")
        if not self.is_ancestor(synced, current):
            raise Unavailable(f"the last sync {synced} is not an ancestor of the current revision {current}")
        spec = app.get("spec") or {}
        sources = spec.get("sources") or ([spec["source"]] if spec.get("source") else [])
        result = ((app.get("status") or {}).get("operationState") or {}).get("syncResult") or {}
        used = result.get("sources") or ([result["source"]] if result.get("source") else [])
        if not sources:
            raise Unavailable("cannot tell what the Application renders from: it has no sources")
        if canonical(used) != canonical(sources):
            raise Unavailable("the Application's sources are not the ones its last sync used")
        paths = set()
        for path in self.source_paths(sources):
            paths |= self.chart_paths(path, (synced, current))
        paths = sorted(paths)
        for rev in (synced, current):
            p = self.git("ls-tree", "-r", rev, "--", *paths)
            if p.returncode:
                raise Unavailable(f"cannot list the Application's inputs at {rev}: {p.stderr.strip()[:200]}")
            for line in p.stdout.splitlines():
                mode, _, rest = line.partition(" ")
                if mode in ("120000", "160000"):
                    raise Unavailable(f"input {rest.split(chr(9), 1)[-1]} at {rev} is a symlink or submodule; "
                                      "its content is not tracked here")
        p = self.git("diff", "--no-renames", "--name-only", synced, current, "--", *paths)
        if p.returncode:
            raise Unavailable(f"cannot compare {synced} and {current}: {p.stderr.strip()[:200]}")
        changed = p.stdout.split()
        if changed:
            raise Unavailable(f"current revision {current} changes {', '.join(changed[:3])}, an input of this "
                              f"Application, since the last sync {synced} (waiting for Argo CD to sync it)")
        return paths

    def source_paths(self, sources):
        """The chart paths and value files of the Application's sources (repository-relative)."""
        refs, charts, values = {}, [], []
        for s in sources:
            if repo_id(s.get("repoURL")) != repo_id(GITOPS_URL):
                raise Unavailable(f"a source is not the GitOps repository: {str(s.get('repoURL'))[:100]}")
            unknown = set(s) - {"repoURL", "targetRevision", "path", "ref", "helm", "name"}
            if unknown:
                raise Unavailable(f"a source uses {sorted(unknown)}, whose inputs this check cannot track")
            if s.get("ref"):
                if s.get("path") or s.get("helm"):
                    raise Unavailable(f"source ref {s['ref']} also renders a path; not supported")
                refs[s["ref"]] = s
        for s in sources:
            if s.get("ref"):
                continue
            if not s.get("path"):
                raise Unavailable("a source has neither a path nor a ref")
            base = repo_path(s["path"])
            helm = s.get("helm") or {}
            # kubeVersion and apiVersions (prod-services.yaml) are set in the Application, not read
            # from Git: a change to them is a change of sources, refused by the comparison above.
            unknown = set(helm) - {"releaseName", "valueFiles", "kubeVersion", "apiVersions"}
            if unknown:
                raise Unavailable(f"a source sets helm {sorted(unknown)} in the Application; not supported")
            charts.append(base)
            for f in helm.get("valueFiles") or []:
                if str(f).startswith("$"):
                    name, _, rest = str(f)[1:].partition("/")
                    if name not in refs:
                        raise Unavailable(f"value file {f} names an unknown source ref")
                    values.append(repo_path(rest))
                else:
                    values.append(repo_path(f"{base}/{f}"))
        if not charts:
            raise Unavailable("the Application renders no path")
        return charts + values

    def chart_paths(self, path, revisions, seen=None):
        """path plus, for a Helm chart, every local (file://) dependency at any of the revisions."""
        seen = set() if seen is None else seen
        if path in seen:
            return set()
        seen.add(path)
        found = {path}
        for rev in revisions:
            if self.git("cat-file", "-e", f"{rev}:{path}/Chart.yaml").returncode:
                continue  # a value file, or a path that is not a chart at this revision
            for legacy in ("requirements.yaml", "requirements.lock"):
                if not self.git("cat-file", "-e", f"{rev}:{path}/{legacy}").returncode:
                    raise Unavailable(f"{path}/{legacy} at {rev}: legacy chart dependencies are not supported")
            p = self.git("show", f"{rev}:{path}/Chart.yaml")
            try:
                chart = yaml.safe_load(p.stdout) if not p.returncode else None
            except yaml.YAMLError:
                chart = None
            if not isinstance(chart, dict):
                raise Unavailable(f"cannot read {path}/Chart.yaml at {rev}")
            for dep in chart.get("dependencies") or []:
                repository = str((dep or {}).get("repository") or "")
                if not repository:
                    continue  # vendored in the chart's own charts/ folder, which is part of path
                if not repository.startswith("file://"):
                    raise Unavailable(f"chart {path} at {rev} depends on {str(dep.get('name'))[:60]} from "
                                      f"{repository[:100] or 'its charts/ folder'}, which this check cannot track")
                found |= self.chart_paths(repo_path(f"{path}/{repository[len('file://'):]}"),
                                          revisions, seen)
        return found

    def check_rollout(self, deployment, image):
        dep = self.kubectl("-n", self.namespace, "get", "deployment", deployment, "-o", "json")
        spec, st = dep.get("spec") or {}, dep.get("status") or {}
        containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
        if [c.get("image") for c in containers][:1] != [image]:
            raise Unavailable(f"Deployment runs {containers[0].get('image') if containers else 'nothing'}, expected {image}")
        want = spec.get("replicas", 1)
        if st.get("observedGeneration", 0) < dep["metadata"].get("generation", 0):
            raise Unavailable("Deployment change not yet observed")
        counts = {k: st.get(k, 0) for k in ("updatedReplicas", "readyReplicas", "availableReplicas")}
        if any(v != want for v in counts.values()) or st.get("replicas", 0) != want:
            raise Unavailable(f"rollout not complete: want {want}, status {counts}, total {st.get('replicas', 0)}")
        selector = ",".join(f"{k}={v}" for k, v in sorted(((spec.get("selector") or {}).get("matchLabels") or {}).items()))
        pods = self.kubectl("-n", self.namespace, "get", "pods", "-l", selector, "-o", "json").get("items", [])
        ready = [p for p in pods if is_ready(p)]
        digest = image.rsplit("@", 1)[1]
        for p in ready:
            ids = [c.get("imageID", "") for c in (p.get("status") or {}).get("containerStatuses") or []]
            if not ids or not all(i.endswith("@" + digest) for i in ids):
                raise Unavailable(
                    f"Ready pod {p['metadata']['name']} runs {ids}, not {digest}. Linkly images are single-platform, "
                    "so the node reports the pushed digest; a multi-platform index would need the verifier extended")
        if len(ready) != want:
            raise Unavailable(f"{len(ready)} Ready pods, expected {want}")
        return dep, ready

    def check_web(self, dep, resources):
        container = dep["spec"]["template"]["spec"]["containers"][0]
        path = ((container.get("readinessProbe") or {}).get("httpGet") or {}).get("path", "/healthz")
        services = resources.get("Service", [])
        if len(services) != 1:
            raise Failed(f"web service needs one Service, found {services}")
        svc = self.kubectl("-n", self.namespace, "get", "service", services[0], "-o", "json")
        port = (svc["spec"].get("ports") or [{}])[0]
        port_ref = port.get("name") or port.get("port")
        proxy = f"/api/v1/namespaces/{self.namespace}/services/http:{services[0]}:{port_ref}/proxy{path}"
        self.kubectl("get", "--raw", proxy, raw=True)
        checks = [("web: Service health", f"GET {path} on Service {services[0]} through the API server returned 2xx")]
        hosts = []
        for name in resources.get("Ingress", []):
            ing = self.kubectl("-n", self.namespace, "get", "ingress", name, "-o", "json")
            hosts += [r["host"] for r in ing["spec"].get("rules") or [] if r.get("host")]
        if not hosts:
            checks.append(("web: Traefik route", "not applicable: the service has no Ingress"))
            return checks
        lb = self.kubectl("-n", "traefik", "get", "service", "traefik", "-o", "json")
        lb_host = (((lb.get("status") or {}).get("loadBalancer") or {}).get("ingress") or [{}])[0].get("hostname")
        if not lb_host:
            raise Unavailable("the traefik Service has no NLB hostname")
        for host in hosts:
            request = urllib.request.Request(f"http://{lb_host}{path}", headers={"Host": host})
            try:
                with OPENER.open(request, timeout=min(10, self.remaining(f"GET {path} with Host {host}"))) as r:
                    code = r.status
            except urllib.error.HTTPError as e:
                code = e.code
            except (urllib.error.URLError, OSError) as e:
                raise Unavailable(f"Traefik NLB request for {host} failed: {e}")
            if not 200 <= code < 300:
                raise Unavailable(f"GET {path} with Host {host} through the Traefik NLB returned {code}")
        checks.append(("web: Traefik route",
                       f"GET {path} through the Traefik NLB returned 2xx for {', '.join(hosts)} (no DNS or TLS checked)"))
        return checks

    def check_worker(self, ready):
        before = {p["metadata"]["uid"]: restarts(p) for p in ready}
        window = f"the {self.args.worker_window}s worker window"
        if self.remaining(window) <= self.args.worker_window:
            raise TimedOut(self.args.timeout, f"not enough time left for {window}")
        time.sleep(self.args.worker_window)
        _, after_pods = self.check_rollout(self.deployment, self.image)
        after = {p["metadata"]["uid"]: restarts(p) for p in after_pods}
        if after != before:
            raise Failed(f"worker pods restarted or were replaced during {self.args.worker_window}s (restart counts {before} -> {after})")
        return [("worker: process stable",
                 f"{len(after)} pod(s) Ready with no restart for {self.args.worker_window}s. This is not proof that queue messages are processed")]

    # --- run ---------------------------------------------------------------
    def run(self):
        self.deadline = time.monotonic() + self.args.timeout
        report = {"application": self.app, "namespace": self.namespace, "result": "fail", "checks": []}
        stage, last, last_stage = "release", "", ""
        try:
            want_repository, want_digest = self.resolve_expected()
        except Failed as e:
            return self.failed(report, stage, str(e))
        report.update(expected_revision=self.args.expected_revision, expected_digest=want_digest)
        while True:
            try:
                stage = "sync"
                revision, resources = self.check_sync()
                report.update(revision=revision, gitops_commit=f"{GITOPS_URL}/commit/{revision}",
                              current_revision=self.current_revision)
                stage = "digest"
                repository, digest = self.git_values(revision)
                if digest != want_digest or want_repository not in (None, repository):
                    detail = (f"{revision} releases {repository}@{digest}, expected "
                              f"{want_repository or repository}@{want_digest}")
                    if self.args.expected_revision:  # R contains E, so a later release replaced it
                        raise Failed(f"a later release superseded the expected one: {detail}")
                    raise Unavailable(detail)
                self.image = f"{repository}@{digest}"
                self.deployment = resources["Deployment"][0]
                dep, ready = self.check_rollout(self.deployment, self.image)
                release = self.args.expected_revision or "the expected digest"
                checks = [("release", f"expecting {digest}" + (f", released at {self.args.expected_revision} on "
                                                               f"{self.args.trusted_ref}" if self.args.expected_revision else "")),
                          ("sync", f"Argo CD synced {revision} (Succeeded; it contains {release}) and the "
                                   "Application is Synced/Healthy" + (
                                       f"; the current revision {self.current_revision} contains that sync and "
                                       f"changes none of its inputs ({', '.join(self.inputs)})" if self.inputs else "")),
                          ("digest", f"Deployment {self.deployment}: {len(ready)} Ready pod(s), all running {digest}")]
                web = bool(((dep["spec"]["template"]["spec"]["containers"][0].get("readinessProbe") or {}).get("httpGet")))
                stage = "web" if web else "worker"
                checks += self.check_web(dep, resources) if web else self.check_worker(ready)
                # Nothing changed while checking: same revision still current.
                if self.check_sync()[0] != revision:
                    raise Unavailable("a newer revision was synced while checking")
                self.remaining("all checks passed, but too late")  # never report a pass after the deadline
                report["checks"] = [{"check": n, "result": "pass", "detail": d} for n, d in checks]
                report["result"] = "pass"
                return report
            except TimedOut as e:
                if last:  # report the check that was still waiting, as when the poll loop runs out
                    stage, last = last_stage, f"timed out after {self.args.timeout}s: {last} (then {e.what})"
                else:
                    last = str(e)
                break
            except Failed as e:
                last = str(e)
                break
            except Unavailable as e:
                last, last_stage = str(e), stage
                if time.monotonic() + self.args.poll_interval > self.deadline:
                    last = f"timed out after {self.args.timeout}s: {last}"
                    break
                time.sleep(self.args.poll_interval)
        return self.failed(report, stage, last)

    def failed(self, report, stage, detail):
        report["result"] = "fail"
        report["checks"] = [{"check": stage, "result": "fail", "detail": detail}]
        report["diagnostics"] = self.diagnostics()
        return report

    def diagnostics(self):
        """Pod states and warning events: no logs, environment or Secrets."""
        out = {"pods": [], "warning_events": []}
        self.deadline = time.monotonic() + DIAGNOSTICS_SECONDS  # bounded even after the time limit has run out
        try:
            prefix = getattr(self, "deployment", self.args.service)
            pods = self.kubectl("-n", self.namespace, "get", "pods", "-o", "json").get("items", [])
            for p in pods:
                if not p["metadata"]["name"].startswith(prefix):
                    continue
                states = []
                for c in (p.get("status") or {}).get("containerStatuses") or []:
                    state = c.get("state") or {}
                    kind = next(iter(state), "unknown")
                    detail = state.get(kind) or {}
                    states.append({"container": c.get("name"), "state": kind, "reason": detail.get("reason"),
                                   "exit_code": detail.get("exitCode"), "restarts": c.get("restartCount", 0),
                                   "image_id": c.get("imageID", "")})
                out["pods"].append({"name": p["metadata"]["name"], "phase": (p.get("status") or {}).get("phase"),
                                    "ready": is_ready(p), "containers": states})
            events = self.kubectl("-n", self.namespace, "get", "events", "--field-selector", "type=Warning",
                                  "-o", "json").get("items", [])
            for e in events[-20:]:
                if str((e.get("involvedObject") or {}).get("name", "")).startswith(prefix):
                    out["warning_events"].append({"object": e["involvedObject"].get("name"),
                                                  "reason": e.get("reason"), "message": str(e.get("message", ""))[:200]})
        except (Unavailable, Failed, KeyError, ValueError) as e:
            out["error"] = str(e)[:300]
        return out


def repo_id(url):
    """A GitHub repository URL in one form: git@github.com:o/r.git and https://github.com/o/r are the same."""
    u = str(url or "").strip().lower()
    for prefix in ("git@github.com:", "ssh://git@github.com/", "https://github.com/"):
        if u.startswith(prefix):
            u = u[len(prefix):]
            break
    else:
        return None
    u = u[:-4] if u.endswith(".git") else u
    return u.rstrip("/") or None


def repo_path(path):
    """A path inside the repository, normalised; Unavailable for anything else."""
    p = str(path or "")
    if not p or "://" in p or p.startswith("/") or any(c in p for c in "*?[]\\:\n"):
        raise Unavailable(f"input path {p[:100]!r} is not a plain path in the GitOps repository")
    parts = []
    for part in p.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise Unavailable(f"input path {p[:100]!r} leaves the GitOps repository")
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        raise Unavailable(f"input path {p[:100]!r} is the whole repository; name the folder")
    return "/".join(parts)


def canonical(sources):
    """Sources compared without the fields Argo CD may fill in or drop (empty values)."""
    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if x not in (None, "", [], {})}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v
    return json.dumps([{**clean(s), "repoURL": repo_id(s.get("repoURL"))} for s in sources or []], sort_keys=True)


def is_ready(pod):
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (pod.get("status") or {}).get("conditions") or [])


def restarts(pod):
    return sum(c.get("restartCount", 0) for c in (pod.get("status") or {}).get("containerStatuses") or [])


def main(argv):
    ap = argparse.ArgumentParser(description="Check that an expected release of a service is deployed and healthy.")
    ap.add_argument("--team", required=True)
    ap.add_argument("--service", required=True)
    ap.add_argument("--env", required=True, choices=("dev", "prod"))
    ap.add_argument("--gitops-dir", required=True, help="a golden-path-gitops checkout (origin is fetched first)")
    ap.add_argument("--expected-revision", help="the GitOps commit (40 hex characters) that released the expected version")
    ap.add_argument("--expected-digest", help="the expected image digest (sha256:<64 hex>)")
    ap.add_argument("--trusted-ref", default="origin/main",
                    help="the expected revision and Argo CD's revision must be on this ref (default origin/main)")
    ap.add_argument("--context", help="kubectl context (default: the current one)")
    ap.add_argument("--kubectl", default="kubectl")
    ap.add_argument("--timeout", type=int, default=600,
                    help="verification deadline in seconds (default 600); not a hard limit on run time, "
                         "see the notes at the top of this script")
    ap.add_argument("--poll-interval", type=int, default=10)
    ap.add_argument("--worker-window", type=int, default=90, help="seconds a worker must stay up (default 90)")
    ap.add_argument("--report", help="also write the JSON report to this file")
    args = ap.parse_args(argv[1:])
    if not (NAME_RE.match(args.team) and NAME_RE.match(args.service)):
        print("error: --team and --service must be DNS labels", file=sys.stderr)
        return 2
    if not (args.expected_revision or args.expected_digest):
        print("error: give the expected release: --expected-revision, --expected-digest or both", file=sys.stderr)
        return 2
    if args.expected_revision is not None and not REV_RE.match(args.expected_revision):
        print("error: --expected-revision must be a full 40-character lowercase commit id", file=sys.stderr)
        return 2
    if args.expected_digest is not None and not DIGEST_RE.match(args.expected_digest):
        print("error: --expected-digest must be sha256:<64 lowercase hex>", file=sys.stderr)
        return 2
    if not 1 <= args.timeout <= 3600 or args.poll_interval < 0 or args.worker_window < 0:
        print("error: --timeout must be 1-3600 seconds", file=sys.stderr)
        return 2
    report = Verifier(args).run()
    text = json.dumps(report, indent=2)
    print(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(f"\n{report['result'].upper()}: {report['application']}", file=sys.stderr)
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
