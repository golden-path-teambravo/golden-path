# Deploy verifier (TEAMBRAVO-116, TEAMBRAVO-117)

The deploy verifier checks every release from inside the cluster and reports
the result as a GitHub check run on the GitOps commit:

- `deploy-check/<team>/<service>/<env>`: the release is deployed and healthy
  (`scripts/verify_deployment.py`, TEAMBRAVO-116).
- `access-check/<team>/<service>/<env>`: after a passing deploy check, the
  service's AWS access matches its resource request
  (`scripts/verify_service_access.py`, TEAMBRAVO-117).

The EKS API endpoint only accepts the approved addresses, so the checks run
in the cluster and only their results leave it. Two separate changes consume
these check runs: the promotion gate in `promote-image.yml` (TEAMBRAVO-116)
and the request-issue reporting workflow (TEAMBRAVO-116/117). Neither is part
of this change, and this change works without them.

Installed by `scripts/bootstrap-deploy-verifier.sh`; the manifests come from
`scripts/deploy-verifier/render.py`. Argo CD does not manage anything here, and
no AppProject can deploy to the `deploy-verifier` namespace.

## Monitoring verification (TEAMBRAVO-122)

The existing access-verifier runner also reports:

- `monitoring-check/<team>/<service>/<env>`.

Monitoring verification runs for registered services with and without
requested AWS resources, after a successful deploy check from the
trusted deployment verifier App.

The verifier checks:

- Workload ownership labels.
- The expected deployed image digest.
- Ready-pod, CPU, memory and restart metrics.
- Metric coverage for the running workload pods.
- SQS exporter availability, queue discovery, queue metrics and shared alert rule health
  when a queue is requested.

An empty metric result is a failure, not a zero value.

Prometheus queries use the Kubernetes API Service proxy, binding
monitoring evidence to the same cluster as the workload verification.

Up to three monitoring checks execute concurrently per polling cycle.
Each subprocess has a 150-second verification deadline and a
165-second outer timeout. Monitoring consumes part of the existing
access runner's execution budget.

Monitoring results are reported independently of AWS access verification
and do not change the production promotion gate.

Completed results are reported on the original service request issue,
including a dashboard link filtered by team, environment, namespace
and service. Grafana remains private and requires authorised access
through a local port-forward.

The existing access verifier GitHub App is reused. No additional
GitHub App or AWS permissions are required for monitoring verification.

### Known limitations

- SQS queues must be automatically discovered by the existing YACE exporter before
  monitoring verification can succeed.
- CloudWatch may omit datapoints for inactive queues. Missing metrics
  are reported explicitly rather than converted to zero.
- Monitoring checks do not send synthetic alerts or modify queues.
- A completed failed check remains evidence for that release; a
  subsequent release obtains a new verification result.

## Two GitHub Apps

Each runner has its own GitHub App, its own private key and its own Secret,
and its pod mounts only that one key. Consumers trust a check run only if it
was created by the App meant to create it, so code in one runner cannot make
the other runner's results.

| | `linkly-deploy-verifier` | `linkly-access-verifier` |
|---|---|---|
| Creates | `deploy-check/...` | `access-check/...` |
| Trusted by | the promotion gate and request reporting, through `vars.DEPLOY_VERIFIER_APP_ID` | request reporting, through `vars.ACCESS_VERIFIER_APP_ID` |
| Repository permissions | Checks: read and write; Contents: read | Checks: read and write; Contents: read |
| Installed on (only selected repositories) | `golden-path-gitops` | `golden-path-gitops`, `golden-path` |
| Tokens the runner asks for | `golden-path-gitops`: checks write, contents read | `golden-path-gitops`: checks write, contents read (clone, own runs, reading deploy-checks); `golden-path`: contents read only (resource requests) |
| Key Secret, mounted only by | `deploy-verifier-app`, CronJob `deploy-check` | `access-verifier-app`, CronJob `access-check` |

