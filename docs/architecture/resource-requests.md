# Service resource requests

How an approved service request becomes an SQS queue, a private S3 bucket
and a scoped Pod Identity role, and what still has to change before this runs
automatically.

## Flow

1. `service_request.py` validates the request issue and prints the normalised
   configuration.
2. `resource_request.py` turns the configuration into
   `terraform/resources/services/<service>.json`. A request without AWS
   resources produces no manifest and no pull request.
3. `propose_resource_request.sh` opens (or reuses) one pull request on
   `feat/resource-request-<service>` containing only that manifest. It records
   `resource_request_created` in the request's progress comment only after it
   has checked the pull request and the manifest.
4. `terraform-resources.yml` plans on the pull request and applies after merge,
   once the approval check passes.

Steps 2 and 3 exist as standalone scripts. They are not yet called from the
request workflow: that needs a GitHub App token and the approval correction
below (PR B).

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

## Approval gap in terraform-resources.yml

The apply job runs only for changes merged through a pull request with an
approval on the final commit from someone other than the **pull request
author**. When automation opens the pull request, the author is the
automation's bot account. Nothing excludes the person who **filed the service
request**, so the requester could approve the infrastructure for their own
request. CODEOWNERS alone does not close this gap.

Further gaps on the same path:

- Any reviewer counts. Approvals are not limited to authorised approvers.
- People who pushed commits to the pull request branch are not excluded.
- A manual run (`workflow_dispatch`) checks only the pull request of the
  commit at the head of `main`. If an earlier resource change was never
  applied, for example because `main` moved on, a later unrelated pull request
  with any independent approval would let the recovery run apply it.

This is not changed here. The correction below is a proposal to agree with
Rowaida before automated resource pull requests are enabled.

### Proposed correction

1. **Trusted requester.** Read `request_issue` from the merged manifest
   (`git show <merge commit>:terraform/resources/services/<service>.json`),
   never from editable issue text, pull request text or a branch name. Take the
   requester from the GitHub API (`GET /repos/{repo}/issues/{n}`, field
   `user.login`). A username written in the issue body or pull request body is
   never trusted.
2. **Matching request.** Check that the issue is in golden-path, is a service
   request, was approved by an authorised approver, and that re-validating its
   body gives the configuration whose digest is recorded as
   `request_validated`. The manifest's team, environments, queue and bucket
   must match that configuration.
3. **Exclusions.** Exclude the requester, the pull request author, and every
   author, committer and pusher of the pull request's commits.
4. **Authorised approval.** Require an approval on the final commit from a
   member of the agreed approver set (for example
   `SERVICE_REQUEST_APPROVERS`, or a team checked through the API).
5. **Review state.** Use each reviewer's latest review. A later dismissal or
   change request cancels an approval. Approvals on earlier commits do not
   count.
6. **Recovery paths.** A manual run must verify every resource change since
   the last successful apply, not only the head commit. Two options: record the
   last applied commit and check every merged pull request that touched
   `terraform/resources/**` since then, or refuse a manual run unless the head
   commit's pull request is the only unapplied resource change.
7. **Manifest pull requests.** For pull requests that add a manifest, also
   check that the merged diff is exactly one manifest and that its
   `request_issue` is the one verified above.

## Ticket 78: exposing the resources to the service (PR C)

PR C extends `gitops_values.py`. For a service whose manifest requests a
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
before its association exists gets no credentials until it is restarted. PR C
must therefore open the GitOps pull request only after the resource pull
request is merged **and** the resource apply for its merge commit has
succeeded.

## Decisions

- Authentication for automation: a dedicated GitHub App installed only on
  golden-path, with Contents and Pull requests read/write and Metadata read,
  and no Workflows or Administration permission. Creating it needs separate
  organisation-owner approval. Tests use a mock.
- The current Go worker template needs a queue: `resource_request.py` rejects
  a Go worker request without one. Other or future worker types are not
  assumed to need SQS. Adding this check to the request form validation is to
  be agreed with Marwa and Rowaida.
- Resource pull requests are merged only during an agreed testing window when
  EKS is running, because Pod Identity associations need the cluster.
