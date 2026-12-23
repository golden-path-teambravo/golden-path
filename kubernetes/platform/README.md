# Platform ingress: Traefik and one shared NLB

TEAMBRAVO-83. All public HTTP(S) traffic to Linkly services enters through **one** internet-facing Network Load Balancer in front of Traefik. Squads publish a service with an Ingress (class `traefik`) from the shared Helm chart, through a GitOps PR. Squads never create load balancers.

```
Internet ── TCP 80/443 ──> NLB (internet-facing, IP targets)
                              │  health check: HTTP /ping on pod port 8080
                              ▼
                     Traefik pods (traefik namespace, 2 replicas)
                     web :8000   websecure :8443
                              │  Ingress rules, class traefik
                              ▼
                     Service in <squad>-dev / <squad>-prod
```

The AWS Load Balancer Controller creates and deletes the NLB for the `traefik/traefik` Service. It is not used for Ingresses: Traefik handles those.

## What is installed

`scripts/bootstrap-platform.sh` installs these from charts pinned in [`charts.lock`](charts.lock). Each chart's SHA-256 matches the official Helm repository index.

| Release | Namespace | Chart | App version | Values |
|---|---|---|---|---|
| `aws-load-balancer-controller` | `aws-load-balancer-controller` | `aws-load-balancer-controller` 3.7.1 (`https://aws.github.io/eks-charts`) | v3.7.1 | [values](aws-load-balancer-controller/values.yaml) |
| `traefik` | `traefik` | `traefik` 43.3.1 (`https://traefik.github.io/charts`) | v3.8.2 | [values](traefik/values.yaml) |

[`namespaces.yaml`](namespaces.yaml) creates both namespaces with Pod Security `restricted` (enforce, audit and warn). Argo CD does not manage these releases and gets no extra permissions.

AWS side (Terraform):

| Resource | Where | What it is |
|---|---|---|
| `linkly-aws-load-balancer-controller-role` | `terraform/modules/iam/load_balancer_controller.tf` (foundation) | Pod Identity role. Trusted only for `aws-load-balancer-controller/aws-load-balancer-controller` on `linkly-eks`. The policy is a reduced version of the upstream v3.7.1 policy: NLBs only (no ALB, WAF or Shield), and every create, change and delete is limited to resources tagged `elbv2.k8s.aws/cluster = linkly-eks` |
| PassRole allow lists | `policies.tf`, `permission_boundary.tf` | The apply role may pass this role only to `pods.eks.amazonaws.com`, as with the worker role. The boundary is 5,829 of 6,144 characters |
| Pod Identity association | `terraform/platform/main.tf` | Links the role to the controller's service account |

## Deployment order