No other permission, no webhook, no organisation permission and no user
authorisation is needed. A token that comes back with any other permission or
repository is refused. The access runner counts a deploy-check only from the
deploy App (`DEPLOY_VERIFIER_APP_ID` in the settings ConfigMap).
`linkly-access-verifier` can technically create a run named `deploy-check/...`
on GitOps, but nothing trusts it: promotion and reporting filter on the deploy
App's ID.

**Setup (organisation owner).** Create both Apps under the organisation, with
the permissions above, "Only on this account", no webhook. Install each on only
the repositories listed. Generate one private key per App and send each key
file to the maintainer who installs the verifier, never through chat or email
(GitHub downloads the file directly to the person generating it). Set the
golden-path repository variables `DEPLOY_VERIFIER_APP_ID` and
`ACCESS_VERIFIER_APP_ID` to the two App IDs; the promotion gate and request
reporting refuse to run if either is missing or both are the same. The
gitops-update App used by
`promote-image.yml` also needs Checks: read on `golden-path-gitops`.

## What runs

| Object | Purpose |
|---|---|
| Namespace `deploy-verifier` | Pod Security `restricted`. Squads have no access. |
| CronJob `deploy-check` (every 2 min, `concurrencyPolicy: Forbid`, 240 s limit) | `run.py deploy` as ServiceAccount `deploy-verifier`, with the deploy App's key |
| CronJob `access-check` (every 5 min, Forbid, 840 s limit) | `run.py access` as ServiceAccount `access-verifier`, with the access App's key |
| ConfigMap `deploy-verifier-code` | The runner and both tools, read with `git show` from the installed golden-path commit (never from a working tree) |
| ConfigMap `deploy-verifier-settings` | `INSTALLED_AT`, `GOLDEN_PATH_COMMIT`, repository names, both App IDs (public) |
| ConfigMap `deploy-verifier-progress` | How far every release has a result (below). Created once by the bootstrap, never reset |
| Secrets `deploy-verifier-app`, `access-verifier-app` | One App private key each (created by the bootstrap, not rendered) |
| Leases `deploy-check`, `access-check` | A run that finds a live holder exits; added to `Forbid` so runs never overlap |
| ValidatingAdmissionPolicies `access-verifier-jobs`, `access-verifier-job-deletes`, `access-test-label-reserved` | The admission guard for the access runner (below) |

The pods use the pinned `python:3.12-bookworm` image. An init container
downloads kubectl v1.36.8 and PyYAML 6.0.3 and checks each against a pinned
SHA-256 (`install_tools.py`, `requirements.txt`). If a hash does not match, the
pod stops before the runner starts.

## Identities and access

Each runner has its own ServiceAccount. Neither can read Secrets through the
API. Only the runner container mounts its App key file, at mode 0440.

| | `deploy-verifier` | `access-verifier` |
|---|---|---|
| `argocd` | get/list Applications | none |
| the 12 squad namespaces | get/list pods, services, events, deployments, ingresses; get `services/proxy` | create/get/list/delete Jobs; get/list pods and deployments; get `pods/log`; get serviceaccounts |
| `traefik` | get Service `traefik` only | none |
| `monitoring` | none | get the named Prometheus Service and its GET-only API proxy |
| `deploy-verifier` | create Leases; get/update Lease `deploy-check`; get/update ConfigMap `deploy-verifier-progress` | create Leases; get/update Lease `access-check` |

Access is granted by RoleBindings in those namespaces only. There is no
ClusterRoleBinding, no wildcard, and no access to Secrets, exec or tokens.

The **admission guard** applies only to requests from
`system:serviceaccount:deploy-verifier:access-verifier`. It admits only the
exact Job that `verify_service_access.job_manifest()` builds:

- in a squad namespace, named `access-test-(service|impostor)-<12 hex>`, with
  the access-test label;
- one try, at most 180 s, and a TTL of 600 s or less;
- one container `probe`, running the pinned AWS CLI image with the committed
  `scripts/access-test/probe.sh` as its only command. The script is compiled
  into the policy, so no other AWS CLI command can run;
