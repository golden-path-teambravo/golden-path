# Linkly Terraform Infrastructure

## Overview

Terraform manages the AWS infrastructure for the Linkly Golden Path platform, including remote state, IAM, VPC networking and Amazon EKS.

The infrastructure is separated into independent configurations to support secure deployments, independent lifecycle management and controlled teardown.

## Repository Structure

```text
terraform/
├── README.md
├── bootstrap/
├── foundation/
├── platform/
└── modules/
    ├── iam/
    ├── vpc/
    └── eks/
```

## Terraform Configurations

| Configuration | Purpose | Dependencies |
|---|---|---|
| `bootstrap/` | Creates and manages the shared S3 Terraform state bucket. | Authorised AWS administrator |
| `foundation/` | Deploys IAM roles, policies, permissions boundaries and GitHub OIDC using the IAM module. | Bootstrap |
| `platform/` | Deploys the VPC and EKS infrastructure using reusable modules. | Bootstrap and foundation |

### Deployment Order

```text
Bootstrap
    |
Foundation (IAM)
    |
Platform
    ├── VPC
    └── EKS (depends on VPC and IAM)
```

Bootstrap must be completed before foundation and platform deployment. Foundation must be deployed before the authenticated platform pipeline can run.

## Modules

### IAM Module

**Location:** `modules/iam/`

Manages AWS permissions for EKS and GitHub Actions.

Provides:

- EKS cluster, worker node and VPC CNI roles.
- Separate Terraform plan and apply roles.
- GitHub OIDC authentication using temporary credentials.
- Independent permissions boundaries.
- Scoped platform state and infrastructure permissions.

**Dependencies:** The shared S3 state bucket must exist.

**Usage:** Called by the foundation configuration. The platform and CI/CD configurations consume the IAM roles it creates.

#### EKS Service Roles

| Role | Purpose | AWS managed policy |
|---|---|---|
| `linkly-eks-cluster-role` | Allows the EKS control plane to manage required AWS resources. | `AmazonEKSClusterPolicy` |
| `linkly-eks-node-role` | Allows worker nodes to join EKS and pull container images from ECR. | `AmazonEKSWorkerNodePolicy`, `AmazonEC2ContainerRegistryPullOnly` |
| `linkly-vpc-cni-role` | Allows the VPC CNI to manage pod networking. | `AmazonEKS_CNI_Policy` |

The VPC CNI role uses EKS Pod Identity to separate networking permissions from the worker node role.

Its trust policy is restricted to:

- Trusted service: `pods.eks.amazonaws.com`
- Kubernetes namespace: `kube-system`
- Kubernetes service account: `aws-node`

Pod Identity session tags must remain enabled.

#### Terraform Automation Roles

| Role | Permissions | Boundary |
|---|---|---|
| `linkly-terraform-plan-role` | Infrastructure inspection, platform state reads and state locking. | `linkly-plan-boundary` |
| `linkly-terraform-apply-role` | Approved infrastructure changes, platform state updates and state locking. | `linkly-foundation-boundary` |

The plan role cannot modify infrastructure or write platform state.

The apply role can manage approved VPC and EKS resources, pass approved IAM roles and create required platform service-linked roles.

The foundation boundary explicitly denies IAM privilege escalation operations, including modifying IAM role policies, removing permissions boundaries and passing unauthorised roles.

Neither automation role is granted access to foundation or bootstrap state objects.

#### IAM Outputs

| Output | Consumer |
|---|---|
| `eks_cluster_role_arn` | EKS control plane |
| `eks_node_role_arn` | EKS worker nodes |
| `vpc_cni_role_arn` | EKS Pod Identity |
| `terraform_plan_role_arn` | GitHub Actions plan workflow |
| `terraform_apply_role_arn` | GitHub Actions apply workflow |
| `github_oidc_provider_arn` | OIDC authentication |
| `plan_boundary_arn` | IAM administration |
| `foundation_boundary_arn` | IAM administration |

Retrieve the outputs after foundation deployment:

```bash
terraform -chdir=terraform/foundation output
```

### VPC Module

**Location:** `modules/vpc/`

Provides the AWS networking infrastructure required by the platform.

Creates:

- Virtual Private Cloud (VPC).
- Public and private subnets.
- Internet gateway.
- Regional NAT gateway.
- Route tables and subnet associations.

**Dependencies:** Remote state, AWS authentication and the required deployment permissions.

