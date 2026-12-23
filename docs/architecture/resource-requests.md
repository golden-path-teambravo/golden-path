# Service resource requests

How an approved service request becomes the service's AWS infrastructure: its
ECR repository and image publishing role always, plus an optional SQS queue,
private S3 bucket and scoped Pod Identity role. One reviewed pull request and
the Resources pipeline set all of it up, so a new service needs no Foundation
apply (TEAMBRAVO-109).

## Flow

1. `service_request.py` validates the request issue and prints the normalised
   configuration.
2. `resource_request.py` turns the configuration and the new service
   repository's immutable ID into `terraform/resources/services/<service>.json`.
   Every request produces a manifest; `queue` and `bucket` are false when
   no SQS/S3 was requested.
3. `propose_resource_request.sh` opens (or reuses) one pull request on
   `feat/resource-request-<service>` containing only that manifest. It records
   `resource_request_created` in the request's progress comment only after it
   has checked the pull request and the manifest.
4. `terraform-resources.yml` plans on the pull request and applies after merge,
   once the approval check passes.

Steps 2 and 3 run in the resource job after repository setup, for every
request. `propose_resource_request.sh` uses two tokens (#80): `PR_TOKEN`, the scoped
`linkly-platform-requests` App token, for Git and pull request operations;
`GH_TOKEN`, the workflow token, for progress reads and writes trusted as
`github-actions[bot]`. `/retry` reuses existing progress and the resource PR.
The approval-range gate below prevents a later apply bypassing an earlier
refused resource change.

## Manifests and Terraform

`terraform/resources/services.tf` reads every manifest and reuses the
existing `queue`, `bucket` and `service-access` modules. Each environment gets
its own queue, bucket and role. Roles get only their own environment's main
queue and bucket, never a dead-letter queue. The access-test resources in
`main.tf` are unchanged and keep their addresses.

Terraform checks every manifest again, independently of the Python generator.
Malformed JSON, unknown, missing or repeated fields, wrong types, invalid
teams, environments, service names or issue numbers, empty resource
selections, reserved names, over-long bucket service names, unexpected files
and service-account collisions all fail the plan. Values are compared by their
JSON encoding, so `"true"` or `"123"` is rejected rather than converted.

### Names

| Resource | Name | Limit |
| --- | --- | --- |
| Queue | `linkly-<service>-<env>` (dead-letter: `-dlq`) | 80 |
| Bucket | `linkly-<service>-<env>-<account-id>` | 63 |
| Role | `linkly-svc-<service>-<env>` | 64 |
| Role policy | `linkly-svc-<service>-<env>-access` | 128 |
| Service account | `<service>-service`, or `<service>` if it contains `service` | 63 |

Service names are 3 to 40 characters, and at most 38 when a bucket is
requested, because a 39-character name would make a 64-character bucket name.
Names are never truncated. The longest names are tested: 38 characters with a
bucket, 40 for a queue only.

Bucket names start with `linkly-` and end with the account ID, so they cannot
match S3's reserved prefixes (`xn--`, `sthree-`, `amzn-s3-demo-`) or suffixes
(`-s3alias`, `--ol-s3`, `.mrap`, `--x-s3`, `--table-s3`). The account ID makes
a clash with another AWS account's bucket very unlikely, but S3 names are
global: if a name is taken, the apply fails and nothing else is changed.

Service names are unique across squads because each service is also a
repository in the organisation, and repository creation refuses a name that
belongs to another request. `access-test` and `hello-worker` own identities
outside the manifests and are reserved.

### Service accounts

The shared chart's `service.fullname` helper uses the release name alone when
it contains the chart name `service`, otherwise `<release>-service`. The
ApplicationSets name each release after its service directory
(`releaseName: "{{ .path.basename }}"`), and generated values set no name
overrides. `tests/provisioning/test_service_account_names.sh` renders the chart
for the cases in `terraform/resources/tests/fixtures/service-account-names.json`
and compares the result with the Terraform and Python rules.

Because of this rule, `payments` and `payments-service` in one squad would
both render `payments-service`. Terraform refuses such manifests, and the
GitOps checks already refuse the duplicate Kubernetes resources.

## Independent approval

The apply job runs `scripts/verify-resource-approval.sh` (#76). It finds the
merged pull request whose merge commit is the commit being applied, and
requires an approval on that pull request's final commit from a member of
`SERVICE_REQUEST_APPROVERS` who is not the pull request author, a commit author
or committer, or the requester of any service manifest the pull request
changed. The requester is read from the API for the `request_issue` in the
merged manifest, never from editable text. Each reviewer's latest decisive
review counts, and approvals on earlier commits do not.

### Earlier refused applies

Before applying, `resource_approval_range.py` finds the last successful
**Resources Apply job** on main, not a PR plan or a run whose apply was
skipped. It checks every resource-changing first-parent commit after that
baseline with the existing independent-review check, as well as the current
head. A later approved PR cannot carry an earlier unapproved manifest into
an apply. API errors, missing history, a non-ancestor baseline or no successful
baseline stop deployment. The apply checkout therefore fetches full history.
The search is deliberately bounded to the latest 100 successful workflow
runs; if no apply baseline is found, stop for administrator investigation.

## Ticket 78: exposing the resources to the service (PR C)

`gitops_values.py` now includes these settings. For a service whose manifest requests a
queue or bucket, each environment's values gain:

```yaml
env:
  - name: AWS_REGION
    value: eu-west-2
  - name: QUEUE_URL
    value: https://sqs.eu-west-2.amazonaws.com/<account-id>/linkly-<service>-<env>
  - name: BUCKET_NAME
    value: linkly-<service>-<env>-<account-id>
```

The account ID is taken from the validated ECR repository URL that
`gitops_values.py` already checks. These values are names, not secrets.
Credentials come only from EKS Pod Identity: the agent provides them to pods
using the associated service account. No IRSA annotations, access keys or
Secrets are added.

### Ordering

A worker must not be deployed before its queue and Pod Identity association
exist. The worker template reads `QUEUE_URL` at startup, and a pod started
before its association exists gets no credentials until it is restarted. Image sync and the reusable initial-values workflow both check
`resource_readiness.py` before opening the initial GitOps PR. They require the
recorded resource PR to be merged, its only changed file to be the exact
expected manifest, and a successful **Resources Apply job** at that merge
commit or a descendant containing the same manifest. A successful plan or
skipped/failed apply does not count. API errors fail closed. Scheduled sync
waits while resources are pending; run it manually after apply to continue.

The live acceptance test is still required: from the generated worker, read a
message from its own queue, verify another service/environment is denied,
and check the Pod Identity association and projected credentials. Historical
workflow success cannot prove that an administrator has not subsequently
deleted a queue or recreated the cluster. Repeat Resources Apply after a
cluster rebuild before admitting workers; remove/recreate existing worker pods
after restoring their associations if credentials were not injected.

## Decisions

- Authentication for automation: resource PRs are opened with the existing
  `linkly-platform-requests` App (#80). No new App is
  needed. Tests use a mock.
- The current Go worker template needs a queue: `resource_request.py` rejects
  a Go worker request without one. Other or future worker types are not
  assumed to need SQS. Repository setup validates this contract before creating
  a repository or publishing starter code.
- Resource pull requests are merged only during an agreed testing window when
  EKS is running, because Pod Identity associations need the cluster.

## ECR in the Resources pipeline (TEAMBRAVO-109)

- `terraform/resources/service_publishing.tf` creates, for every valid
  manifest, the `linkly/<service>` ECR repository (immutable tags, untagged
  images expire after 7 days) and the `linkly-ecr-publish-<service>` role.
- The role trusts only `github_repository` from the manifest, from its
  main-only `ecr-<service>` GitHub environment, and may push only to its own
  repository. Terraform and `resource_request.py` both reject a repository
  outside the organisation or named after another service.
- The Resources pipeline may create publishing roles only with the
  `linkly-ecr-publish-boundary` attached, which allows nothing beyond pushing
  to `linkly/*` repositories (`terraform/modules/iam/ecr_publish_boundary.tf`).
  Shared IAM, OIDC and the boundaries stay in Foundation.
- A service without SQS/S3 creates no Pod Identity association, so its
  infrastructure PR can be applied while EKS is down.
- Platform teardown destroys only the platform state, so service ECR
  repositories and their images survive it.
- The test repositories from before this change (`test-service`, `test-web`,
  `eid-python-demo`) were deleted rather than migrated between states; new
  test services are created through the combined pipeline.

## Continuing a request after Resources Apply (TEAMBRAVO-112)

A new service repository's first CI run cannot publish: its ECR repository and
publishing role only exist once its infrastructure PR is merged and applied.
The request now carries on by itself instead of waiting for a person:

1. The service templates publish only when the repository variable
   `PUBLISH_READY` is `true`, so the starter code's first run builds, tests and
   scans, skips publishing and passes.
2. After a successful Resources Apply, the **Continue Service Requests** job in
   `terraform-resources.yml` runs `scripts/provisioning/continue_requests.py`.
   For every manifest on the applied commit whose request has not yet been
   continued, it checks the service repository still matches the manifest's
   immutable `github_repository`, sets `PUBLISH_READY=true`, starts the
   repository's CI on `main` (`workflow_dispatch`), and records
   `infrastructure_applied` (the apply run) in the request's progress.
3. CI publishes the first image; Sync Service Images then proposes the initial
   GitOps values as before.

The job uses the `linkly-repo-publisher` App, scoped to the applied service
repositories with Actions and Variables write only. Progress and status are
written with the workflow token. Requests already continued, or whose image is
already published, are skipped, so a manual run of Terraform Resources from
`main` retries only what failed. The independent-approval and permissions
boundary checks on the apply itself are unchanged.