- only the probe's settings, as plain values (no Secrets, `envFrom`,
  `AWS_ENDPOINT_URL` or `AWS_CONFIG_FILE`);
- every queue, bucket and role value derived from the one service named in
  `ROLE`, for this namespace's environment;
- the service's own ServiceAccount (`EXPECT=service`), or `default` without a
  token (`EXPECT=none`);
- `PREFIX` under `_linkly-access-test/<12 hex>/`;
- only a `/tmp` emptyDir; no host namespaces, privileges or added
  capabilities; read-only root filesystem; non-root;
- no other field at all. The Job, pod template, pod, container, security
  contexts, settings, mounts and volumes may only carry the fields listed in
  `render.py` (so no lifecycle hooks, exec probes, DNS settings, node or
  runtime selection, finalizers or annotations), and the Job is not suspended.

**Ownership is authoritative, not a naming convention:**

- The access-test label is **reserved** (`access-test-label-reserved`).
  Nobody but the access runner may create a Job carrying it: no squad, no
  CronJob, no administrator. Nobody may add it to an existing Job. So a Job
  with that label was created by the access runner, and the runner may delete
  only such Jobs (`access-verifier-job-deletes`). Its stale-Job clean-up uses
  the same label. While it runs, `verify_service_access.py` also tracks each
  Job by the UID it created, and each pod by its owner reference.
- **Which AWS identity a pod gets is decided by AWS**, not by the Job. EKS Pod
  Identity gives `linkly-svc-<service>-<env>` only to pods of that service's
  ServiceAccount in the namespace recorded in its approved resource request
  (`terraform/modules/service-access`). The probe checks that the identity
  it got is exactly `ROLE`. The guard keeps the runner from pointing that
  identity at another service's queue, bucket or prefix. A Job in the wrong
  namespace gets no service identity, and its access check fails; it is never
  a false pass.

The access runner can therefore not run a service's identity against another
service's resources, or run anything but the probe.

`tests/deploy_verifier/cluster_check.py` checks the RBAC matrix and the
policies against a real kube-apiserver (`--mutants` also removes each guard
rule in turn and confirms a test catches it).

## Check-run contract

| Field | Value |
|---|---|
| App | `deploy-check`: `linkly-deploy-verifier`; `access-check`: `linkly-access-verifier`. Consumers ignore runs from any other App |
| `head_sha` | the release commit R: a first-parent commit on GitOps `main` that changed `services/<team>/<service>/values-<env>.yaml` |
| `external_id` | `deploy-check/<team>/<service>/<env>/<R>/<digest>` on success; `.../<R>` otherwise; `access-check/<team>/<service>/<env>/<R>` |
| `started_at` | the deadline clock (below) |
| conclusion | `success` only if the tool passed for R within the deadline; otherwise `failure`, also for a release replaced before it was verified |

Rules the runner keeps:

- **Every release gets a pass or fail.** Every commit on GitOps `main` from
  2026-12-26 (`COVERAGE_SINCE`, before the verifier first ran) that changes a
  values file gets exactly one check run per values file it changes, also if
  it was made while the cluster was down. So does the latest release of every
  values file, however old. Several releases between two polls all get
  results: older ones fail as "superseded", because they were never shown to
  work. A release whose values file was removed before it was verified fails
  as well; removing a values file is not itself a release. Promotion only
  ever uses the latest release.
- **Nothing is skipped to save time.** ConfigMap `deploy-verifier-progress`
  records the newest commit up to which every release has been looked at,
  plus the few releases still open (waiting for a sync, or in conflict). Each
  run looks at the latest release of every values file first, then the open
  ones, then newer releases oldest first, spending at most `LOOKUP_BUDGET`
  (30 s) on those older ones; what is left waits for the next run. The record
  only moves past a commit when all of its releases were looked at, and an
  open release stays on the list until it has a result. If the record is lost
  (a new cluster), the runner starts again from `COVERAGE_SINCE` and works
  through the backlog over the next runs. A wrong record cannot hide a
  release: it can only make the runner look at releases again.
