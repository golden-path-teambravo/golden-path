# GitHub access for self-service automation

The self-service workflows act on behalf of a developer after a service request is approved. They need to do two things that the built-in `GITHUB_TOKEN` cannot do, because it only works in the repository that runs the workflow:

1. Create a new service repository, push the generated template into it (including `.github/workflows/ci.yml`) and apply its governance settings.
2. Open a pull request in `golden-path-gitops` with the service's deployment values.

## Decision

Use GitHub Apps owned by the `golden-path-teambravo` organisation, not personal access tokens.

| | GitHub App | Personal access token |
| --- | --- | --- |
| Tied to a person | No | Yes, and it breaks when they leave |
| Token lifetime | 1 hour, created per job | Long-lived until someone rotates it |
| Permissions | Only what the app is granted, narrowed again per token | Everything the person can do |
| Audit trail | Actions show as the app | Actions show as the person |

## The apps

| App | Status | Installed on | Permissions | Used for |
| --- | --- | --- | --- | --- |
| `teambravo-gitops` | Existing, reused | `golden-path-gitops` only | Repository: Contents write, Pull requests write, Metadata read | Opening deployment PRs |
| `linkly-repo-publisher` | New | The service repositories it creates, and `linkly-provisioning-anchor` | Organisation: Repository creation write. Repository: Administration write, Contents write, Workflows write, Metadata read | Creating service repositories, publishing the template and applying governance |

Neither app has webhooks.

**`teambravo-gitops`** is already installed only on `golden-path-gitops`, so it cannot write to any other repository. Before it is used, an organisation owner confirms it has the permissions above and no others are needed.

**`linkly-repo-publisher`** uses the newer Repository creation permission instead of Administration on every repository. It is installed on `linkly-provisioning-anchor`, a test repository for the governance settings, and gets access to service repositories by creating them. Its repository permissions apply only to those repositories; `golden-path` and `golden-path-gitops` are excluded:

- **Contents: write** to push the generated template.
- **Workflows: write** because the template contains `.github/workflows/ci.yml`; GitHub refuses pushes that add or change workflow files without it.
- **Administration: write** to apply the repository settings and branch protection from `scripts/provisioning/service_rules.py`.

**Limit:** Administration: write also allows deleting, renaming and transferring the repositories the app has access to. For this app that means the service repositories it created and `linkly-provisioning-anchor`. The self-service workflows never call these operations, the app is installed on no other repositories, and its private key can only be used from `main`. Any request to give it access to other repositories needs an organisation owner.

## Creating a service repository

This happens for each approved request and uses two separate tokens, because a token cannot be limited to a repository that does not exist yet.

1. **Create:** the creation token inherits the publisher installation's approved permissions, using the pinned token action with the organisation owner and no repository or permission overrides. Live probes found that narrowed tokens could create repositories but did not attach the App to them; the inherited-permission token created the repository, attached the App and allowed a fresh repository-scoped publishing token. The installation still uses **Only select repositories**, never All repositories, and excludes both platform repositories. The token is broader than the publishing token: it carries the App's existing Administration, Contents, Workflows and other approved permissions on its selected repositories. It is a short-lived setup credential used only after independent request approval in the protected self-service environment, and revoked at job end. The metadata preflight still rejects an empty installation. No PAT or additional App permission is introduced.
2. **Check:** the workflow stops if the name is a platform repository (`golden-path`, `golden-path-gitops`). If a repository with that name already exists, the workflow continues only if the publisher app has access to it and its description names this request's issue number, which means an earlier run of the same request created it. Otherwise it stops, so a request never takes over a repository it did not create. Each later step checks whether its work is already done, so a failed setup resumes where it stopped.
3. **Publish and govern:** a second token, limited to the new repository only, with `contents`, `workflows` and `administration` write, pushes the template, adds `CODEOWNERS` and applies the branch protection.
4. **Propose deployment:** a `teambravo-gitops` token, limited to `golden-path-gitops`, opens the PR with the service's values.

Each token expires after one hour and is revoked when its job ends.

```yaml
- name: Create publishing token for the new repository
  id: publish-token
  uses: actions/create-github-app-token@<pinned commit SHA>
  with:
    app-id: ${{ vars.REPO_PUBLISHER_APP_ID }}
    private-key: ${{ secrets.REPO_PUBLISHER_PRIVATE_KEY }}
    owner: golden-path-teambravo
    repositories: ${{ steps.request.outputs.service }}
    permission-contents: write
    permission-workflows: write
    permission-administration: write
```

Tokens are passed to `gh` or `git` through environment variables and are never printed.
## Where the credentials live

