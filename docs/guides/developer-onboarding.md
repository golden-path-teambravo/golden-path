# Developer onboarding: get a new service

This guide is for Linkly squad developers. It explains how to request a new
service, check its progress, change its settings, ask for a queue or bucket,
and retry a request that failed.

## 1. Request a service

1. In `golden-path`, open **Issues → New issue → Request a service**.
2. Fill in the form:

| Field | Options | Notes |
|---|---|---|
| Service name | 3 to 40 characters | Lowercase letters, numbers and single hyphens, starting with a letter. Not `argocd`, `default`, `platform` or `linkly`, and not starting with `kube-`, `aws-` or `linkly-` |
| Team | accounts, analytics, growth, integrations, links, mobile | Your squad. The service deploys to `<team>-dev` and `<team>-prod` |
| Language | Go, Python | See [Current limits](#current-limits) |
| Service type | Web service, Worker | A worker has no web address and reads from a queue |
| Environment | dev, or dev and prod | Prod is only available alongside dev |
| Size | small, medium, large | CPU and memory per pod (table below) |
| AWS resources | SQS queue (with a dead-letter queue), private S3 bucket | Optional. Tick the boxes; do not type in this field |

| Size | Requests (CPU / memory) | Limits (CPU / memory) |
|---|---|---|
| small | 50m / 64Mi | 200m / 128Mi |
| medium | 100m / 128Mi | 500m / 256Mi |
| large | 250m / 256Mi | 1 CPU / 512Mi |

3. Submit. Within a minute a comment on the issue says whether the request is
   valid. If it isn't, edit the issue to fix the fields it lists. It is checked again.

Avoid names that differ from another service in your squad only by `-service`
(for example `web` and `web-service`): they would create resources with the same name.

## 2. Get it approved

Someone on the platform team's approver list must add the **approved** label.
You can't approve your own request. Once it is approved, the platform:

1. creates your private repository `golden-path-teambravo/<service>` from the
   template, with CI already set up;
2. opens a reviewed pull request for your service's image registry (ECR);
3. opens a reviewed pull request in `golden-path-gitops` with your dev (and prod)
   settings;
4. if you ticked AWS resources, opens a reviewed Terraform pull request for them.
   Its plan is posted on the pull request, and nothing is created until someone
   else approves and merges it.

Nothing is applied or deployed without a reviewed pull request.

## 3. Check progress

One status comment on your issue is kept up to date. It shows each step, which
are done and which are pending, with links to your repository, the pull
requests and the workflow run. If a step fails, it says which stage failed and
what to do next.

A pull request in the status means the change has been proposed, not that it is
live. Your running service appears in Argo CD as `<team>-<service>-dev` (and
`-prod`).

## 4. Retry a failed request

Ask anyone on the approver list to comment exactly:

```
/retry
```

on your issue. It must be the whole comment, and it can't come from you. The retry
picks up from the last completed step: anything already created is reused,
never created twice.

## 5. Change your service's settings

Your settings are in `golden-path-gitops`:

```
services/<team>/<service>/values-dev.yaml
services/<team>/<service>/values-prod.yaml
```

Change them through a pull request. Dev updates automatically after merge. Prod
changes wait until a platform admin syncs them.

| Safe to change | Notes |
|---|---|
| `replicaCount` | Number of pods |
| `resources` | CPU and memory. Stay within your squad's quota |
| `env` | Settings for your app, such as `LOG_LEVEL`. **Never secrets**: values files are in Git |
| `ingress` | Web services only, never workers. Ask the platform team for a hostname |

| Do not change | Why |
|---|---|
| `image.digest` | Your CI updates it through a pull request after each build. The same image moves from dev to prod |
| `nameOverride`, `fullnameOverride`, `serviceAccount.name` | Refused: they could take another service's name or AWS access |
| `podLabels` `service`, `team`, `environment` | Used for ownership, dashboards and cost reports |
| Worker settings (`service.enabled: false`, no ports or probes) | A worker has no web endpoint |

## 6. Use your queue or bucket

Your app reaches AWS through EKS Pod Identity. There are no AWS keys in your
code or settings. Your service can use only its own queue and bucket in its own
environment. Names follow this pattern:

| Resource | Name |
|---|---|
| Queue | `linkly-<service>-<env>` (dead-letter queue `linkly-<service>-<env>-dlq`) |
| Bucket | `linkly-<service>-<env>-<account-id>` |

## 7. Monitoring and help

- Every service gets a Grafana dashboard and default alerts, sent to your squad's Slack channel.
- For anything else, ask the platform team (the approvers) in the team chat, with a link to your issue.

## Current limits

These parts are still being finished. The status comment shows how far your request got.

- **Python:** only the Go templates are live. A Python request stops with a clear message.
- **Images:** a new service repository can't publish its image yet, so its
  first deployment needs the platform team.
- **AWS resources:** queue and bucket requests are being connected to the
  request flow. Until then, the platform team raises the Terraform pull request.
- **HTTPS addresses:** public hostnames are set up by the platform team.

## Feedback

When you follow this guide for the first time, write down any step that was
confusing and how it could be clearer.

| Date | Who | Confusing step | Suggestion |
|---|---|---|---|
| | | | |
