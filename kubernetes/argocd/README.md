# Argo CD

Argo CD deploys workloads to the Linkly EKS cluster from the
[golden-path-gitops](https://github.com/golden-path-teambravo/golden-path-gitops)
repository (TEAMBRAVO-41). It is installed by
[`scripts/bootstrap-argocd.sh`](../../scripts/bootstrap-argocd.sh) after the
platform Terraform has created the cluster, and is installed again after
every rebuild.

| File | Purpose |
|---|---|
| `values.yaml` | Helm values for the pinned Argo CD chart |
| `../../scripts/bootstrap-argocd.sh` | Installs Argo CD and connects the GitOps repository |

## What is installed

- Chart `argo-cd` **10.20.6** (Argo CD **v3.6.4**) from `https://argoproj.github.io/argo-helm`, in namespace `argocd`.
- Components: application controller, repo-server, API server and UI, ApplicationSet controller, Redis.
- Disabled: Dex (single sign-on) and notifications.
- No Ingress or LoadBalancer. All Services are `ClusterIP`; the UI is reached with `kubectl port-forward`.
- Host verification on: Argo CD trusts only GitHub's published SSH host keys.
- Anonymous access and the pod terminal are off; users without a role get no access.
- Small resource requests (250m CPU and 640Mi memory in total) sized for 3 x t3.medium nodes.

## Prerequisites

- The platform Terraform has been applied and the EKS cluster is `ACTIVE`.
- You are signed in to AWS in the Linkly account with an identity that has an EKS cluster-admin access entry.
- `aws`, `kubectl` and `helm` (v3 or v4) are installed.
- On Windows, run the script from Git Bash. `.gitattributes` keeps `*.sh` files with Unix line endings, so the script runs even when Git converts other files to Windows line endings.
- The read-only deploy key's private key is on your machine, outside every Git repository.

## Installation

```bash
export AWS_ACCOUNT_ID=264724983119
export CLUSTER_NAME=linkly-eks
export AWS_REGION=eu-west-2
export GITOPS_SSH_KEY_FILE="$HOME/.ssh/linkly-argocd-gitops"

./scripts/bootstrap-argocd.sh
```

The script stops with an error if anything is wrong. In order, it:

1. Checks the tools, the values file and that the key file is an OpenSSH private key (without printing it).
2. Checks that AWS credentials belong to `AWS_ACCOUNT_ID` and that the cluster is `ACTIVE`.
3. Writes a temporary kubeconfig that contains only this cluster and deletes it on exit. Every `kubectl` and `helm` call names this cluster's context, so your own kubeconfig and other clusters are never used.
4. Waits for the nodes (10 min) and CoreDNS (5 min).
5. Runs `helm upgrade --install` with `--wait` (10 min). This installs the first time and updates on reruns.
6. Creates or updates the repository Secret `argocd/gitops-repo` with server-side apply. The key goes straight from the file into the cluster: it is not printed, not written to disk and not stored in a `last-applied-configuration` annotation. The Secret is scoped to the `dev` project. If someone else changed the Secret, the script stops instead of overwriting it.

It never prompts, so the same command can run as a pipeline step with the key supplied from a secret.

## Opening the UI

Use a kubeconfig file just for this cluster, so your default kubeconfig and
current context stay unchanged:

```bash
aws eks update-kubeconfig --name linkly-eks --region eu-west-2 \
  --kubeconfig ~/.kube/linkly-eks --alias linkly-eks
export KUBECONFIG=~/.kube/linkly-eks

kubectl --context linkly-eks -n argocd get secret argocd-initial-admin-secret \
  -o jsonpath='{.data.password}' | base64 -d; echo
kubectl --context linkly-eks -n argocd port-forward svc/argocd-server 8080:443
```

Open `https://localhost:8080` and sign in as `admin`. The certificate is self-signed.

## GitOps repository access

Argo CD reads `golden-path-gitops` over SSH with a dedicated **read-only deploy key**:

- ED25519, comment `linkly-argocd-readonly`, fingerprint `SHA256:/HWCsUCv9LJky9/Dflfq986r/A3p/c0bbwL+YmGlldc`.
- Registered by a gitops repository admin with **Allow write access** unchecked.
- No passphrase, because Argo CD signs in unattended. The private key is never committed and only enters the cluster as the `gitops-repo` Secret.
- If it is exposed: remove the deploy key in GitHub, delete the local files, create a new key and rerun the bootstrap.

### Deploy key test evidence (2026-12-10)

Run with only the deploy key (`IdentitiesOnly=yes`) and strict host checking against GitHub's host keys from `https://api.github.com/meta` (ED25519 `SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU`).

| Test | Command | Result |
|---|---|---|
| Signs in as the deploy key | `ssh -T git@github.com` | PASS: `Hi golden-path-teambravo/golden-path-gitops! You've successfully authenticated, but GitHub does not provide shell access.` |
| Can read | `git ls-remote git@github.com:golden-path-teambravo/golden-path-gitops.git` | PASS: refs listed, including `refs/heads/main`; exit 0 |
| Cannot write | `git push --dry-run … HEAD:refs/heads/argocd-readonly-test` | PASS: `ERROR: The key you are authenticating with has been marked as read only.`; exit 128 |

## Status

| Item | Status |
|---|---|
| Read-only deploy key | Done (evidence above) |
| Argo CD Helm values and bootstrap script | Written; checked with `helm lint`, `helm template` and `bash -n` |
| EKS cluster available | Unverified: to be checked once the AWS session is renewed |
| Argo CD installed on EKS | Pending: EKS availability |
| Repository connection from Argo CD | Pending: install |
| AppProjects and dev ApplicationSet | Pending: team agreement on architecture and namespace ownership |
| Test workload healthy, automatic sync, self-heal | Pending |
