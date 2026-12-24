# Namespaces and isolation in the shared EKS cluster

Ticket: [TEAMBRAVO-26](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-26/)

**Status: DESIGN ONLY.** This records what the team agreed. Nothing here is built or tested yet; implementation and evidence belong to the linked tickets.

This expands the "Cluster: One EKS, namespaces — needs RBAC, quotas" row in [design-decisions.md](design-decisions.md).

## Summary

Dev and prod share one EKS cluster and the same three t3.medium workers. To keep that safe, every squad gets its own dev and prod namespace. Developers get a limited role in their own dev namespace only, prod changes only through reviewed GitOps PRs, every namespace blocks privileged pods, and every namespace has quotas.

## Why one shared cluster

- **Budget (Dan):** a second EKS control plane adds about $0.10/hour (about $73/month if left running) on a $200 project budget.
- **Consistency (Jas):** one cluster, one shared Helm chart, one way to deploy.
- **What sharing risks, and what reduces it:**

| Risk | Reduced by |
|---|---|
| One app uses up CPU or memory and slows prod | Quotas and default limits per namespace |
| One squad changes another squad's app | RBAC per namespace |
| A bad change reaches prod | Prod changes only through reviewed GitOps PRs (Amara) |
| An app escapes onto the worker machine | Pod Security blocks privileged pods and host access |
| Pods in different squads talk to each other | Network policies |
| Dev reads prod secrets | Secrets split by environment, read via per-service Pod Identity |

We would choose separate clusters only for compliance needs, a larger budget, or production availability targets the shared cluster can't meet.

## Decisions

### 1. Namespaces

| Namespace | Purpose |
|---|---|
| `<squad>-dev`, `<squad>-prod` | Squad services. Squads: links, analytics, accounts, growth, integrations, mobile (12 namespaces) |
| `argocd`, `traefik`, `aws-load-balancer-controller`, `cert-manager`, `external-dns`, `monitoring` | Platform tools, owned by the platform team. `traefik` and `aws-load-balancer-controller` are created by the platform bootstrap with Pod Security `restricted` (see [platform ingress](../../kubernetes/platform/README.md)) |
| `kube-system` | EKS add-ons (VPC CNI, CoreDNS, kube-proxy, Pod Identity agent) |

Every squad namespace is labelled `team: <squad>` and `environment: dev|prod`. These match the shared Helm chart's pod labels and the Alertmanager routing by `team` label.

**Why per squad, not one shared `dev`/`prod`:** squads must be kept apart. With one shared `dev`, any developer could change another squad's services.

### 2. Access rules (RBAC)

