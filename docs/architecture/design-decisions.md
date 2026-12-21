# Linkly Golden Path – Architecture & Key Design Decisions

Our target is for a developer to fill in a GitHub Issue Form and have a healthy service with a dashboard within 30 minutes, using an already running foundation. Web services get HTTPS; workers do not need a public endpoint. This target still needs a timed demonstration, including any required approval waits.

[![Architecture diagram](golden-path-architecture.png)](golden-path-architecture.png)

## Why we chose this design

- **Git is the only way in:** every change is a reviewed PR with a record of who asked and who approved (Amara).
- **Two platform repos, plus service repos:** `golden-path` holds templates, reusable workflows and Terraform; `golden-path-gitops` holds the shared Helm chart, ApplicationSets, values and image digests. Each application has its own repository for code, tests, Dockerfile and a workflow that calls the shared CI workflow.
- **One cluster, one Helm chart:** every service looks the same (Jas), no Kubernetes YAML for developers (Priya), workers can turn ingress off (Tom).
- **Access and budget controls:** OIDC, Pod Identity and a permissions boundary limit access. Tags, cost tracking and teardown help us manage the $200 budget (Dan); pricing is recorded below, and actual spending will be checked during testing.

## How it works

- **New service:** the Issue Form triggers a workflow that creates a repository for that service from a Copier template and proposes its GitOps values. After the image is built and the required changes are approved, the ApplicationSet deploys it.
- **Deployment:** GitHub Actions builds once, scans, adds an SBOM, pushes to ECR and writes the digest to GitOps; Argo CD syncs it.
- **Traffic:** Route 53, NLB, Traefik, pods; cert-manager and ExternalDNS automate HTTPS and DNS.
- **AWS resources:** a reviewed Terraform PR creates them; each service reaches only its own through Pod Identity.

## If setup fails halfway, a retry continues where it stopped

- Each request has one ID (the issue number) and a saved progress record in the Platform repo.
- Each step checks whether its result already exists (service repository, ECR repo, GitOps values) and skips it if so.
- A step is marked done only once verified, and GitHub Actions `concurrency` allows one run per request.
- A `/retry` comment resumes from the last finished step.

**Proof:** submit the same request twice and stop a run halfway; afterwards there is exactly one service repository, ECR repo and GitOps entry.

## A critical vulnerability stops deployment until it's fixed

- Trivy scans every image in our shared workflow; a **CRITICAL** finding or a scan error fails the job.
- A failing image never reaches ECR or GitOps, so Argo CD keeps running the last good version.
- Squads can't skip it: only the pipeline writes digests, and actions are pinned to commit SHAs.

**Proof:** push an image with a known critical CVE and show it stops before GitOps. **Next step:** Cosign image signing.

## Key design decisions

| Decision | Options considered | Our choice | Trade-off |
| --- | --- | --- | --- |
| Front door | Issue Form, CLI, Backstage | GitHub Issue Form | Basic UI |
| Repos | Service folders in Platform, or separate service repos | Platform + GitOps + one repo per service | Independent ownership and releases; more repos to maintain |
| Cluster | Shared, or dev and prod | One EKS, namespaces | Needs RBAC, quotas |
| Compute | Managed, Fargate, self-managed | Managed EC2 nodes | Cost while running |
| Deployment | CI kubectl, Argo CD, Flux | Argo CD + digests | Limit Argo access |
| Packaging | Raw YAML, chart per service | One shared chart | Bug hits all |
| AWS access | Keys, IRSA, Pod Identity | Pod Identity + PR | Review adds time |
| Pipelines | Per service, reusable | Reusable + OIDC | Bad release hits all |
| Ingress | LB per service, ALB | NLB + Traefik | Shared failure point |
| Region | London, Stockholm | London (`eu-west-2`) | Code, diagram and cost estimates must use the same region |
| Outgoing internet | Zonal NAT, regional NAT | Regional NAT gateway + teardown | NAT hours are charged for each configured AZ, plus usage |

## Budget and shared AWS testing timetable

