# Linkly Terraform and IAM Foundation

## Overview

Terraform manages the Linkly AWS infrastructure using separate configurations and a shared, encrypted, versioned S3 backend with native state locking. IAM is deployed independently so routine platform deployments cannot modify their own permissions.

```text
terraform/
├── README.md
├── bootstrap/       # S3 remote state backend
├── foundation/      # IAM, OIDC and persistent ECR repositories
├── platform/        # VPC, EKS and runtime infrastructure
└── modules/
    ├── iam/         # Reusable IAM module
    ├── vpc/         # Reusable VPC module
    ├── eks/         # Reusable EKS module
    └── ecr/         # Reusable ECR module
```

Deployment order: **Bootstrap → Foundation → Platform**. Routine platform teardown preserves bootstrap and IAM.

## Tool versions

| Tool | Version |
| :---------------------- | :---------------------------------------------------------- |
| AWS CLI | 2.32.0 or later |
| Terraform CLI | 1.16.2 (original documented pin; team confirmation pending) |
| Terraform constraint | >= 1.15.0, < 2.0.0 |
| AWS provider | 6.74.0 |
| AWS provider constraint | >= 6.23.0, < 7.0 |

Use the repository's `.terraform-version` and each root configuration's `.terraform.lock.hcl` as the source of truth. Commit provider lockfiles with checksums for Windows AMD64, Linux AMD64, macOS Intel and Apple Silicon. If checksums are missing, run the following in each affected root and review the changes:

```bash
terraform providers lock -platform=windows_amd64 -platform=linux_amd64 -platform=darwin_amd64 -platform=darwin_arm64
```

Never delete lockfiles or disable checksum verification to resolve provider errors.

The Terraform CLI pin is recorded at the repository root in `.terraform-version` and used by CI. Provider versions and checksums are recorded separately for each root configuration.

## AWS and remote state configuration

| Setting | Value |
| :------------------------- | :----------------------------------------- |
| AWS account | `264724983119` |
| Region | `eu-west-2` |
| CLI profile | `linkly` |
| State bucket | `linkly-tfstate-264724983119-eu-west-2` |
| Bootstrap state | `bootstrap/terraform.tfstate` |
| Foundation state | `foundation/terraform.tfstate` |
| Platform state | `platform/terraform.tfstate` |
| Encryption | SSE-S3 (AES256) |
| Versioning / public access | Enabled / blocked |
| Locking | Native S3 lockfile (`use_lockfile = true`) |

S3 was selected over local state or HCP Terraform for shared access using existing AWS infrastructure. Native S3 locking avoids DynamoDB; SSE-S3 avoids a separate customer-managed KMS key. Separate state keys support independent lifecycles. Account restrictions (`allowed_account_ids`) protect against using the wrong AWS account, but do not replace IAM access controls.

Required tags are `team`, `service`, `environment` and `cost-centre`, using lowercase kebab-case. The state bucket uses `platform`, `terraform-state`, `shared` and `platform` respectively.

## Authentication

Each team member must have individual AWS and repository access, the approved tool versions and backend permissions. Use temporary credentials; never commit credentials or hardcode a local profile in Terraform.

```bash
aws configure set region eu-west-2 --profile linkly
aws login --profile linkly
export AWS_PROFILE=linkly
aws sts get-caller-identity
terraform version
```

PowerShell users should set `$env:AWS_PROFILE = "linkly"` instead of using `export`. If necessary, use `aws login --remote --profile linkly` for browser authentication on another device. Verify the account ID before continuing.

## One-time S3 backend bootstrap

**The Linkly bucket already exists. Skip bootstrap for normal operations.** This procedure is only for an authorised first-time deployment, with independent review and an approved exception to pipeline-only deployment.

1. Verify your AWS identity and check the bucket with `aws s3api head-bucket --bucket linkly-tfstate-264724983119-eu-west-2`. A failed request does not prove absence. Confirm there is no existing bucket or state requiring recovery before proceeding.

