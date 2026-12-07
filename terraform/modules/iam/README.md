# IAM Foundation

## Overview

This module manages AWS Identity and Access Management (IAM) for the Linkly platform. It defines which AWS services and GitHub Actions workflows can access our infrastructure and what actions they are permitted to perform.

The module provides:

- IAM roles for the EKS cluster, EC2 worker nodes and VPC CNI.
- Separate IAM roles for Terraform plan and apply workflows.
- GitHub OIDC authentication, removing the need to store long-lived AWS access keys in GitHub.
- Permissions boundaries to restrict what the Terraform roles can do.
- IAM role ARN outputs for integration with the platform and CI/CD configurations.

## Architecture

IAM resources are managed independently from the platform infrastructure.

```text
terraform/
├── foundation/       # Deploys IAM roles, policies and OIDC
├── platform/         # Deploys VPC and EKS infrastructure
└── modules/
    └── iam/          # Reusable IAM module
```

The foundation configuration calls the IAM module and exposes its outputs for other components of the platform.

The IAM foundation must be deployed before the platform because the EKS cluster and GitHub Actions workflows depend on the IAM roles it creates.

Keeping IAM separate also prevents routine platform deployments from modifying their own permissions.

## IAM Roles

### EKS Cluster Role

**Role name:** `linkly-eks-cluster-role`

Allows the EKS control plane to interact with AWS services and manage the resources required to operate the Kubernetes cluster.

- Trusted service: `eks.amazonaws.com`
- AWS managed policy: `AmazonEKSClusterPolicy`
- Permissions boundary: None

### EC2 Worker Node Role

**Role name:** `linkly-eks-node-role`

Allows EC2 worker nodes to join the EKS cluster, communicate with the control plane and pull container images from Amazon ECR.

- Trusted service: `ec2.amazonaws.com`
- AWS managed policies:
  - `AmazonEKSWorkerNodePolicy`
  - `AmazonEC2ContainerRegistryPullOnly`
- Permissions boundary: None

### VPC CNI Role

**Role name:** `linkly-vpc-cni-role`

Allows the VPC Container Network Interface (CNI) to manage the networking resources required to assign IP addresses to Kubernetes pods.

This role uses EKS Pod Identity, keeping CNI networking permissions separate from the EC2 worker node role.

- Trusted service: `pods.eks.amazonaws.com`
- AWS managed policy: `AmazonEKS_CNI_Policy`
- Kubernetes namespace: `kube-system`
- Kubernetes service account: `aws-node`
- Permissions boundary: None

Pod Identity session tags must remain enabled because the trust policy uses them to restrict access to the specified namespace and service account.

### Terraform Plan Role

**Role name:** `linkly-terraform-plan-role`

Used by GitHub Actions when running Terraform plans for pull requests.

The role can:

- Read existing AWS infrastructure.
- Read the platform Terraform state.
- Manage the platform state lock.

It cannot modify the platform state or create infrastructure.

- Trusted principal: GitHub OIDC pull requests
- IAM policy: `linkly-terraform-plan-policy`
- Permissions boundary: `linkly-plan-boundary`

### Terraform Apply Role

**Role name:** `linkly-terraform-apply-role`

Used by GitHub Actions to deploy approved platform infrastructure changes.

The role can:

- Read and update the platform Terraform state.
- Manage approved VPC and EKS resources in `eu-west-2`.
- Pass the approved IAM roles to their designated AWS services.
- Create the EKS service-linked roles required by EKS.

The role cannot modify its own IAM permissions, remove its permissions boundary or pass unauthorised IAM roles.

- Trusted principal: GitHub OIDC foundation environment
- IAM policy: `linkly-terraform-apply-policy`
- Permissions boundary: `linkly-foundation-boundary`

## Permissions Boundaries

A permissions boundary defines the maximum permissions an IAM role can have. An action must be permitted by both the IAM policy and its permissions boundary.

This provides an additional security control if permissions are incorrectly expanded in the future.

| Boundary | Purpose |
|---|---|
| `linkly-plan-boundary` | Restricts the plan role to infrastructure inspection, state reads and state locking. |
| `linkly-foundation-boundary` | Allows approved platform deployments while preventing IAM privilege escalation. |

The foundation boundary explicitly denies actions such as creating IAM users, modifying IAM role policies, removing permissions boundaries and passing unauthorised roles.

## GitHub OIDC Authentication

GitHub Actions authenticates with AWS using OpenID Connect (OIDC).

Instead of storing permanent AWS credentials in GitHub, workflows request temporary AWS credentials by assuming the appropriate IAM role.

The OIDC trust policies restrict authentication to the Linkly GitHub repository using its immutable repository identifier:

```text
golden-path-teambravo@363236741/golden-path@1477074510
```

The plan role is restricted to pull request workflows:

```text
repo:golden-path-teambravo@363236741/golden-path@1477074510:pull_request
```

The apply role is restricted to workflows using the `foundation` GitHub environment:

```text
repo:golden-path-teambravo@363236741/golden-path@1477074510:environment:foundation
```

### GitHub Deployment Protection

The following GitHub protections are required before deploying the IAM foundation:

- A GitHub environment named `foundation`.
- Deployment branches restricted to `main`.
- Independent pull request approval.
- Mandatory CI checks before merging.
- Restricted direct pushes and bypass permissions.

Our GitHub Team plan does not support required environment reviewers for private repositories. Deployment approval is therefore enforced through the protected pull request process.

