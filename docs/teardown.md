# Foundation Teardown and Cost Control

## Overview

The teardown process removes unused AWS foundation resources between working sessions to reduce costs while protecting Terraform state.

- `teardown.sh` removes the running foundation safely.
- `check-resources.sh` checks for remaining AWS resources that may generate costs.

## Prerequisites

- AWS CLI v2
- Terraform (version specified in `.terraform-version`)
- kubectl
- jq
- Bash
- Appropriate AWS IAM and Kubernetes permissions

## Setup

From the repository root, make both scripts executable:

```bash
chmod +x scripts/teardown.sh
chmod +x scripts/check-resources.sh
```

Configure your AWS profile:

```bash
export AWS_PROFILE=linkly
```

Replace `linkly` with your own AWS profile name if different.

## Running the Teardown

Before running teardown, notify the team, pause deployment workflows and ensure application data can safely be removed.

```bash
./scripts/teardown.sh <eks-cluster-name>
```

The script:

1. Authenticates the user through AWS browser login.
2. Verifies the AWS account and target infrastructure.
3. Requests confirmation before destructive operations.
4. Removes Kubernetes ingress and LoadBalancer services.
5. Checks for remaining load balancers and persistent volumes.
6. Generates a Terraform destroy plan for review.
7. Destroys the platform infrastructure following approval.
8. Verifies that the Terraform state bucket remains accessible.

The bootstrap stack is excluded from destruction.

## Checking Remaining Resources

Authenticate with AWS:

```bash
aws login --profile "$AWS_PROFILE"
```

Run:

```bash
./scripts/check-resources.sh
```

This read-only script checks for remaining EKS clusters, EC2 instances, NAT gateways, load balancers, Elastic IPs, EBS volumes, snapshots, VPC endpoints, ECR repositories and CloudWatch logs.

Review the output and confirm that no unwanted billable resources remain.

## Retained Resources and Costs

| Resource | Reason | Remaining cost |
|---|---|---|
| Terraform state bucket | Preserve infrastructure state | S3 storage, versions and requests |
| Bootstrap IAM roles and policies | Support future deployments | No direct charge |
| GitHub OIDC provider | CI/CD authentication | No direct charge |
| Permissions boundaries | Maintain security controls | No direct charge |
| Default VPC | Existing account infrastructure | No direct VPC charge |

Any retained application storage, container images, snapshots or logs may incur additional charges.

Use AWS Cost Explorer to review actual costs and [AWS S3 pricing](https://aws.amazon.com/s3/pricing/) for state storage charges.

## Security Controls

- Browser-based authentication with temporary credentials.
- AWS account and cluster verification.
- Explicit destruction confirmation.
- Terraform destroy plan review.
- State bucket protection and state locking.
- Immediate termination when critical commands fail.
- No hardcoded credentials.

## Recreating the Foundation

Use the latest approved configuration from `main`.

Authenticate with AWS and initialise Terraform:

```bash
aws login --profile "$AWS_PROFILE"

cd terraform/platform
terraform init
terraform plan
```

Review the plan and recreate the foundation using the team's approved Terraform apply workflow.

## References

- [AWS EKS cluster deletion](https://docs.aws.amazon.com/eks/latest/userguide/delete-cluster.html)
- [Terraform destroy](https://developer.hashicorp.com/terraform/cli/commands/destroy)
- [Terraform lifecycle protection](https://developer.hashicorp.com/terraform/language/meta-arguments/lifecycle)# Foundation Teardown and Cost Control

## Overview

The teardown process removes unused AWS foundation resources between working sessions to reduce costs while protecting Terraform state.

- `teardown.sh` removes the running foundation safely.
- `check-resources.sh` checks for remaining AWS resources that may generate costs.

## Prerequisites

- AWS CLI v2
- Terraform (version specified in `.terraform-version`)
- kubectl
- jq
- Bash
- Appropriate AWS IAM and Kubernetes permissions

## Setup

From the repository root, make both scripts executable:

```bash
chmod +x scripts/teardown.sh
chmod +x scripts/check-resources.sh
```

Configure your AWS profile:

```bash
export AWS_PROFILE=linkly
```

Replace `linkly` with your own AWS profile name if different.

## Running the Teardown

Before running teardown, notify the team, pause deployment workflows and ensure application data can safely be removed.

```bash
./scripts/teardown.sh <eks-cluster-name>
```

The script:

1. Authenticates the user through AWS browser login.
2. Verifies the AWS account and target infrastructure.
3. Requests confirmation before destructive operations.
4. Removes Kubernetes ingress and LoadBalancer services.
5. Checks for remaining load balancers and persistent volumes.
6. Generates a Terraform destroy plan for review.
7. Destroys the platform infrastructure following approval.
8. Verifies that the Terraform state bucket remains accessible.

The bootstrap stack is excluded from destruction.

## Checking Remaining Resources

Authenticate with AWS:

```bash
aws login --profile "$AWS_PROFILE"
```

Run:

```bash
./scripts/check-resources.sh
```

This read-only script checks for remaining EKS clusters, EC2 instances, NAT gateways, load balancers, Elastic IPs, EBS volumes, snapshots, VPC endpoints, ECR repositories and CloudWatch logs.

Review the output and confirm that no unwanted billable resources remain.

## Retained Resources and Costs

| Resource | Reason | Remaining cost |
|---|---|---|
| Terraform state bucket | Preserve infrastructure state | S3 storage, versions and requests |
| Bootstrap IAM roles and policies | Support future deployments | No direct charge |
| GitHub OIDC provider | CI/CD authentication | No direct charge |
| Permissions boundaries | Maintain security controls | No direct charge |
| Default VPC | Existing account infrastructure | No direct VPC charge |

Any retained application storage, container images, snapshots or logs may incur additional charges.

Use AWS Cost Explorer to review actual costs and [AWS S3 pricing](https://aws.amazon.com/s3/pricing/) for state storage charges.

## Security Controls

- Browser-based authentication with temporary credentials.
- AWS account and cluster verification.
- Explicit destruction confirmation.
- Terraform destroy plan review.
- State bucket protection and state locking.
- Immediate termination when critical commands fail.
- No hardcoded credentials.

## Recreating the Foundation

Use the latest approved configuration from `main`.

Authenticate with AWS and initialise Terraform:

```bash
aws login --profile "$AWS_PROFILE"

cd terraform/platform
terraform init
terraform plan
```

Review the plan and recreate the foundation using the team's approved Terraform apply workflow.

## References

- [AWS EKS cluster deletion](https://docs.aws.amazon.com/eks/latest/userguide/delete-cluster.html)
- [Terraform destroy](https://developer.hashicorp.com/terraform/cli/commands/destroy)
- [Terraform lifecycle protection](https://developer.hashicorp.com/terraform/language/meta-arguments/lifecycle)