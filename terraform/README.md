
# Linkly — Terraform Remote State

## Overview

This directory provides the shared Terraform foundation for the
Linkly Golden Path platform.

Terraform state is stored in a private, encrypted and versioned
Amazon S3 bucket. Native S3 state locking prevents concurrent
Terraform operations from modifying the same state.

The implementation uses separate bootstrap and platform
configurations so that the main platform infrastructure can be
managed independently of the Terraform state bucket.

## Tool versions

| Tool | Version |
|---|---|
| AWS CLI | 2.32.0 or later |
| Terraform CLI | 1.16.2 (pinned in the repository and CI; team confirmation pending) |
| Terraform CLI constraint | >= 1.15.0, < 2.0.0 |
| AWS provider | 6.74.0 |
| AWS provider constraint | >= 6.23.0, < 7.0 |

The Terraform CLI version is recorded in `.terraform-version`
at the repository root.

Provider versions and checksums are recorded in each
configuration's `.terraform.lock.hcl` file.

The dependency lock files support:

- Windows AMD64
- Linux AMD64
- macOS Intel
- macOS Apple Silicon

Provider dependency lock files must be committed to Git.

## Repository structure

```text
terraform/
├── README.md
├── bootstrap/
│   ├── .terraform.lock.hcl
│   ├── backend.tf
│   ├── main.tf
│   └── versions.tf
└── platform/
    ├── .terraform.lock.hcl
    ├── backend.tf
    ├── providers.tf
    ├── versions.tf
    └── test.tf
```

- `bootstrap/` creates and manages the Terraform state bucket.
- `platform/` manages the main platform infrastructure.

Each configuration uses a separate state key within the
same S3 bucket.

The temporary `test.tf` file is used during initial acceptance
testing and must be removed once testing is complete.

## AWS configuration

| Setting | Value |
|---|---|
| Project | Linkly |
| AWS account ID | 264724983119 |
| Platform deployment region | eu-west-2 (London) |
| Existing state bucket region | eu-north-1 (Stockholm) |
| CLI profile | linkly |
| State bucket | linkly-tfstate-264724983119-eu-north-1 |
| Bootstrap state key | bootstrap/terraform.tfstate |
| Platform state key | platform/terraform.tfstate |
| Encryption | SSE-S3 (AES256) |
| Versioning | Enabled |
| Public access | Blocked |
| State locking | Native S3 lockfile |

Both configurations restrict AWS operations to the Linkly
project account using `allowed_account_ids`.

This is an account safety guardrail, not a list of individual
team members or a replacement for IAM permissions.

## Prerequisites

Before using Terraform, ensure that:

- You have individual access to the Linkly AWS project.
- Your AWS CLI version meets the minimum requirement.
- Terraform is installed using the team-approved version.
- You have access to the golden-path repository.
- Your AWS permissions allow access to the shared backend.

No shared passwords or permanent AWS access keys are required.

## AWS authentication

Each team member must authenticate using their own Linkly
AWS project identity and temporary credentials.

### Windows PowerShell

```powershell
aws --version
aws configure set region eu-west-2 --profile linkly
aws login --profile linkly
$env:AWS_PROFILE = "linkly"
aws sts get-caller-identity
terraform version
```

### Bash (Linux/macOS)

```bash
aws --version
aws configure set region eu-west-2 --profile linkly
aws login --profile linkly
export AWS_PROFILE=linkly
aws sts get-caller-identity
terraform version
```

If browser-based authentication cannot be completed on the
same device, use:

```bash
aws login --remote --profile linkly
```

Confirm that the AWS account ID returned by
`aws sts get-caller-identity` is `264724983119`.

Each team member will have their own identity and temporary
credentials while accessing the same AWS project account.

Do not hardcode AWS credentials or CLI profile names in
Terraform configuration. Future GitHub Actions workflows
will authenticate using OIDC.

## Architecture decisions

| Decision | Alternatives | Selected approach | Rationale |
|---|---|---|---|
| State storage | Local state, S3, HCP Terraform | S3 | Shared state using existing AWS access |
| State locking | DynamoDB, native S3 locking | Native S3 | Avoids an additional locking service |
| State separation | Single state, separate states | Bootstrap and platform | Independent lifecycle management |
| Encryption | SSE-S3, SSE-KMS | SSE-S3 | Encryption without a separate customer-managed KMS key |
| State recovery | No history, S3 versioning | S3 versioning | Previous state versions can be recovered |
| Authentication | Permanent keys, temporary credentials | Temporary credentials | Avoids long-lived AWS credentials |

These decisions support the requirements of the Golden Path
project while minimising unnecessary infrastructure and
operational overhead.