2. In a clean, previously uninitialised `terraform/bootstrap` directory, temporarily disable the remote backend and create a local plan:

```bash
cd terraform/bootstrap
mv backend.tf backend.tf.disabled
terraform init
terraform fmt -check
terraform validate
terraform plan -out=bootstrap.tfplan
```

The original bootstrap expects four additions: the bucket, versioning, encryption and public access block. Stop if unexpected changes appear. After approval, apply the saved plan (no further prompt):

```bash
terraform apply bootstrap.tfplan
BUCKET=$(terraform output -raw state_bucket_name)
aws s3api get-bucket-versioning --bucket "$BUCKET"
aws s3api get-bucket-encryption --bucket "$BUCKET"
aws s3api get-public-access-block --bucket "$BUCKET"
aws s3api get-bucket-tagging --bucket "$BUCKET"
```

Verify versioning, AES256 encryption, all four public access restrictions and mandatory tags. Wait at least 15 minutes after first enabling versioning before migration.

Expected first-time plan: `Plan: 4 to add, 0 to change, 0 to destroy.` Expected apply: `Apply complete! Resources: 4 added, 0 changed, 0 destroyed.` The bootstrap initially uses local state because the S3 backend cannot be initialised before the bucket exists. On PowerShell, use `Rename-Item` instead of `mv` and `$BUCKET = terraform output -raw state_bucket_name` for the bucket variable.

## Migrate local state to S3

From `terraform/bootstrap`, securely back up local state and restore the backend configuration:

```bash
umask 077
cp terraform.tfstate terraform.tfstate.pre-migration.backup
mv backend.tf.disabled backend.tf
aws s3api head-object --bucket "$BUCKET" --key bootstrap/terraform.tfstate
```

Check the backend bucket, key, region and account restriction. Confirm the destination key is empty; access denied or connectivity errors are not proof of absence. Stop if remote state already exists.

```bash
terraform init -migrate-state
terraform state list
aws s3 ls "s3://$BUCKET/bootstrap/"
terraform plan
```

Approve only migration to an empty destination. Never use `-force-copy` or `-reconfigure` to bypass migration. Verify the four bootstrap resources are in remote state and the plan reports no changes. Only after verification and team approval securely remove redundant local state, backups and plans. Never commit them.

If Terraform requests permission to overwrite existing remote state, answer `no` and investigate. Expected bootstrap state entries:

```text
data.aws_caller_identity.current
aws_s3_bucket.terraform_state
aws_s3_bucket_public_access_block.state
aws_s3_bucket_server_side_encryption_configuration.state
aws_s3_bucket_versioning.state
```

Expected plan: `No changes. Your infrastructure matches the configuration.` S3 remains the authoritative state source. Retain recovery copies if migration fails or state integrity is unconfirmed. On PowerShell, use `Copy-Item` instead of `cp` and `Rename-Item` instead of `mv`, and protect the backup with local file permissions.

## Daily Terraform usage and state locking

From the repository root, after authentication:

```bash
terraform -chdir=terraform/platform init
terraform -chdir=terraform/platform fmt -check
terraform -chdir=terraform/platform validate
terraform -chdir=terraform/platform plan
```

Use the required platform variables and deploy approved changes through GitHub Actions, not unapproved local applies.

Native S3 locking creates `<state-key>.tflock` for each root. No DynamoDB table is required. Authorised default-workspace identities need:

| Resource | Permissions |
| :----------- | :-------------------------------------------------- |
| Bucket | `s3:ListBucket` (appropriately scoped) |
| State object | `s3:GetObject`; `s3:PutObject` for apply identities |
| Lock object | `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` |

Routine operations do not require deletion of the state object. On a lock error, contact the owner and retry with `terraform plan -lock-timeout=60s`. Never use `-lock=false` or manually delete an active lock. Force-unlock only a confirmed stale lock with team approval. Locking does not prevent direct S3 modifications by administrators.

The lock objects are associated with their respective state keys:

