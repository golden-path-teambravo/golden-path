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

## Plain-English guidance (TEAMBRAVO-123)

Every status says **who needs to act**: nobody (the platform is working),
the requester, their squad, an approver from the agreed
`SERVICE_REQUEST_APPROVERS` list, or whoever looks after the platform. It never
points developers at "the platform team", because that team hands over and
leaves; squads use the golden path without it.
When a step fails, the comment also says **what went wrong**, **what to do**
and **where to look** first (the failed workflow step, the request form, the
service's logs or dashboard, or a platform component). These are fixed texts
chosen by the failure reason, never raw errors.

GitHub does not notify anyone when a comment is edited, so the platform posts
one short extra comment that mentions the person who opened the request when
the request becomes blocked or the service goes live in dev or prod. A hidden
state line at the end of the status comment records what was last announced,
so the same state is never announced twice. Bots and logins that are not
plain GitHub user names are never mentioned.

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

Once the service has a name, the status links to the shared **Linkly Service
Overview** Grafana dashboard (`linkly-service-overview`) with the team,
environment, namespace and service already selected, for dev and prod. By
default the links use `http://localhost:3000` with the loopback-only command
`kubectl -n monitoring port-forward --address 127.0.0.1 svc/monitoring-grafana 3000:80`.
A platform administrator can set the **non-secret** repository variable
`GRAFANA_DASHBOARD_URL` to a shared Grafana HTTPS origin instead; the same
rules apply as for `ARGOCD_DASHBOARD_URL` (origin only, no credentials,
tokens, query strings, fragments or paths).

The status is derived from verified progress. The initial image handoff and
live end-to-end provisioning must be demonstrated separately. An image or
deployment is not reported as complete solely on the basis of a generated PR.
