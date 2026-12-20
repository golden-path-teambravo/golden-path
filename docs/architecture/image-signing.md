# Image Signing and Verification

## Overview

This design proposes signing container images after they pass
the Golden Path CI checks and verifying their signatures before
deployment to Kubernetes.

## Design decision

Use AWS Signer with the Notation CLI to sign container image
digests stored in private ECR repositories.

This integrates with the existing AWS infrastructure and avoids
the need to store or manage long-lived signing keys in GitHub.

## Signing identity

Reuse the existing service-specific AWS publishing roles,
assumed through GitHub Actions OIDC.

Each service will have a dedicated signing profile managed
through Terraform Foundation.

Publishing roles will only be permitted to sign using their
assigned profile and publish to their own ECR repository.
Signing profile administration remains with the platform team.

## Signing flow

1. Run application tests and build the container image.
2. Scan the image using Trivy and generate its SBOM.
3. Publish the accepted image to private ECR.
4. Retrieve the immutable ECR image digest.
5. Sign the image by digest using Notation and AWS Signer.
6. Verify the signature before allowing the GitOps update.
7. Propose the signed digest in the service's dev values file.
8. Promote the same verified digest to prod through a reviewed PR.

The image is built and signed once. Promotion does not rebuild
or re-sign the image.

Signatures remain associated with their image in ECR and must
be preserved alongside images required for deployment and rollback.

## Deployment verification

Use Kyverno with AWS Signer verification support as a
Kubernetes admission control mechanism on EKS.

Before a service Pod is admitted in dev or prod, verify:

- The image is referenced by its immutable digest.
- The image belongs to an approved ECR repository.
- The signature is valid and matches the image digest.
- The signature comes from the service's trusted signing profile.
- The signature has not been revoked.

Verification policies are managed by the platform team and
cannot be modified by application squads.

## Failure behaviour

If signing or CI verification fails, the pipeline stops and
does not propose a GitOps update.

If deployment verification fails, Kubernetes rejects the
affected workload. Missing signatures, untrusted identities
and unavailable verification must fail closed.

Argo CD reports the deployment failure for investigation.
An existing healthy deployment must not be deliberately
removed to bypass verification.

## Trade-off

AWS Signer avoids managing signing keys and integrates with
our existing AWS IAM model. However, it introduces AWS-specific
dependencies and an additional admission controller to maintain.

Signature storage and admission controller resource usage must
be considered within the platform's cost and capacity budget.

## Future validation

- Confirm a correctly signed image is accepted.
- Confirm an unsigned image is rejected.
- Confirm a signature from another service is rejected.
- Confirm verification failures prevent deployment.
- Confirm dev-to-prod promotion retains the same signed digest.

## References

- [Amazon ECR image signing](https://docs.aws.amazon.com/AmazonECR/latest/userguide/image-signing.html)
- [AWS Signer verification](https://docs.aws.amazon.com/signer/latest/developerguide/image-verification.html)
- [Amazon EKS image verification](https://docs.aws.amazon.com/eks/latest/userguide/image-verification.html)