```text
bootstrap/terraform.tfstate.tflock
foundation/terraform.tfstate.tflock
platform/terraform.tfstate.tflock
```

## IAM foundation

The foundation creates five roles, two permissions boundaries and a GitHub OIDC provider. Its Terraform state is separate from platform state.

| Role | Trust | Purpose / permissions |
| :---------------------------- | :----------------------------------- | :---------------------------------------------------------------------------------------------------------------------------- |
| `linkly-eks-cluster-role` | `eks.amazonaws.com` | `AmazonEKSClusterPolicy` |
| `linkly-eks-node-role` | `ec2.amazonaws.com` | `AmazonEKSWorkerNodePolicy`, `AmazonEC2ContainerRegistryPullOnly` |
| `linkly-vpc-cni-role` | `pods.eks.amazonaws.com` | `AmazonEKS_CNI_Policy` through Pod Identity |
| `linkly-terraform-plan-role` | GitHub OIDC pull requests and main | Infrastructure inspection, platform state reads and locking |
| `linkly-terraform-apply-role` | GitHub OIDC `foundation` environment | Approved platform changes in London, platform state writes and locking, scoped role passing and required service-linked roles |

The CNI trust restricts Pod Identity to namespace `kube-system` and service account `aws-node`; session tags must remain enabled. The three EKS service roles have no permissions boundary in the documented design.

### Permissions boundaries

| Policy | Boundary |
| :------------------------------ | :--------------------------- |
| `linkly-terraform-plan-policy` | `linkly-plan-boundary` |
| `linkly-terraform-apply-policy` | `linkly-foundation-boundary` |

Identity permissions must also be permitted by the boundary. The plan role cannot create infrastructure or write platform state. The apply boundary denies IAM privilege escalation, including changing role policies, removing boundaries and passing unauthorised roles. Neither CI role has access to foundation state.

### GitHub OIDC

GitHub Actions assumes temporary AWS credentials without permanent AWS keys. Trust is restricted to immutable repository subjects:

```text
repo:golden-path-teambravo@363236741/golden-path@1477074510:pull_request
repo:golden-path-teambravo@363236741/golden-path@1477074510:ref:refs/heads/main
repo:golden-path-teambravo@363236741/golden-path@1477074510:environment:foundation
```

The OIDC audience is `sts.amazonaws.com`. The pull_request and ref:refs/heads/main subjects are

for the Terraform plan role. The environment:foundation

subject is for the Terraform apply role.

### Module inputs and outputs

Inputs: `project_name` (`linkly`), `github_repository` (immutable identifier above without `repo:` or subject suffix), `aws_region`, `state_bucket_name`, `platform_state_key` and `tags`.

| Output | Consumer |
| :--------------------------------------------- | :----------------------- |
| `eks_cluster_role_arn` | EKS cluster |
| `eks_node_role_arn` | EKS node group |
| `vpc_cni_role_arn` | Pod Identity association |
| `github_oidc_provider_arn` | GitHub OIDC |
| `terraform_plan_role_arn` | GitHub plan workflow |
| `terraform_apply_role_arn` | GitHub apply workflow |
| `foundation_boundary_arn`, `plan_boundary_arn` | IAM administration |

### Deploy the foundation

An authorised AWS administrator must deploy the initial foundation using temporary credentials because the GitHub roles do not yet exist. Use approved configuration from `main`, authenticate as above and run:

```bash
terraform fmt -check -recursive terraform
terraform -chdir=terraform/foundation init
terraform -chdir=terraform/foundation validate
terraform -chdir=terraform/foundation plan -out=foundation.tfplan
```

Review the plan and obtain explicit deployment approval before applying:

```bash
terraform -chdir=terraform/foundation apply foundation.tfplan
terraform -chdir=terraform/foundation output
```

The CI/CD owner uses the plan and apply role ARN outputs as `role-to-assume` in the respective workflows. The apply workflow must use the `foundation` environment. No additional plan/apply roles are needed.

### Project DNS zone