The agreed platform deployment region is eu-west-2 (London).
The platform AWS provider uses London. The existing Terraform
state bucket and both S3 backend blocks remain in eu-north-1
(Stockholm), where the bucket was originally created.

The backend region locates the state bucket; the provider region
controls where platform resources are deployed. They do not
have to match. The bootstrap provider remains in Stockholm to
manage the existing bucket. Commands that inspect the bucket
must use `--region eu-north-1` where an explicit region is needed.

Do not rename or recreate the bucket just to match London, and
do not change the backend region without a reviewed state
migration. Any later bucket move is separate work. Before adding
platform AWS resources, review a plan for existing resources
that might be affected by the provider-region change.

## One-time S3 backend bootstrap

> IMPORTANT: The Linkly state bucket has already been created.
> Existing team members must skip this section and proceed to
> Daily team usage.

This procedure is only required for an authorised first-time
deployment where the backend does not yet exist.

The S3 backend cannot be initialised until its bucket exists.
Therefore, the bootstrap configuration must initially use
local state.

### 1. Verify the AWS account and bucket

Confirm your AWS identity:

```powershell
aws sts get-caller-identity
```

Check whether the intended bucket already exists:

```powershell
aws s3api head-bucket --bucket linkly-tfstate-264724983119-eu-north-1
```

If the bucket already exists, stop and use the existing
remote backend.

A failed request does not necessarily mean the bucket is
absent. Confirm whether the failure is caused by permissions,
connectivity or a missing bucket before proceeding.

Never bootstrap over existing infrastructure or remote state.

Confirm that there is no previous state requiring recovery.

Obtain independent peer review and deployment approval through
the team's agreed bootstrap process.

A local bootstrap must only be performed as an explicitly
approved exception to the project's pipeline deployment rule.

### 2. Initialise local Terraform state

Use a clean working directory that has not previously been
initialised against the remote backend.

From the repository root, using PowerShell:

```powershell
cd terraform/bootstrap

Rename-Item backend.tf backend.tf.disabled

terraform init
terraform fmt -check
terraform validate
terraform plan "-out=bootstrap.tfplan"
```

Temporarily renaming `backend.tf` allows Terraform to use
its default local backend.

The expected first-time bootstrap plan is:

```text
Plan: 4 to add, 0 to change, 0 to destroy.
```

The four resources are:

- S3 state bucket.
- S3 bucket versioning configuration.
- S3 server-side encryption configuration.
- S3 public access block configuration.

Stop and investigate if the plan contains unexpected changes.

### 3. Apply the reviewed bootstrap plan

Only after obtaining approval:

```powershell
terraform apply bootstrap.tfplan
```

Applying a saved plan executes the reviewed changes without
an additional confirmation prompt.

The expected result is:

```text
Apply complete! Resources: 4 added, 0 changed, 0 destroyed.
```

Retrieve the bucket name:

```powershell
$BucketName = terraform output -raw state_bucket_name
```

### 4. Verify the S3 bucket

Run:

```powershell
aws s3api get-bucket-versioning --bucket $BucketName

aws s3api get-bucket-encryption --bucket $BucketName

aws s3api get-public-access-block --bucket $BucketName

aws s3api get-bucket-tagging --bucket $BucketName
```

Confirm that:

- Bucket versioning is enabled.
- Server-side encryption uses AES256.
- All four public access restrictions are enabled.
- All four mandatory resource tags are present.

Wait at least 15 minutes after initially enabling S3 versioning
before migrating Terraform state into the bucket.

## Migrate local state to S3

### 1. Back up the local state

Create a private temporary backup:

```powershell
Copy-Item terraform.tfstate terraform.tfstate.pre-migration.backup
```

State files may contain sensitive information. Keep the backup
private and do not commit it to Git.

### 2. Restore the remote backend configuration

```powershell
Rename-Item backend.tf.disabled backend.tf
```

Confirm that `backend.tf` contains the correct bucket name,
region, state key and AWS account restriction.

Check whether the destination state object already exists:

```powershell
aws s3api head-object --bucket $BucketName --key bootstrap/terraform.tfstate
```

The destination state key must be empty before attempting
first-time migration.

If the object exists, stop and investigate.

Do not interpret an access denied or connectivity error as
proof that the destination is empty.

### 3. Migrate the state

```powershell
terraform init -migrate-state
```

Approve only the migration of the existing local state into
an empty remote backend.

If Terraform detects existing remote state or requests
permission to overwrite it, answer `no` and stop.

Investigate with the platform team before continuing.

Never use `-force-copy` to bypass migration confirmation.

Do not use `-reconfigure` as a substitute for migrating
existing state.