**Planned on 4 December; accepted by the team at stand-up, confirmed by Eid on 5 December 2026.** The timetable uses the availability shared on 3 December and Marwa’s weekend update. All times are UK time (GMT during this project). Everyone accepted the testing windows; name an operator and backup for each session before starting.

### Cost allowance

Assume one shared EKS cluster in London, three Linux `t3.medium` workers, a regional NAT gateway covering three availability zones, one public NLB and small worker disks. Dev and prod use separate namespaces in this cluster. **Agreed starting size:** use three `t3.medium` workers, one per availability zone. Test with the platform tools and sample services running together, and increase the instance size if CPU, memory or pod scheduling shows more capacity is needed. Update the cost estimate before increasing capacity; this starting choice is not evidence that the workload fits.

| Component | Planning allowance per running hour | Status |
| --- | ---: | --- |
| EKS control plane, standard Kubernetes support | $0.10 | Published cluster fee; avoid extended-support pricing |
| Three EC2 workers | $0.18 | Rounded allowance; confirm the London instance rate and sizing |
| Regional NAT across three configured AZs | $0.15 | London planning rate of $0.05 per AZ-hour; confirm in saved estimate |
| One NLB, before traffic charges | $0.04 | Rounded allowance; confirm London pricing |
| Public IPv4 addresses | $0.03 | Assumes six addresses at $0.005 each/hour; verify actual count |
| Small worker disks | $0.01 | Rounded allowance; confirm disk sizes and retained monitoring storage |
| **Base total** | **$0.51/hour** | **Estimate, not a spending cap or an account bill** |

**Pricing status:** Eid confirmed the pricing review is complete and recorded in these design notes. The figures remain estimates rather than guaranteed charges; rows labelled as rounded allowances should still be treated as allowances. During implementation, check the deployed resource counts against this plan and compare actual billing after the first test session. Recalculate if the configuration changes.

Extra costs include NAT data processing, load-balancer traffic, cross-zone/internet transfer, logs, retained volumes and snapshots, ECR/S3 storage and requests, DNS/domain registration, secrets, CPU-credit surcharges and applicable taxes. Resources retained between sessions still cost money. Do not subtract credits or assume free-tier coverage until eligibility and remaining balance are confirmed in the account.

| Scenario over four weeks | Shared AWS hours | Estimated base cost |
| --- | ---: | ---: |
| Leave the platform running continuously | 672 | $342.72 |
| Use every agreed window below | 90 | $45.90 |
| Proposed windows plus 30 hours for overruns/retests | 120 | $61.20 |
| Initial maximum planned runtime, including all setup and cleanup | 160 | $81.60 |

These are four-week comparisons, not a claim that the remaining project has four full weeks left. Count actual hours from the billing start date. Several people using one cluster at once do not multiply its running hours; additional clusters or resources do add cost.

- **Confirmed total project budget:** $200, including GitHub. Proposed allocation of the remaining AWS budget: $85 for planned runtime, $36.60 for other usage and retained resources, and $40 held as a reserve. These allocations total $161.60. Review remaining money and hours weekly rather than treating the runtime allowance as permission to spend it all.
- **Confirmed payment:** GitHub cost $38.40 and is included in the $200 project budget. This leaves **$161.60 before AWS charges and any further project expenses**. Record GitHub as a separate expense line without adding it to the AWS bill; subtract actual AWS charges from the remaining amount as they appear. Include any future GitHub renewal within the same total budget.
- **Budget notifications:** propose AWS actual-spend alerts at $50, $100 and $140, plus a forecast alert against the $161.60 remaining AWS allowance. Reduce the allowance if further project expenses occur. Send them to Eid and an agreed backup. Review cumulative project spend even if the project crosses a monthly billing boundary.
- **Daily check:** the session operator records runtime, retained resources, actual charges and remaining budget in the shared cost tracker. Budget notifications can be delayed and do not stop ordinary AWS spending.
- **S3 access:** use an S3 gateway endpoint where suitable to avoid sending S3 traffic through NAT. Gateway endpoints have no additional endpoint charge; interface endpoints have different pricing and need a separate cost check.