Foundation also holds the project's public Route 53 hosted zone (`modules/dns_zone`). Its domain is `project-hub.click`, the default of `project_domain` (a null domain creates no zone). Its outputs are `project_zone_id`, `project_zone_arn`, `project_zone_name` and `project_zone_name_servers`. Ownership, delegation and adopting an existing zone are described in [DNS](../docs/architecture/dns.md).

## ECR repositories

The reusable module in `terraform/modules/ecr` creates private,
per-service container image repositories.

### Design decisions

| Configuration | Reason |
| :--- | :--- |
| Private per-service repositories | Isolate service images and support repository-specific permissions. |
| Immutable image tags | Prevent existing image tags from being overwritten. |
| Lifecycle policy | Expire untagged images older than seven days while retaining tagged images. |
| Resource tagging | Identify the owning team, service, environment and cost centre. |
| `force_delete = false` by default | Prevent accidental deletion of repositories containing images. |

Promoted images must retain an image tag, even when deployments reference
them by digest. The same image is promoted between environments without
rebuilding.

### Module inputs and outputs

| Input | Purpose |
| :--- | :--- |
| `name` | Service repository name using the `linkly/` prefix. |
| `tags` | Required resource ownership and cost allocation tags. |
| `force_delete` | Allow deletion of non-empty repositories when explicitly enabled. |

| Output | Consumer |
| :--- | :--- |
| `repository_name` | Repository identification. |
| `repository_url` | Container image publishing workflow. |
| `repository_arn` | Repository-specific IAM permissions. |

Foundation uses `for_each` to create one ECR repository per service from the repository configuration in `foundation/main.tf`, avoiding duplicate module blocks and supporting future self-service provisioning. ECR repositories remain available independently of the Platform infrastructure.

### IAM permissions

The Terraform Plan role has read-only ECR permissions. The Terraform
Apply role can manage ECR repositories and lifecycle policies.

Both the IAM policies and their permissions boundaries restrict ECR
access to `linkly/*` repositories within the approved AWS account and
region.


### Deployment and cleanup

ECR repositories are managed by Foundation so that container images
remain available when the Platform infrastructure is destroyed.

#### Migrating existing repositories

1. Obtain PR approval and squash merge into `main`.
2. Coordinate with the team and pause deployments and teardown operations.
3. Securely back up both Platform and Foundation Terraform states.
4. Generate, review and apply a fresh Platform plan to remove ECR
   from its state without destroying the repository.
5. Generate, review and apply a fresh Foundation plan to import
   the existing ECR repository and lifecycle policy.
6. Verify that ECR is managed only by Foundation and that existing
   images and their digests remain unchanged.
7. Resume normal Platform deployments and teardown operations.

#### Temporary import blocks

The import blocks in `terraform/foundation/main.tf` are temporary
and are required only for the existing repository migration.

Once the migration has been successfully verified, remove the import
blocks through a follow-up PR. Leaving them in place would cause fresh
deployments to fail because they expect the repository to already exist.

Routine Platform teardown preserves service ECR repositories and their
stored images: they are in the Resources state, which teardown does not touch.

### Acceptance testing

- Review the Terraform plan and verify the required resource tags.
- Deploy the test repository through the approved platform workflow.
- Verify repository privacy, tag immutability and the lifecycle policy.
- Verify normal platform teardown removes the temporary repository and images.
- Record plan, deployment and cleanup evidence on TEAMBRAVO-51.

## Secure image publishing

The reusable publishing workflow publishes accepted container images
to private ECR repositories using temporary AWS credentials.

### Design decisions

- Reuse the existing GitHub OIDC provider.
- Create service-specific IAM publishing roles using `for_each`.
- Restrict image publishing permissions to the service's own ECR repository.
- Separate build and publishing jobs to isolate AWS credentials.
- Publish only after the Trivy vulnerability gate passes.
- Transfer the accepted image without rebuilding it.
- Use unique image tags to support ECR tag immutability.
- Return the published image digest for downstream GitOps integration.
- Pin third-party actions to full commit SHAs.