### 4. Verify remote state

```powershell
terraform state list

aws s3 ls "s3://$BucketName/bootstrap/"

terraform plan
```

The remote state must contain the bootstrap resources.

Expected state entries include:

```text
data.aws_caller_identity.current
aws_s3_bucket.terraform_state
aws_s3_bucket_public_access_block.state
aws_s3_bucket_server_side_encryption_configuration.state
aws_s3_bucket_versioning.state
```

The subsequent Terraform plan should report:

```text
No changes. Your infrastructure matches the configuration.
```

This confirms that the existing infrastructure is being
managed through the remote state.

### 5. Remove redundant local files

Once remote state migration has been verified and the team
has confirmed that no local recovery copies are required,
securely remove redundant local state files, temporary
state backups and saved deployment plans.

The S3 backend must remain the authoritative source of
Terraform state.

Do not remove recovery copies if migration has failed or
remote state integrity has not been confirmed.

Never commit local state, saved plans, temporary backend
files or state backups to Git.

## Daily team usage

Once the S3 bucket exists, team members do not need to
repeat the bootstrap process.

Authenticate using the instructions above and ensure that
the correct Linkly AWS account is active.

From the repository root:

```powershell
cd terraform/platform

terraform init
terraform fmt -check
terraform validate
terraform plan
```

Terraform will connect to the existing S3 backend.

Infrastructure changes must follow the team's agreed pull
request review and deployment process.

Do not execute unapproved infrastructure changes locally.

Once the authenticated Terraform deployment pipeline has
been implemented, infrastructure applies must run through
the approved GitHub Actions process.

## State locking

Both backend configurations use:

```hcl
use_lockfile = true
```

Terraform automatically manages an S3 lock object when
performing operations that require a state lock.

The lock objects are associated with their respective
Terraform state keys.

```text
bootstrap/terraform.tfstate.tflock
platform/terraform.tfstate.tflock
```

No DynamoDB table is required.

State locking prevents concurrent Terraform operations
from modifying the same state. It does not prevent someone
with direct administrative S3 permissions from modifying
or deleting state outside Terraform.

### Required backend permissions

Authorised Terraform identities require appropriately scoped
S3 permissions.

| Resource | Required permission |
|---|---|
| State bucket | s3:ListBucket |
| State object | s3:GetObject |
| State object | s3:PutObject |
| Lock object | s3:GetObject |
| Lock object | s3:PutObject |
| Lock object | s3:DeleteObject |

Routine Terraform operations using the default workspace
do not require permission to delete the main state object.

Future CI/CD roles should use least-privilege permissions
scoped to the appropriate state and lock objects.

### Handling state locks

If a state lock is encountered, contact the lock owner
and retry once their operation completes.

For example:

```powershell
terraform plan "-lock-timeout=60s"
```

Never bypass locking using `-lock=false`.

Force-unlock must only be used for a confirmed stale lock
following team approval.

Do not manually delete an active lock object from S3.

## Resource tagging

The Terraform state bucket uses the team's four mandatory tags.

| Tag | Value |
|---|---|
| team | platform |
| service | terraform-state |
| environment | shared |
| cost-centre | platform |

Tag keys and values use the team's lowercase and kebab-case
naming convention.

These tags identify resource ownership and support cost
attribution.

## Continuous integration

The Terraform CI workflow is defined in:

```text
.github/workflows/terraform-ci.yml
```

It runs on pull requests targeting `main`.

The workflow checks:

- Conventional pull request title formatting.
- Terraform formatting.
- Bootstrap initialisation and validation.
- Platform initialisation and validation.

Initialisation uses:

```bash
terraform init -backend=false -lockfile=readonly
```

This allows configuration validation without connecting
to the remote backend or requiring AWS credentials.

Provider dependency lock files are committed and treated
as read-only during CI.

Third-party GitHub Actions are pinned to full commit SHAs
to reduce software supply-chain security risks.

Checkout credentials are not persisted.

The workflow uses read-only repository permissions and
does not authenticate to AWS or execute deployment commands.

### Pull request governance

Changes must follow the team's agreed review process:

- Use conventional PR titles.
- Link the associated sprint ticket.
- Require at least one independent approving review.
- Require the configured CI status checks to pass.
- Address all P1 and P2 review findings.
- Squash merge approved changes into `main`.

Required status checks and approval rules must be enforced
through GitHub branch protection or repository rulesets.

The authenticated Terraform plan and apply workflow using
AWS OIDC is covered by a separate ticket.

## Security

The following controls are implemented:

