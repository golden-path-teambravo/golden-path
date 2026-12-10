# Namespaces and isolation in the shared EKS cluster

Ticket: [TEAMBRAVO-26](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-26/)

This expands the "Cluster: One EKS, namespaces — needs RBAC, quotas" row in [design-decisions.md](design-decisions.md).

## Summary

Dev and prod share one EKS cluster and the same three t3.medium workers. To keep that safe, every squad gets its own dev and prod namespace, developers can change only their own dev namespace, prod changes only through reviewed GitOps PRs, and every namespace has CPU and memory quotas.


## Why one shared cluster

- **Budget (Dan):** a second EKS control plane adds about $0.10/hour (about $73/month if left running) on a $200 project budget.
- **Consistency (Jas):** one cluster, one shared Helm chart, one way to deploy.
- **What sharing risks, and what reduces it:**

| Risk | Reduced by |
|---|---|
| One app uses up CPU or memory and slows prod | Quotas and default limits per namespace |
| One squad changes another squad's app | RBAC per namespace |
| A bad change reaches prod | Prod changes only through reviewed GitOps PRs (Amara) |
| Pods in different squads talk to each other | Network policies |
| Dev reads prod secrets | Secrets split by environment, read via per-service Pod Identity |

We would choose separate clusters only for compliance needs, a larger budget, or production availability targets the shared cluster can't meet.

## Decisions

### 1. Namespaces

| Namespace | Purpose |
|---|---|
| `<squad>-dev`, `<squad>-prod` | Squad services. Squads: links, analytics, accounts, growth, integrations, mobile (12 namespaces) |
| `argocd`, `traefik`, `cert-manager`, `external-dns`, `monitoring` | Platform tools, owned by the platform team |
| `kube-system` | EKS add-ons (VPC CNI, CoreDNS, kube-proxy, Pod Identity agent) |

Every squad namespace is labelled `team: <squad>` and `environment: dev|prod`. These match the shared Helm chart's pod labels and the Alertmanager routing by `team` label.

**Why per squad, not one shared `dev`/`prod`:** squads must be kept apart. With one shared `dev`, any developer could change another squad's services.

### 2. Access rules (RBAC)

| Who | Where | Access |
|---|---|---|
| Group `<squad>-developers` | `<squad>-dev` | Built-in `edit` ClusterRole, through a RoleBinding |
| Group `<squad>-developers` | `<squad>-prod`, other squads | None |
| Platform team | Whole cluster | Cluster admin, through the EKS admin access entries (PR #11) |
| Argo CD | Squad namespaces | Deploys from Git |

- **Built-in `edit`:** can manage deployments, pods, services and config, but not RBAC, so squads can't give themselves more access.
- **No human access to prod:** prod changes only through GitOps PRs, matching "Git is the only way in". Read-only `view` on a squad's own prod is a possible later change if debugging needs it.
- **Group names** come from squad (non-admin) EKS access entries in Terraform. PR #11 currently creates admin access entries only, so this needs a follow-up ticket.

### 3. Quotas (provisional)

The three t3.medium workers give about 6 vCPU and 12 GiB in total, before the system and platform tools take their share. These numbers are **provisional until [TEAMBRAVO-29](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-29/) measures real capacity.**

**ResourceQuota per namespace (ceilings, not reservations):**

| | requests.cpu | requests.memory | limits.cpu | limits.memory |
|---|---|---|---|---|
| `<squad>-dev` | 250m | 512Mi | 1 | 1Gi |
| `<squad>-prod` | 500m | 1Gi | 2 | 2Gi |

**LimitRange defaults per namespace,** for pods that don't set their own (same as the shared Helm chart defaults):

| | CPU | Memory |
|---|---|---|
| Default request | 50m | 64Mi |
| Default limit | 200m | 128Mi |

The squad request ceilings add up to about 4.5 vCPU. With the platform tools that is close to the cluster's total, so TEAMBRAVO-29 must confirm the numbers or the worker size.

### 4. Settings and secrets

- **Settings:** each service has separate `values-dev.yaml` and `values-prod.yaml` files in the GitOps repo, as in the shared Helm chart.
- **Secrets (proposed):** stored in AWS Secrets Manager, split by environment, never in Git. Each service reads only its own environment's secrets through its own Pod Identity role, so a dev pod cannot read a prod secret. Secrets Manager has a monthly cost per secret, so add it to the cost estimate. Details in [TEAMBRAVO-91](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-91/).

## Bring back

- **Finding:** one shared cluster is safe enough at our scale if every namespace has access rules, quotas and network rules.
- **Recommendation:** dev and prod namespaces per squad; squads edit their own dev only; prod changes only through GitOps; quotas on every namespace.
- **Trade-off:** 12 squad namespaces means more configuration and small quota slices, in return for real isolation between squads.
- **Blockers:**
  - EKS cluster not deployed yet (PR #11, [TEAMBRAVO-21](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-21/))
  - No squad access entries yet; follow-up Terraform ticket needed
  - Capacity not measured yet ([TEAMBRAVO-29](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-29/))

## Implementation and checks

| Ticket | What it does | Status |
|---|---|---|
| [TEAMBRAVO-45](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-45/) | Namespaces and RBAC | In progress (gitops PR #2) |
| [TEAMBRAVO-46](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-46/) | Quotas and default limits 
| [TEAMBRAVO-47](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-47/) | Network policies between squads | 
| [TEAMBRAVO-91](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-91/) | Application secrets 
| [TEAMBRAVO-34](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-34/) | Verify dev/prod separation once the controls exist 
| New ticket | Squad (non-admin) EKS access entries with Kubernetes groups | To be raised |

## Evidence still needed

None of this is proven until the cluster is running. TEAMBRAVO-34 should record: a squad identity using its own dev namespace, the same identity denied in another squad's namespace and in prod, a workload over its quota being rejected, and cross-squad traffic being blocked.