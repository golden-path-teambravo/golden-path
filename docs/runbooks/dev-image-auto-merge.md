# Automatic merge of dev image updates (TEAMBRAVO-115)

After a service publishes a new image, the platform opens a GitOps pull request
that changes `image.digest` in `services/<squad>/<service>/values-dev.yaml`.
Before TEAMBRAVO-115 a person had to approve and merge every one. Now a pull
request that **only** changes that digest is checked, approved and merged
automatically. Anything else waits for a person.

## How it works

`.github/workflows/reusable-gitops-update.yml`, after the pull request is
opened or updated:

| Step | What it does |
|---|---|
| Verify Dev Image Pull Request | `scripts/provisioning/dev_image_pr.py` reads the pull request from GitHub and checks it was opened by `teambravo-gitops[bot]` on `ci/image-<squad>-<service>` in the GitOps repository, targets `main`, is open and not a draft, changes exactly one file (this service's **existing** `values-dev.yaml`), and that the file is `main`'s file byte for byte with only the `image.digest` value replaced by the digest that was just published (so a change of type, such as `1` to `true`, also counts as a difference). Before returning it reads the pull request again and stops if the branch, the target or `main` moved, or the pull request was closed or made a draft. Any failure stops the job and leaves the pull request for review |
| Generate Approver Token | Token for the separate approver App, only after the check passed |
| Approve and Enable Auto-Merge | The approver App approves the **exact commit that was checked** and enables squash auto-merge with `--match-head-commit`, so only that commit can merge, and only once the required checks pass |

The approval comes from a different App to the one that pushed the commit, so
it still counts when the last pusher cannot approve.

What is never approved automatically: a new service (initial registration),
any prod values file, any other file or field, and pull requests from people.
Production promotion is unchanged.

Until `DEV_IMAGE_APPROVER_APP_ID` is set, the workflow skips these steps and
the pull request waits for a person, as before.

## Setup (organisation owner)

1. Create a GitHub App, for example `linkly-dev-image-approver`, with repository
   permissions **Pull requests: Read and write** and **Contents: Read and
   write**. No webhook. Install it on `golden-path-gitops` only.
2. In golden-path, environment `gitops-update`: add variable
   `DEV_IMAGE_APPROVER_APP_ID` and secret `DEV_IMAGE_APPROVER_PRIVATE_KEY`.
3. In golden-path-gitops settings: turn on **Allow auto-merge**.
4. In golden-path-gitops branch protection for `main`: make
   **Validate service values** a required check, keep **Dismiss stale
   approvals** on, and confirm an approval from the approver App counts
   towards the required review.

## Check after setup

1. Publish a new image for a test service. The GitOps pull request shows an
   approval from the approver App on its latest commit, auto-merge enabled,
   and merges once **Validate service values** passes.
2. Push a change to another field on a `ci/image-...` branch: the job fails,
   nothing is approved, and the pull request waits for review.
3. Argo CD deploys the new digest and the application stays Healthy.