**Usage:** Called by the platform configuration. The VPC ID and subnet IDs are supplied to the EKS module.

### EKS Module

**Location:** `modules/eks/`

Provides the managed Kubernetes infrastructure required to run Linkly workloads.

Creates:

- EKS cluster.
- Managed worker node groups.
- EC2 launch templates.
- EKS access entries and policy associations.
- CoreDNS, kube-proxy, VPC CNI and Pod Identity add-ons.
- Auto Scaling group tags.

**Dependencies:**

- VPC ID and subnet IDs from the VPC module.
- EKS cluster, worker node and VPC CNI roles from the IAM foundation.
- Approved administrator principals and public endpoint access CIDRs.

**Usage:** Called by the platform configuration. IAM roles are retrieved through IAM data sources, and networking values are supplied by the VPC module.

## AWS Configuration

| Setting | Value |
|---|---|
| Project | Linkly |
| AWS account | `264724983119` |
| AWS region | `eu-west-2` |
| CLI profile | `linkly` |
| State bucket | `linkly-tfstate-264724983119-eu-west-2` |

## Terraform Remote State

All three configurations use the same private S3 bucket with independent state files.

| Configuration | State key |
|---|---|
| Bootstrap | `bootstrap/terraform.tfstate` |
| Foundation | `foundation/terraform.tfstate` |
| Platform | `platform/terraform.tfstate` |

The backend uses:

- SSE-S3 encryption.
- S3 versioning.
- Blocked public access.
- Native S3 state locking.
- Terraform deletion protection.

The state bucket has already been provisioned. Routine deployments must not recreate or destroy it.

The plan and apply roles can manage the platform lock object. Only the apply role can update the platform state object.

## Prerequisites

- Individual access to the Linkly AWS account.
- AWS CLI 2.32.0 or later.
- Terraform using the repository's approved version.
- Access to the GitHub repository.
- Appropriate IAM and backend permissions.

| Dependency | Version constraint |
|---|---|
| Terraform | `>= 1.15.0, < 2.0.0` |
| AWS provider | `>= 6.23.0, < 7.0` |

Use `.terraform-version` and each configuration's `.terraform.lock.hcl` for the pinned versions.

## AWS Authentication

Authenticate using individual temporary AWS credentials.

**Bash (macOS/Linux):**

```bash
aws configure set region eu-west-2 --profile linkly
aws login --profile linkly
export AWS_PROFILE=linkly
aws sts get-caller-identity
```

**PowerShell (Windows):**

```powershell
aws configure set region eu-west-2 --profile linkly
aws login --profile linkly
$env:AWS_PROFILE = "linkly"
aws sts get-caller-identity
```

Confirm that the active AWS account is `264724983119`.

## Usage

Run all commands from the repository root.

### Bootstrap

Only required when creating a new state backend. The existing Linkly backend must be reused.

First-time bootstrap and state migration require separate team approval.

### Foundation

The initial IAM deployment must be performed by an authorised AWS administrator because the GitHub Actions roles do not exist until foundation has been deployed.

```bash
terraform -chdir=terraform/foundation init
terraform -chdir=terraform/foundation validate
terraform -chdir=terraform/foundation plan -out=foundation.tfplan
```

After reviewing the plan and obtaining approval:

```bash
terraform -chdir=terraform/foundation apply foundation.tfplan
terraform -chdir=terraform/foundation output
```

### Platform

Ensure bootstrap and foundation are available before running:

```bash
terraform -chdir=terraform/platform init
terraform -chdir=terraform/platform validate
terraform -chdir=terraform/platform plan
```

Supply the required platform input variables before planning.

Platform applies must run through the approved deployment pipeline once available. Do not perform unapproved local applies.

Reusable modules are consumed by their respective root configurations and should not be deployed independently.

## CI/CD Integration

GitHub Actions authenticates with AWS using OpenID Connect (OIDC), removing the need for permanent AWS access keys.

### OIDC Trust Configuration

Both automation roles restrict authentication to the immutable GitHub repository identifier:

```text
golden-path-teambravo@363236741/golden-path@1477074510
```

**Plan role subject:**

```text
repo:golden-path-teambravo@363236741/golden-path@1477074510:pull_request
```

**Apply role subject:**

```text
repo:golden-path-teambravo@363236741/golden-path@1477074510:environment:foundation
```

The required OIDC audience is `sts.amazonaws.com`.

### Using the Automation Roles