## Module Inputs

The following values are supplied to the IAM module by the foundation root configuration.

| Variable | Value | Purpose |
|---|---|---|
| `project_name` | `linkly` | Prefix used when naming IAM resources. |
| `github_repository` | `golden-path-teambravo@363236741/golden-path@1477074510` | Identifies the repository permitted to authenticate with AWS. |
| `aws_region` | `eu-west-2` | Restricts approved infrastructure operations to London. |
| `state_bucket_name` | `linkly-tfstate-264724983119-eu-west-2` | Shared S3 bucket containing Terraform state. |
| `platform_state_key` | `platform/terraform.tfstate` | State file accessible to the Terraform plan and apply roles. |
| `tags` | `team`, `service`, `environment`, `cost-centre` | Required resource ownership and cost allocation tags. |

## Terraform State Management

The IAM foundation and platform infrastructure use the same S3 bucket but maintain separate Terraform state files.

| Configuration | State key |
|---|---|
| Foundation | `foundation/terraform.tfstate` |
| Platform | `platform/terraform.tfstate` |

The foundation backend is configured with:

- S3 bucket: `linkly-tfstate-264724983119-eu-west-2`
- AWS region: `eu-west-2`
- State encryption enabled.
- S3 state locking enabled.

Separating the state files allows IAM resources to be deployed and maintained independently of the platform.

The Terraform plan and apply roles are granted access to the platform state, not the foundation state.

IAM resources must remain intact when the platform infrastructure is destroyed.

## Deploying the IAM Foundation

The initial deployment must be performed by an authorised AWS administrator using temporary credentials. The GitHub Actions roles cannot deploy themselves because they do not exist until the foundation has been created.

Run the following commands from the repository root.

### 1. Authenticate with AWS

```bash
aws login --profile linkly
export AWS_PROFILE=linkly
aws sts get-caller-identity
```

Confirm that the AWS account ID is `264724983119`.

### 2. Initialise Terraform

```bash
terraform -chdir=terraform/foundation init
```

This initialises the S3 backend and installs the required Terraform providers.

### 3. Validate the configuration

```bash
terraform -chdir=terraform/foundation validate
```

### 4. Generate a deployment plan

```bash
terraform -chdir=terraform/foundation plan -out=foundation.tfplan
```

Review the planned IAM resources and obtain deployment approval before continuing.

### 5. Deploy the foundation

```bash
terraform -chdir=terraform/foundation apply foundation.tfplan
```

### 6. Retrieve the outputs

```bash
terraform -chdir=terraform/foundation output
```

The outputs contain the IAM resource ARNs required by the platform and CI/CD configurations.

## Using the IAM Outputs

An Amazon Resource Name (ARN) uniquely identifies an AWS resource. Other Terraform configurations and GitHub Actions workflows use these ARNs to reference the IAM roles created by the foundation.

| Output | Used by |
|---|---|
| `eks_cluster_role_arn` | EKS cluster configuration |
| `eks_node_role_arn` | EKS managed node group configuration |
| `vpc_cni_role_arn` | EKS Pod Identity association |
| `github_oidc_provider_arn` | GitHub OIDC authentication |
| `terraform_plan_role_arn` | GitHub Actions plan workflow |
| `terraform_apply_role_arn` | GitHub Actions apply workflow |
| `foundation_boundary_arn` | IAM administration |
| `plan_boundary_arn` | IAM administration |

### CI/CD Integration

After deploying the foundation, the CI/CD owner can retrieve the plan and apply role ARNs:

```bash
terraform -chdir=terraform/foundation output -raw terraform_plan_role_arn

terraform -chdir=terraform/foundation output -raw terraform_apply_role_arn
```

The appropriate ARN is supplied to `role-to-assume` in the GitHub Actions AWS authentication step.

The apply workflow must use the `foundation` GitHub environment.

The CI/CD owner does not need to create additional Terraform plan or apply roles.

## Permission Testing

Initial permission testing was performed using the AWS IAM Policy Simulator through the AWS console and CLI.

The purpose of these tests was to verify that approved operations are permitted and unauthorised operations are denied.

| Test | AWS action | Expected result | Actual result |
|---|---|---|---|
| Plan role reads platform state | `s3:GetObject` | Allowed | Allowed |
| Plan role writes platform state | `s3:PutObject` | Denied | Denied |
| Apply role creates a VPC in London | `ec2:CreateVpc` | Allowed | Allowed |
| Apply role modifies its own permissions | `iam:PutRolePolicy` | Denied | Explicit deny |
| Apply role removes its permissions boundary | `iam:DeleteRolePermissionsBoundary` | Denied | Explicit deny |
| Apply role passes an unauthorised IAM role | `iam:PassRole` | Denied | Explicit deny |

All six initial policy simulation tests passed.

The tests evaluated the identity policies together with their permissions boundaries. Screenshot evidence is attached to the acceptance testing review comment in PR #6.

These simulations were performed before deployment and the final service-linked role boundary correction.

Runtime testing against the deployed IAM roles is pending. OIDC authentication and role assumption will be verified with the CI/CD owner under TEAMBRAVO-22.

## References

- [AWS IAM Roles](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles.html)
- [AWS Permissions Boundaries](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html)
- [AWS EKS Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-id-role.html)
- [GitHub OIDC Authentication](https://docs.github.com/en/actions/reference/security/oidc)
- [AWS IAM Policy Simulator](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_testing-policies.html)