- **One result per release.** A completed check run is never changed. If two
  check runs exist for one release, the runner leaves both alone and exits 1,
  and promotion refuses.
- **The deadline is fixed per release.** It is 600 s from the start of the
  first Argo CD sync that contains R, as Argo CD records it in the
  Application's history and operation state, not from when the runner first
  notices the release. If that sync started before the verifier was installed
  (`INSTALLED_AT`), the clock starts at the installation instead, because
  nothing could have been checked earlier. The clock is written to the check
  run's `started_at` when verification begins (GitHub's own creation time on a
  queued run is ignored) and is never moved later: not by retries, missed
  polls, restarts, Argo CD history roll-off or a new installation. Each attempt
  gets only the time left.
- An automatically synced (dev) application has 900 s from the release to
  start syncing it. A missing dev Application also counts. After that, the
  release fails. A manually synced (prod) release waits, queued, until someone
  syncs it, also while its Application does not exist yet.
- **Bound to the release.** Success needs the tool's report to name R and a
  valid digest. The digest is in `external_id`, and promotion compares it with
  the digest in the values file at R.
- The access check runs once per release, only after exactly one passing deploy
  check from the deploy App. An access check still in progress after 15
  minutes was interrupted, and is run again.

## Guarantees during outages

The runner fails closed: it never reports success without fresh evidence.

| Outage | What happens |
|---|---|
| GitHub API down, or an App cannot mint a token | The run exits without results. A check run in progress stays in progress. Promotion finds no passing check and refuses. |
| A GitHub write fails part-way | The run stops without recording progress; the next run looks at those releases again. A release never gets a second check run, and a completed one is never changed. |
| Cluster or runners down (also between windows) | No results. The deadline keeps running, so a release synced but not verified before the outage fails afterwards; it is never reported green late. Releases made meanwhile are picked up afterwards. |
| Missed polls or a restarted runner | The stored clock and the Lease keep the deadline and prevent overlapping runs. |
| Promotion's own GitHub read fails | Promotion refuses; a reporting failure can never authorise promotion. |

What cannot be guaranteed while GitHub or the cluster is down: results appear
only after it recovers, and a release whose 600 s ran out during the outage
fails even if it is healthy (verify it again by releasing it again).

## Install

Run this after `scripts/bootstrap-platform.sh` and
`scripts/bootstrap-argocd.sh`, from a clean checkout of a commit on
`origin/main`:

```bash
export AWS_PROFILE=linkly AWS_REGION=eu-west-2 AWS_ACCOUNT_ID=264724983119 CLUSTER_NAME=linkly-eks
export DEPLOY_VERIFIER_APP_ID=<linkly-deploy-verifier App ID>
export DEPLOY_VERIFIER_KEY_FILE="$HOME/.config/linkly/deploy-verifier.pem"
export ACCESS_VERIFIER_APP_ID=<linkly-access-verifier App ID>
export ACCESS_VERIFIER_KEY_FILE="$HOME/.config/linkly/access-verifier.pem"
scripts/bootstrap-deploy-verifier.sh
```

The script:

1. checks both key files and the code; refuses the same App ID, or the same
   key, for both runners;
2. lists everyone else who could obtain the keys (below), and stops unless
   each finding is accepted;
3. applies the manifests with server-side apply, and creates the progress
   ConfigMap if it does not exist;
4. stores one Secret per App;
5. checks the runners' access with `kubectl auth can-i`.

Running it again keeps the original `INSTALLED_AT` and the progress record.

### Who else could obtain the keys

Before it stores any key, the bootstrap runs
`scripts/deploy-verifier/key_exposure.py` on the cluster's RBAC and Argo CD
AppProjects. It lists:

- every subject that can read Secrets in `deploy-verifier`;
- every subject that can start a workload there (and mount a Secret), exec
  into its pods, impersonate, or escalate or bind roles;
- every AppProject that can create ClusterRoles, ClusterRoleBindings or
  admission webhooks, or deploy into `deploy-verifier` or `kube-system`.

