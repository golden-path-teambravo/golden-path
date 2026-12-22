# Test optional AWS resources end to end

Use a dedicated dev service during an agreed testing window with EKS running.
Do not use production queues or the Terraform state bucket for these tests.

1. Submit a Go worker request with **SQS queue** selected. Optionally select S3.
   Another authorised person approves it; the requester cannot self-approve.
2. Confirm repository setup and the ECR PR finish, then one resource PR opens
   with only `terraform/resources/services/<service>.json`. Check the status
   comment links it. Repeat `/retry` and confirm the same PR is reused.
3. Review both infrastructure PRs. Merge/apply foundation for ECR using the
   existing administrator process; merge the independently approved resource
   PR and wait for **Resources Apply**. Keep EKS running during that apply.
4. Publish an accepted image. Before resource apply completes, image sync must
   report `waiting for Resources Apply` and create no initial GitOps PR.
5. After Resources Apply succeeds, run Sync Service Images. The GitOps PR
   must contain distinct dev/prod resource names when both were requested,
   `AWS_REGION`, `QUEUE_URL` and/or `BUCKET_NAME`, with no AWS keys or IRSA
   annotations. The worker has no Service, Ingress, HTTP port or HTTP probes.
6. Independently approve/merge the GitOps PR. Confirm Argo CD is Synced/Healthy,
   the worker is Ready, the Pod Identity service account matches the Terraform
   association, and a test message is processed. For S3, use the service's own
   bucket for put/get/delete through its service account; the starter worker
   does not itself implement S3 operations.
7. Confirm access to another service/environment is denied. A web request
   without extra AWS resources must still deploy without waiting for Resources
   Apply and must not produce a resource PR or AWS-related app settings.
8. Record issue, service repo, infrastructure PRs, apply run and GitOps PR links,
   plus live access-test output. Delete test messages and all object versions
   before any later bucket cleanup. Cleanup must follow reviewed Terraform
   changes, not manual state removal.

## Approval recovery regression

In a dedicated test setup, merge a resource PR whose independent approval is
missing, and verify apply refuses it. A later approved resource PR must also
refuse to apply while the earlier change lacks the required approval. Restore
approval/revert the change through reviewed work; do not bypass the gate.

## Existing requests

For a previously approved request that selected resources but has no resource
PR, an independent approver can use `/retry` after this integration is merged.
The existing repository and ECR PR are reused. This change does not overwrite
GitOps values already on main: if that service was deployed before resources
were connected, add its settings in a separate reviewed GitOps PR after its
resource apply succeeds.
