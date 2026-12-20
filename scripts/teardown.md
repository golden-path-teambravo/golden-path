# Platform Teardown and Cost Control

## Overview

Remove unused Linkly platform infrastructure between sessions to reduce AWS costs. Routine teardown preserves the IAM foundation and S3 backend so the platform can be recreated from Terraform.

| Script | Purpose |
|---|---|
| `scripts/teardown.sh` | Cleans up Kubernetes-created resources and destroys the approved Terraform platform. |
| `scripts/check-resources.sh` | Read-only inventory of AWS resources and expected IAM resources. |

Deployment order: **Bootstrap → IAM foundation → Platform → Workloads**. Teardown removes the platform in reverse dependency order, including Kubernetes cleanup before EKS and networking. IAM removal is a separate, explicitly approved operation; routine teardown never deletes IAM or bootstrap.

## AWS configuration

| Setting | Value |
|---|---|
| Account | `264724983119` |
| Region | `eu-west-2` |
| Profile | `linkly` |
| State bucket | `linkly-tfstate-264724983119-eu-west-2` |
| Bootstrap state | `bootstrap/terraform.tfstate` |
| Foundation state | `foundation/terraform.tfstate` |
| Platform state | `platform/terraform.tfstate` |

See the [Terraform README](../terraform/README.md) for backend configuration, state locking, IAM and deployment instructions.

## Prerequisites

- Use the approved configuration from `main` and repository-pinned Terraform and provider versions.
- Install Bash, AWS CLI v2, Terraform, jq and kubectl (only needed when EKS exists).
- Use authorised temporary AWS credentials and, for EKS, Kubernetes access permitting the required cleanup.
- Obtain team approval, stop concurrent Terraform operations and pause deployment pipelines and workload reconciliation. Keep storage and load balancer controllers running until cleanup completes.
- Back up required application data and make the same required platform input variables available as during deployment. Never commit credentials, sensitive variables or state.

## Run teardown

From the repository root:

```bash
export AWS_PROFILE=linkly
aws login --profile linkly
./scripts/check-resources.sh
```

Review the inventory before proceeding. The teardown script also authenticates and verifies the target account.

### Standard teardown

```bash
./scripts/teardown.sh
```

| Deployment | Behaviour |
|---|---|
| Bootstrap or IAM only, no platform state | No destruction attempted; review inventory for unmanaged resources or unexpected missing state. |
| VPC/NAT without EKS | Skip Kubernetes and proceed to the platform destroy plan and load balancer checks. |
| EKS without persistent storage | Clean up Kubernetes resources before Terraform destruction. |
| EKS with persistent storage | Stop unless storage cleanup is explicitly requested and supported. |

### Approved persistent storage deletion

```bash
./scripts/teardown.sh --delete-storage
```

Use only after the team approves permanent deletion of application data, including monitoring data. Stop workloads using PVCs before execution. Automatic cleanup supports bound EBS CSI volumes with a `Delete` reclaim policy. Retained, unsupported, unbound or actively used storage requires manual review. Do not bypass storage checks or force-remove finalizers.

### Confirmation and cleanup

1. Review the initial Terraform plan. When EKS exists, enter `DESTROY-LINKLY` to approve Kubernetes cleanup.
2. If storage exists and `--delete-storage` was supplied, review the listed PVCs and EBS volumes, then enter `DELETE-STORAGE`. The script verifies storage has not changed, deletes approved PVCs and waits for their PVs and recorded EBS volumes to disappear.
3. Ingress and LoadBalancer services are removed, and a fresh destroy plan is generated when EKS cleanup has occurred. The script checks both AWS load balancer types in each state-managed VPC every 10 seconds, for up to 60 attempts per VPC. It stops if cleanup does not complete.
4. Review the final destroy plan and enter `CONFIRM-DESTROY` to apply it. For VPC-only deployments this is the only destruction prompt. The saved plan executes without another Terraform confirmation.

Cancelling the final plan does not reverse earlier Kubernetes cleanup. If a check fails, investigate before retrying; do not blindly delete remaining resources.

## Verify remaining resources and costs

```bash
./scripts/check-resources.sh
```

The inventory checks the protected S3 bucket, current state objects, expected IAM resources and regional infrastructure. It distinguishes IAM resources recorded in Terraform state from expected absence, unexpected missing resources, unmanaged resources and API errors. An absent resource is not proof it was never deployed. Unexpected resources or failed checks return a non-zero exit status.

A successful inventory does not prove zero remaining costs. Review the output and confirm ownership of resources in the shared AWS account before any manual cleanup. Check AWS Cost Explorer separately, allowing for billing data delays.

| Deliberately retained or potentially remaining | Cost |
|---|---|
| IAM roles, policies, boundaries and GitHub OIDC | No direct IAM charge |
| Route 53 hosted zone for the project domain (foundation, once a domain is set) | Monthly hosted zone and query charges |
| S3 state, versions and requests | Storage and request charges |
| Retained EBS volumes and snapshots | Storage charges |
| ECR images and CloudWatch logs | Storage and applicable service charges |

Investigate any remaining unwanted EKS clusters, EC2 instances, NAT gateways, load balancers, public IPs, volumes or VPC endpoints. Resources outside platform state are not automatically deleted by Terraform.

## Safety and redeployment

The teardown script validates the AWS account, initialized backend, workspace, state and cluster identity; isolates its temporary files; checks the saved destroy plan for protected IAM and state bucket changes; and verifies that foundation state remains unchanged and the platform state and bucket still exist after apply. These checks do not replace team coordination or AWS access controls.

To recreate the platform, reuse the existing bootstrap and IAM foundation, initialise and plan `terraform/platform` with the approved inputs, then deploy through the approved workflow. Restore workloads and required data. If IAM was separately removed, redeploy foundation first using the approved administrator procedure.

IAM destruction is intentionally not part of this script. Any separately approved IAM removal must verify that dependent workloads, platform resources and automation no longer need the roles. Never delete the active S3 backend.

## Validation and acceptance

Before merging changes, run:

```bash
bash -n scripts/teardown.sh
bash -n scripts/check-resources.sh
shellcheck scripts/teardown.sh scripts/check-resources.sh
git diff --check
```

Use mocked AWS, Terraform and kubectl commands to test critical safety paths without touching infrastructure. Record results in PR #8. After deployment, obtain approval for a live teardown, verify remaining resources and billing, recreate the stack from Terraform and record evidence on TEAMBRAVO-23. Static checks alone do not satisfy the live acceptance criteria.

## References

- [Amazon EKS cluster deletion](https://docs.aws.amazon.com/eks/latest/userguide/delete-cluster.html)
- [Terraform apply and saved plans](https://developer.hashicorp.com/terraform/cli/commands/apply)
- [Kubernetes persistent volumes](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)