Nothing below is stored in Git.

| Name | Kind | Where |
| --- | --- | --- |
| `GITOPS_APP_ID` | Variable | `golden-path` repository |
| `GITOPS_APP_PRIVATE_KEY` | Secret | `golden-path`, `self-service` environment |
| `REPO_PUBLISHER_APP_ID` | Variable | `golden-path` repository |
| `REPO_PUBLISHER_PRIVATE_KEY` | Secret | `golden-path`, `self-service` environment |

App IDs are not secret; private keys are. The `self-service` environment is limited to `main`, so a pull request cannot use the keys.

## One-time setup (organisation owner)

1. **`teambravo-gitops`:** confirm it is installed only on `golden-path-gitops` with the permissions above. Generate a private key for the self-service workflows and add `GITOPS_APP_ID` and `GITOPS_APP_PRIVATE_KEY`.
2. **`linkly-repo-publisher`:** create the app under the organisation's Developer settings with the permissions above, no webhook and "Only on this account". First create an empty private repository named `linkly-provisioning-anchor` with no code, workflows, secrets or deployments. Install the App with "Only select repositories" and select that anchor. Keep both platform repositories excluded. Never delete the anchor during service cleanup. This is a one-time organisation setup, not a per-service step. Generate a private key and add `REPO_PUBLISHER_APP_ID` and `REPO_PUBLISHER_PRIVATE_KEY`.
3. Create the `self-service` environment in `golden-path`, limited to `main`.
4. Delete the downloaded key files.

## Proving the limits

A test workflow, run once setup is done, records:

| Test | Expected |
| --- | --- |
| Creation token creates a test repository | Allowed |
| Creation token tries to access either platform repository | Denied: neither platform repo is selected |
| Publishing token, limited to the test repository, pushes the template including `.github/workflows/ci.yml` | Allowed |
| Publishing token, limited to the test repository, tries to write to `golden-path` | Denied |
| `teambravo-gitops` token opens a draft PR in `golden-path-gitops` | Allowed |
| `teambravo-gitops` token tries to create a branch in `golden-path` | Denied |
| Running the creation step again for the same request continues with the existing test repository; a request with a different issue number stops | Continue / Stop |

The test repository is deleted afterwards by an organisation owner. The tests do not use the publisher's delete access.

## Key rotation and removal

Generate a new private key, update the secret, then delete the old key in the app settings. If a key is exposed, delete it in the app settings first; the app stops working until a new key is added. Uninstalling an app removes all its access immediately.

## References

- [GitHub changelog: GitHub App improvements for least privilege and management (13 Oct 2026)](https://blog.github.com/changelog/2026-10-13-github-app-improvements-for-least-privilege-and-management/)
## Empty-installation recovery (request #138)

Deleting every selected test/service repository leaves the installation with zero repositories. In the observed failure GitHub issued a token with no repository permissions and POST `/orgs/golden-path-teambravo/repos` returned 403, even though the App installation still listed Administration and Repository creation write. Organisation repository creation was enabled.

To recover, an organisation owner creates the empty private `linkly-provisioning-anchor` repository and selects it in the existing publisher installation. Keep existing service selections; do not select `golden-path`, `golden-path-gitops`, or All repositories. No new App permission is needed. Keep the anchor empty and exclude it from demo cleanup. After the workflow change merges, an independent approver retries the original request.

Live acceptance: create two differently named services consecutively without installation changes between them, verify both publishing tokens target only their service, retry one request without duplication, delete both demo services while keeping the anchor, and create a third fresh service. Offline tests do not establish this live acceptance.

## Automatic publisher access (request #142)

Request #142 exposed a second failure after the anchor repair: a token narrowed to Administration write and Metadata read created the repository, but the App installation lookup returned 404, preventing its repository-scoped publishing token. Live disposable-repository probes reproduced the missing attachment with narrowed token variants. The inherited-permission creation token successfully attached the App and minted the fresh publishing token without manual repository selection. The workflow therefore retains the standard token-action installation scope for creation; publishing and governance still use the separate token scoped to the service name.

For a repository stranded by the old path, do not grant access to arbitrary existing repositories on retry. If the repo is completely empty and its description matches this request, an organisation owner can remove that disposable repo once and retry the same issue. If it contains any code or a saved repository-created progress entry, preserve it and investigate before recovery. This is repair of the old failed test, not a per-service setup requirement.

Final acceptance must still cover two real service requests, publishing, GitOps registration and retry. Successful diagnostic token probes alone do not establish the full app-deployment flow.
