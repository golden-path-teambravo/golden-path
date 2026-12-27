# Slack Webhook Recovery

Implements [TEAMBRAVO-126](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-126/).

## Architecture

AWS Secrets Manager is the persistent source of truth for Slack
webhook credentials used by Alertmanager.

The Terraform foundation manages the secret resource and dedicated
IAM reader role. Secret values are populated separately by an
authorised administrator.

The platform bootstrap retrieves and validates all seven webhook
values before modifying the cluster, then reconciles the
`monitoring/slack-webhooks` Kubernetes Secret before deploying
the monitoring Application.

| Component | Name |
|---|---|
| AWS Secrets Manager secret | `linkly/monitoring/slack-webhooks` |
| IAM reader role | `linkly-slack-webhook-reader-role` |
| AWS CLI reader profile | `linkly-slack-webhook-reader` |
| Kubernetes namespace | `monitoring` |
| Kubernetes Secret | `slack-webhooks` |
| AWS region | `eu-west-2` |

Routine platform teardown preserves the foundation stack and
the Secrets Manager secret.

## Permissions

The reader role trusts the configured `AccountFullAccessRole`
and grants `secretsmanager:GetSecretValue` on the exact webhook
secret ARN.

The reader role cannot modify the secret or retrieve other
secrets through its identity policy.

An authorised administrator remains responsible for initial
credential population, updates and rollback.

The bootstrap uses the dedicated reader profile for retrieval
and the existing administrator identity for Kubernetes operations.

## Initial setup

1. Merge the independently reviewed implementation.
2. Apply Terraform foundation using the approved administrator
   deployment procedure.
3. Populate all seven Slack webhook credentials.
4. Configure the dedicated AWS CLI reader profile.
5. Run platform bootstrap and Argo CD bootstrap in the existing
   deployment order.
6. Verify Alertmanager readiness and notification delivery.

Do not run the updated Argo CD bootstrap before the secret has
been populated.

### Configure the AWS CLI reader profile

Authenticate using the existing Linkly administrator profile.

```bash
aws configure set role_arn \
  arn:aws:iam::264724983119:role/linkly-slack-webhook-reader-role \
  --profile linkly-slack-webhook-reader

aws configure set source_profile linkly \
  --profile linkly-slack-webhook-reader

aws configure set region eu-west-2 \
  --profile linkly-slack-webhook-reader
```

Verify that the profile assumes the expected role:

```bash
aws sts get-caller-identity \
  --profile linkly-slack-webhook-reader \
  --query Arn \
  --output text
```

The returned ARN must identify an assumed session of
`linkly-slack-webhook-reader-role`.

### Populate webhook credentials

Obtain the existing webhook URLs through an authorised Slack
administrator or create replacement webhooks.

The secret must contain these seven keys:

- platform
- links
- analytics
- accounts
- growth
- integrations
- mobile

From an interactive Linux or WSL terminal, enter the values
using hidden input prompts:

```bash
(
  set +x
  set -o pipefail

  python3 - <<'PY' | aws secretsmanager put-secret-value \
    --profile linkly \
    --region eu-west-2 \
    --secret-id linkly/monitoring/slack-webhooks \
    --secret-string file:///dev/stdin \
    --query VersionId \
    --output text \
    --no-cli-pager
import getpass
import json
import warnings

warnings.simplefilter("error", getpass.GetPassWarning)

keys = (
    "platform", "links", "analytics", "accounts",
    "growth", "integrations", "mobile",
)

values = {}

for key in keys:
    value = getpass.getpass(f"{key} webhook URL: ")

    if not value or any(c.isspace() for c in value):
        raise SystemExit(f"Invalid webhook value for {key}")

    values[key] = value

print(json.dumps(values))
PY
)
```

Do not place webhook values in Git, Terraform configuration,
Terraform state, shell command arguments or logs.

Do not enable shell tracing or AWS CLI debug output while
handling credentials.

