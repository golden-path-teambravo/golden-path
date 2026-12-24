# Argo CD bootstrap tests

Offline regression tests for [`scripts/bootstrap-argocd.sh`](../../scripts/bootstrap-argocd.sh)
and [`scripts/argocd_admin_policy.py`](../../scripts/argocd_admin_policy.py)
(TEAMBRAVO-41, TEAMBRAVO-82, TEAMBRAVO-81, TEAMBRAVO-87). Nothing real is contacted: no AWS account, no
cluster and no GitHub API. Only the chart download, if you don't provide the
chart file, uses the network.

## Requirements

- Bash (Git Bash on Windows), `git`, `tar`, `helm`, `kubectl`, `ssh-keygen`.
- Python 3.9 or later with PyYAML and jsonschema (`pip install pyyaml jsonschema`).
- A local clone of `golden-path-gitops` that contains the commit pinned in
  `kubernetes/argocd/gitops-revision`, the monitoring commit pinned in
  `kubernetes/argocd/monitoring/gitops-revision` and the last pre-TEAMBRAVO-81
  pin `2451460` (`git fetch` them if needed).

## Running

From the root of `golden-path`:

```bash
tests/argocd/run.sh ../golden-path-gitops
```

Optional environment variables:

| Variable | Use |
|---|---|
| `PYTHON` | The Python with PyYAML and jsonschema, if it is not `python3` (for example `PYTHON=python`) |
| `ARGOCD_CHART_TGZ` | An already downloaded `argo-cd` chart file. Its SHA-256 must match `CHART_SHA256` in the bootstrap. Without it, the chart is downloaded from `https://argoproj.github.io/argo-helm`. |
| `GITOPS_CANDIDATE_TREE` | A `golden-path-gitops` working tree whose admin changes are not merged and pinned yet. The suites test that tree instead of the pinned commit, and the output says the pin is **PENDING**. The pin and the approved list are still checked against each other. The bootstrap itself never accepts an unpinned tree. |
| `GITOPS_BASELINE` | The `golden-path-gitops` commit that the cluster's existing dev Applications track today (usually GitOps `main`). Default: the pinned commit. Every existing dev service is rendered from it and from the tested tree, and the results must be identical. |

To test GitOps admin changes before they are merged and pinned (as TEAMBRAVO-81
did before GitOps PR #7 merged), use the candidate tree:

```bash
GITOPS_CANDIDATE_TREE=../golden-path-gitops GITOPS_BASELINE=<gitops main SHA> \
  tests/argocd/run.sh ../golden-path-gitops
```

The script exits 0 only if every suite passes. It works in a temporary
directory, which it deletes on exit, and uses an empty kubeconfig there, so
your own kubeconfig and contexts are never read.

## What runs

`run.sh` extracts the pinned GitOps commit, checks its admin manifests against
`kubernetes/argocd/gitops-admin-manifests`, checks the pinned monitoring values
against `kubernetes/argocd/monitoring/gitops-manifests`, verifies the chart's SHA-256,
renders the chart and hello-web, and runs the policy check. Then:

| Suite | What it covers |
|---|---|
| `test_policy.py` | The policy check on its own: accepted and refused ApplicationSets, namespaces, RBAC, the `default`, `dev`, `prod` and `monitoring` AppProjects, the monitoring Namespace and Application, and repository Secret listings. Also checks that the test key is never printed. |
| `test_bootstrap.sh` | The whole bootstrap with fake `gh`, `aws`, `helm` and cluster `kubectl` (see `fakes/`). Covers the happy path, a repeated run, the upgrade from a dev-only Secret, and refusals: invalid pins and approved lists, unreviewed GitOps history, policy violations, unsafe repository credentials, unapproved monitoring configuration and local changes. A throwaway SSH key is generated for each run and deleted afterwards. |
| `test_render.py` | The Argo CD chart render and settings (including stricter Git file matching and the default annotation tracking), CRD schema validation, and **simulations** re-implemented in Python from the v3.6.6 source: AppProject permission rules, repository credential lookup, the Git file generator in both matching modes (with Argo CD's handling of duplicate Application names) and `FailOnSharedResource`. It also compares the dev Applications the pinned and the new ApplicationSets generate, and renders every existing dev service with real `helm template` before and after, which must be identical. |
| GitOps service validator | If the tested tree has `tools/service-validator/`, `run.sh` runs it on that tree. It is validation only; its own tests live in the GitOps repository. |

What each kind of test shows:

| Kind | Examples | Shows |
|---|---|---|
| Real Helm rendering | `helm template` of the Argo CD chart and of hello-web dev and prod, before and after | What Kubernetes would receive |
| Schema validation | Argo CD CRD schemas from chart 10.20.9 | The objects are well-formed |
| Policy and mocked bootstrap | `argocd_admin_policy.py`, fake `gh`, `aws`, `helm` and cluster | What the bootstrap accepts, refuses and applies |
| Simulation | AppProject rules, credential lookup, Git file generator, duplicate names, `FailOnSharedResource` | What Argo CD should decide, from its v3.6.6 source |
| Live enforcement | Only the live acceptance tests in the pull request | What Argo CD and Kubernetes actually do |

The simulations and the fake cluster show what the configuration should do.
They are not Argo CD or Kubernetes enforcing it. The live acceptance tests in
the pull request check the real behaviour on a cluster.

## Lint

```bash
shellcheck -S warning tests/argocd/run.sh tests/argocd/test_bootstrap.sh tests/argocd/fakes/*
```

The assertions in `test_bootstrap.sh` are strings run by `eval`, so ShellCheck
reports them as information (`SC2016`); that is expected.
