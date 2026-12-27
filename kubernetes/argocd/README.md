# Argo CD

Argo CD deploys squad services to the Linkly EKS cluster from the
[golden-path-gitops](https://github.com/golden-path-teambravo/golden-path-gitops)
repository (TEAMBRAVO-41). It is installed by
[`scripts/bootstrap-argocd.sh`](../../scripts/bootstrap-argocd.sh) after the
platform Terraform has created the cluster, and is installed again after
every rebuild.

| File | Purpose |
|---|---|
| `values.yaml` | Helm values for the pinned Argo CD chart |
| `projects/default.yaml`, `projects/dev.yaml`, `projects/prod.yaml`, `projects/monitoring.yaml` | AppProjects: `default` (locked), `dev`, `prod` and `monitoring` |
| `gitops-revision` | The reviewed `golden-path-gitops` commit the bootstrap applies (see "Pinned commit" below) |
| `gitops-admin-manifests` | The approved list of admin manifest paths and Git blob hashes at that commit |
| `monitoring/` | The `monitoring` Namespace and Application, with their own pin (`gitops-revision`) and approved values hash (`gitops-manifests`) (TEAMBRAVO-87, section 14) |
| `../../scripts/bootstrap-argocd.sh` | Installs Argo CD and applies the admin-approved configuration |
| `../../scripts/argocd_admin_policy.py` | Checks the pinned commit and every admin manifest before anything is applied |

## Two kinds of change

| Change | Who approves it | How it reaches the cluster |
|---|---|---|
| **Application change:** a service's `values-dev.yaml` (image digest, replicas, settings) or the shared chart in `charts/service` | A reviewed `golden-path-gitops` PR | **Automatically.** Argo CD watches `main` and syncs. |
| **New service:** a new `services/<squad>/<service>/values-dev.yaml` | A reviewed `golden-path-gitops` PR | **Automatically.** The `dev-services` ApplicationSet creates its Application. |
| **Prod values:** a new or changed `services/<squad>/<service>/values-prod.yaml`, or a chart change that reaches prod | A reviewed `golden-path-gitops` PR that passes the "Independent promotion approval" check | The `prod-services` ApplicationSet creates or updates the prod Application, and Argo CD syncs it automatically after merge, without self-heal or pruning (section 7). |
| **Admin change:** a file in `argocd/applicationsets/` or `platform/namespaces/` | A reviewed `golden-path-gitops` PR, **then** a reviewed `golden-path` PR that pins its merge commit | **Only when a platform admin runs the bootstrap.** Argo CD never reads these folders. |
| **Argo CD itself:** `values.yaml`, `projects/`, the chart version | A reviewed `golden-path` PR | Only when a platform admin runs the bootstrap. |
| **Monitoring:** `platform/monitoring/values.yaml` in GitOps, or the chart version | A reviewed `golden-path-gitops` PR for the values, **then** a reviewed `golden-path` PR that pins them | Only when a platform admin runs the bootstrap (section 14). |

Eid approved this approach on 12 December 2026: the ApplicationSets stay in the GitOps repository, but they are applied by the trusted bootstrap from an explicitly reviewed commit, not by an Argo CD Application. The implementation details below, the `services/<squad>/<service>/values-<env>.yaml` layout and the pruning setting are proposals for team review, not part of that approval. Prod was synced manually (TEAMBRAVO-81); since TEAMBRAVO-119 it syncs automatically after merge, without self-heal or pruning (section 7). See [design decisions](../../docs/architecture/design-decisions.md#argo-cd-applicationsets-are-applied-by-the-platform-bootstrap).

> **Pinned commit.** `gitops-revision` pins `golden-path-gitops` commit `163bd6672aa898b8656fbff6e86e58b9dfd14093`, the merge commit of GitOps PR #45, approved on its final commit (TEAMBRAVO-119). `gitops-admin-manifests` lists its nine admin files: the seven in `platform/namespaces` from PR #2, `dev-services` from PR #7, and `prod-services` from PRs #44 (automatic sync without self-heal or pruning) and #47 (pinned Helm `kubeVersion` and `apiVersions`). The previous pin was `058e405` (PR #7, manual prod sync); the new policy refuses it. Later changes to the admin folders need a new reviewed pin (section 10).
>
> Monitoring has a **separate** pin, `monitoring/gitops-revision`: `b53f6104db0b28779366c46da77d228ea669b403`, the merge commit of GitOps PR #14. The two pins are reviewed and changed independently.

## What is installed

- Chart `argo-cd` **10.20.9** (Argo CD **v3.6.6**) from `https://argoproj.github.io/argo-helm`, in namespace `argocd`. The bootstrap checks the chart file's SHA-256 before installing it.
- Components: application controller, repo-server, API server and UI, ApplicationSet controller, Redis.
- Disabled: Dex (single sign-on) and notifications.
- No Ingress or LoadBalancer. All Services are `ClusterIP`; the UI is reached with `kubectl port-forward`.
- Host verification on: Argo CD trusts only GitHub's published SSH host keys.
- Anonymous access and the pod terminal are off; users without a role get no access.
- ApplicationSet controller limits (`configs.params`): SCM provider and pull request generators off, token references limited to `scm-creds` Secrets, and policy `create-update` with per-ApplicationSet overrides off, so no ApplicationSet can delete Applications. Stricter Git file matching is on (`applicationsetcontroller.enable.new.git.file.globbing`): `*` matches exactly one folder, and symlinks pointing outside the repository are ignored. Argo CD's default passes the pattern to `git ls-files`, where `*` also matches `/`.
- Resource tracking is Argo CD v3.6.6's default, the `argocd.argoproj.io/tracking-id` annotation (`application.resourceTrackingMethod` is not set). `FailOnSharedResource` relies on it.
- Small resource requests (250m CPU and 896Mi memory in total, after #62 raised the application controller to 512Mi) sized for 3 x t3.medium nodes.

## 1. Initial EKS deployment

Argo CD needs a running cluster. The platform stack (`terraform/platform`) is applied only by the **Terraform Apply** workflow on `main`:

1. Run **Terraform Apply** from `main` with `plan_run_id` empty. It creates an encrypted saved plan and a plan summary. On a fresh account, check that the summary only adds resources.
2. Run **Terraform Apply** again from `main` with `plan_run_id` set to that run's ID. It applies the saved plan in the `foundation` environment, and stops if `main` has moved since the plan.
3. Wait until the cluster is `ACTIVE`:

   ```bash
   aws eks describe-cluster --name linkly-eks --region eu-west-2 --query cluster.status --output text
   ```

Never use **Re-run** on an Apply run: a saved plan is valid once, and a re-run after any change fails with `Saved plan is stale`. Create a new plan instead.

The cluster runs Kubernetes 1.36 with access entries only (`authentication_mode = "API"`). The person running the bootstrap needs an EKS cluster-admin access entry from `admin_principal_arns`.

## 2. Installing Argo CD

Prerequisites:

- The cluster is `ACTIVE` and you are signed in to AWS in the Linkly account with a cluster-admin identity.
- `aws`, `kubectl`, `helm` (v3 or v4), `gh`, `git` and `python3` (3.9 or later, standard library only) are installed.
- `gh auth login` is done with an account that can read `golden-path-gitops`.
- You are on a clean, up-to-date checkout of `golden-path` `main`. The script refuses to run if `kubernetes/argocd/` or the bootstrap scripts have uncommitted or untracked changes, and records the commit it ran from.
- On Windows, run the script from Git Bash. `.gitattributes` keeps `*.sh` and `*.py` files with Unix line endings.
- The read-only deploy key's private key is on your machine, outside every Git repository.
- The Slack webhook secret must be populated in AWS Secrets Manager and the scoped reader profile configured. See [Slack Webhook Recovery](../../docs/runbooks/slack-webhook-recovery.md).

```bash
export AWS_PROFILE=linkly
export AWS_ACCOUNT_ID=264724983119
export CLUSTER_NAME=linkly-eks
export AWS_REGION=eu-west-2
export GITOPS_SSH_KEY_FILE="$HOME/.ssh/linkly-argocd-gitops"

./scripts/bootstrap-argocd.sh
```

The script never prompts and stops at the first error. Everything that comes from GitHub is downloaded and checked **before** AWS or the cluster is contacted, so a failed check changes nothing. In order, it:

1. Checks the tools, the files and that the key file is an OpenSSH private key (without printing it).
2. Verifies the pinned GitOps commit and its review, then the pinned monitoring commit and its review in the same way (section 5).
3. Downloads `platform/namespaces/` and `argocd/applicationsets/` at exactly that commit, checks them against the approved list, checks where every file came from, and does the same for `platform/monitoring/values.yaml` at the monitoring pin. It then checks the admin files, the four AppProjects and the monitoring Namespace and Application against the platform policy (section 5).
4. Downloads chart 10.20.9 and checks its SHA-256.
5. Checks that AWS credentials belong to `AWS_ACCOUNT_ID` and that the cluster is `ACTIVE`. Verifies the scoped Slack webhook reader identity, retrieves the credentials from Secrets Manager and validates all seven required values.
6. Writes a temporary kubeconfig that contains only this cluster and deletes it on exit. Your own kubeconfig and other clusters are never used.
7. Waits for the nodes (10 min) and CoreDNS (5 min).
8. Checks the repository credentials already in `argocd` (section 3). It stops, before installing or changing anything, if another Secret or credential template could give the GitOps deploy key to a project other than the one it is scoped to.
9. Runs `helm upgrade --install` with `--wait` (10 min). This installs the first time and updates on reruns.
10. Applies, with server-side apply as field manager `bootstrap-argocd`:
    1. the squad Namespaces, the `squad-developer` ClusterRole and the squad RoleBindings;
    2. the `monitoring` Namespace;
    3. the Secret `monitoring/slack-webhooks`, restored from AWS Secrets Manager;
    4. the `default`, `dev`, `prod` and `monitoring` AppProjects;
    5. the Secret `monitoring/grafana-admin`, created with a random password only if it does not exist (section 14);
    6. the repository Secrets `argocd/gitops-repo` (project `dev`), `argocd/gitops-repo-prod` (project `prod`) and `argocd/gitops-repo-monitoring` (project `monitoring`), then checks the credentials again;
    7. the ApplicationSets;
    8. the `monitoring` Application.
11. Records what it applied in the ConfigMap `argocd/platform-bootstrap`: GitOps commit, PR number, chart version, `golden-path` commit, and the monitoring commit, PR number and values hash.
12. Warns about ApplicationSets, Applications or Namespaces it applied earlier that are not at their pinned commit. It never deletes them (section 11).

Every applied object except `monitoring/grafana-admin` is labelled `platform.linkly.internal/managed-by: bootstrap-argocd`, and the GitOps objects are annotated with `platform.linkly.internal/gitops-revision`. Conflicts are not forced for Namespaces, RBAC, ApplicationSets or the monitoring Application: if someone changed one of their fields by hand, the script stops instead of overwriting it. The AppProjects are forced, because Argo CD creates `default` with everything allowed and the bootstrap must take it over.

Conflicts on the Slack webhook Secret's managed fields are also forced, because AWS Secrets Manager is the authoritative source of its credential values.

## 3. GitOps repository authentication

Argo CD reads `golden-path-gitops` over SSH with a dedicated **read-only deploy key**:

- ED25519, comment `linkly-argocd-readonly`, fingerprint `SHA256:/HWCsUCv9LJky9/Dflfq986r/A3p/c0bbwL+YmGlldc`.
- Registered by a gitops repository admin with **Allow write access** unchecked.
- No passphrase, because Argo CD signs in unattended. The private key is never committed and only enters the cluster as three repository Secrets, one per project (TEAMBRAVO-82, TEAMBRAVO-87):

  | Secret | `project` | Used by |
  |---|---|---|
  | `gitops-repo` | `dev` | Applications and ApplicationSets in `dev` |
  | `gitops-repo-prod` | `prod` | Applications and ApplicationSets in `prod` |
  | `gitops-repo-monitoring` | `monitoring` | The `monitoring` Application, for its values file |

- Argo CD gives a project-scoped Secret only to Applications and ApplicationSets of that exact project. `dev`, `prod` and `monitoring` cannot use each other's Secret, and the locked `default` project can use none of them. The `dev-services` ApplicationSet must keep the fixed project name `dev` so its Git generator finds the same credentials.
- Each Secret is built in memory and sent with server-side apply, so the key is not printed, not written to disk, not passed as a command argument (only the file path is) and not stored in a `last-applied-configuration` annotation. The fixed names make a rerun update the same three Secrets.
- **Shared key.** All three Secrets hold the same read-only deploy key. This separates the projects inside Argo CD, but not at GitHub: they cannot be revoked separately, and removing the key disconnects all three. Separate keys would need more deploy keys registered by a GitOps repository admin.
- If it is exposed: remove the deploy key in GitHub, delete the local files, create a new key and rerun the bootstrap.

**Credential checks.** Argo CD also uses an **unscoped** repository Secret for the same URL as a fallback for any project, and a `repo-creds` credential template for every repository whose URL starts with the template's URL, again for any project. Either would let `default`, or any other project, use the deploy key. Before installing anything, and again after applying its Secrets, the bootstrap lists the Secrets in `argocd` labelled `argocd.argoproj.io/secret-type` `repository`, `repository-write`, `repo-creds` or `repo-write-creds`, and stops if:

- another Secret of either repository type is for the GitOps repository (in any URL form), scoped or not;
- a credential template's URL is a prefix of the GitOps repository URL;
- `gitops-repo`, `gitops-repo-prod` or `gitops-repo-monitoring` exists but was not created by the bootstrap, is for another repository or is scoped to the wrong project;
- after the apply, any of the three Secrets is missing.

It never deletes anything: an admin removes the unexpected Secret after checking where it came from, then reruns the bootstrap. If a run stops part-way, for example after the dev Secret but before the prod one, rerun it: the check accepts the bootstrap's own Secrets, and the run applies the rest. Only each Secret's name, labels, URL and project are read; the listing goes through a pipe to the policy check and is never written to disk or printed.

The bootstrap itself reads the GitOps repository through the GitHub API with your `gh` login, not with the deploy key.

### Deploy key test evidence (2026-12-10, rechecked 2026-12-12, 2026-12-13 and live on 2026-12-14)

Run with only the deploy key (`IdentitiesOnly=yes`) and strict host checking against GitHub's host keys from `https://api.github.com/meta` (ED25519 `SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU`).

| Test | Command | Result |
|---|---|---|
| Signs in as the deploy key | `ssh -T git@github.com` | PASS: `Hi golden-path-teambravo/golden-path-gitops! You've successfully authenticated, but GitHub does not provide shell access.` |
| Can read | `git ls-remote git@github.com:golden-path-teambravo/golden-path-gitops.git` | PASS: refs listed, including `refs/heads/main`; exit 0 |
| Cannot write | `git push --dry-run … HEAD:refs/heads/argocd-readonly-test` | PASS: `ERROR: The key you are authenticating with has been marked as read only.`; exit 128 |

## 4. Trusted bootstrap of namespaces, AppProjects and ApplicationSets

| What | Source | Applied by |
|---|---|---|
| 12 squad Namespaces, `squad-developer` ClusterRole, 6 dev RoleBindings | `golden-path-gitops` `platform/namespaces/` at the pinned commit (TEAMBRAVO-45) | Bootstrap |
| AppProjects `default`, `dev`, `prod` and `monitoring` | This folder, `projects/` | Bootstrap |
| `monitoring` Namespace and Application | This folder, `monitoring/` | Bootstrap |
| `monitoring/grafana-admin` Secret | Random password generated by the bootstrap | Bootstrap, only if it does not exist |
| `monitoring/slack-webhooks` Secret | AWS Secrets Manager | Bootstrap, reconciled on every run |
| Repository Secrets (one per project) | Deploy key file on the admin's machine | Bootstrap |
| ApplicationSets | `golden-path-gitops` `argocd/applicationsets/` at the pinned commit | Bootstrap |
| Service Applications | Generated by the ApplicationSets | ApplicationSet controller |
| Deployments, Services, ServiceAccounts, Ingresses | `charts/service` with each service's `values-dev.yaml` or `values-prod.yaml`, on `main` | Argo CD, through the `dev` project (automatic) or the `prod` project (automatic after merge, no self-heal) |
| Prometheus, Alertmanager, Grafana and their operator, CRDs and RBAC | Chart `kube-prometheus-stack` with `platform/monitoring/values.yaml` at the monitoring pin | Argo CD, through the `monitoring` project (automatic) |

The AppProjects are kept in this repository, not in the GitOps repository, so a GitOps change cannot widen them:

| Project | Can deploy |
|---|---|
| `default` | Nothing: no sources, destinations or resource kinds. Any Application that falls back to it cannot sync. |
| `dev` | `Deployment`, `Service`, `ServiceAccount` and `Ingress`, only in the six `<squad>-dev` namespaces, only from `golden-path-gitops`. No cluster-scoped resources. |
| `prod` | The same four kinds, only in the six `<squad>-prod` namespaces, only from `golden-path-gitops`, in-cluster only. No cluster-scoped resources. |
| `monitoring` | The kinds `kube-prometheus-stack` needs, only in the `monitoring` and `kube-system` namespaces, only from the prometheus-community chart repository and `golden-path-gitops`. **Includes cluster-scoped kinds:** CRDs, ClusterRoles, ClusterRoleBindings and admission webhooks (section 14). |

`dev` and `prod` are separate projects (TEAMBRAVO-82), so an Application in one cannot deploy into the other's namespaces, and each has its own repository Secret (section 3). The `prod-services` ApplicationSet (TEAMBRAVO-81) creates the `prod` Applications, and only through project `prod`; the policy ties each ApplicationSet to its own project, namespaces and values file. Prod changes go only through reviewed GitOps PRs, and reach the cluster only when a platform admin syncs them.

Namespaces and squad RBAC are never deployed by Argo CD: no project allows Namespaces, and `dev` and `prod` allow no RBAC. Only the bootstrap applies them, from the reviewed commit and after the policy check. The one exception for RBAC is the `monitoring` project, for the roles its chart creates.

## 5. Verifying the reviewed commit and the admin paths

The bootstrap does not rely on branch protection or `CODEOWNERS` in `golden-path-gitops`: their settings cannot be checked from the API, so every rule below is checked directly.

**The pinned commit.** `gitops-revision` must hold exactly one full 40-character lowercase SHA. Anything else stops the bootstrap, including an empty file, a short SHA, a branch name or extra text. Using the GitHub API, the bootstrap then checks that:

1. GitHub knows that exact commit.
2. The commit is on `golden-path-gitops` `main` (`compare/<commit>...main` is `identical` or `ahead`).
3. It is the merge commit of exactly one merged pull request into `main`.
4. That pull request has no outstanding **Changes requested**, and has an **approval of its final commit** from someone other than its author.

**The monitoring pin.** `monitoring/gitops-revision` gets the same four checks. The only file read at that commit is `platform/monitoring/values.yaml`. Its blob hash must match `monitoring/gitops-manifests`, and it must come from an approved pull request, checked as for the admin files below.

**The exact files.** Only these two folders are downloaded, at the service pin:

- `platform/namespaces/`
- `argocd/applicationsets/`

Each folder may only contain lowercase `*.yaml` files (and `README.md`, which is skipped). Subfolders, links and other names stop the bootstrap. Each downloaded file's Git blob hash must match the hash GitHub lists for it at that commit.

The set of paths and hashes must then equal `gitops-admin-manifests` exactly. That file is reviewed in `golden-path`. An added, missing or changed file stops the bootstrap, even if it was merged in GitOps.

**Where every file came from.** For each admin file, the bootstrap finds the last commit that changed it before the pinned commit. That commit must belong to a pull request merged into `main`, either as one of its commits or as its merge commit. That pull request must have an approval of its final commit from someone other than its author, with no outstanding **Changes requested**. The file at the pinned commit must also be byte-for-byte the file in that pull request's final commit.

This covers the whole history of every file that will be applied, not just the last pull request. A direct push, an unapproved pull request, or a merge that changed the approved content stops the bootstrap.

**The content.** `kubectl` converts the YAML to JSON locally, and the policy check accepts only:

| Folder | Allowed |
|---|---|
| `platform/namespaces/` | The 12 agreed squad Namespaces with matching `team` and `environment` labels and Pod Security `enforce` set to `baseline` or `restricted`; the `squad-developer` ClusterRole with only the agreed resources and verbs (no Secrets, `pods/exec`, RBAC, wildcards, escalation or aggregation); RoleBindings only in `<squad>-dev`, only to `squad-developer`, only for Group `<squad>-developers`. |
| `argocd/applicationsets/` | Exactly two ApplicationSets in `argocd`, `dev-services` and `prod-services`, each **exactly** the approved shape for its environment (`expected_applicationset_spec` in the policy): the Git generator on this repository at `main` with the six paths `services/<squad>/*/values-<env>.yaml`; `syncPolicy` exactly `applicationsSync: create-update` and `preserveResourcesOnDeletion: true`; Applications named `<squad>-<service>-<env>` in the fixed project `<env>`, rendering `charts/service` from `main` with release name `<service>` and only `values-<env>.yaml`, deployed in-cluster to `<squad>-<env>`; sync options `CreateNamespace=false` and `FailOnSharedResource=true`; dev with automatic sync and self-heal, prod with automatic sync and no self-heal; prod renders with exactly the pinned Helm `kubeVersion` (`1.36.0`) and `apiVersions`, dev with neither; pruning never automatic; no finalizers, `templatePatch`, inline Helm values or Helm parameters. |

The four AppProjects, the `monitoring` Namespace and the `monitoring` Application come from this repository and must also equal the approved values in the policy exactly.

The JSON that passed the check is exactly what is applied. Anything not explicitly allowed is refused.

Use a merge commit or a squash merge for GitOps pull requests that change these folders. A rebase merge with more than one commit rewrites the approved commits, so the bootstrap refuses it.

## 6. Automatic service discovery

Two ApplicationSets use the Git files generator, each on the six squad folders only (TEAMBRAVO-81):

| ApplicationSet | Files | Application | Project | Namespace | Sync |
|---|---|---|---|---|---|
| `dev-services` | `services/<squad>/*/values-dev.yaml` | `<squad>-<service>-dev` | `dev` | `<squad>-dev` | Automatic, self-heal |
| `prod-services` | `services/<squad>/*/values-prod.yaml` | `<squad>-<service>-prod` | `prod` | `<squad>-prod` | Automatic, no self-heal (section 7) |

Each Application renders `charts/service` from `main` with release name `<service>` and only its own environment's values file. Namespaces are never created by Argo CD (`CreateNamespace=false`). The dev Application names, namespaces, release names and values files are the same as before TEAMBRAVO-81, so existing dev workloads are not touched.

The ApplicationSet controller rechecks the repository about every 3 minutes, so a new service's Applications appear within a few minutes of its PR merging. No bootstrap run or admin action is needed for that, in dev or prod.

**Name collisions.** Squad names contain no hyphen and each environment has its own suffix, so `<squad>-<service>-<env>` is unique for every folder the generators read. Folders for other squads are never read, and with stricter file matching `services/<squad>/a/b/values-dev.yaml` is not read either. Argo CD's default matching would read it and give it the same name as `services/<squad>/b/`; Argo CD v3.6.6 then drops **both** Applications from the ApplicationSet (it never overwrites one with the other), so the existing service would stop receiving updates. Two services can still render the same resource names in one namespace (for example `web` and `web-service`, because the chart adds `-service` only when the release name lacks it): `FailOnSharedResource=true` makes the second Application's sync fail instead of taking over the first one's resources, but only once the first has synced them. The GitOps repository's service validator (`tools/service-validator/`) reports these cases before merge; it is not a required check yet.

Because the policy is `create-update`, removing a values file does **not** delete the Application or its workloads. Retiring a service is an admin step (section 11).

Discovery never touches admin configuration. The generators only match `services/<squad>/<service>/values-<env>.yaml`. The generated Applications only render `charts/service` with values from `services/`. The `dev` and `prod` projects refuse Namespaces, RBAC, Argo CD objects, Secrets and anything outside their own six namespaces. Merging a change to `argocd/` or `platform/` has no effect until it is pinned.

## 7. Automatic deployment of application changes

Each Application tracks `main`. Argo CD compares every Application with Git every 120 seconds, plus up to 60 seconds of jitter. When a merged PR changes a service's values or the shared chart, Argo CD syncs automatically, usually within 2 to 4 minutes. There is no webhook, so the change is found by this periodic comparison; in the live test the sync began 3 minutes 36 seconds after the merge (see "Live validation"). Typical changes are a new image digest, replica count or setting.

Pruning is **off** (proposed safety default). If a resource disappears from the rendered chart, Argo CD shows the Application as `OutOfSync` but does not delete it. An admin can then remove it with a manual sync with prune. The team will decide whether to turn pruning on after the first live tests. Changing it means editing the ApplicationSet and the policy check together, through sections 9 and 10.

### Prod: automatic sync after an approved merge (TEAMBRAVO-119)

Prod used to be synced by hand (TEAMBRAVO-81), so every release waited for a platform admin. Prod Applications now sync automatically once a change is merged to GitOps `main`, with `selfHeal: false` and `prune: false`. Nothing is deleted automatically. A manual change in the cluster is not reverted *straight away*: Argo CD only shows it as drift. **It is not protected, though.** Both sources of every prod Application track `main` (the values file and the shared chart), so the next commit to GitOps `main`, even a dev-only change or a chart change, can start an automatic sync of a prod Application that has drifted, and that sync puts back what Git says. An emergency fix made directly in the cluster can therefore be undone by an unrelated merge. Use the pause below whenever you change prod by hand.

The gate is before the merge. The required GitOps check "Independent promotion approval" runs on every pull request: a new prod image comes only from the signed promotion workflow, a new prod service only from the platform's registration PR, and any change to prod values or to the shared chart needs an approval of its latest commit from someone other than its author. People cannot change a prod image digest by hand. The policy (`scripts/argocd_admin_policy.py`) refuses a prod ApplicationSet without automatic sync, with self-heal, or with pruning. It also requires prod's pinned Helm `kubeVersion` and `apiVersions` (`PROD_HELM_KUBE_VERSION`, `PROD_HELM_API_VERSIONS`): Argo CD renders prod with them instead of the cluster's, and the GitOps approval check renders every prod image with the same values, so a chart that picks its image from `.Capabilities` cannot render one image in CI and another in prod. When EKS is upgraded, change `kubeVersion` in `prod-services.yaml` and `PROD_HELM_KUBE_VERSION` together, with a new pin. After each sync, the deploy verifier (TEAMBRAVO-116) reports whether the release is healthy.

#### Emergency fix in prod: pause automatic sync first

Do **not** change the generated Application's `syncPolicy` to stop syncing. The `prod-services` ApplicationSet owns those Applications (`applicationsSync: create-update`) and puts their spec back within minutes, and the policy allows no extra ApplicationSet fields, such as `ignoreApplicationDifferences`. Pause at the **`prod` AppProject** instead, with an Argo CD *deny sync window*. A deny window blocks automatic syncs of the Applications it matches and leaves the ApplicationSet untouched. `manualSync: true` keeps a deliberate manual sync possible during the pause.

The preferred emergency fix is still through Git (roll back or promote a fixed digest through the normal promotion PR), because then nothing has to be paused. Pause only when the fix cannot wait for that.

1. **Pause before touching the cluster.** As a platform admin, add a deny window for the affected Application (or `*` for every prod Application):

   ```bash
   kubectl -n argocd patch appproject prod --type merge -p \
     '{"spec":{"syncWindows":[{"kind":"deny","schedule":"* * * * *","duration":"1h","applications":["links-hello-web-prod"],"manualSync":true,"timeZone":"UTC"}]}}'
   ```

   `schedule: "* * * * *"` with `duration: 1h` makes the window active from now on until it is removed. This merge patch replaces the whole `syncWindows` list, which the approved `prod` project leaves empty.
2. **Check that the pause is active** before changing anything: in the UI the Application shows a sync window icon and **Sync windows: Deny**, or run `kubectl -n argocd get appproject prod -o jsonpath='{.spec.syncWindows}'`.
3. **Make the emergency fix** in the cluster and record it (who, when, what, why) in an incident note.
4. **Put the fix into Git.** Raise the GitOps change that makes `main` match the fix (for example a promotion PR with the fixed digest), and get it approved and merged as usual. While the window is active, the merge does not sync.
5. **Check before resuming:** in the UI, **App Diff** for the Application must show no difference between the cluster and `main`. If it still shows a difference, resuming will overwrite the fix.
6. **Resume** by removing the window:

   ```bash
   kubectl -n argocd patch appproject prod --type json -p '[{"op":"remove","path":"/spec/syncWindows"}]'
   ```

   Then confirm the Application is **Synced** and **Healthy**.

Notes:
- While the window is active, **no** automatic prod release reaches the matched Applications. Tell the team, and keep the pause as short as possible.
- The AppProjects come from this repository and the bootstrap applies them with force (section 4), so re-running `scripts/bootstrap-argocd.sh` removes the window. Do not re-run the bootstrap during a pause.
- A permanent pause or scheduled freeze must be added to `projects/prod.yaml` and the policy through a reviewed PR, not by hand.

#### Manual sync (only during a pause)

With automatic sync, prod normally needs no manual sync. If an admin has to sync a prod Application by hand while a deny window is active:

1. Open the UI and sign in as admin ("Opening the UI").
2. Open the prod Application, for example `links-hello-web-prod`, and check that its target revision is `main` and that **App Diff** shows only the change from the merged PR.
3. Choose **Sync** and keep the defaults: no revision override, **Prune** unticked, no **Replace** or **Force**. Synchronize.
4. Wait for **Synced** and **Healthy**, then record the synced revision shown under **Last Sync** next to the merged PR.

**Limitations of syncing with the admin login (accepted temporarily for the simulation):**

- The admin account is shared and can do anything in Argo CD, so the sync history shows "admin", not the person.
- A sync can be asked for any revision, including a branch that was never reviewed; the prod project only limits the repository, not the revision. The procedure above syncs `main` only, and the operator checks the revision afterwards.
- Argo CD keeps sync history in the Application and Kubernetes keeps events for about an hour; notifications are off, so there is no separate audit trail. Record each prod sync (who, when, PR, revision) in the PR.
- A dedicated sync-only account with its own RBAC, or SSO, is a follow-up.

**Shared chart:** every Application renders `charts/service` from `main`. A merged chart change reaches every dev service within minutes and every prod service at its next sync, whichever service the sync was meant for. Review chart changes with prod in mind: with automatic prod sync they reach every prod service once merged, so the GitOps approval check requires an independent approval for any change under `charts/`. Pinning a chart version for prod is a possible follow-up.

## 8. Self-healing

`selfHeal: true`. If someone changes or deletes a resource that Argo CD manages, for example `kubectl scale` or editing a Deployment, Argo CD puts it back to what Git says, normally within seconds of noticing the change. Self-healing is a backup; RBAC stops squad developers changing most of these objects in the first place.

In the live test, Argo CD restored a manual scale to 3 replicas in 0.47 seconds and a changed label in 0.41 seconds (see "Live validation"). A self-heal shows up as an automated, partial sync in the Application's events and operation state, not as a new entry in its sync history. Kubernetes keeps events for about an hour.

## 9. Updating ApplicationSets through a reviewed GitOps PR

1. Open a PR in `golden-path-gitops` that changes `argocd/applicationsets/` (or `platform/namespaces/`).
2. Before asking for review, check it locally against the same policy, using a `golden-path` checkout:

   ```bash
   for f in argocd/applicationsets/*.yaml; do
     kubectl annotate --local -f "$f" -o json platform.linkly.internal/policy-check=1
   done > /tmp/sets.json
   python3 ../golden-path/scripts/argocd_admin_policy.py check applicationsets \
     0000000000000000000000000000000000000000 /tmp/sets.json /tmp/approved.json
   ```

3. Someone other than the author approves the **final** commit. A new push needs a new approval.
4. Merge it. Nothing changes in the cluster yet.

## 10. Validating and applying a new pin

1. Print the new approved list at the merge commit of the GitOps PR (`NEW`):

   ```bash
   NEW=<full merge commit SHA>
   gh api "repos/golden-path-teambravo/golden-path-gitops/git/trees/${NEW}?recursive=1" --jq \
     '.tree[] | select(.type == "blob" and (.path | test("^(platform/namespaces|argocd/applicationsets)/[a-z0-9]([a-z0-9-]*[a-z0-9])?\\.yaml$"))) | "\(.sha) \(.path)"'
   ```

2. Open a `golden-path` PR that changes only `kubernetes/argocd/gitops-revision` (to `NEW`) and `kubernetes/argocd/gitops-admin-manifests` (to that list). Link the GitOps PR(s) in the description.
3. The reviewer reads the **complete** admin change between the current pin (`OLD`) and `NEW`, not just the last GitOps PR:

   ```bash
   git -C golden-path-gitops fetch origin
   git -C golden-path-gitops diff OLD NEW -- argocd/applicationsets platform/namespaces
   ```

   The diff of `gitops-admin-manifests` in the PR shows every added, removed or changed admin file by hash. Every line must be explained by the diff above. For the first pin, `OLD` is the empty tree: review the full content of both folders.
4. After it is approved and merged, a platform admin runs the bootstrap from an up-to-date `main` (section 2). The output names the pinned commit, its PR and approvers, and the PR each admin file came from. Check the result:

   ```bash
   kubectl --context linkly-eks -n argocd get configmap platform-bootstrap -o jsonpath='{.data}'; echo
   kubectl --context linkly-eks -n argocd get applicationsets,applications
   ```

The monitoring pin is changed separately (section 14).

If any check fails, the bootstrap stops before touching the cluster and the previous configuration keeps running.

## 11. Safe rollback

| What to roll back | How |
|---|---|
| A service release (bad digest or values) | Revert the GitOps PR (`git revert`, reviewed PR). Argo CD syncs the previous state automatically. `argocd app rollback` is not used, because automatic sync would undo it. |
| An ApplicationSet or namespace change | Revert the `golden-path` pin PR, so `gitops-revision` and `gitops-admin-manifests` return to the previous approved pair, then rerun the bootstrap. The previous pin is still a reviewed merge on `main` and passes the same checks. |
| Argo CD chart or values | Revert the `golden-path` PR and rerun the bootstrap. |
| Monitoring chart or values | Revert the `golden-path` PR that changed `monitoring/` and rerun the bootstrap. Pruning is off, so resources that only the newer version had are left in place. |

Restoring an earlier pin is safe: the bootstrap only creates and updates, the ApplicationSet controller cannot delete Applications (`create-update`), and Applications have no deletion finalizer. Fields that only the newer version set are removed from objects the bootstrap owns, as server-side apply intends. The bootstrap never deletes anything. After a rollback it warns about ApplicationSets, Applications or Namespaces that are not at their pin. An admin removes them by hand, after checking what they own:

- `kubectl -n argocd delete applicationset <name> --cascade=orphan` removes the ApplicationSet and **keeps** its Applications and workloads.
- Without `--cascade=orphan`, its Applications are deleted too. The workloads still stay running, because the Applications have no deletion finalizer (`preserveResourcesOnDeletion: true`).
- To retire a service completely, follow "Removing a service or a temporary test service" below.

### Removing a service or a temporary test service

Deleting a values file is **not** enough: the ApplicationSets never delete Applications (`create-update`), pruning is off, and deleting an Application leaves its workloads (`preserveResourcesOnDeletion: true`, no deletion finalizer). Remove a service in this order, as a platform admin, one environment at a time (`<env>` is `dev` or `prod`):

1. Record what exists, so nothing else is removed:

   ```bash
   APP=<squad>-<service>-<env>; NS=<squad>-<env>
   kubectl --context linkly-eks -n argocd get application "$APP" -o jsonpath='{.status.resources}'; echo
   kubectl --context linkly-eks -n "$NS" get deploy,svc,sa,ingress \
     -o custom-columns='KIND:.kind,NAME:.metadata.name,TRACKING:.metadata.annotations.argocd\.argoproj\.io/tracking-id'
   ```

   Only objects whose tracking ID starts with `$APP:` belong to it.
2. Remove the values file through a reviewed, merged GitOps PR. Otherwise the ApplicationSet recreates the Application within minutes.
3. Delete the Application. Its workloads stay:

   ```bash
   kubectl --context linkly-eks -n argocd delete application "$APP"
   ```

4. Delete exactly the objects recorded in step 1 by name, for example:

   ```bash
   kubectl --context linkly-eks -n "$NS" delete deployment/<name> service/<name> serviceaccount/<name>
   ```

   Never delete by label alone, and never delete the namespace.
5. Check that nothing is left and that other Applications are unaffected:

   ```bash
   kubectl --context linkly-eks -n argocd get applications
   kubectl --context linkly-eks -n "$NS" get deploy,svc,sa,ingress
   ```

A temporary Application created by hand for a test (not by an ApplicationSet) skips step 2. If it was never synced, step 4 has nothing to delete.

## 12. Security boundaries

- **Who can change what Argo CD may deploy:** only `golden-path` reviewers (AppProjects, values, pin and approved list) and a platform admin running the bootstrap. A GitOps PR alone can change service workloads in `<squad>-dev`, within the `dev` project's kinds, and nothing else.
- **No reliance on GitOps branch protection or `CODEOWNERS`:** the bootstrap checks the review of every admin file itself (section 5).
- **`default` project locked;** `dev` and `prod` each limited to their own six namespaces, four kinds, one repository, the in-cluster destination and no cluster-scoped resources.
- **`monitoring` project is privileged.** It may create cluster-wide roles, CRDs and webhooks, and its namespace allows privileged pods. Its only Application, chart version, values commit and values hash are fixed by the reviewed `golden-path` configuration, so a GitOps merge alone cannot change what it deploys (section 14).
- **Prod deploys only what passed the GitOps approval check** (section 7): a signed promotion or registration, or an independently approved change that does not touch prod images.
- **What GitOps review alone protects:** which squad folder a service is added to, its values (within the chart and project limits), and chart changes. There is no `CODEOWNERS` file or required GitOps CI yet, so these rely on the reviewer; the service validator helps but is not enforced.
- **No Namespaces or squad RBAC from Argo CD.** They come only from the reviewed pin, through the policy check. Only the `monitoring` project may create RBAC, for its own chart.
- **ApplicationSet controller:** no SCM provider or pull request generators, strict token references, and `create-update` enforced for every ApplicationSet.
- **Deploy key:** read-only, never printed, in one Secret per project (`dev`, `prod`, `monitoring`). No unscoped Secret or credential template may cover the GitOps repository; the bootstrap checks this before and after applying. The key is shared, so it cannot be revoked for one project only.
- **Argo CD access:** `ClusterIP` only, local admin through port-forward, no anonymous access, no web terminal.

### Known limitations of TEAMBRAVO-81

- **The service validator is not enforced.** `golden-path-gitops` has no required CI check, so a GitOps pull request can merge without running it. Its rules (layout, names, digest format, overrides, prod needs dev, unique names and resources) rely on the reviewer until that check exists.
- **CODEOWNERS and required approval rules are separate work.** Nothing yet limits a squad's folder to that squad. This change modifies no repository settings.
- **`FailOnSharedResource` is partial protection, not an ownership boundary.** It refuses a sync only when an object is already tracked by another Application. The first Application to sync wins, and objects created outside Argo CD are not detected.
- **Unresolved:** Ingress hostname ownership (one service can claim another's host) and an approved image registry list (any registry is accepted; only the digest form is required).
- **TEAMBRAVO-103** (chart hardening) may change hello-web's image, container port and security settings. Its dev and prod values must then change together, and the live tests must use the new image.
- **Not tested live.** The results so far are offline only: real Helm rendering, schema validation, a mocked bootstrap and a simulation of Argo CD's generator and sync rules. The live acceptance tests have not been performed.

### Why there is no root Application

The first design used a `gitops-root` Application that synced `argocd/` from GitOps `main`. It was rejected because anyone who could merge to the GitOps repository could then:

- **Create any ApplicationSet.** The [Argo CD security guidance](https://argo-cd.readthedocs.io/en/stable/operator-manual/applicationset/Security/) says only admins should do this, because generators can read Secrets in `argocd` and send them to an arbitrary URL. This includes the deploy key and the `argocd-secret` signing key.
- **Change Namespace Pod Security labels** to `privileged` and run a privileged pod from the shared chart. That leads to node root, the application controller's token, and cluster admin, because the controller's ClusterRole is `*` on `*`.
- **Create RoleBindings or name-colliding objects** inside the namespaces Argo CD manages.

With the bootstrap, a merged GitOps change to these folders does nothing until a second, explicit admin review pins it.

### Follow-ups (not in this change)

- Sync impersonation (`application.sync.impersonation.enabled`, enforced) so the `dev` project deploys with a namespaced service account instead of the controller's cluster-wide one.
- `CODEOWNERS` and branch protection on `golden-path-gitops` for `argocd/` and `platform/`, as defence in depth (the bootstrap does not depend on them), and per-squad owners for `services/<squad>/`. Planned separately with a required CI check that runs the GitOps service validator; neither is configured by this change.
- Admission control for Service `externalIPs` (CVE-2020-8554) and quotas (TEAMBRAVO-46) before squad access entries exist.
- A dedicated prod admin account instead of the shared admin login. A prod chart pinning model (section 7).
- Separate deploy keys for dev, prod and monitoring, if independent revocation is required.
- Found in live testing:
  - The shared chart sets no `securityContext`, so hello-web runs as root. It is admitted under `baseline` but warned about under `restricted`. Safe defaults in `charts/service` also need an unprivileged image.
  - Squad namespaces have no NetworkPolicies, ResourceQuotas or LimitRanges.
  - Self-heal corrections are only recorded as Kubernetes events, and notifications are off.
  - Each new hello-web pod logs one `Readiness probe failed ... connection refused` event as it starts (see "Live validation"). It is harmless; a `startupProbe` or `initialDelaySeconds` in the shared chart would remove the noise.
  - After the first sign-in, rotate the admin password and delete `argocd-initial-admin-secret`.

## 13. Teardown and re-bootstrap

Prometheus, Alertmanager and Grafana use temporary storage, so monitoring data and the Grafana password are lost with the cluster, and no volumes are left behind.

Teardown (follow the session checklist in [design decisions](../../docs/architecture/design-decisions.md#session-checklist-and-cleanup-ownership)):

1. Remove anything that created a load balancer while the controllers still run. The bootstrap creates none: Argo CD is `ClusterIP` only.
2. Tear down the platform stack with the team's reviewed Terraform procedure. Argo CD, its Secrets and the namespaces go with the cluster. Nothing for Argo CD lives outside it.
3. The deploy key stays registered in GitHub and on the admin's machine. Remove it only if it is no longer needed or was exposed.

Re-bootstrap after the cluster is back:

1. Section 1, then section 2 from an up-to-date `golden-path` `main`. The same pins restore the same namespaces, projects, ApplicationSets and monitoring Application.
2. The ApplicationSet recreates every service's Application from `main`, and Argo CD deploys them.
3. A new admin password is generated. Read it again (below).

## 14. Monitoring (TEAMBRAVO-87)

The bootstrap also installs the shared monitoring stack: `kube-prometheus-stack` **96.9.1** from `https://prometheus-community.github.io/helm-charts`, as the Argo CD Application `monitoring` in project `monitoring`. No ApplicationSet creates it, and the Git file matching setting does not affect it.

| Item | Value |
|---|---|
| Values | `platform/monitoring/values.yaml` in `golden-path-gitops`, at the commit in `monitoring/gitops-revision` (not `main`) |
| Approved hash | `monitoring/gitops-manifests` |
| Sync | Automatic with self-heal, pruning off; `CreateNamespace=false`, `FailOnSharedResource=true`, `ServerSideApply=true` |
| Namespace | `monitoring`, applied by the bootstrap, Pod Security `enforce: privileged` |
| Access | `ClusterIP` only, no Ingress |

- **Grafana login.** On the first run the bootstrap creates the Secret `monitoring/grafana-admin` (user `admin`, random password). Later runs keep it. The password is written only to the bootstrap's private temporary folder, is never printed or passed as a command argument, and is not in Git.
- **What the review relies on.** The policy fixes the chart name, version and repository, but, unlike the Argo CD chart, the bootstrap does not check this chart's SHA-256: Argo CD downloads it when it syncs.
- **Changing the values.** Merge an approved GitOps PR, then open a `golden-path` PR that sets the new merge commit in **both** `monitoring/gitops-revision` and the values source in `monitoring/application.yaml`, and the new hash in `monitoring/gitops-manifests`. The policy refuses the Application if its commit is not the pinned one. Print the hash with:

  ```bash
  gh api "repos/golden-path-teambravo/golden-path-gitops/contents/platform/monitoring/values.yaml?ref=<full merge commit SHA>" --jq .sha
  ```

- **Changing the chart version** also needs a change to `MONITORING_CHART_VERSION` in `scripts/argocd_admin_policy.py`.

- **Slack webhook credentials.** Bootstrap restores `monitoring/slack-webhooks` from AWS Secrets Manager before
  deploying the monitoring Application. The credentials survive routine platform teardown. See
  [Slack Webhook Recovery](../../docs/runbooks/slack-webhook-recovery.md) for setup, updates and rollback.

## Opening the UI

Use a kubeconfig file just for this cluster, so your default kubeconfig and
current context stay unchanged:

```bash
aws eks update-kubeconfig --name linkly-eks --region eu-west-2 \
  --kubeconfig ~/.kube/linkly-eks --alias linkly-eks
export KUBECONFIG=~/.kube/linkly-eks

# Copy the password to the clipboard without showing it (clip on Windows, pbcopy on macOS)
kubectl --context linkly-eks -n argocd get secret argocd-initial-admin-secret \
  -o jsonpath='{.data.password}' | base64 -d | clip
kubectl --context linkly-eks -n argocd port-forward --address 127.0.0.1 svc/argocd-server 8080:443
```

Open `https://localhost:8080` and sign in as `admin`. The certificate is self-signed. Do not print the password, paste it into a ticket or capture it in a screenshot, and never forward with `--address 0.0.0.0`.

## Live validation

Validated against `linkly-eks`: Kubernetes 1.36, 3 x t3.medium nodes, eu-west-2.

- **First install:** 14 December 2026, 01:39–01:41 UTC, from `golden-path` commit `5cf1480`.
- **Reinstall after the cluster was rebuilt:** 15 December 2026, 03:26–03:27 UTC, from `2cda07b` (see below).
- **Both runs:** `pipefail` on; the script exited 0, and its last line was `Done. Argo CD is installed in namespace argocd with GitOps commit 2451460…`. The script used only its own temporary kubeconfig, and no personal kubeconfig was changed.

**Installation**

| Check | Result |
|---|---|
| Checks before the cluster | Pin approved (PR #3, approved by Rowaida03); 8 admin files match the approved list, and each traces to gitops PR #2 or #3; policy accepted 19 namespace and RBAC objects, 1 ApplicationSet and 2 AppProjects; chart SHA-256 verified |
| Helm release | `argocd` revision 1, `deployed`: chart `argo-cd-10.20.9`, Argo CD `v3.6.6` |
| Argo CD pods | 5 of 5 Running and Ready with 0 restarts; Services are `ClusterIP` only, with no Ingress |
| Squad namespaces | 12 of 12, with Pod Security `enforce=baseline`, `audit=restricted` and `warn=restricted`, and the revision annotation set to the pin |
| RBAC | ClusterRole `squad-developer`; 6 RoleBindings, one per dev namespace (none in prod) |
| `platform-bootstrap` | `gitopsRevision=2451460…`, `gitopsPullRequest=3`, `chartVersion=10.20.9`, `goldenPathCommit=5cf1480…` |
| AppProjects | `default` empty (locked); `dev` as in section 4 |
| Repository | Connected over SSH with the deploy key: both sources of the Application were fetched at `2451460`. The Secret is scoped to `dev` and has no last-applied annotation. |
| Service discovery | `dev-services` generated `links-hello-web-dev` with no admin action, and its first sync was automated |
| Workload | `links-hello-web-dev` Synced and Healthy. Deployment, Service and ServiceAccount `hello-web-service` in `links-dev`; image pinned by digest. |
| HTTP | `GET /` through a localhost port-forward returned `HTTP/1.1 200 OK` |

**Self-healing.** Both drifts were made with `kubectl` as cluster admin and corrected by an automated sync, with no manual sync.

| Drift | Corrected | Time from change to Git value |
|---|---|---|
| `kubectl scale --replicas=3` | `spec.replicas` back to 1 (generation 2 → 3) | 0.47 s |
| Label `app.kubernetes.io/version` set to `drift-test` (not a selector label) | Back to `1.16.0`; pod not restarted | 0.41 s |

**Negative security tests.** Every attempt was refused. The temporary Applications had no sync policy and no finalizer; they created no objects and were deleted straight after.

| Attempt | Refused by | Message |
|---|---|---|
| Privileged pod; hostNetwork and hostPath pod in `links-dev` (server-side dry run) | Pod Security admission | `violates PodSecurity "baseline:latest": privileged` / `host namespaces (hostNetwork=true), hostPath volumes` |
| As `links-developers` (impersonated): Secrets in `links-dev` and `argocd`, pods in `accounts-dev` and `links-prod`, a Deployment in `growth-dev`, changes to the Application, AppProject, ApplicationSet or `argocd-cm`, creating an Application, `exec` | Kubernetes RBAC | `Forbidden` (all 11) |
| Application in `dev` targeting `links-prod` | `dev` AppProject | `InvalidSpecError: ... namespace 'links-prod' do not match any of the allowed destinations in project 'dev'` |
| Application in `dev` with Namespaces and a ClusterRole (dry-run sync) | `dev` AppProject | `resource :Namespace is not permitted in project dev; resource rbac.authorization.k8s.io:ClusterRole is not permitted in project dev` |
| Application in `default` using `golden-path-gitops` | Locked `default` AppProject | `application repo ...golden-path-gitops.git is not permitted in project 'default'` |
| Argo CD API without a session, and with a forged token (6 endpoints and 1 forged token) | Argo CD API server | `HTTP 401` `no session information` |
| Dry-run push with the deploy key | GitHub | `The key you are authenticating with has been marked as read only` (exit 128) |

**Known limitation.** Argo CD only rejects cluster-scoped resources in `dev` when a sync is attempted. When it only compares, it lists them with status `Unknown` and raises no condition.

**Repeatable bootstrap.** The cluster was destroyed on 14 December and rebuilt on 15 December through the reviewed Terraform pipeline. The same bootstrap, with the same pin, reinstalled Argo CD on the new cluster in about 90 seconds. Every check passed again: pin approval, the 8 admin hashes and their pull requests, the policy check and the chart checksum, then 5/5 Argo CD pods Ready, 12 squad namespaces, RBAC spot checks, the `platform-bootstrap` record and the repository connection. The ApplicationSet recreated `links-hello-web-dev`, and its first sync was automated. A first attempt stopped at the AWS account check because the operator's credentials had expired; nothing had been applied, and the rerun succeeded.

**Automatic sync of a reviewed Git change.** gitops PR #4 changed one line, hello-web's dev `replicaCount` from 1 to 2. Marwaa-m approved its final commit. Nobody synced, refreshed or scaled anything by hand.

| Time (UTC, 15 Dec) | Event |
|---|---|
| 03:36:53 | Baseline: `links-hello-web-dev` Synced and Healthy, 1/1 replica, at `2451460`; automated sync and self-heal on, prune off |
| 03:42:11 | gitops PR #4 merged: `9b0f604f62d63dcdee504482bf1c3a26e11bf6ca` |
| 03:45:47 | Periodic comparison (`comparison expired`) found `9b0f604`; Argo CD started an automated sync |
| 03:45:48 | Sync succeeded: Deployment `configured`, Service and ServiceAccount unchanged; second pod created |
| 03:45:52 | Second pod Ready; Application Healthy, 2/2 replicas |

| Measure | Result |
|---|---|
| Merge to automated sync | 3 min 36 s |
| Sync operation | about 1 s |
| Merge to 2 healthy replicas | 3 min 41 s |
| Revision | Both sources at `9b0f604`, the merge commit |
| How the sync started | `initiatedBy: automated` in the operation and in sync history (entry 1; entry 0 is the automated first sync at `2451460`) |
| No manual action | No refresh annotation; no sync or refresh calls in the API server log; `spec.replicas` written only by `argocd-controller` |
| Admin configuration | The 8 admin hashes are identical at `9b0f604`. The cluster's record still shows pin `2451460`, which stays valid now that GitOps `main` has moved on. |
| Argo CD | 5/5 pods Running and Ready, 0 restarts |

The time to detect a change depends on polling: 120 s, plus up to 60 s of jitter, and the controller notices that a comparison has expired on its next pass. The last comparison before the merge was at 03:41:42, so the next was due from about 03:43:42 and ran at 03:45:47.

**Readiness probe warning.** Each new hello-web pod logged one Warning event, `Readiness probe failed: ... connect: connection refused`. The shared chart's readiness probe (`GET /` on port `http`) has no initial delay. The kubelet probed as soon as the container started, before nginx was listening. The next probe passed. The pod became Ready within a second (03:45:51 to 03:45:52 for the second pod), with no restarts, and the liveness probe never failed. It is not a fault in Argo CD or the deployment.

## Status

| Item | Status |
|---|---|
| Read-only deploy key | Done; rechecked live |
| Helm values, bootstrap and policy check | Done; 744 offline tests in [`tests/argocd/`](../../tests/argocd/README.md), `helm lint`, `bash -n`, ShellCheck |
| `prod` AppProject and project-scoped prod repository Secret (TEAMBRAVO-82) | Implemented and tested offline; live acceptance tests pending |
| Dev and prod ApplicationSets, manual prod sync, stricter file matching, `FailOnSharedResource` (TEAMBRAVO-81) | Implemented and tested offline against the pinned GitOps commit `058e405` (GitOps PR #7, merged); live acceptance tests pending |
| `monitoring` AppProject, repository Secret, Namespace and Application (TEAMBRAVO-87) | Implemented and tested offline against the pinned GitOps commit `b53f610` (GitOps PR #14, merged); live checks pending |
| GitOps PRs #1 (chart), #2 (namespaces and RBAC), #3 (dev ApplicationSet) | Merged |
| `gitops-revision` and `gitops-admin-manifests` | Pinned to `058e405`, the merge commit of gitops PR #7 (TEAMBRAVO-81). Previously `2451460` (PR #3) |
| EKS cluster, Argo CD install, repository connection | Done (live validation above) |
| Re-bootstrap after a cluster rebuild | Done: 15 December 2026, same pin, all checks passed |
| Test workload healthy, service discovery, self-heal | Done |
| Negative security tests | Done |
| Automatic sync after a reviewed Git change | Done: gitops PR #4, approved by Marwaa-m and merged as `9b0f604`. The sync began 3 min 36 s after the merge, with 2/2 healthy replicas at 3 min 41 s and no manual action. |
| Admin password rotation and removal of the initial Secret | Pending: separate approved step |
| Pruning and Application deletion in dev | Follow-up: suggested in the gitops PR #3 review; prune stays off |
