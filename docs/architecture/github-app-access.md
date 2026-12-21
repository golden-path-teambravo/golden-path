# GitHub access for self-service automation

The self-service workflows act on behalf of a developer after a service request is approved. They need to do two things that the built-in `GITHUB_TOKEN` cannot do, because it only works in the repository that runs the workflow:

1. Create a new service repository and push the generated template into it.
2. Open a pull request in `golden-path-gitops` with the service's deployment values.

## Decision

Use two GitHub Apps owned by the `golden-path-teambravo` organisation, not personal access tokens.

| | GitHub App | Personal access token |
| --- | --- | --- |
| Tied to a person | No | Yes, and it breaks when they leave |
| Token lifetime | 1 hour, created per job | Long-lived until someone rotates it |
| Permissions | Only what the app is granted, narrowed again per token | Everything the person can do |
| Audit trail | Actions show as the app | Actions show as the person |

## The two apps

| App | Installed on | Repository permissions | Used for |
| --- | --- | --- | --- |
| `linkly-gitops-proposer` | `golden-path-gitops` only | Contents: write, Pull requests: write, Metadata: read | Opening deployment PRs |
| `linkly-repo-creator` | All repositories in the organisation | Administration: write, Contents: write, Metadata: read | Creating service repositories and pushing the template |

Both apps have no organisation permissions and no webhooks.

`linkly-gitops-proposer` cannot write to any other repository, because it is not installed anywhere else.

`linkly-repo-creator` has to be installed on all repositories so it can create and then write to new ones. This is the broadest access in the design, so it is reduced in three ways:

- **Each token is narrowed when it is created** to the one repository the job needs and to the permissions above, using `actions/create-github-app-token` with `repositories` and `permission-*` inputs.
- **Platform repositories are refused:** the automation will not act on `golden-path` or `golden-path-gitops` (the same rule as `scripts/provisioning/service_rules.py`).
- **The key is only usable from `main`:** it is stored as a secret of a `self-service` environment limited to `main`, so a pull request cannot use it.

## Where the credentials live

Nothing below is stored in Git.

| Name | Kind | Where |
| --- | --- | --- |
| `GITOPS_PROPOSER_APP_ID` | Variable | `golden-path` repository |
| `GITOPS_PROPOSER_PRIVATE_KEY` | Secret | `golden-path`, `self-service` environment |
| `REPO_CREATOR_APP_ID` | Variable | `golden-path` repository |
| `REPO_CREATOR_PRIVATE_KEY` | Secret | `golden-path`, `self-service` environment |

App IDs are not secret; private keys are. Tokens are created inside the job, expire after one hour and are revoked when the job ends.

## How a workflow gets a token

```yaml
- name: Create GitOps token
  id: gitops-token
  uses: actions/create-github-app-token@<pinned commit SHA>
  with:
    app-id: ${{ vars.GITOPS_PROPOSER_APP_ID }}
    private-key: ${{ secrets.GITOPS_PROPOSER_PRIVATE_KEY }}
    owner: golden-path-teambravo
    repositories: golden-path-gitops
    permission-contents: write
    permission-pull-requests: write
```

The token is then passed to `gh` or `git` through an environment variable, never printed.

## Proving the limits

A test workflow, run once the apps exist, records:

| Test | Expected |
| --- | --- |
| Proposer token opens a draft PR in `golden-path-gitops` | Allowed |
| Proposer token tries to create a branch in `golden-path` | Denied |
| Creator token, narrowed to a test repository, pushes to it | Allowed |
| Creator token, narrowed to that test repository, tries to write to `golden-path-gitops` | Denied |

## Setup (organisation owner)

1. Create each app under the organisation's Developer settings with the permissions above, no webhook, and "Only on this account".
2. Install `linkly-gitops-proposer` on `golden-path-gitops` only, and `linkly-repo-creator` on all repositories.
3. Generate a private key for each app and add the variables and secrets above. Delete the downloaded key files afterwards.
4. Create the `self-service` environment in `golden-path`, limited to `main`.

## Key rotation and removal

Generate a new private key, update the secret, then delete the old key in the app settings. If a key is exposed, delete it in the app settings first; the app stops working until a new key is added. Uninstalling an app removes all its access immediately.