Sources: [EKS pricing](https://aws.amazon.com/eks/pricing/), [EC2 pricing](https://aws.amazon.com/ec2/pricing/on-demand/), [VPC and NAT pricing](https://aws.amazon.com/vpc/pricing/), [NLB pricing](https://aws.amazon.com/elasticloadbalancing/pricing/), [EBS pricing](https://aws.amazon.com/ebs/pricing/), [gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/gateway-endpoints.html) and [AWS Budgets guidance](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html).

### Team availability

| Person | Weekdays | Saturday | Sunday | Where their availability helps |
| --- | --- | --- | --- | --- |
| Eid | After 18:00 | Anytime | Anytime | Evening decisions, reviews and coordination; not the default infrastructure operator |
| Marwa | 17:00–20:00 | 10:00–15:00 on 5 December | 10:00–15:00 on 6 December | Weekday setup and this weekend’s daytime foundation work; later weekends to confirm |
| Imad | 09:00–15:00 and 17:00–21:00 | Anytime | Anytime | Daytime preparation, evening testing and cleanup |
| Feras | After 17:00 until 02:00 the next day | Anytime | Anytime | Evening testing and cleanup; earlier availability next week is not yet scheduled |
| Rowaida | From 10:00 | From 12:00 | 19:00–20:00 | Daytime preparation, Saturday testing and the Sunday joint test |

**Wider availability:** Imad has explicit daytime and evening windows; Feras has the latest stated weekday finish; Rowaida is available from 10:00 on weekdays and from 12:00 on Saturdays. Eid and Marwa have narrower weekday windows. Use this to arrange handovers, not to assume people with wider availability should take more work. Confirm each person's actual weekly capacity at stand-up.

### Agreed weekly testing windows

| Day | Spin-up and readiness checks | Joint testing | Cleanup and verification | Total AWS window |
| --- | --- | --- | --- | ---: |
| Monday–Friday, only when tests are ready | 17:00–18:00 | 18:00–19:30 | 19:30–20:00 | 3 hours/day; 15 hours/week |
| Saturday | 12:00–13:00 | 13:00–16:00 | 16:00–17:00 | 5 hours |
| Sunday | 18:00–19:00 | 19:00–20:00 | 20:00–20:30 | 2.5 hours |
| **Maximum if every window is used** | | | | **22.5 hours/week** |

- **Weekday team overlap:** 18:00–20:00. End new tests at 19:30 so Marwa can join cleanup before 20:00.
- **Saturday overlap:** 12:00–15:00 on 5 December fits everyone’s stated availability. Later weekends remain to be confirmed.
- **Sunday overlap:** 19:00–20:00 fits Rowaida’s stated window, but Marwa is unavailable then on 6 December. There is no all-team overlap that Sunday. Share daytime preparation notes with Marwa and post evening test results for her afterwards; other available implementers handle setup and cleanup.
- **Suggested weekday setup pool:** Marwa, Imad, Feras or Rowaida, after confirming they can attend. Choose one operator and one backup for each used session; do not assign them automatically from availability.
- **Cleanup cover:** select an operator and backup who can stay until the end of that day's window. Sunday cleanup must not depend on Rowaida being available after 20:00.
- **No automatic deployments:** these are bookable windows, not a configured scheduler. Skip unused windows. Do local work, PR reviews, Terraform validation and Helm rendering without a running cluster where possible.
- **Readiness and overruns:** provision times are allowances, not measured guarantees. If setup takes longer, shorten testing or record an agreed extension against the 30-hour retest buffer. Do not leave infrastructure running unattended because a test ran late.

### This weekend: 5–6 December 2026

Marwa is available **10:00–15:00 on both days this weekend**. This does not change her availability for later weekends.

| Day | Agreed plan | Attendance and handover |
| --- | --- | --- |
| Saturday 5 December | Spin up 11:00–12:00; joint testing 12:00–14:00; cleanup 14:00–15:00 | All five can join testing from 12:00 based on stated availability. Confirm the setup operator and cleanup backup before starting. |
| Sunday 6 December | Keep setup 18:00–19:00, testing 19:00–20:00 and cleanup 20:00–20:30 | Marwa cannot join this evening session. Use her 10:00–15:00 window for local preparation or reviews and hand over before the evening session; do not start an extra AWS stack by default. |

Saturday’s shorter window reduces this weekend’s planned runtime from 7.5 to **6.5 hours**, about **$3.32 in base costs** at the $0.51/hour allowance, before extras and retained resources. The recurring four-week comparison above remains a planning baseline; track actual sessions separately. No availability window automatically schedules or starts infrastructure.

### Session checklist and cleanup ownership

1. Before spin-up, post the test goal, operator, backup and planned end time in the team thread. Check remaining budget, existing resources and that the required code and reviews are ready.
2. Start the runtime record when the first billable resource is created. Confirm the cluster and required add-ons are healthy before timing the self-service deployment target; still count setup time in AWS costs.
3. Run the agreed tests and capture evidence. Use small test data and short monitoring retention. No extra environment or load balancer without updating the cost estimate.
4. Stop new tests at the cleanup time. Remove Kubernetes resources that create load balancers while the controllers still work, then follow the reviewed Terraform teardown procedure for the temporary stack. Keep the Terraform backend and explicitly agreed persistent resources separate from teardown.
5. Verify the EKS cluster, workers, NAT and NLB are deleted, and check for leftover public IPs, EBS volumes and snapshots. Retain only named resources with an owner and a cost allowance. Allow for controller cleanup and billed partial hours; cleanup is complete when resources are gone, not when the command starts.
6. Post the finish time, resources retained, any cleanup failure and test results. If cleanup fails, the operator stays responsible and hands over explicitly to the backup; do not silently leave it overnight. Check billing again the following day because charges can appear later.

This timetable does not provision or delete anything. Teardown automation and any future scheduling need their own reviewed implementation and a successful restore test. See [AWS EKS cleanup guidance](https://docs.aws.amazon.com/eks/latest/userguide/delete-cluster.html).

## PR review cover

- **Agreed backup reviewer for all areas:** Imad, based on the team’s availability discussion. He provides backup cover for infrastructure, CI/security, self-service, GitOps and production changes.
- **Agreed primary reviewer for all areas:** Eid Abokor (team lead), including infrastructure and production PRs. Reviewers must understand the change before approving it.
- **Reviewer for Eid’s PRs:** Imad. Nobody approves their own PR; if the author and reviewer both contributed to a change, arrange another independent reviewer.
- **Reviewer for Imad’s PRs:** Eid Abokor (team lead). Imad cannot approve his own PR. If Eid is also a co-author or unavailable, arrange another independent reviewer with the relevant knowledge before merging.
- This records the decision only. CODEOWNERS and review-request automation must be updated separately to enforce the agreed review routing.

## Improvements following the architecture review

These notes clarify the intended design. They do not mean the changes have been built or tested. The diagram should be updated to match the agreed decisions below.

### Region and NAT: London with a regional NAT gateway

- **Agreed region:** London (`eu-west-2`), using `eu-west-2a`, `eu-west-2b` and `eu-west-2c` in the diagram.
- **Agreed NAT choice:** a Regional NAT Gateway provides outgoing internet access for private workloads across the availability zones. In automatic mode, AWS manages its availability-zone expansion as workloads require it.
- **Why:** the team manages one regional gateway rather than separate zonal gateways, and outgoing access can operate across multiple zones.
- **Trade-off:** one regional gateway does not mean one flat gateway charge. AWS charges gateway hours for each configured availability zone, plus data processing and other applicable charges. Check the full running cost against $200 before deployment.
- **Diagram:** keep the London labels and `Regional NAT gateway`. Its zone coverage must match the deployed configuration; automatic expansion can take up to 60 minutes.
- **Check before closing:** confirm Terraform creates the regional gateway and the correct routes. Align deployment settings and cost estimates with London. The Terraform remote-state backend is configured for London (eu-west-2). Any future backend-region change requires a reviewed state migration.
- **References:** [AWS Regional NAT Gateway documentation](https://docs.aws.amazon.com/vpc/latest/userguide/nat-gateways-regional.html) and [AWS VPC pricing](https://aws.amazon.com/vpc/pricing/).

### Alerts: show how a notification reaches the team

- **Agreed destination:** Slack. Prometheus evaluates alert rules → Alertmanager → the owning squad’s Slack channel. Grafana provides dashboards for investigation.
- Add `team` and `service` labels to alerts so Alertmanager can route them to the right destination.
- During implementation, record the exact Slack channel and configure a fallback route for missing or unknown team labels. Store Slack webhook or app credentials outside Git.
- **Trade-off:** routing needs maintaining as teams and services change; a dashboard alone does not prove someone receives an alert.
- **Diagram improvement:** show Alertmanager explicitly between Prometheus and the squad notification channels.
- **Implementation evidence still needed:** configure Slack routing, send a test alert and recovery notification, and record delivery evidence. Slack is agreed; the exact channel identifier and test evidence belong in the implementation ticket.

### Domain and HTTPS

- **Agreed DNS service:** Amazon Route 53 manages the project’s DNS records and hosted zone.
- **Agreed certificate tool:** cert-manager automates certificate requests and renewal. Keep Traefik and the existing Let’s Encrypt design for HTTPS.
- These tool choices are agreed. Record the actual domain/hosted zone and certificate challenge configuration in the implementation ticket; Route 53 is a service, not the domain name itself. Test DNS resolution, certificate issuance and HTTPS before marking implementation complete.

### Repositories: separate platform, deployment settings and application code

- **Agreed approach (option 2):** keep `golden-path` and `golden-path-gitops` as the two platform repositories. Add an application repository only when a service is requested; do not create one shared repository called `services`.
- **`golden-path`:** Terraform, service templates, the self-service form and reusable CI workflows. Application code belongs in the generated service repositories.
- **`golden-path-gitops`:** the shared Helm chart, ApplicationSets, dev/prod values and image digests.
- **Each service repository:** for example, `link-api` or `click-worker`. It contains that service's code, tests, Dockerfile and a small CI workflow that calls a versioned shared workflow from `golden-path`. The owning squad maintains it.
- **Request flow:** the form creates the named service repository from a template and proposes its deployment settings in GitOps. Optional AWS resources still go through a reviewed Terraform PR.
- **Deployment flow:** a service code change triggers its CI workflow → shared tests, build and scan → ECR image → reviewed GitOps image-reference update → Argo CD deploys it. Production promotion uses the same image digest.
- **Why:** squads can manage access, customise their services, and test and release independently. This supports different languages and workers without a public endpoint, as described in the interviews.
- **Trade-off:** more repositories need permissions, branch protection and workflow updates. Reusable workflows reduce duplication, but separate repositories do not isolate failures in the shared EKS cluster or shared chart.
- **Diagram:** keep `Service repos — one per service` and the form's repository-creation step; these already show this approach.
- **Implementation check:** use the request ID to avoid creating duplicate repositories on retry. Configure repository-creation permissions, ownership and review rules as part of the self-service work. These notes record the decision; they do not create the repositories or prove the workflow is implemented.

### Argo CD: ApplicationSets are applied by the platform bootstrap

- **Agreed approach (Eid approved this approach on 12 December 2026):** keep the ApplicationSets in `golden-path-gitops` (`argocd/applicationsets/`), but apply them through the trusted platform bootstrap from a reviewed, pinned commit. There is no Argo CD Application that syncs the `argocd/` folder.
- **Still proposals for team review:** the implementation details below, the `services/<squad>/<service>/values-dev.yaml` layout and leaving pruning off. The ApplicationSet was approved and merged in GitOps PR #3; turning on pruning and Application deletion in dev was suggested in that review and agreed as a follow-up.
- **Where things live:** AppProjects, Argo CD values and the pinned commit (`kubernetes/argocd/gitops-revision`) in `golden-path`; ApplicationSets, squad namespaces and RBAC (`platform/namespaces/`), the shared chart and service values in `golden-path-gitops`.
- **Two kinds of change:** application changes (values, image digests, the shared chart, new services) deploy automatically from GitOps `main`. ApplicationSet and namespace changes need a reviewed GitOps PR, then a reviewed `golden-path` PR that pins its merge commit, then an admin bootstrap run.
- **Checks before anything is applied:**
  - The pinned commit must be a merged, independently approved PR on `main`.
  - Only the two admin folders are downloaded, at that commit. Their paths and Git blob hashes must equal a list reviewed in `golden-path`.
  - Every admin file must be byte-for-byte the content of an independently approved PR merged into `main`. GitOps branch protection is not relied on.
  - A policy check accepts only the agreed namespaces, RBAC and ApplicationSet shape.
- **Safety defaults:**
  - The `default` project is locked.
  - The `dev` project is limited to the six `<squad>-dev` namespaces and the chart's four namespaced kinds.
  - The `prod` project (TEAMBRAVO-82) has the same limits for the six `<squad>-prod` namespaces. Each project has its own repository Secret for the same read-only deploy key; no unscoped Secret or credential template may cover the GitOps repository. The `prod-services` ApplicationSet (TEAMBRAVO-81) creates one `prod` Application per `services/<squad>/<service>/values-prod.yaml`; prod is synced manually until automatic prod sync is approved.
  - SCM and pull request generators are off.
  - ApplicationSets create and update Applications but never delete them, and workloads are kept if an Application is deleted.
  - Dev: automatic sync and self-heal are on. Prod: manual sync. Pruning stays off until the team reviews it.
  - Both ApplicationSets read only the six squad folders, Argo CD's stricter Git file matching is on (so `*` is one folder), and `FailOnSharedResource=true` stops a sync that would take over another Application's resource.
- **Why:** with a root Application, anyone who could merge to GitOps could create ApplicationSets (which can read Secrets in `argocd`) and change namespace Pod Security labels, a path to cluster admin.
- **Trade-off:** an ApplicationSet change needs two reviews and a manual admin run.
- **Current status:** GitOps PRs #1, #2 and #3 are merged. On 14 December 2026 the bootstrap installed Argo CD on `linkly-eks` from the merge commit of PR #3. Installation, service discovery, self-healing and the negative security tests passed. On 15 December, after the cluster was rebuilt, the same bootstrap reinstalled it. Automatic sync after a reviewed Git change also passed: GitOps PR #4 was merged, and Argo CD reached 2 healthy replicas 3 min 41 s later, with no manual sync (see the [Argo CD README](../../kubernetes/argocd/README.md#live-validation)). Those runs used the pin `2451460` (PR #3). The pin is now `058e405`, the merge commit of GitOps PR #7, which adds `prod-services` (TEAMBRAVO-81); its live tests are pending.
- **Details:** [`kubernetes/argocd/README.md`](../../kubernetes/argocd/README.md).

### Deployment timings: record measurements, not guesses

Time a new service request using the same request ID from form submission to a healthy deployment and usable dashboard. Run both a web-service example and a worker example. The foundation must already be running.

| Stage | What to measure | Measured time | Evidence |
| --- | --- | --- | --- |
| Request and setup | Validate the form, create the service repository and propose GitOps settings | Not measured | Workflow run link |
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

**Stand-up decisions recorded:** London, regional NAT, separate application repos, `t3.medium` starting workers, Eid as primary reviewer, Imad as backup, Slack alerts, Route 53 DNS, cert-manager and the accepted testing timetable.

**Implementation and evidence still needed:** capacity test results, actual spending, review-routing configuration, the exact domain/hosted zone and certificate challenge, Slack channel configuration and alert delivery, cleanup/rebuild tests and measured deployment timings. Track these in the implementation/test tickets; agreement on the design does not mean these tests have passed.