The Kubernetes and EKS control plane, kube-system controllers and Argo CD
itself are trusted by design. Anything else stops the install. The platform
owner either removes that access, or accepts each finding in writing; the
installer then lists the accepted IDs:

```bash
export DEPLOY_VERIFIER_ACCEPTED_EXPOSURE="AppProject:monitoring,ServiceAccount:monitoring/<name>"
```

The output names every finding and whether it was accepted, so the record of
acceptance goes with the install log. At the time of writing, the
`monitoring` AppProject (ClusterRoleBindings, webhooks and `kube-system`) is
expected to be found. Do not load real keys until its owner has narrowed it
or accepted it.

## Private keys: storage, rotation and revocation

**Storage.** One maintainer (currently Feras) keeps both key files outside
every Git repository, readable only by them (`chmod 600`; on Windows, a folder
only their account can read).

- The bootstrap refuses a key inside a Git working tree, or one readable by
  others.
- Never send a key over Slack, email or chat.
- Never paste it into a terminal, issue, Terraform variable or CI secret.
- If another maintainer needs to install the verifier, generate new keys for
  them in the App settings rather than copying the files.

**In the cluster.** Each key lives only in its own Secret in `deploy-verifier`,
mounted only by its own runner.

- The bootstrap builds each Secret client-side and sends it through a pipe;
  server-side apply keeps no copy in an annotation.
- The keys are never in Git, Terraform state, logs or check-run output.
- The runners keep tokens in memory and pass them to git only through
  environment variables.
- Tokens last at most one hour. Each is limited to one repository and to the
  exact permissions asked for. The runner refuses a token with any other
  permission.

**Rotation** (each App at least every 90 days, and whenever a maintainer
leaves). The two Apps rotate independently:

1. In that App's settings, generate a new private key.
2. Run the bootstrap with that App's key file variable pointing at the new
   file. It replaces only that Secret.
3. Wait for a successful run of that runner's CronJob
   (`kubectl -n deploy-verifier get jobs`), then delete the old key in the App
   settings.
4. Securely delete the old key file.

**Revocation** (if a key may be exposed):

1. Delete that key in its App's settings at once. Tokens already issued expire
   within an hour; to stop them sooner, suspend that App's installations.
2. Delete its Secret (`kubectl -n deploy-verifier delete secret
   deploy-verifier-app`, or `access-verifier-app`). That runner then fails
   without reporting; for the deploy App, promotion refuses, because no new
   check runs appear.
3. Review the check runs that App created since the exposure. An exposed
   access App key cannot create results that promotion trusts. Then install a
   new key as above.

The cluster is torn down between windows, so the Secrets go with it. Install
the keys again with the bootstrap in each window.

## Failure modes

| Symptom | Meaning |
|---|---|
| No new check runs | The runners are not running, a Secret is missing, or an App cannot mint a token. Promotion refuses (fails closed). |
| `deploy-check` failure "did not start a sync" | Argo CD did not pick up the release within 900 s, or the dev Application is missing. |
| `deploy-check` failure with diagnostics | The tool's verdict: pod states, exit codes, warning events. No logs, environment or Secrets. |
| Two check runs for one release | A conflict, left for a person to look at. Promotion refuses. |
| Init container fails | A download did not match its pinned SHA-256. |
| Bootstrap stops at "others could obtain the App keys" | See "Who else could obtain the keys". |

## Cost

Each run downloads about 57 MB (kubectl and PyYAML) through the NAT gateway,
roughly $0.40 for a 5-hour window. The pods are small and short-lived. The
deploy runner makes one GitHub API call per values file and per newer or open
release each run, well inside each App's hourly limit.

## Known limits

- A worker check shows the process stays up. It is not proof that queue
  messages are processed.
- Multi-platform image indexes fail closed. Linkly images are single-platform.
- Both runners can read pod specs (and the access runner pod logs) in squad
  namespaces. Squads must keep secrets out of plain environment values and
  logs.
- Releases before 2026-12-26 that were already replaced get no result; the
  verifier did not exist then.
