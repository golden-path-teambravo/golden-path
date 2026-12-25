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

## What runs

| Object | Purpose |
|---|---|
| Namespace `deploy-verifier` | Pod Security `restricted`. Squads have no access. |
| CronJob `deploy-check` (every 2 min, `concurrencyPolicy: Forbid`, 240 s limit) | `run.py deploy` as ServiceAccount `deploy-verifier` |
| CronJob `access-check` (every 5 min, Forbid, 840 s limit) | `run.py access` as ServiceAccount `access-verifier` |
| ConfigMap `deploy-verifier-code` | The runner and both tools, read with `git show` from the installed golden-path commit (never from a working tree) |
| ConfigMap `deploy-verifier-settings` | `INSTALLED_AT`, `GOLDEN_PATH_COMMIT`, repository names |
| Secret `github-app` | The verifier GitHub App's ID and private key (created by the bootstrap, not rendered) |
| Leases `deploy-check`, `access-check` | A run that finds a live holder exits; added to `Forbid` so runs never overlap |
| ValidatingAdmissionPolicies `access-verifier-jobs`, `access-verifier-job-deletes` | The admission guard for the access runner (below) |

The pods use the pinned `python:3.12-bookworm` image. An init container
downloads kubectl v1.36.8 and PyYAML 6.0.3 and checks each against a pinned
SHA-256 (`install_tools.py`, `requirements.txt`). If a hash does not match, the
pod stops before the runner starts.

## Identities and access

Each runner has its own ServiceAccount. Neither can read Secrets through the
API. Only the runner container mounts the App key file, at mode 0440.

| | `deploy-verifier` | `access-verifier` |
|---|---|---|
| `argocd` | get/list Applications | none |
| the 12 squad namespaces | get/list pods, services, events, deployments, ingresses; get `services/proxy` | create/get/list/delete Jobs; get/list pods; get `pods/log`; get serviceaccounts |
| `traefik` | get Service `traefik` only | none |
| `deploy-verifier` | create Leases; get/update Lease `deploy-check` | create Leases; get/update Lease `access-check` |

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

The access runner can therefore not run a service's identity against another
service's resources, or run anything but the probe. It may delete only Jobs
that carry the access-test label.

`tests/deploy_verifier/cluster_check.py` checks the RBAC matrix and the guard
against a real kube-apiserver (`--mutants` also removes each guard rule in turn
and confirms a test catches it).

## Check-run contract

| Field | Value |
|---|---|
| App | the verifier App (`vars.DEPLOY_VERIFIER_APP_ID`); consumers ignore runs from any other App |
| `head_sha` | the release commit R: the latest first-parent commit on GitOps `main` that changed `services/<team>/<service>/values-<env>.yaml` |
| `external_id` | `deploy-check/<team>/<service>/<env>/<R>/<digest>` on success; `.../<R>` otherwise; `access-check/<team>/<service>/<env>/<R>` |
| conclusion | `success` only if the tool passed for R within the deadline; otherwise `failure`, also for a release replaced before it was verified |

Rules the runner keeps:

- **Every release gets a pass or fail.** Every run lists the latest release of
  every values file plus every release committed in the last 7 days (and not
  before 2026-12-26), including releases made while the cluster was down. Each
  one gets exactly one check run. Several releases between two polls all get
  results: older ones fail as "superseded", because they were never shown to
  work. Promotion only ever uses the latest release.
- **One result per release.** A completed check run is never changed. If two
  check runs exist for one release, the runner leaves both alone and exits 1,
  and promotion refuses.
- **The deadline is fixed per release.** It is 600 s from the start of the
  first Argo CD sync that contains R (or from `INSTALLED_AT`, if later). The
  clock is stored as the check run's `started_at` when verification begins and
  is never moved later: not by retries, missed polls, restarts, Argo CD history
  roll-off or a new installation. Each attempt gets only the time left.
- An automatically synced (dev) application has 900 s from the release to
  start syncing it. A missing dev Application also counts. After that, the
  release fails. A manually synced (prod) release waits, queued, until someone
  syncs it, also while its Application does not exist yet.
- **Bound to the release.** Success needs the tool's report to name R and a
  valid digest. The digest is in `external_id`, and promotion compares it with
  the digest in the values file at R.
- The access check runs once per release, only after exactly one passing deploy
  check. An access check still in progress after 15 minutes was interrupted,
  and is run again.

## Guarantees during outages

The runner fails closed: it never reports success without fresh evidence.

| Outage | What happens |
|---|---|
| GitHub API down, or the App cannot mint a token | The run exits without results. A check run in progress stays in progress. Promotion finds no passing check and refuses. |
| A GitHub write fails part-way | The run stops; the next run picks the release up again. A release never gets a second check run, and a completed one is never changed. |
| Cluster or runners down (also between windows) | No results. The deadline keeps running, so a release synced but not verified before the outage fails afterwards; it is never reported green late. |
| Missed polls or a restarted runner | The stored clock and the Lease keep the deadline and prevent overlapping runs. |
| Promotion's own GitHub read fails | Promotion refuses; a reporting failure can never authorise promotion. |

