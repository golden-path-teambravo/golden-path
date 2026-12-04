# Linkly Golden Path – Architecture & Key Design Decisions

Our target is for a developer to fill in a GitHub Issue Form and have a healthy service with a dashboard within 30 minutes, using an already running foundation. Web services get HTTPS; workers do not need a public endpoint. This target still needs a timed demonstration, including any required approval waits.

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
| Cost | NAT per AZ, one NAT | One zonal NAT gateway + teardown | Outgoing access depends on one AZ |

## Improvements following the architecture review

These notes clarify the intended design. They do not mean the changes have been built or tested. The diagram should be updated to match the agreed decisions below.

### NAT: make the label match the design

- **Current design choice:** one zonal NAT gateway in one public subnet. Private subnets use it for outgoing internet access.
- **Why:** sharing one gateway reduces the running cost compared with a gateway in each availability zone.
- **Trade-off:** if its availability zone fails, private workloads in the other zones also lose this outgoing route. Cross-zone traffic and NAT data processing can add cost.
- **Diagram improvement:** replace the ambiguous `NAT GW (regional)` label with `NAT gateway — single AZ` if Terraform follows this design.
- **Check before closing:** confirm the Terraform gateway type, routes and cost estimate. If the team chooses a Regional NAT Gateway instead, review its pricing and behaviour and update this decision and the diagram together.

### Alerts: show how a notification reaches the team

- **Proposed flow:** Prometheus evaluates alert rules → Alertmanager → the owning squad's agreed channel. Grafana provides dashboards for investigation.
- Add `team` and `service` labels to alerts so Alertmanager can route them to the right destination.
- Agree a fallback destination for alerts with missing or unknown team labels. Store notification credentials outside Git.
- **Trade-off:** routing needs maintaining as teams and services change; a dashboard alone does not prove someone receives an alert.
- **Diagram improvement:** show Alertmanager explicitly between Prometheus and the squad notification channels.
- **Check before closing:** the whole team agrees the channel and backup contact, and a test alert reaches the expected destination. The destination and test evidence are still to be recorded.

### Repositories: keep the diagram consistent with the two-repo approach

- **Current documented approach:** `golden-path` contains service folders under `services/<service-name>`, templates, reusable build workflows and Terraform. The form creates a service folder, not a separate repository for every service.
- `golden-path-gitops` contains the shared Helm chart, ApplicationSets, dev/prod values and image digests.
- CI builds the service image and pushes it to ECR, then proposes the GitOps image-reference update through the agreed PR process. Argo CD reads GitOps and deploys the referenced image.
- **Why:** two repositories separate build/platform code from deployment settings without creating a new repository for every small service.
- **Trade-off:** service folders share repository access and workflows. CODEOWNERS helps route reviews but does not provide folder-level read isolation; workflows must select the right service.
- **Diagram improvement:** replace `Service repos — one per service` with `Service folders in golden-path`; keep the app-build and GitOps flows visible.
- **Check before closing:** confirm this approach with the whole team. A move to separate service repositories is a design change that must update the form, workflows, these notes and the diagram together.

### Deployment timings: record measurements, not guesses

Time a new service request using the same request ID from form submission to a healthy deployment and usable dashboard. Run both a web-service example and a worker example. The foundation must already be running.

| Stage | What to measure | Measured time | Evidence |
| --- | --- | --- | --- |
| Request and setup | Validate the form, create the service folder and propose GitOps settings | Not measured | Workflow run link |
| Review waits | Time waiting for any required setup, AWS-resource or deployment approval | Not measured | PR links and timestamps |
| Build and scan | Test, build once, scan, generate SBOM and push the accepted image to ECR | Not measured | Workflow run and image digest |
| GitOps update | Record and merge the approved image-reference change | Not measured | GitOps PR and commit |
| Deployment | Argo CD sync, image pull, pod startup and readiness | Not measured | Argo CD and Kubernetes evidence |
| Verification | HTTPS and dashboard for a web service; processed test message and dashboard for a worker | Not measured | Test result links |
| Total elapsed | Form submission to successful verification, including review waits | Not measured | Start and finish timestamps |

- Record the commit, image digest, worker sizes and test conditions with each run. If stages overlap, calculate total elapsed time from timestamps rather than adding overlapping durations.
- Show automated work and human waiting time separately, while keeping both in the end-to-end total.
- **Trade-off:** required reviews improve safety but can delay the 30-minute target. Report any missed target honestly and identify the slow stage.
- **Check before closing:** link actual results here. Until then, the 30-minute figure is a target, not a verified result.

**Still to confirm:** node sizes and costs against $200, named prod and infrastructure PR reviewers and backups, domain and certificate challenge, alert destinations, and measured deployment timings. Review the four items above with the whole team and link implementation or test tickets where work remains.