### Workflows

| Workflow | Purpose |
| --- | --- |
| `reusable-build.yml` | Test, build, scan and save the accepted image. |
| `reusable-publish.yml` | Authenticate, publish and return the image digest. |
| `example-publish.yml` | Manually trigger test image publishing. |

### Deployment requirements

Service ECR repositories and publishing roles are created by the Resources
pipeline from each service's manifest
(`terraform/resources/service_publishing.tf`), not by Foundation. Service
setup locks each service repository's `ecr-<service>` GitHub environment to
`main` before the role is used. Every publishing role carries the
`linkly-ecr-publish-boundary` permissions boundary from the IAM module, so it
can only push to `linkly/*` repositories. See
`docs/architecture/resource-requests.md`.

- Verify that services cannot assume another service's publishing role.

### Acceptance testing

- Verify successful publishing using OIDC without permanent AWS keys.
- Verify that publishing to another existing service repository is denied.
- Verify that failed vulnerability scans prevent publishing.
- Verify that the workflow returns a valid SHA-256 image digest.

Publishing does not deploy an application to Kubernetes.
The returned digest supports downstream GitOps deployment to dev
and subsequent promotion to prod without rebuilding the image.

## CI and pull request governance

The original `.github/workflows/terraform-ci.yml` validates PRs targeting `main`, checks conventional PR titles and Terraform formatting, and initialises/validates bootstrap and platform without AWS access. Include foundation validation in the review process.

```bash
terraform init -backend=false -lockfile=readonly
terraform validate
```

Run these in each root for credential-free validation. Keep lockfiles read-only in CI, pin third-party actions to full commit SHAs, disable persisted checkout credentials and use read-only repository permissions for validation. Authenticated plan/apply workflows are separate (TEAMBRAVO-22).

The validation workflow does not authenticate to AWS or execute deployment commands. Required approval and status-check rules must be enforced through branch protection or repository rulesets, rather than relying on documentation alone.

Before deployment, verify that GitHub branch protection or rulesets enforce:

- Conventional PR titles, linked tickets, at least one independent approval, required CI checks and resolution of P1/P2 findings and conversations.
- No direct pushes or unauthorised bypasses, dismissal of stale approvals and squash-only merges.
- A `foundation` environment restricted to deployments from `main`.

The documented GitHub Team private-repository limitation prevents required environment reviewers; independent approval is therefore enforced through protected PRs. Verify the actual repository settings before deployment.

### Deployment considerations

- Always generate a fresh Final Plan run rather than rerunning an existing Final Plan job to avoid artifact conflicts.
- Review the final plan before manually triggering Apply.
- Perform a manual follow-up plan after deployment to confirm there are no unexpected changes.
- Coordinate deployments and teardown with the team, as GitHub Actions concurrency does not cover local Terraform or Kubernetes operations.

## Acceptance testing

### Remote state and locking (TEAMBRAVO-18)

The original acceptance procedure requires the two-person test on the PR branch before approval and merging, followed by reviewed cleanup and a CI rerun. The CI workflow sets `TF_INPUT=false`; the manual acceptance test must enable interactive input. The ticket remains in progress until the test passes and evidence is recorded. Any repeat test on deployed infrastructure requires team approval and must affect only the temporary test resource.

Two independently authenticated team members must demonstrate shared platform state and locking. Coordinate with the team, use the same reviewed configuration and backend, enable interactive input (`TF_INPUT=true` or unset), and ensure no other operations are active. Stop if any unrelated infrastructure changes appear.

Temporarily add `terraform/platform/test.tf`:

```hcl
resource "terraform_data" "shared_state_test" {
  input = "Linkly shared Terraform state is working"
}
```

1. Both testers authenticate independently, initialise `terraform/platform` and run `terraform state list`. Verify the same account, bucket and state key.

2. Tester A runs `terraform apply` (or `terraform apply -replace=terraform_data.shared_state_test` if it already exists), confirms only the test resource is affected and leaves the approval prompt open.

