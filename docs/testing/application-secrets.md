# Application Secrets Manager Integration

Ticket: [TEAMBRAVO-91](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-91/)

Validation date: 2026-12-27.

## Architecture

Application workloads retrieve secrets directly from AWS Secrets
Manager using the AWS SDK and EKS Pod Identity.

The implementation uses:

- Boto3 for application-level secret retrieval.
- Existing service IAM roles and Pod Identity associations.
- Explicitly approved secret ARNs in Terraform.
- A permissions boundary scoped by team, service and environment.
- Secret names referenced in GitOps service values.

No secret contents are stored in Git, Terraform state or
Kubernetes Secrets by this integration.

Secrets Store CSI Driver and External Secrets Operator were not
introduced, following the simplified scope agreed with the team lead.

## Secret naming convention

linkly/apps/<team>/<service>/<environment>/<secret-name>

## Application integration workflow

1. An authorised operator creates and populates the secret in
   AWS Secrets Manager with the required ownership tags.
2. The platform team approves the exact secret ARN in
   terraform/resources/service_secrets.tf.
3. Terraform applies the service IAM grant and permissions boundary.
4. The application uses its existing Pod Identity credentials.
5. GitOps configures the secret name and SDK region.
6. Argo CD deploys the application configuration.

The demonstration uses APP_SECRET_NAME and AWS_DEFAULT_REGION.
The application checks the current secret version every 30 seconds.

## Live validation

Application: eid-e2e-web
Namespace: growth-dev
Service account: eid-e2e-web-service
AWS region: eu-west-2

### Authorised retrieval

The application assumed the expected IAM role:

linkly-svc-eid-e2e-web-dev

Application log:

    secret-probe: validated version 4794c16e-30e6-4af9-8f00-1b2e7857f63c

Result: PASS.

### Secret update

A new version of the dedicated test secret was created in AWS
Secrets Manager.

AWS-generated version ID:

    8cb17d29-a175-48ee-b22a-3e6484fc61f5

Application log:

    secret-probe: validated version 8cb17d29-a175-48ee-b22a-3e6484fc61f5

The pod UID remained unchanged:

    c4725223-64d4-42ee-979f-33d3faa77b65

Container restart count before and after the update: 0.

No secret contents were exposed in the application logs.

Result: PASS.

### Cross-service access denial

A temporary test pod was created in links-dev using the
hello-worker-service service account.

The pod assumed the expected IAM role:

    linkly-hello-worker-role

An attempt to retrieve the growth development application's
secret returned AccessDeniedException.

Test output:

    PASS: Cross-service secret access denied

The pod completed with status Succeeded and was deleted.

Result: PASS.

## Deployment issues resolved

- The initial Resources Apply failed because the EKS cluster
  had been torn down. A fresh apply succeeded after restoration.
- Boto3 required AWS_DEFAULT_REGION. The dev GitOps configuration
  was corrected through PR #53.
- The service permissions boundary had not been deployed.
  Applying the Terraform foundation stack resolved the IAM denial.

The authorised application subsequently retrieved its permitted
secret successfully.

## Validation summary

| Acceptance criterion | Result |
| --- | --- |
| Deployment through GitOps | PASS |
| Secret names referenced instead of values | PASS |
| Authorised retrieval through Pod Identity | PASS |
| Cross-service access denied | PASS |
| Updated secret reflected without pod restart | PASS |
| Temporary negative-test pod removed | PASS |

## Limitations and future improvements

- The integration validates secret retrieval and refresh rather
  than consuming a production application credential.
- Secret creation and ARN approval remain operator-managed.
- GitHub Issue form integration is deferred.
- The reusable service-access module supports secret-only roles,
  but resources-stack role creation still requires S3 or SQS.
- Standardising SDK region configuration is a future improvement.
- Evaluate production caching and refresh requirements rather
  than adopting the demonstration polling interval universally.
- Slack secret migration is outside this ticket's agreed scope.

## Cost and cleanup

The demonstration introduces a Secrets Manager secret and
periodic API requests. No additional Kubernetes controllers
are installed.

Retain the dedicated test secret and scoped grant until the
project demonstration is complete.

Afterwards, remove the GitOps secret reference, remove the
Terraform grant and schedule the test secret for deletion.

## Implementation and evidence

- [IAM permissions boundary and service-access module](https://github.com/golden-path-teambravo/golden-path/pull/149)
- [Explicit application secret grant](https://github.com/golden-path-teambravo/golden-path/pull/150)
- [Application repository](https://github.com/golden-path-teambravo/eid-e2e-web)
- [Automatic development image update](https://github.com/golden-path-teambravo/golden-path-gitops/pull/51)
- [GitOps secret configuration](https://github.com/golden-path-teambravo/golden-path-gitops/pull/52)
- [SDK region configuration fix](https://github.com/golden-path-teambravo/golden-path-gitops/pull/53)
- [Successful Terraform Resources Apply](https://github.com/golden-path-teambravo/golden-path/actions/runs/52138888399)
- [Application SDK integration PR](https://github.com/golden-path-teambravo/eid-e2e-web/pull/1)
