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
- Obtain team approval, stop concurrent Terraform operations and pause deployment pipelines. Once every confirmation has been given, the script records the replica counts of the Argo CD application and ApplicationSet controllers and scales them to 0, so nothing recreates Ingresses, Services or claims while they are deleted. Storage and load balancer controllers keep running until cleanup completes.
- Back up required application data. Never commit credentials, sensitive variables or state.
- Export the platform variables that have no default, with the values used for deployment. Today that is only `public_access_cidrs`, taken from the repository variable `EKS_PUBLIC_ACCESS_CIDRS` (CI sets it the same way). Terraform needs it even to plan a destroy. The script checks it before signing in: it must be a JSON list of unique IPv4 `/32` CIDRs. The value is never printed, and the script does not read it from state.

## Run teardown

From the repository root:

```bash
export AWS_PROFILE=linkly
aws login --profile linkly
./scripts/check-resources.sh
```

Review the inventory before proceeding. The teardown script also authenticates and verifies the target account.

### AWS credentials during teardown

`aws login` credentials last 15 minutes; the AWS CLI refreshes them from the login session until the session itself ends (its length is set by the account's sign-in settings). During the authentication-expiry incident, Terraform's credentials expired part-way through a run. Teardown therefore no longer lets Terraform read the `linkly` profile directly:

- It writes a private copy of your AWS config with a `teardown-terraform` profile whose `credential_process` is `aws configure export-credentials --profile linkly --format process`. Terraform asks the CLI for credentials whenever its current ones are about to expire, so the CLI is the only program that refreshes the session. Your own config file is not changed.
- Before `terraform init`, it checks that this path returns credentials for account `264724983119`. If not, it stops and asks you to run `aws login --profile linkly`.
- There is no fixed time limit: a run can take as long as the login session lasts. Start teardown with a fresh `aws login` (the script runs it).
- If `terraform plan` or `apply` stops part-way, the script prints recovery steps: sign in again, check the state and lock with the [state recovery runbook](../docs/runbooks/terraform-state-recovery.md) (never force-unlock or push `errored.tfstate` without following it), then rerun teardown, which plans again from the current state.

A live run longer than 15 minutes is still needed to confirm the refresh works end to end (see the platform integration checklist).

### Standard teardown

```bash
# Paste the value of the EKS_PUBLIC_ACCESS_CIDRS repository variable; read -s keeps it off the screen and out of shell history.
read -rs TF_VAR_public_access_cidrs && export TF_VAR_public_access_cidrs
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

All confirmations are collected before anything is paused or deleted. Cancelling at any prompt leaves the platform exactly as it was.

1. Review the Terraform destroy plan. When EKS exists, enter `DESTROY-LINKLY` to approve Kubernetes cleanup.
2. If storage exists and `--delete-storage` was supplied, review the listed PVCs and EBS volumes, then enter `DELETE-STORAGE`.
3. Enter `CONFIRM-DESTROY` to approve applying the reviewed plan. For VPC-only deployments this is the only prompt.
4. The script records the Argo CD controller replica counts and scales the controllers to 0. If they do not stop, or a check fails before anything is deleted, the script restores the recorded counts and exits.
5. Approved storage is rechecked and deleted; the script waits for the PVs and recorded EBS volumes to disappear.
6. Ingress and LoadBalancer services are removed while the AWS Load Balancer Controller is still running, so it deletes the shared Traefik NLB, its target groups and its security groups. The script checks each state-managed VPC every 10 seconds, for up to 60 attempts, until no load balancers (both types), target groups or security groups tagged `elbv2.k8s.aws/cluster` remain. It only reads AWS here and stops if cleanup does not complete; leftover controller security groups would otherwise block the VPC deletion.
7. When EKS cleanup has run, Terraform plans again. The saved plan is applied only if it deletes exactly the resources approved in step 3; otherwise the script stops without applying.

Once deletion has started (step 5 or 6), a failure leaves Argo CD paused on purpose: restarting reconciliation could recreate a half-removed load balancer. The script prints the recorded replica counts so the team can restore them deliberately after deciding whether to finish or abandon the teardown. If a check fails, investigate before retrying; do not blindly delete remaining resources.

## Verify remaining resources and costs

```bash
./scripts/check-resources.sh
```

The inventory checks the protected S3 bucket, current state objects, expected IAM resources and regional infrastructure. It distinguishes IAM resources recorded in Terraform state from expected absence, unexpected missing resources, unmanaged resources and API errors. An absent resource is not proof it was never deployed. Unexpected resources or failed checks return a non-zero exit status.

A successful inventory does not prove zero remaining costs. Review the output and confirm ownership of resources in the shared AWS account before any manual cleanup. Check AWS Cost Explorer separately, allowing for billing data delays.

| Deliberately retained or potentially remaining | Cost |
|---|---|
| IAM roles, policies, boundaries and GitHub OIDC | No direct IAM charge |
| Route 53 hosted zone for `project-hub.click` (foundation) | Monthly hosted zone and query charges |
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
tests/teardown/test_teardown.sh .   # needs jq; fake aws, terraform and kubectl
git diff --check
```

Use mocked AWS, Terraform and kubectl commands to test critical safety paths without touching infrastructure. Record results in PR #8. After deployment, obtain approval for a live teardown, verify remaining resources and billing, recreate the stack from Terraform and record evidence on TEAMBRAVO-23. Static checks alone do not satisfy the live acceptance criteria.

## References

- [Amazon EKS cluster deletion](https://docs.aws.amazon.com/eks/latest/userguide/delete-cluster.html)
- [Terraform apply and saved plans](https://developer.hashicorp.com/terraform/cli/commands/apply)
- [Kubernetes persistent volumes](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)