3. Tester B runs `terraform plan -lock-timeout=5s`. Record the expected state-lock error, not an authentication or permission error. Do not bypass the lock.

4. Tester A enters `yes` to complete the reviewed test operation and release the lock. This creates no additional AWS service.

5. Tester B runs `terraform state list` and `terraform plan -lock-timeout=30s`. Verify the test resource is visible, the lock is available and the plan reports no changes if the configuration is unchanged.

6. Remove `test.tf` through the reviewed cleanup process. Review and apply a plan that removes only the test resource. Confirm it is absent from state and the S3 backend remains intact. Rerun CI after committing cleanup.

Record tester names, date/time/timezone, independent authentication, backend initialisation, lock error, successful operation, second tester's state access, plan after release, cleanup and backend preservation on TEAMBRAVO-18 with a link from PR #3. Do not include sensitive state or credentials. Acceptance remains pending unless recorded evidence confirms completion; CI alone is not proof of shared-state access or locking.

### IAM permission testing (PR #6)

| Test | Action | Expected | Initial result |
| :----------------------------- | :---------------------------------- | :------- | :------------- |
| Plan reads platform state | `s3:GetObject` | Allow | Allowed |
| Plan writes platform state | `s3:PutObject` | Deny | Denied |
| Apply creates VPC in London | `ec2:CreateVpc` | Allow | Allowed |
| Apply modifies own policies | `iam:PutRolePolicy` | Deny | Explicit deny |
| Apply removes boundary | `iam:DeleteRolePermissionsBoundary` | Deny | Explicit deny |
| Apply passes unauthorised role | `iam:PassRole` | Deny | Explicit deny |

Initial simulations tested policies together with boundaries; evidence was recorded on PR #6. Rerun them against the latest policies and boundaries, including newly added permissions and their scope restrictions. Validate the latest foundation configuration and verify GitHub protections before deployment. Runtime role assumption and OIDC testing remain subject to TEAMBRAVO-22 integration and recorded evidence.

## Security, recovery and teardown

The state bucket blocks public access, encrypts state, retains versions and uses `force_destroy = false` and `prevent_destroy = true`. These Terraform safeguards do not prevent authorised direct AWS deletion. Never commit state files, backups, plans, local credentials or temporary backend files.

For state recovery, stop pipelines and local operations, coordinate with the platform team, retain a secure recovery copy and review the impact before restoring an S3 version. Verify restored state and review a Terraform plan before further applies. Versioning is not a complete disaster recovery solution. See the [Terraform state recovery runbook](../docs/runbooks/terraform-state-recovery.md) for the full procedure, including the recovery test.

Routine teardown must preserve IAM and the backend. S3 storage, historical versions and requests can still incur charges; do not report zero AWS spending without billing verification.

Final bucket deletion requires separate approval: stop operations, remove and verify dependent infrastructure, securely retain required state records, migrate bootstrap state to a safe alternative backend, verify migration, approve removal of deletion protection, remove remaining versions/delete markers, destroy bootstrap using migrated state and verify resources and billing. Never delete an active Terraform backend.

## Troubleshooting

- Authentication or access denied: verify account, profile, temporary credentials and backend permissions; reauthenticate or contact the access owner. Never remove account restrictions.
- State locks: contact the owner and follow the stale-lock procedure above.
- Provider checksum errors: regenerate cross-platform checksums using the documented lock command and commit reviewed changes.
- Formatting failures: run `terraform fmt -recursive terraform`, then `terraform fmt -check -recursive terraform` and rerun CI.

## References

- [Terraform S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3)
- [Terraform init](https://developer.hashicorp.com/terraform/cli/commands/init) and [provider locking](https://developer.hashicorp.com/terraform/cli/commands/providers/lock)
- [S3 versioning](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Versioning.html)
- [IAM permissions boundaries](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html)
- [EKS Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-id-role.html)
- [GitHub OIDC](https://docs.github.com/en/actions/reference/security/oidc)
- [IAM Policy Simulator](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_testing-policies.html)
