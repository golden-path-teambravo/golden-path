# Service request status

The provisioning workflow updates one developer-facing bot comment on the original
service request. It is separate from the machine-readable progress comment.
The table is based on saved, verified references and does not mark a step done
merely because its workflow was attempted.

- The repository setup and ECR proposal jobs update status at start and finish.
- The initial GitOps proposal updates status on completion or failure.
- Failure reasons use fixed stage descriptions and remediation guidance, not
  raw API responses, credentials, commands, or logs. The linked workflow run
  provides detailed evidence to authorised users.
- An ECR or GitOps PR reference records a proposal, not an approved apply, merge,
  or healthy deployment. Check Argo CD for live application health.
- An authorised approver can comment `/retry` on an approved service request
  to resume the connected repository and ECR steps.

## Dashboard configuration

The default dashboard link is `https://localhost:8080`, using the existing
loopback-only port-forward procedure in [Argo CD access instructions](../../kubernetes/argocd/README.md).
Only users with approved cluster access should use this procedure; the cluster
must be running. No credentials are included or requested in issue comments.

If the team later has an approved shared dashboard, a platform administrator
can optionally set the **non-secret** repository variable
`ARGOCD_DASHBOARD_URL` to the real shared Argo CD HTTPS origin or applications
URL. Do not use URL credentials, tokens, query strings or fragments.
If the variable is unset or invalid, status uses the documented local access
instead of generating an unsafe link. Application names are
`<team>-<service>-dev` and, where requested, `<team>-<service>-prod`.

The status is derived from verified progress. The initial image handoff and
live end-to-end provisioning must be demonstrated separately. An image or
deployment is not reported as complete solely on the basis of a generated PR.
