# Service resource manifests

Each file here sets up the AWS infrastructure for one approved service: its ECR
repository and image publishing role always, plus an optional SQS queue and/or
private S3 bucket. The file name is the service name, for example `orders.json`.

Manifests are written by `scripts/provisioning/resource_request.py` and arrive
in their own pull request (`feat/resource-request-<service>`). Do not edit them
by hand: Terraform checks every manifest again and the plan fails if one is
invalid.

```json
{
  "github_repository": "golden-path-teambravo@363236741/orders@1507000001",
  "team": "links",
  "environments": ["dev", "prod"],
  "queue": true,
  "bucket": false,
  "request_issue": 123
}
```

| Field | Rule |
| --- | --- |
| `github_repository` | The service's own repository, `golden-path-teambravo@363236741/<service>@<repository id>`; only it may publish images |
| `team` | One of accounts, analytics, growth, integrations, links, mobile |
| `environments` | Exactly `["dev"]` or `["dev", "prod"]` |
| `queue`, `bucket` | Booleans; both may be `false` for an image-only service |
| `request_issue` | The approved request issue number in golden-path |

No other fields are allowed.

## What each service gets

| Resource | Name |
| --- | --- |
| ECR repository | `linkly/<service>`, immutable tags, untagged images expire after 7 days |
| Publishing role | `linkly-ecr-publish-<service>`, trusting only `github_repository` from its `ecr-<service>` environment, with the `linkly-ecr-publish-boundary` boundary |

## What each environment gets (only with a queue or bucket)

| Resource | Name |
| --- | --- |
| Queue (if requested) | `linkly-<service>-<env>`, with `linkly-<service>-<env>-dlq` |
| Bucket (if requested) | `linkly-<service>-<env>-<account-id>` |
| Role | `linkly-svc-<service>-<env>`, with the `linkly-svc-boundary` boundary |
| Pod Identity association | Namespace `<team>-<env>`, service account as rendered by the shared chart |

The role can use only its own environment's queue and bucket. It has no access
to the dead-letter queue or to any other service's resources.

The service account is `<service>-service`, or `<service>` when the name
already contains `service`, matching the shared Helm chart's fullname helper
for a release named after the service.

## Names

- Service names are 3 to 40 characters. With a bucket they must be at most 38,
  so that the bucket name fits S3's 63-character limit. Names are never
  truncated.
- Reserved names: `access-test`, `argocd`, `default`, `golden-path`,
  `golden-path-gitops`, `hello-worker`, `linkly`, `platform`, and anything
  starting with `aws-`, `kube-` or `linkly-`.
- Two services may not resolve to the same service account in one namespace.

## Applying

The plan runs on the pull request. After merge, `terraform-resources.yml`
applies once the PR has an independent approval on its final commit. Pod
Identity associations need the EKS cluster, so merge PRs that request a queue
or bucket only during an agreed testing window when EKS is running. An
image-only service (no queue or bucket) does not touch EKS.

## Temporary access tests

Access-test infrastructure is disabled by default. Set `enable_access_test_resources = true` only for a scheduled live acceptance test with a running EKS cluster. Return it to `false` and apply after testing; empty the test bucket first if it contains objects or old versions. These fixtures are separate from requested service manifests.