1. **Foundation apply from `main`** (creates the IAM role). The platform plan reads the role, so it fails until this is done. This is why the IAM change and the platform association can be merged as two steps, as with the worker role (#27, then #25).
2. **Platform apply** (EKS and the Pod Identity association).
3. **Platform bootstrap:**

   ```bash
   export AWS_PROFILE=linkly
   aws login --profile linkly
   AWS_ACCOUNT_ID=264724983119 CLUSTER_NAME=linkly-eks AWS_REGION=eu-west-2 \
     ./scripts/bootstrap-platform.sh
   ```

   The script needs Bash 4 or newer and stops with an error, before contacting AWS or the cluster, on an older shell. macOS ships Bash 3.2, so on a Mac install Homebrew Bash and run the script with it, keeping the same variables:

   ```bash
   brew install bash
   export AWS_PROFILE=linkly
   aws login --profile linkly
   AWS_ACCOUNT_ID=264724983119 CLUSTER_NAME=linkly-eks AWS_REGION=eu-west-2 \
     "$(brew --prefix bash)/bin/bash" scripts/bootstrap-platform.sh
   ```

   The script refuses to run if `kubernetes/platform/` or the script has uncommitted changes. It downloads both charts and checks their SHA-256 before contacting AWS. It then checks the account, that the cluster is `ACTIVE` and that the controller's Pod Identity association exists, and installs into a private kubeconfig. It applies in order: namespaces, the admission policies, the controller, then Traefik. Finally it waits for the NLB address. It deletes nothing and can be run again.
4. **Argo CD bootstrap** (`scripts/bootstrap-argocd.sh`), so services with an Ingress are synced after Traefik exists.

## Testing before DNS records exist

The project domain `project-hub.click` is delegated to the platform's Route 53 zone (TEAMBRAVO-84). Hostnames follow `service.squad.dev.domain` (dev) and `service.squad.domain` (prod). The linked GitOps change enables the hello-web dev Ingress with `hello-web.links.dev.project-hub.click`.

No record is created for it yet, so the first test sends the Host header straight to the NLB:

```bash
NLB=$(kubectl -n traefik get service traefik -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')
curl -sS -H 'Host: hello-web.links.dev.project-hub.click' "http://${NLB}/"
```

Records:

1. ExternalDNS (TEAMBRAVO-85) creates them, once the hostname-ownership policy is enforced.
2. Until then, a platform administrator may add one alias record by hand for an agreed test, with approval. It must be deleted before ExternalDNS is enabled: ExternalDNS does not take over a record without its ownership TXT record.
3. cert-manager (TEAMBRAVO-86) adds TLS.

Until TEAMBRAVO-86, port 443 reaches Traefik's `websecure` entry point, which serves Traefik's built-in self-signed certificate. There is no HTTP-to-HTTPS redirect, so that HTTP-01 challenges on port 80 keep working.

## Security controls

- **One public entry point.** Only the `traefik/traefik` Service carries the internet-facing scheme annotation. The controller watches only the `traefik` namespace (`--watch-namespace=traefik`). Its Service mutator webhook is off, so it never claims other `LoadBalancer` Services. Services without annotations default to `internal`.
- **No dashboard or API.** `--api.dashboard=false`, no dashboard IngressRoute, the CRD and Gateway providers are off, metrics (9100) and the `traefik` entry point (8080, `/ping`) are not on the NLB.
- **No ExternalName Services**, so an Ingress cannot route traffic to arbitrary outside hosts.
- **The IngressClass `traefik` is not the default.** The controller creates no IngressClass and ignores the old `kubernetes.io/ingress.class` annotation.
- **Ingress changes never depend on the controller.** Its Ingress validation webhook (`failurePolicy: Fail` on every Ingress) is disabled.
- **Admission policies** (`admission/`, built-in ValidatingAdmissionPolicies, applied by the bootstrap before the controllers, `failurePolicy: Fail`, `Deny`). They cover every namespace except the platform namespaces listed in the bindings, matched by name:
  - `ingress-hostnames`: an Ingress may only use hosts its namespace owns, `<service>.<team>.dev.project-hub.click` in dev and `<service>.<team>.project-hub.click` in prod. The team and environment come from the namespace labels, and a namespace with missing or invalid labels gets no Ingress. Also denied: hostless rules, `defaultBackend`, wildcards, any class other than `spec.ingressClassName: traefik`, the legacy class annotation and `external-dns.alpha.kubernetes.io/*` annotations.
  - `service-exposure`: Services must be `ClusterIP`. `LoadBalancer`, `NodePort`, `ExternalName`, `externalIPs`, load balancer fields and `service.beta.kubernetes.io/`/`service.kubernetes.io/` annotations are denied.
  - Squads and the dev/prod Argo CD projects cannot change namespaces or these policies, and cannot deploy to the exempt namespaces. The tests check this.
- **Restricted pods** in both namespaces: non-root, read-only root filesystem, no privilege escalation, all capabilities dropped, `RuntimeDefault` seccomp.
- **Mandatory tags** (`team`, `service`, `environment`, `cost-centre`) on everything the controller creates.
- **Supply chain.** Charts are pinned by version and SHA-256. The values and the script must be committed. The controller authenticates with Pod Identity (no IRSA annotation, no long-lived keys).

## Residual risks

| Risk | Until | Mitigation now |
|---|---|---|
| A cluster admin, or a platform namespace (`monitoring`, `kube-system`), can still create a `LoadBalancer` Service or route any host | By design: those namespaces are exempt | Only platform-reviewed manifests reach them. The monitoring Argo CD project can create ClusterRoleBindings, which is a separate escalation path to review |
| The upstream controller ClusterRole is cluster-wide (patch Services and Ingresses, create ConfigMaps) | Upstream chart | It watches one namespace. Only the platform team can change its release |
| `Describe*` calls are on `*`, and listener actions are not tag-scoped (they are limited to NLB listener ARNs) | AWS has no resource-level support for these | Every create, change and delete of load balancers, target groups and security groups requires the cluster tag |
| Opening the health-check and traffic ports on the node security group relies on that group carrying the `kubernetes.io/cluster/linkly-eks` tag | Live check | If the controller logs `AccessDenied` for `AuthorizeSecurityGroupIngress`, stop and review: do not widen the policy without approval |

## DNS records (ExternalDNS, TEAMBRAVO-85)

ExternalDNS 0.24.0 (chart 1.24.0, pinned in [`external-dns/chart.lock`](external-dns/chart.lock)) creates the public records for Ingresses, pointing at the shared NLB. The configuration targets `project-hub.click` and hosted zone `Z0252879EK2ZQHSL3BBK`. The platform bootstrap never installs ExternalDNS; the separate installer runs only after all prerequisites pass.

**Before merging this activation:** apply a reviewed foundation plan that creates `linkly-external-dns-role` and updates the deployment role’s `iam:PassRole` permission, then run the Platform Plan check. The committed `terraform/platform/external-dns.auto.tfvars` enables the role lookup in every platform plan, including teardown. Merging before the role exists would break those plans.

Installation prerequisites:

1. The project zone exists (TEAMBRAVO-84: `project-hub.click`, applied and delegated) and the ExternalDNS IAM change (the foundation PR for TEAMBRAVO-85) is merged and applied, which creates `linkly-external-dns-role`. Until then no role exists and the role is not passable.
2. The platform is applied with `enable_external_dns = true`, which creates the Pod Identity association for `external-dns/external-dns`. The variable default is `false`, but the committed `external-dns.auto.tfvars` sets it to `true` for this platform.
3. The **Ingress hostname-ownership policy** is enforced: `ingress-hostnames` with binding `ingress-hostnames-squads` ([`admission/ingress-hostnames.yaml`](admission/ingress-hostnames.yaml)), applied by the bootstrap.
4. [`external-dns/config.env`](external-dns/config.env) contains `PROJECT_DOMAIN=project-hub.click` and `ZONE_ID=Z0252879EK2ZQHSL3BBK`. `HOSTNAME_POLICY` and `HOSTNAME_POLICY_BINDING` already name that policy and binding. The script refuses to run while any value is empty.

Then `scripts/enable-external-dns.sh` (with `AWS_ACCOUNT_ID`, `CLUSTER_NAME`, `AWS_REGION`) installs it. First it checks:

- The chart's SHA-256.
- The account and that the cluster is `ACTIVE`.
- That `ZONE_ID` is the **public** zone for `PROJECT_DOMAIN`.
- That the Pod Identity association exists.
- That the hostname policy is **actually in force**, not just present by name:
  - the binding names the policy and uses `validationActions: [Deny]`, and the policy fails closed (`failurePolicy: Fail`);
  - there is at least one squad namespace (labels `team` and `environment`), and in **every** one of them server-side dry runs are denied by that policy through that binding for each of:
    - a host outside the project domain;
    - another squad's host (a real squad when there is one) and the squad's own host in the other environment;
    - a lookalike squad name (`gate-check.x<squad>.dev.<domain>`), which catches a suffix check without a label boundary;
    - wildcard hosts, both above the squad (`*.dev.<domain>`) and inside it (`*.<squad>.dev.<domain>`);
    - the namespace's own host with an `external-dns.alpha.kubernetes.io/hostname` or `external-dns.alpha.kubernetes.io/target` annotation;
    - the namespace's own host with a `spec.tls` host it does not own;
    - another squad's host on an Ingress selected by the legacy `kubernetes.io/ingress.class: traefik` annotation instead of `ingressClassName`;
  - in the same namespaces, an Ingress for the namespace's own name (`gate-check.<squad>.dev.<domain>` in dev, `gate-check.<squad>.<domain>` in prod) is admitted, with and without TLS for that name.

  Dry runs store nothing. If any check fails in any namespace, nothing is installed.

Why the policy must cover annotations and TLS hosts: ExternalDNS publishes every host in `spec.rules` and `spec.tls` and every host in the `external-dns.alpha.kubernetes.io/hostname` annotation, and the `target` annotation replaces the NLB as the record target. It also selects Ingresses that name the class only in the legacy annotation. `--ignore-ingress-tls-spec` is set, so TLS hosts are not published, but ExternalDNS 0.24.0 refuses to start with `--ignore-hostname-annotation` unless `--fqdn-template` is also set, and no flag disables the `target` annotation. The hostname policy is therefore what keeps a squad to its own names. Ingresses in platform namespaces (no `team` label) are not covered by the gate; only cluster administrators can create them (TEAMBRAVO-46 must keep it that way).

What it may do:

| Layer | Limit |
|---|---|
| Kubernetes | Reads Ingresses only (`--source=ingress`), and only those of class `traefik`; hosts from `spec.rules` only (`--ignore-ingress-tls-spec`). Read-only ClusterRole |
| Zone selection | `--zone-id-filter=<ZONE_ID>`, `--domain-filter=<PROJECT_DOMAIN>`, `--aws-zone-type=public` |
| Ownership | TXT registry with owner ID `linkly-eks`. `--policy=sync` deletes records only when their Ingress goes *and* the record carries this owner's TXT record; other records are never changed |
| Record types | `A` and `AAAA` (Route 53 alias records to the NLB) plus the TXT ownership records |
| IAM (`terraform/modules/iam/external_dns.tf`) | `ListHostedZones` on `*`. ExternalDNS lists every zone and then filters by ID in memory, and Route 53 has no resource-level permissions for this call; it returns zone names and IDs only. `ListResourceRecordSets` on the exact zone ARN. `ChangeResourceRecordSets` on the exact zone ARN, only for `A`, `AAAA` and `TXT` records whose names are inside the project domain (`ForAllValues:StringEquals` on `route53:ChangeResourceRecordSetsRecordTypes`, `ForAllValues:StringLike` on `route53:ChangeResourceRecordSetsNormalizedRecordNames`). Both keys carry one value per change, so a batch that mixes an allowed change with any other is denied as a whole; `Null` conditions require both keys, because `ForAllValues` alone is true when a key is missing. No wildcard zone. No `ListTagsForResources`: ExternalDNS 0.24.0 only calls it with a zone tag filter, which is not used |

These are the only Route 53 calls the v0.24.0 AWS provider makes with these flags (`provider/aws/aws.go`). The foundation boundary is 6,138 of 6,144 characters with the role (6,022 without, equal to the live policy), so no further passable role fits without restructuring; see the boundary size note in `terraform/modules/iam/permission_boundary.tf`. The live policy-simulator checks for this role are in the [integration checklist](../../docs/testing/platform-integration-checklist.md).

**Disable or remove:** `helm uninstall external-dns -n external-dns --kube-context linkly-eks` stops all changes. Records already created stay in place (remove them through a reviewed change), then set `enable_external_dns = false`.

## Rollback and removal

- **Bad upgrade:** `helm rollback <release> --kube-context linkly-eks -n <namespace>`, or check out the previous `charts.lock`/values commit and rerun the bootstrap.
- **Remove ingress only:** uninstall `traefik` first, wait until the NLB, its target groups and its security groups are gone, then uninstall the controller. If the controller is removed first, the Service's finalizer blocks its deletion and the NLB is left behind.
- **Whole platform:** `scripts/teardown.sh` pauses Argo CD, deletes Ingresses and `LoadBalancer` Services while the controller is still running, and waits for the AWS resources to go before destroying EKS (see [teardown](../../scripts/teardown.md)).

## Upgrading a chart

Change the version and SHA-256 in `charts.lock` (from the official repository `index.yaml`), check the upstream IAM policy for that version against `load_balancer_controller.tf`, then run the offline tests. Traefik's CRDs are never installed (`--skip-crds`).

## Tests

Offline (no AWS, no cluster):

```bash
tests/platform/run.sh          # renders both charts and checks the settings above; bootstrap with fake aws/kubectl/helm
tests/teardown/test_teardown.sh .
tests/admission/run.sh         # admission policies on a real kube-apiserver in Docker (also in CI)
GITOPS_DIR=../golden-path-gitops tests/admission/run.sh   # plus squad RBAC checks
(cd terraform/modules/iam && terraform init -backend=false && terraform test)   # IAM role, boundary and PassRole
```

Before enabling the policies on a cluster that already has workloads, take a snapshot (`kubectl get namespaces,ingresses,services -A -o json > snapshot.json`) and run `tests/admission/run.sh --audit snapshot.json`. It lists every existing object the policies would deny.

After the foundation apply, `tests/iam/test_platform_controller_roles.sh` checks the live role with the IAM policy simulator. The live acceptance steps are in the [platform integration checklist](../../docs/testing/platform-integration-checklist.md).