Retrieve the role ARNs:

```bash
terraform -chdir=terraform/foundation output -raw terraform_plan_role_arn
terraform -chdir=terraform/foundation output -raw terraform_apply_role_arn
```

Supply the appropriate ARN to `role-to-assume` in the GitHub Actions AWS authentication step.

Workflows must use `id-token: write` when requesting OIDC credentials.

The plan and apply roles are designed to operate against `terraform/platform`, not to manage their own IAM foundation.

### Deployment Protection

- GitHub environment named `foundation`.
- Environment deployments restricted to `main`.
- Independent pull request approval.
- Mandatory CI checks.
- Restricted direct pushes and bypass permissions.

The team's GitHub Team plan does not support required environment reviewers for private repositories. Deployment approval is therefore enforced through the protected pull request process.

## Security and Governance

- Use temporary AWS credentials and least-privilege permissions.
- Restrict deployments to the approved AWS account and region.
- Maintain independent permissions boundaries for Terraform automation.
- Prevent platform automation from modifying its own IAM permissions.
- Restrict automation roles to platform state and lock objects.
- Never commit credentials, Terraform state or saved plans.
- Commit provider dependency lock files.
- Require independent PR approval and passing CI checks.
- Resolve review findings before squash merging into `main`.

### Resource Tagging

All supported AWS resources must include the following mandatory tags:

| Tag | Purpose |
|---|---|
| `team` | Resource ownership |
| `service` | Resource or service identification |
| `environment` | Deployment environment |
| `cost-centre` | Cost allocation |

Tag keys and values must follow the lowercase kebab-case convention.

## Validation and Acceptance Testing

Before submitting infrastructure changes:

```bash
terraform fmt -check -recursive terraform
```

Initialise, validate and review the plan for each affected Terraform configuration.

### IAM Permission Testing

Initial testing was performed using the AWS IAM Policy Simulator.

| Test | Expected result | Initial result |
|---|---|---|
| Plan role reads platform state | Allow | Passed |
| Plan role writes platform state | Deny | Passed |
| Apply role creates a VPC in London | Allow | Passed |
| Apply role modifies its own permissions | Explicit deny | Passed |
| Apply role removes its permissions boundary | Explicit deny | Passed |
| Apply role passes an unauthorised IAM role | Explicit deny | Passed |

All six initial simulations passed. Evidence is recorded in [PR #6](https://github.com/golden-path-teambravo/golden-path/pull/6).

These simulations were performed before the latest IAM permission changes.

Final policy simulation, IAM policy size verification and runtime permission testing remain outstanding. OIDC authentication and role assumption must be verified with the CI/CD owner under TEAMBRAVO-22.

### Remote State Testing

Verify that independently authenticated team members can access the same remote state and that concurrent Terraform operations are prevented by state locking.

Record acceptance testing evidence in the associated PR and sprint ticket.

Successful Terraform validation does not confirm runtime AWS permissions or state locking behaviour.

## Teardown

Routine teardown removes platform infrastructure while preserving the IAM foundation and shared S3 backend.

Complete project teardown requires separate approval and must follow the reverse deployment order:

```text
Platform → Foundation → Bootstrap
```

Never delete the S3 bucket while Terraform still uses it as an active backend. Required state must be securely retained or migrated before removing the backend.

Verify resource removal and remaining AWS costs after teardown. Retained S3 state and historical versions may continue to incur storage costs.

## Troubleshooting

| Issue | Action |
|---|---|
| Expired AWS credentials | Reauthenticate using `aws login --profile linkly`. |
| Incorrect AWS account | Run `aws sts get-caller-identity`. |
| Access denied | Check IAM policies, permissions boundaries and active credentials. |
| State lock | Contact the lock owner. Never bypass an active lock. |
| Provider checksum mismatch | Review and regenerate the provider lock file for supported platforms. |
| OIDC authentication failure | Check the repository subject, GitHub environment, audience and role trust policy. |
| IAM policy size exceeded | Check generated policy JSON against AWS IAM character limits. |

## References

- [Terraform S3 Backend](https://developer.hashicorp.com/terraform/language/backend/s3)
- [AWS IAM Roles](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles.html)
- [AWS IAM Permissions Boundaries](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html)
- [Amazon EKS Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html)
- [AWS IAM Policy Simulator](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_testing-policies.html)
- [GitHub OIDC Authentication](https://docs.github.com/en/actions/reference/security/oidc)
