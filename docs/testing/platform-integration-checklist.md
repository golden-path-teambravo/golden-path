# Platform integration checklist (TEAMBRAVO-81 to 86)

The live acceptance steps for the Argo CD prod changes, ingress, DNS and certificates, in the order they must run. Offline tests are listed in each ticket's documentation; **passing them does not tick anything here.** Record the date, the commit, the command and the observed result for each step. Do not record secrets, kubeconfig contents, tokens or account-sensitive network details.

Each phase needs its own approval to run. Phases D and E also need the project domain, which does not exist yet.

## A. Before starting

- [ ] The PRs being tested are merged; record the `golden-path` and `golden-path-gitops` commits.
- [ ] Foundation applied from `main` (IAM roles, boundary). `tests/iam/test_platform_controller_roles.sh` passes against the live roles.
- [ ] Platform applied from `main`. `aws eks list-pod-identity-associations` shows the controller association (and, after TEAMBRAVO-85, the ExternalDNS one).
- [ ] **Credentials:** a session started with `aws login --profile linkly` keeps working in a Terraform run longer than 15 minutes through the teardown's `credential_process` profile (the CLI refreshes it). Record the run's length and that no `ExpiredToken` error occurred.

## B. Argo CD (TEAMBRAVO-81, 82)

- [ ] `scripts/bootstrap-argocd.sh` from the approved pin exits 0; the `default` AppProject is still locked.
- [ ] The prod ApplicationSet discovers prod services from `golden-path-gitops`; prod Applications are created **without** automated sync.
- [ ] A prod Application only syncs when a person syncs it; dev Applications still sync automatically and self-heal.
- [ ] Negative tests: a `dev` Application cannot target a prod namespace, and a `prod` Application cannot target a dev namespace.

## C. Ingress and the shared NLB (TEAMBRAVO-83)

- [ ] `scripts/bootstrap-platform.sh` exits 0 and prints the NLB address. Both charts reported `SHA-256 matches`.
- [ ] `helm list -A`: `aws-load-balancer-controller` 3.7.1 and `traefik` 43.3.1, both `deployed`.
- [ ] Controller logs show no `AccessDenied`. If `AuthorizeSecurityGroupIngress` is denied on the node security group, stop and review; do not widen the policy.
- [ ] **Exactly one** load balancer exists in the platform VPC: an internet-facing NLB with listeners 80 and 443 only, tagged `elbv2.k8s.aws/cluster=linkly-eks` and with the four mandatory tags.
- [ ] Both target groups use IP targets; every Traefik pod is `healthy` (health check HTTP `/ping` on port 8080).
- [ ] Port 8080 and 9100 are not reachable through the NLB.
- [ ] `curl -H 'Host: hello-web.links.dev.project-hub.click' http://<NLB>/` returns HTTP 200 from hello-web (GitOps hello-web Ingress change merged and synced by Argo CD).
- [ ] An unknown Host header returns 404 from Traefik.
- [ ] The Traefik dashboard is not reachable (`/dashboard/` returns 404).
- [ ] **TEAMBRAVO-46 applied:** a `LoadBalancer` Service and a `NodePort` Service are rejected in a squad namespace (server-side dry run). *Until this passes, squads must not get cluster access.*
- [ ] With Traefik running, deleting one Traefik pod keeps the curl test working (PDB and two replicas).

## D. DNS (TEAMBRAVO-84, 85). Needs the domain.

- [ ] Before merging ExternalDNS activation: foundation apply creates `linkly-external-dns-role` and updates deployment `iam:PassRole`; the updated PR has a successful Platform Plan check.

- [ ] The domain is chosen and approved; Terraform foundation creates the public hosted zone; `prevent_destroy` is set.
- [ ] Delegation: `dig NS <domain>` from a public resolver returns the four Route 53 name servers in the Terraform output.
- [ ] **Hostname-ownership policy enforced:** the policy and its binding are active, deny mode is set, and they cover every squad namespace. An Ingress in `links-dev` for a host outside `*.links.dev.<domain>` is rejected.
- [ ] Only then: platform applied with `enable_external_dns = true`, `PROJECT_DOMAIN` and `ZONE_ID` set in `external-dns/config.env` in a reviewed PR (the policy and binding names are already set), and `scripts/enable-external-dns.sh` exits 0. Record its dry-run gate output (10 bypass attempts denied and 2 own-host Ingresses admitted in every squad namespace). It creates alias A and AAAA records and TXT ownership records for `hello-web.links.dev.<domain>`.
- [ ] Policy simulator on `linkly-external-dns-role`: `ChangeResourceRecordSets` allowed on the project zone ARN, denied on any other zone ARN; no `route53:CreateHostedZone`, `DeleteHostedZone` or `ListTagsForResources`. Try a CNAME and a name outside the domain in a real change: both are denied (AccessDenied). Then try one batch that mixes an allowed A record with a record outside the domain: the whole batch is denied and neither record is created.
- [ ] Removing the Ingress removes the record (policy `sync`), and a record without the owner TXT is left untouched.
- [ ] No `.test` host remains in any values file, and any record added by hand for testing was deleted before ExternalDNS was enabled.

## E. Certificates (TEAMBRAVO-86). Needs the domain and the ACME email.

- [ ] cert-manager controller, webhook and cainjector Running; CRDs installed at the pinned version.
- [ ] Issuers are activated only after the domain and ACME email are set. Staging issuer first. The script reports the HTTP-01 solver Ingress, Service and Pod admitted in every squad namespace.
- [ ] A staging certificate for `hello-web.links.dev.<domain>` is issued over HTTP-01 through Traefik. The solver Service is `ClusterIP`.
- [ ] `activate-cluster-issuers.sh production` without `--staging-certificate`, or naming a Certificate that is not yet Ready, is refused.
- [ ] Only after staging works: `activate-cluster-issuers.sh production --staging-certificate links-dev/hello-web-tls` reports the staging revision and applies the production issuer; one production certificate is issued; `curl https://hello-web.links.dev.<domain>/` succeeds with a trusted certificate.
- [ ] Renewal: `cmctl renew` (or the documented equivalent) on the staging certificate succeeds.

## F. Teardown and rebuild

- [ ] `scripts/teardown.sh` asks for `DESTROY-LINKLY` (and `DELETE-STORAGE` if storage exists) and `CONFIRM-DESTROY` before pausing or deleting anything. Answering anything else at the last prompt leaves Argo CD running and nothing deleted.
- [ ] After all confirmations, the script prints the recorded Argo CD controller replica counts and scales the controllers to 0 before any deletion.
- [ ] Ingresses and `LoadBalancer` Services are deleted while the controller is running. The script reports no load balancers, target groups or controller security groups left in the VPC before applying, and the fresh plan matches the approved one.
- [ ] Nothing was recreated during teardown: no new load balancer appeared between the Service deletion and the destroy.
- [ ] After destroy: `scripts/check-resources.sh` shows no NLB, target groups or `elbv2.k8s.aws/cluster` security groups. The hosted zone (once it exists), foundation IAM and the state bucket are still there, and foundation state is unchanged.
- [ ] Rebuild: platform apply, `bootstrap-platform.sh`, `bootstrap-argocd.sh`; section C passes again.
