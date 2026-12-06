# IAM Module

## Overview

Manages AWS IAM roles, GitHub OIDC authentication and permissions boundaries for the Linkly platform using least-privilege permissions and temporary credentials.

## IAM Roles and Policies

| Role | Trusted principal | Attached policies | Boundary |
|---|---|---|---|
| EKS cluster | eks.amazonaws.com | AmazonEKSClusterPolicy | None |
| EC2 worker | ec2.amazonaws.com | AmazonEKSWorkerNodePolicy, AmazonEC2ContainerRegistryPullOnly | None |
| VPC CNI | pods.eks.amazonaws.com | AmazonEKS_CNI_Policy | None |
| Terraform plan | GitHub OIDC pull requests | Custom plan policy | linkly-plan-boundary |
| Terraform apply | GitHub OIDC foundation environment | Custom apply policy | linkly-foundation-boundary |

All role names use the `linkly-` prefix and `-role` suffix.

The CNI trust policy restricts access to the `kube-system` namespace and `aws-node` service account. Pod Identity session tags must remain enabled.

The plan role allows infrastructure inspection, state reads and state locking. The apply role permits approved infrastructure changes while restricting IAM administration and unauthorised role passing.

## Inputs

| Variable | Value |
|---|---|
| project_name | linkly |
| github_repository | golden-path-teambravo@363236741/golden-path@1477074510 |
| aws_region | eu-west-2 |
| state_bucket_name | Confirmed shared state bucket |
| platform_state_key | platform/terraform.tfstate |
| tags | team, service, environment, cost-centre |

The GitHub repository input must use the immutable OIDC format.

## Outputs

| Output | Consumer |
|---|---|
| eks_cluster_role_arn | EKS cluster |
| eks_node_role_arn | EC2 worker nodes |
| vpc_cni_role_arn | EKS Pod Identity |
| github_oidc_provider_arn | GitHub authentication |
| terraform_plan_role_arn | CI/CD plan workflow |
| terraform_apply_role_arn | CI/CD apply workflow |
| foundation_boundary_arn | IAM administration |
| plan_boundary_arn | IAM administration |

### Using IAM Role ARNs

The CI/CD workflows consume the `terraform_plan_role_arn` and `terraform_apply_role_arn` outputs for AWS authentication through GitHub OIDC.

Once the foundation configuration is deployed and the module outputs are exposed at root level, retrieve the ARNs from the repository root:

```bash
terraform -chdir=terraform/foundation output -raw terraform_plan_role_arn
terraform -chdir=terraform/foundation output -raw terraform_apply_role_arn
```

The CI/CD owner references these ARNs using `role-to-assume` in the GitHub Actions AWS authentication step. The apply job must use the `foundation` environment.

No additional plan or apply IAM roles need to be created by the CI/CD owner.

Required IAM outputs must be confirmed with the self-service owner before closing TEAMBRAVO-20.

## GitHub Deployment Prerequisites

A repository administrator must:

- Create the `foundation` environment under Settings > Environments.
- Restrict deployments to `main`.
- Require independent PR approval and mandatory CI checks.
- Restrict direct pushes and bypass permissions.

GitHub Team does not support required environment reviewers for private repositories. Approval is therefore enforced through the protected PR process.

## Foundation Deployment

The proposed Terraform structure is:

| Directory | Responsibility | State key |
|---|---|---|
| bootstrap | State bucket | bootstrap/terraform.tfstate |
| foundation | IAM and OIDC | foundation/terraform.tfstate |
| platform | VPC and EKS | platform/terraform.tfstate |

The foundation configuration requires team agreement before implementation.

Initial IAM deployment must be performed by an authorised AWS administrator using temporary credentials.

Once configured, authenticate and initialise:

```bash
aws login --profile linkly
export AWS_PROFILE=linkly

cd terraform/foundation
terraform init
terraform validate
terraform plan
```

Review the plan before applying through the approved privileged deployment process.

IAM resources must remain intact during platform teardown.

## Permission Tests

| Action | Expected | Result |
|---|---|---|
| Plan role reads platform state | Allowed | Pending |
| Plan role writes platform state | Denied | Pending |
| Apply role performs approved infrastructure operation | Allowed | Pending |
| Apply role modifies its own IAM permissions | Denied | Pending |
| Apply role removes its boundary | Denied | Pending |
| Apply role passes an unauthorised role | Denied | Pending |

Initial testing uses the AWS IAM Policy Simulator, followed by runtime verification coordinated with the CI/CD owner under TEAMBRAVO-22.

## References

- [AWS Permissions Boundaries](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html)
- [AWS EKS Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-id-role.html)
- [GitHub OIDC](https://docs.github.com/en/actions/reference/security/oidc)
- [AWS IAM Policy Simulator](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_testing-policies.html)