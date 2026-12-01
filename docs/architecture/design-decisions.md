# Linkly Golden Path – Architecture & Key Design Decisions

A developer fills in a GitHub Issue Form and, within 30 minutes, their service is live on HTTPS with a dashboard, with nothing done by hand.

[![Architecture diagram](golden-path-architecture.png)](golden-path-architecture.png)

## Why we chose this design

- **Git is the only way in:** every change is a reviewed PR with a record of who asked and who approved (Amara).
- **Two repos:** Platform holds how we build (code, templates, workflows, Terraform); GitOps holds what runs (Helm chart, ApplicationSets, values, digests).
- **One cluster, one Helm chart:** every service looks the same (Jas), no Kubernetes YAML for developers (Priya), workers can turn ingress off (Tom).
- **Safe and cheap:** OIDC, Pod Identity, a permissions boundary, one NAT, tags and teardown keep us inside $200 (Dan).

## How it works

- **New service:** the Issue Form triggers a workflow that adds a service folder (Copier template) and GitOps values; the ApplicationSet deploys it.
- **Deployment:** GitHub Actions builds once, scans, adds an SBOM, pushes to ECR and writes the digest to GitOps; Argo CD syncs it.
- **Traffic:** Route 53, NLB, Traefik, pods; cert-manager and ExternalDNS automate HTTPS and DNS.
- **AWS resources:** a reviewed Terraform PR creates them; each service reaches only its own through Pod Identity.

## If setup fails halfway, a retry continues where it stopped

- Each request has one ID (the issue number) and a saved progress record in the Platform repo.
- Each step checks whether its result already exists (folder, ECR repo, GitOps values) and skips it if so.
- A step is marked done only once verified, and GitHub Actions `concurrency` allows one run per request.
- A `/retry` comment resumes from the last finished step.

**Proof:** submit the same request twice and stop a run halfway; afterwards there is exactly one folder, ECR repo and GitOps entry.

## A critical vulnerability stops deployment until it's fixed

- Trivy scans every image in our shared workflow; a **CRITICAL** finding or a scan error fails the job.
- A failing image never reaches ECR or GitOps, so Argo CD keeps running the last good version.
- Squads can't skip it: only the pipeline writes digests, and actions are pinned to commit SHAs.

**Proof:** push an image with a known critical CVE and show it stops before GitOps. **Next step:** Cosign image signing.

## Key design decisions

| Decision | Options considered | Our choice | Trade-off |
| --- | --- | --- | --- |
| Front door | Issue Form, CLI, Backstage | GitHub Issue Form | Basic UI |
| Repos | Monorepo, 2 repos, repo per service | Platform + GitOps | Needs CODEOWNERS |
| Cluster | Shared, or dev and prod | One EKS, namespaces | Needs RBAC, quotas |
| Compute | Managed, Fargate, self-managed | Managed EC2 nodes | Cost while running |
| Deployment | CI kubectl, Argo CD, Flux | Argo CD + digests | Limit Argo access |
| Packaging | Raw YAML, chart per service | One shared chart | Bug hits all |
| AWS access | Keys, IRSA, Pod Identity | Pod Identity + PR | Review adds time |
| Pipelines | Per service, reusable | Reusable + OIDC | Bad release hits all |
| Ingress | LB per service, ALB | NLB + Traefik | Shared failure point |
| Cost | NAT per AZ, one NAT | One NAT + teardown | NAT in one AZ |

**Still to confirm:** node size against $200, who approves prod and infra PRs, domain and certificate challenge, and where alerts go.
