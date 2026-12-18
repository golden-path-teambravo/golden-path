# Private S3 bucket module

Creates one private, encrypted S3 bucket for a single service. Settings that keep the bucket safe are fixed in the module and cannot be turned off by callers.

## What it creates

| Setting | Behaviour |
|---|---|
| Public access | All four S3 public access blocks on; no public ACLs or policies |
| Object ownership | Bucket owner enforced; ACLs disabled |
| Encryption | Every object encrypted at rest (SSE-S3, AES-256) |
| Transport | Bucket policy denies any request not using HTTPS |
| Versioning | On; overwritten or deleted files keep their previous version |
| Tags | The four mandatory tags on the bucket |

## Inputs

| Input | Default | Rule |
|---|---|---|
| `name` | required | 3–63 lowercase letters, numbers or hyphens, starting and ending with a letter or number; unique across AWS |
| `noncurrent_version_retention_days` | `30` | 1–365 days |
| `tags` | required | Must include non-empty `team`, `service`, `environment` and `cost-centre` |

## Data retention

- **Current files** are kept until someone deletes them. There is no automatic expiry.
- **Old versions** (from an overwrite or delete) are kept for `noncurrent_version_retention_days`, then removed permanently.
- **Unfinished uploads** are removed after 7 days.

## Deletion behaviour

- `force_destroy = false`: Terraform **cannot delete a bucket that still contains files or old versions**. The destroy fails, so nothing is lost by accident.
- To remove a bucket on purpose, a person must empty it first (including old versions) after agreeing with the owning team, then run the reviewed destroy.
- Any plan that destroys or replaces a bucket must be reviewed before apply. A changed `name` replaces the bucket, so treat a name change as a delete.

## Usage

```hcl
module "reports_bucket" {
  source = "../modules/bucket"

  name = "linkly-reports-dev-264724983119"

  tags = {
    team        = "links"
    service     = "reports"
    environment = "dev"
    cost-centre = "links"
  }
}
```