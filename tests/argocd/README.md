# Argo CD bootstrap tests

Offline regression tests for [`scripts/bootstrap-argocd.sh`](../../scripts/bootstrap-argocd.sh)
and [`scripts/argocd_admin_policy.py`](../../scripts/argocd_admin_policy.py)
(TEAMBRAVO-41, TEAMBRAVO-82). Nothing real is contacted: no AWS account, no
cluster and no GitHub API. Only the chart download, if you don't provide the
chart file, uses the network.

## Requirements

- Bash (Git Bash on Windows), `git`, `tar`, `helm`, `kubectl`, `ssh-keygen`.
- Python 3.9 or later with PyYAML and jsonschema (`pip install pyyaml jsonschema`).
- A local clone of `golden-path-gitops` that contains the commit pinned in
  `kubernetes/argocd/gitops-revision` (`git fetch` it if needed).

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

The script exits 0 only if every suite passes. It works in a temporary
directory, which it deletes on exit, and uses an empty kubeconfig there, so
your own kubeconfig and contexts are never read.

## What runs

`run.sh` extracts the pinned GitOps commit, checks its admin manifests against
`kubernetes/argocd/gitops-admin-manifests`, verifies the chart's SHA-256,
renders the chart and hello-web, and runs the policy check. Then:

| Suite | What it covers |
|---|---|
| `test_policy.py` | The policy check on its own: accepted and refused ApplicationSets, namespaces, RBAC, the `default`, `dev` and `prod` AppProjects, and repository Secret listings. Also checks that the test key is never printed. |
| `test_bootstrap.sh` | The whole bootstrap with fake `gh`, `aws`, `helm` and cluster `kubectl` (see `fakes/`). Covers the happy path, a repeated run, the upgrade from a dev-only Secret, and refusals: invalid pins and approved lists, unreviewed GitOps history, policy violations, unsafe repository credentials and local changes. A throwaway SSH key is generated for each run and deleted afterwards. |
| `test_render.py` | The Argo CD chart render and settings, CRD schema validation, and two **simulations**: Argo CD's AppProject permission rules and its repository credential lookup, re-implemented in Python from the v3.6.6 source and applied to our projects and Secrets. |

The simulations and the fake cluster show what the configuration should do.
They are not Argo CD or Kubernetes enforcing it. The live acceptance tests in
the pull request check the real behaviour on a cluster.

## Lint

```bash
shellcheck -S warning tests/argocd/run.sh tests/argocd/test_bootstrap.sh tests/argocd/fakes/*
```

The assertions in `test_bootstrap.sh` are strings run by `eval`, so ShellCheck
reports them as information (`SC2016`); that is expected.