- Public access to the state bucket is blocked.
- Terraform state is encrypted at rest using SSE-S3.
- S3 versioning preserves previous state snapshots.
- Native S3 locking protects against concurrent state updates.
- Account restrictions prevent accidental operations in
  another AWS account.
- State files, backups, saved plans and local credentials
  are excluded from Git using the configured ignore patterns.
- Provider dependency lock files are committed to Git.
- The state bucket uses Terraform deletion protection.
- Permanent AWS credentials are not required.

The state bucket uses:

```hcl
force_destroy = false

lifecycle {
  prevent_destroy = true
}
```

These settings protect against accidental Terraform
destruction while the lifecycle configuration remains present.

They are not a replacement for AWS access controls and
do not prevent authorised direct deletion through AWS.

## Recovery and cleanup

### State recovery

S3 version history can be used to recover previous
Terraform state snapshots.

State restoration must be coordinated with the platform
team while Terraform pipelines and local operations
are stopped.

Do not restore or overwrite state without reviewing the
impact on existing infrastructure.

Retain a secure recovery copy before performing any
approved restoration.

After recovery, verify the remote state and review a
Terraform plan before applying further changes.

S3 versioning protects state history but is not a complete
disaster recovery solution for the entire platform.

### Routine platform teardown

The bootstrap and platform configurations use independent
state files.

Routine platform teardown must preserve the state bucket
unless the team has explicitly approved complete teardown
and state migration.

This allows platform infrastructure to be removed and
rebuilt without unnecessarily recreating its backend.

S3 storage, historical state versions and requests may
continue to incur costs after platform teardown.

This is a documented residual cost and must not be
reported as zero AWS spending.

The team's requirement to remove billable resources between
sessions must be addressed through the agreed teardown
and billing verification process.

### Final project cleanup

Final deletion of the state bucket requires a separately
approved procedure coordinated with the teardown owner.

The cleanup process must:

1. Stop all routine Terraform pipelines and local operations.
2. Remove dependent platform infrastructure through the
   approved cleanup process.
3. Verify that dependent infrastructure has been removed.
4. Securely retain any required state records.
5. Migrate bootstrap state away from the bucket to a safe
   alternative backend before deleting its current backend.
6. Verify that the migrated bootstrap state is complete.
7. Review and authorise removal of bucket deletion protection.
8. Remove remaining S3 object versions and delete markers.
9. Destroy the bootstrap infrastructure using the migrated state.
10. Verify resource deletion and check for remaining
    billable resources.

Never delete the S3 bucket while Terraform still depends
on it as its active backend.

The automated teardown and billing verification process
is covered by the associated teardown work.

## Troubleshooting

### AWS authentication failure

Confirm that the `linkly` profile is active.

For PowerShell:

```powershell
echo $env:AWS_PROFILE
```

Authenticate again if required:

```powershell
aws login --profile linkly
$env:AWS_PROFILE = "linkly"
aws sts get-caller-identity
```

### Incorrect AWS account

Verify the active AWS identity:

```powershell
aws sts get-caller-identity
```

The account ID must match the Linkly project account.

Do not remove the account restrictions to bypass this error.

### S3 AccessDenied

Verify:

- The active AWS account.
- The current CLI profile.
- Whether temporary credentials have expired.
- Whether your AWS identity has the required backend permissions.

Contact the AWS access owner if permissions are insufficient.

### State lock error

Check whether another team member or pipeline is operating
on the same Terraform state.

Do not bypass an active lock.

### Provider checksum mismatch

Provider checksum mismatches can occur when dependency
lock files are generated on one operating system and
used on another.

Regenerate cross-platform checksums from the repository root:

```powershell
terraform -chdir=terraform/bootstrap providers lock "-platform=windows_amd64" "-platform=linux_amd64" "-platform=darwin_amd64" "-platform=darwin_arm64"

terraform -chdir=terraform/platform providers lock "-platform=windows_amd64" "-platform=linux_amd64" "-platform=darwin_amd64" "-platform=darwin_arm64"
```

Review and commit the updated dependency lock files.

Do not delete the dependency lock files or disable checksum
verification to bypass the problem.

### Terraform formatting failure

From the repository root:

```powershell
terraform fmt -recursive terraform
terraform fmt -check -recursive terraform
```

Commit the formatting corrections and allow CI to run again.

## Acceptance testing

The original remote state ticket requires two independently
authenticated team members to demonstrate access to the
same Terraform state and verify that concurrent Terraform
operations are prevented by state locking.

Complete the two-person acceptance test on the PR branch before
approval and merging. Record the evidence, clean up the temporary
resource, and rerun CI after pushing the cleanup commit.

