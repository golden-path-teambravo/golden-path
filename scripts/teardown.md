# Platform Teardown and Cost Control

## Overview

The teardown process removes unused Linkly platform infrastructure between working sessions to reduce AWS costs while preserving the resources required for redeployment.

It supports both complete platform deployments and partial deployments where only networking infrastructure exists.

## Scripts

| Script | Purpose |
|---|---|
| `scripts/teardown.sh` | Safely destroys platform infrastructure and cleans up Kubernetes-created resources. |
| `scripts/check-resources.sh` | Performs a read-only inventory of remaining AWS resources. |

## Infrastructure Lifecycle

```text
Bootstrap → Foundation → Platform → Workloads → Teardown
```

Teardown targets only the platform infrastructure. The bootstrap and IAM foundation configurations are retained.

| Destroyed | Retained |
|---|---|
| VPC and networking resources | S3 state bucket |
| Regional NAT gateway | Terraform state files |
| EKS cluster and worker nodes | IAM roles and policies |
| Kubernetes ingress and load balancers | Permissions boundaries |
| Approved persistent storage | GitHub OIDC provider |

See the [Terraform documentation](../terraform/README.md) for infrastructure architecture and dependencies.

## Prerequisites

The operator requires:

- AWS CLI v2
- Terraform using the repository's approved version
- Bash and jq
- kubectl when EKS is deployed
- Authorised AWS and Kubernetes access

Before teardown:

- Use the latest approved configuration from `main`.
- Obtain team approval and notify active users.
- Pause deployment pipelines and workload reconciliation.
- Back up any application data that must be retained.
- Keep load balancer and EBS CSI controllers running until cleanup completes.
- Ensure the required platform Terraform variables are available.

## AWS Configuration

| Setting | Value |
|---|---|
| AWS account | `264724983119` |
| Region | `eu-west-2` |
| AWS profile | `linkly` |
| State bucket | `linkly-tfstate-264724983119-eu-west-2` |
| Platform state | `platform/terraform.tfstate` |
| Foundation state | `foundation/terraform.tfstate` |

Run all commands from the repository root.

```bash
export AWS_PROFILE=linkly
chmod +x scripts/teardown.sh scripts/check-resources.sh
```

## Running the Teardown

### 1. Check Existing Resources

Authenticate with AWS and review the running infrastructure:

```bash
aws login --profile linkly
./scripts/check-resources.sh
```

### 2. Choose the Teardown Mode

**Standard teardown:**

```bash
./scripts/teardown.sh
```

The script automatically detects the EKS cluster from Terraform state.

If no cluster exists, Kubernetes cleanup is skipped and the script proceeds to the Terraform destroy plan. This allows VPC and NAT gateway resources to be removed independently of EKS.

**Teardown with persistent storage:**

```bash
./scripts/teardown.sh --delete-storage
```

Use this option when the team has approved permanent deletion of application data, including storage used by Prometheus and Alertmanager.

Workloads using persistent storage must be stopped before running the script.

Automatic storage cleanup supports bound EBS CSI volumes with a `Delete` reclaim policy. Retained, unsupported or actively used volumes require manual review.

### 3. Approve Kubernetes Cleanup

When EKS exists, review the initial destroy plan and type:

```text
DESTROY-LINKLY
```

The script removes Kubernetes ingress and LoadBalancer services.

If persistent storage deletion has been requested, an additional confirmation is required:

```text
DELETE-STORAGE
```

The script deletes the approved persistent volume claims and verifies that the corresponding persistent volumes and EBS volumes have been removed.

### 4. Approve Terraform Destruction

Review the final Terraform destroy plan and type:

```text
CONFIRM-DESTROY
```

Terraform destroys the platform infrastructure while protecting the S3 backend and IAM foundation.

For VPC-only deployments, this is the only destruction confirmation required.

Cancelling at this stage does not restore Kubernetes resources or data already removed during cleanup.

### 5. Verify Remaining Resources

```bash
./scripts/check-resources.sh
```

Review the inventory to confirm that unwanted platform resources have been removed and that the IAM foundation and Terraform state remain intact.

Investigate unexpected resources before deleting anything manually.

## Safety Controls

The teardown script includes:

- AWS account and region verification.
- Terraform backend, state and workspace verification.
- Automatic EKS cluster detection.
- Explicit confirmation before destructive operations.
- Persistent storage approval and deletion verification.
- Checks for remaining AWS load balancers.
- Destroy plan checks protecting IAM and the state bucket.
- Foundation state verification before and after teardown.
- Immediate termination when critical checks fail.

The script uses temporary AWS credentials and does not store permanent access keys.

## Recreating the Platform

The bootstrap and IAM foundation do not need to be redeployed after routine teardown.

```bash
aws login --profile linkly
terraform -chdir=terraform/platform init
terraform -chdir=terraform/platform validate
terraform -chdir=terraform/platform plan
```

Review the plan and deploy through the approved GitHub Actions workflow.

Restore the required Kubernetes workloads, monitoring services and application data before resuming normal operations.

## Remaining AWS Costs

Teardown reduces infrastructure costs but does not guarantee zero AWS charges.

| Retained resource | Potential cost |
|---|---|
| S3 Terraform state and historical versions | Storage and requests |
| IAM roles, policies and OIDC | No direct charge |
| Retained EBS volumes and snapshots | Storage |
| ECR images | Storage |
| CloudWatch logs | Storage and ingestion |

Use `check-resources.sh` and AWS Cost Explorer to investigate remaining resources and actual charges.

The resource inventory is not a complete billing report.

## References

- [AWS EKS Cluster Deletion](https://docs.aws.amazon.com/eks/latest/userguide/delete-cluster.html)
- [Terraform Destroy](https://developer.hashicorp.com/terraform/cli/commands/destroy)
- [Kubernetes Persistent Volumes](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)
- [AWS Cost Explorer](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/)