What cannot be guaranteed while GitHub or the cluster is down: results appear
only after it recovers, and a release whose 600 s ran out during the outage
fails even if it is healthy (verify again by releasing it again). A release
older than 7 days that was superseded while the verifier was down for the whole
of that time gets no result; it can never be promoted, because promotion uses
only the latest release.

The runner makes about one GitHub API call per release in the 7-day window
plus one per values file, every 2 minutes, which stays well inside the App's
hourly limit for Linkly's release rate.

## Install

Run this after `scripts/bootstrap-platform.sh` and
`scripts/bootstrap-argocd.sh`, from a clean checkout of a commit on
`origin/main`:

```bash
export AWS_PROFILE=linkly AWS_REGION=eu-west-2 AWS_ACCOUNT_ID=264724983119 CLUSTER_NAME=linkly-eks
export DEPLOY_VERIFIER_APP_ID=<App ID>
export DEPLOY_VERIFIER_KEY_FILE="$HOME/.config/linkly/deploy-verifier.pem"
scripts/bootstrap-deploy-verifier.sh
```

The script:

1. checks the key file and the code;
2. applies the manifests with server-side apply;
3. stores the Secret;
4. checks the runners' access with `kubectl auth can-i`.

Running it again keeps the original `INSTALLED_AT`.

## Private key: storage, rotation and revocation

**Storage.** One maintainer (currently Feras) keeps the key file outside every
Git repository, readable only by them (`chmod 600`; on Windows, a folder only
their account can read).

- The bootstrap refuses a key inside a Git working tree, or one readable by
  others.
- Never send the key over Slack, email or chat.
- Never paste it into a terminal, issue, Terraform variable or CI secret.
- If another maintainer needs to install the verifier, generate a new key for
  them in the App settings rather than copying the file.

**In the cluster.** The key lives only in Secret `deploy-verifier/github-app`.

- The bootstrap builds the Secret client-side and sends it through a pipe;
  server-side apply keeps no copy in an annotation.
- The key is never in Git, Terraform state, logs or check-run output.
- The runner keeps tokens in memory and passes them to git only through
  environment variables.
- Tokens last at most one hour. Each is limited to one repository and to the
  exact permissions asked for. The runner refuses a token with any other
  permission.

**Rotation** (at least every 90 days, and whenever a maintainer leaves):

1. In the App settings, generate a new private key.
2. Run the bootstrap with `DEPLOY_VERIFIER_KEY_FILE` pointing at the new file.
   It replaces the Secret.
3. Wait for a successful `deploy-check` run (`kubectl -n deploy-verifier get jobs`),
   then delete the old key in the App settings.
4. Securely delete the old key file.

**Revocation** (if the key may be exposed):

1. Delete the key in the App settings at once. Tokens already issued expire
   within an hour; to stop them sooner, suspend the App's installations.
2. Delete the Secret: `kubectl -n deploy-verifier delete secret github-app`.
   The runners then fail without reporting, and promotion refuses, because no
   new check runs appear.
3. Review the check runs the App created since the exposure, then install a
   new key as above.

The cluster is torn down between windows, so the Secret goes with it. Install
the key again with the bootstrap in each window.

## Failure modes

| Symptom | Meaning |
|---|---|
| No new check runs | The runners are not running, the Secret is missing, or the App cannot mint a token. Promotion refuses (fails closed). |
| `deploy-check` failure "did not start a sync" | Argo CD did not pick up the release within 900 s, or the Application is missing. |
| `deploy-check` failure with diagnostics | The tool's verdict: pod states, exit codes, warning events. No logs, environment or Secrets. |
| Two check runs for one release | A conflict, left for a person to look at. Promotion refuses. |
| Init container fails | A download did not match its pinned SHA-256. |

## Cost

Each run downloads about 57 MB (kubectl and PyYAML) through the NAT gateway,
roughly $0.40 for a 5-hour window. The pods are small and short-lived.

## Known limits

- The Argo CD sync start comes from the Application's history. Releases synced
  before installation are timed from `INSTALLED_AT`.
- A worker check shows the process stays up. It is not proof that queue
  messages are processed.
- Multi-platform image indexes fail closed. Linkly images are single-platform.
- **Open decision (blocks promotion use):** the access runner mounts the same
  App key as the deploy runner. Code running in the access runner could mint a
  token and create a passing `deploy-check` run, which the promotion gate would
  trust. Both run reviewed code from the same commit, and only cluster admins
  can create pods or read Secrets in this namespace, but the trust boundary
  should be a separate App for the access runner (or no key in the access pod
  at all) before the promotion gate is enabled.
- Both runners can read pod specs (and the access runner pod logs) in squad
  namespaces. Squads must keep secrets out of plain environment values and
  logs.
- The `monitoring` AppProject can create ClusterRoleBindings, webhooks and
  Jobs in `kube-system`. That is a path to reading any Secret, including this
  one. Its values are pinned to a reviewed GitOps commit and only the platform
  bootstrap creates that Application; narrowing it is for the monitoring owner
  and is tracked separately.