The test is still pending unless evidence is linked below or in
the PR. A passing CI validation does not prove AWS access or
concurrent state locking. The current CI sets `TF_INPUT=false`;
the interactive manual test below must run with interactive input
enabled (`TF_INPUT=true` or unset) so Tester A can hold the prompt.

A temporary Terraform resource is used for testing:

```hcl
resource "terraform_data" "shared_state_test" {
  input = "Linkly shared Terraform state is working"
}
```

This resource creates a Terraform state record without
provisioning an additional AWS service.

### Test prerequisites

- Both testers must use their own AWS identities.
- Both testers must use the same reviewed Terraform configuration.
- Both testers must connect to the same platform state key.
- The test must be coordinated with the platform team.
- No other Terraform operations may be active during the test.
- The test must not create, replace or destroy unrelated
  infrastructure.

If unrelated infrastructure changes are proposed,
stop and coordinate with the platform team.

### Step 1 — Initialise the shared backend

Both testers authenticate independently and verify their
AWS identities.

From the repository root, both testers run:

```powershell
cd terraform/platform

terraform init
terraform state list
```

Confirm that both testers are using the same AWS account,
S3 backend and Terraform state key.

### Step 2 — Tester A acquires the state lock

Tester A checks whether the temporary resource already
exists in the platform state:

```powershell
terraform state list
```

If `terraform_data.shared_state_test` does not exist,
Tester A runs:

```powershell
terraform apply
```

If `terraform_data.shared_state_test` already exists,
Tester A runs:

```powershell
terraform apply "-replace=terraform_data.shared_state_test"
```

The replacement option ensures that an existing test resource
produces a pending change rather than a no-change result.

Confirm that the plan only creates or replaces the
temporary test resource.

Stop if any unrelated infrastructure changes are proposed.

Tester A must leave the confirmation prompt open without
answering while Tester B attempts to acquire the state lock.

### Step 3 — Tester B attempts a concurrent operation

While Tester A is holding the lock, Tester B runs:

```powershell
terraform plan "-lock-timeout=5s"
```

The expected result is a state lock acquisition error.

Confirm that the error is caused by the existing state lock,
rather than expired credentials or insufficient permissions.

Record the error as evidence that concurrent operations
are prevented.

Do not bypass the lock or attempt to force-unlock it.

### Step 4 — Tester A completes the test apply

Once Tester B has recorded the lock error, Tester A may
approve the reviewed temporary resource operation by
entering:

```text
yes
```

Terraform should complete the test operation and release
the state lock.

No additional AWS service should be created.

### Step 5 — Tester B verifies shared state

Tester B runs:

```powershell
terraform state list
```

The shared state should include:

```text
terraform_data.shared_state_test
```

Tester B then runs:

```powershell
terraform plan "-lock-timeout=30s"
```

Terraform should successfully acquire and release the state
lock now that Tester A's operation has completed.

If both testers are using the same unchanged configuration
and there are no other pending infrastructure changes,
the plan should report no changes.

This demonstrates that:

- Both team members can access the same remote state.
- Changes made by one team member are visible to the other.
- Concurrent operations against the same state are prevented.
- Normal Terraform operations resume after lock release.

### Step 6 — Clean up the test resource

After the acceptance test has passed, remove the temporary
`test.tf` configuration through the agreed reviewed
cleanup process.

Review the resulting Terraform plan before applying.

The cleanup plan must only remove:

```text
terraform_data.shared_state_test
```

Stop if any unrelated infrastructure changes are proposed.

Do not destroy the bootstrap configuration or the shared
S3 state bucket.

Confirm that the temporary resource has been removed from
the platform state and that the shared backend remains intact.

### Acceptance evidence

Record the following on Ticket 18, with a link from a
comment on PR #3:

- Tester names.
- Test date.
- Test time and timezone.
- Successful independent AWS authentication.
- Successful shared backend initialisation.
- Concurrent state lock error.
- Successful test resource operation.
- Successful shared state access by the second tester.
- Successful plan after lock release.
- Successful temporary test resource cleanup.
- Confirmation that the S3 backend remains intact.

Do not include credentials, access tokens or sensitive
Terraform state contents in the evidence.

The remote state ticket must remain in progress until
the acceptance test has passed and the evidence has
been recorded.

## References

- [Terraform S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3)
- [Terraform initialisation](https://developer.hashicorp.com/terraform/cli/commands/init)
- [Terraform apply](https://developer.hashicorp.com/terraform/cli/commands/apply)
- [Terraform provider dependency locking](https://developer.hashicorp.com/terraform/cli/commands/providers/lock)
- [Amazon S3 versioning](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Versioning.html)
- [GitHub Actions security hardening](https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions)