## Credential updates

Repeat the credential population procedure using the complete
set of seven webhook values.

Secrets Manager creates a new version and assigns it the
`AWSCURRENT` staging label.

Rerun `scripts/bootstrap-argocd.sh` to reconcile the Kubernetes
Secret with the current version.

There is no automatic or continuous synchronisation between
Secrets Manager and Kubernetes.

Verify Alertmanager configuration reload, readiness and notification
delivery after each update.

## Cluster rebuild recovery

Follow the existing platform deployment and bootstrap procedures.

The persistent Secrets Manager secret and reader role do not
need to be recreated during routine platform rebuilds.

Argo CD bootstrap restores `monitoring/slack-webhooks` before
applying the monitoring Application.

If credentials cannot be retrieved or any required value is
missing or invalid, bootstrap fails before modifying the cluster.

After correcting the problem, rerun bootstrap.

## Validation

Inspect Secrets Manager resource metadata without retrieving
credential values:

```bash
aws secretsmanager describe-secret \
  --profile linkly \
  --region eu-west-2 \
  --secret-id linkly/monitoring/slack-webhooks \
  --query '{ARN:ARN,Name:Name,Tags:Tags}'
```

Compare the secret ARN before and after routine platform teardown
to verify persistence.

Check the Kubernetes Secret exists:

```bash
kubectl -n monitoring get secret slack-webhooks
```

Check Alertmanager readiness:

```bash
kubectl -n monitoring get pods \
  -l app.kubernetes.io/name=alertmanager

kubectl -n monitoring wait \
  --for=condition=Ready pod \
  -l app.kubernetes.io/name=alertmanager \
  --timeout=5m
```

Send a controlled test alert to Alertmanager and confirm that
the notification reaches the expected Slack channel.

Record the test outcome without exposing webhook credentials.

## Rollback

List secret version identifiers and staging labels:

```bash
aws secretsmanager list-secret-version-ids \
  --profile linkly \
  --region eu-west-2 \
  --secret-id linkly/monitoring/slack-webhooks \
  --query 'Versions[].{VersionId:VersionId,Stages:VersionStages}'
```

Identify the current version and the previous known-good
version.

With administrator approval, move `AWSCURRENT` back to the
previous version:

```bash
aws secretsmanager update-secret-version-stage \
  --profile linkly \
  --region eu-west-2 \
  --secret-id linkly/monitoring/slack-webhooks \
  --version-stage AWSCURRENT \
  --move-to-version-id "$PREVIOUS_VERSION_ID" \
  --remove-from-version-id "$CURRENT_VERSION_ID"
```

Set both version ID variables from the preceding metadata output
before running this command.

Rerun bootstrap and verify notification delivery.

Rollback requires the previous Slack webhooks to remain valid.
Revoked webhook credentials must be replaced rather than restored.

Do not destroy the persistent Secrets Manager resource as part
of an application or bootstrap rollback.

## Recurring costs

The implementation stores all seven webhook values in one
Secrets Manager secret.

Based on published AWS pricing examples:

| Item | Estimated cost |
|---|---:|
| One secret | $0.40 per month |
| API requests | $0.05 per 10,000 calls |
| Annual secret storage | $4.80 |

Actual charges depend on regional pricing, usage, applicable
taxes and AWS credits.

The secret remains chargeable after platform teardown because
it is intentionally persistent.

See [AWS Secrets Manager pricing](https://aws.amazon.com/secrets-manager/pricing/).

## Limitations

- Continuous secret synchronisation is not implemented.
- Automatic Slack webhook rotation is not implemented.
- Alertmanager requires verification after credential changes.
- Offline regression tests do not prove live IAM enforcement
  or Slack notification delivery.

## Related tickets

- [TEAMBRAVO-90](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-90/): Slack alert routing.
- [TEAMBRAVO-91](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-91/): Application secrets management.
- [TEAMBRAVO-107](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-107/): Capacity testing.