| Who | Where | Access |
|---|---|---|
| Group `<squad>-developers` | `<squad>-dev` | Custom `squad-developer` ClusterRole, through a RoleBinding |
| Group `<squad>-developers` | `<squad>-prod`, other squads | None |
| Platform team | Whole cluster | Cluster admin (PR #11), for setup and recovery |
| Argo CD (`dev` project) | `<squad>-dev` | Deploys the shared chart's Deployments, Services, ServiceAccounts and Ingresses from Git. Cannot create Namespaces, RBAC or anything cluster-scoped |
| Argo CD (`prod` project, TEAMBRAVO-82) | `<squad>-prod` | The same four kinds, from reviewed GitOps PRs only. Separate from `dev`, so neither project can deploy into the other's namespaces. Applications come from `services/<squad>/<service>/values-prod.yaml` and are synced manually by a platform admin (TEAMBRAVO-81) |
| Platform bootstrap | Namespaces and RBAC | Applies `platform/namespaces/` from a reviewed, pinned GitOps commit (see [Argo CD](../../kubernetes/argocd/README.md)) |

**Why not the built-in `edit` role:** it also lets developers read Secrets, run pods as any service account, create LoadBalancer and NodePort services, change Ingresses and change NetworkPolicies. Squads don't need any of that.

**The `squad-developer` role (dev namespaces only):**

| Developers can | On |
|---|---|
| Create, change, delete | Deployments, ReplicaSets, StatefulSets, Jobs, CronJobs, Services, ConfigMaps |
| View and delete | Pods |
| View | Pod logs, Events |
| Port-forward | Pods, for local testing |

| Developers cannot | Why |
|---|---|
| Read or change Secrets directly | App secrets come from Secrets Manager through Pod Identity (see the note below on the namespace boundary) |
| Create ServiceAccounts, Roles or RoleBindings | Can't create identities or give themselves more access |
| Change NetworkPolicies | Only the platform team changes traffic rules |
| Create or change Ingresses | Public routes only change through GitOps PRs |
| Change ResourceQuotas or LimitRanges | Can't lift their own limits |
| Open a shell in a pod (`pods/exec`) | Not needed for normal debugging |

**The namespace is the access boundary.** Anyone who can change deployments in a squad's dev namespace can make a pod mount a Kubernetes Secret or run as an existing service account in that namespace, so blocking direct Secret reads does not stop that. Services in the same squad dev namespace therefore share one access boundary. This is accepted for dev: it never reaches another squad's namespace or prod, and Pod Identity roles are scoped per service and environment, so the most a developer can reach is that squad's dev AWS access.

- **Prod:** developers cannot change prod directly. All normal prod changes go through reviewed GitOps PRs. Platform admins keep cluster admin for recovery only; an emergency change must be recorded and followed by the matching Git change, or Argo CD will revert it.
- **Self-healing is a backup, not the control:** Argo CD puts back anything changed by hand, but RBAC stops the change from happening in the first place.
- **Group names** come from squad (non-admin) EKS access entries in Terraform. PR #11 currently creates admin access entries only, so this needs a follow-up ticket.

### 3. Pod security

Every squad namespace gets Kubernetes Pod Security Admission labels:

| Label | Effect |
|---|---|
| `pod-security.kubernetes.io/enforce: baseline` | Rejects privileged containers, host networking and ports, and `hostPath` volumes that read the worker machine's files |
| `pod-security.kubernetes.io/warn: restricted` and `audit: restricted` | Warns about pods that aren't fully hardened (for example running as root), without blocking them yet |

**Why `baseline` first:** `restricted` also requires every pod to run as non-root with hardened settings. The shared Helm chart doesn't set those yet, and the current test image runs as root. Once the chart sets a hardened `securityContext`, we switch to enforcing `restricted`.

### 4. Quotas (provisional)

The three t3.medium workers give about 6 vCPU and 12 GiB in total, before the system and platform tools take their share. CPU and memory numbers are **provisional until [TEAMBRAVO-29](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-29/) measures real capacity.**

**ResourceQuota per namespace (ceilings, not reservations):**

| | requests.cpu | requests.memory | limits.cpu | limits.memory | services.loadbalancers | services.nodeports |
|---|---|---|---|---|---|---|
| `<squad>-dev` | 250m | 512Mi | 1 | 1Gi | 0 | 0 |
| `<squad>-prod` | 500m | 1Gi | 2 | 2Gi | 0 | 0 |

Squads can't create LoadBalancer or NodePort services: all public traffic comes through the shared NLB and Traefik.

**Until TEAMBRAVO-46 is applied, nothing in the cluster enforces this.** A Service of type `LoadBalancer` in a squad namespace, for example through the shared chart's `service.type` in a GitOps PR, would get a Classic Load Balancer from EKS. The AWS Load Balancer Controller does not handle it: it only watches the `traefik` namespace. Until then, GitOps reviewers must reject any `service.type` other than `ClusterIP`, and **TEAMBRAVO-46 is a prerequisite before squads get cluster access.**

**LimitRange defaults per namespace,** for pods that don't set their own (same as the shared Helm chart defaults):

| | CPU | Memory |
|---|---|---|
| Default request | 50m | 64Mi |
| Default limit | 200m | 128Mi |

The squad request ceilings add up to about 4.5 vCPU. With the platform tools that is close to the cluster's total, so TEAMBRAVO-29 must confirm the numbers or the worker size.

### 5. Ingress hostnames

- Developers can't create Ingresses by hand. Ingresses come from the shared Helm chart through GitOps PRs, where reviewers check the hostname.
- Ingresses use the IngressClass `traefik` (not the default class). Traefik also serves Ingresses with no class, so reviewers reject those.
- Hosts are under the project domain `project-hub.click` (for example `hello-web.links.dev.project-hub.click`). Until a DNS record exists, they are tested with a `Host` header against the shared NLB.
- **Proposed:** a ValidatingAdmissionPolicy (built into Kubernetes) automatically rejects any Ingress in a squad namespace whose host isn't under that squad's approved domain. This needs the project domain decided first and gets its own ticket.

### 6. Settings and secrets

- **Settings:** each service has separate `values-dev.yaml` and `values-prod.yaml` files in the GitOps repo, as in the shared Helm chart.
- **Secrets (proposed):** stored in AWS Secrets Manager, split by environment, never in Git. Each service reads only its own environment's secrets through its own Pod Identity role, so a dev pod cannot read a prod secret. Secrets Manager has a monthly cost per secret, so add it to the cost estimate. Details in [TEAMBRAVO-91](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-91/).
 Within a squad's dev namespace, any developer who can deploy can reach that namespace's secrets through a pod, so dev should only hold dev secrets; prod secrets live only in prod namespaces, which developers can't deploy to.
 
## Bring back

- **Finding:** one shared cluster is safe enough at our scale if every namespace has limited access, pod security, quotas and network rules.
- **Recommendation:** dev and prod namespaces per squad; a limited `squad-developer` role in dev only; prod changes only through GitOps; pod security and quotas on every namespace.
- **Trade-off:** more configuration (12 squad namespaces, a custom role, extra policies) in return for real isolation between squads.
- **Blockers:**
  - EKS was deployed once for testing and has been torn down to save cost. It needs bringing back up for the access and isolation tests ([TEAMBRAVO-21](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-21/))
  - No squad access entries yet; follow-up Terraform ticket needed
  - Capacity not measured yet ([TEAMBRAVO-29](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-29/))
  - Project domain not decided, needed for the Ingress hostname policy

## Implementation and checks

| Ticket | What it does | Status |
|---|---|---|
| [TEAMBRAVO-45](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-45/) | Namespaces, `squad-developer` role, RoleBindings and Pod Security labels | Merged (gitops PR #2) and pinned for the Argo CD bootstrap (TEAMBRAVO-41), which applies it; not synced by Argo CD. Applied to `linkly-eks` on 14 December 2026: 12 namespaces with Pod Security labels, the role and 6 dev RoleBindings, checked live; applied again from the same pin after the cluster rebuild on 15 December 2026 |
| [TEAMBRAVO-46](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-46/) | Quotas (including zero LoadBalancer/NodePort) and default limits | Not started |
| [TEAMBRAVO-47](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-47/) | Network policies between squads | Not started |
| [TEAMBRAVO-91](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-91/) | Application secrets | Not started |
| [TEAMBRAVO-34](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-34/) | Verify dev/prod separation once the controls exist | Not started |
| New ticket | Squad (non-admin) EKS access entries with Kubernetes groups | To be raised |
| New ticket | Ingress hostname policy per squad domain | To be raised |
| New ticket | Hardened `securityContext` in the shared Helm chart, then enforce `restricted` | To be raised |

## Evidence still needed

None of this is proven until the cluster is running. TEAMBRAVO-34 should record:

- A squad identity using its own dev namespace, and denied in another squad's namespace and in prod
- The same identity denied when reading Secrets or changing a NetworkPolicy
- A privileged pod and a `hostPath` pod rejected in a squad namespace
- A LoadBalancer service rejected in a squad namespace (also in the [platform integration checklist](../testing/platform-integration-checklist.md))
- A workload over its quota rejected
- Cross-squad traffic blocked