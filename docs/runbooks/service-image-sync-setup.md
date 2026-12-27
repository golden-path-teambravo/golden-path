# Automatic image-sync settings for service repositories

TEAMBRAVO-114: an approved service request now prepares the service's
`image-sync` environment before pushing its generated code. It restricts the
environment to the `main` branch (not tags), writes `IMAGE_SYNC_APP_ID` and
`IMAGE_SYNC_APP_PRIVATE_KEY`, and reads back the variable and secret metadata.
Secrets are passed to `gh secret set` on stdin and encrypted by the CLI, never
committed, printed or passed as command arguments.

## One-time owner setup before rollout

1. In `linkly-repo-publisher`, add **Repository permissions → Environments:
   read and write**, save, and accept the installation update. Keep the existing
   selected-repository installation; do not install it on all repositories.
   No additional repository Secrets or organisation Secrets permission is needed.
2. In `golden-path` → Settings → Environments → **self-service**, add:
   - Variable `IMAGE_SYNC_APP_ID`: the existing `linkly-image-sync` App ID (`6378136`).
   - Secret `IMAGE_SYNC_APP_PRIVATE_KEY`: a valid private key for that App.
   GitHub cannot read an existing secret back out of another repository. An owner
   must supply the downloaded PEM or generate a new key once. Keep self-service
   restricted to main.
3. Keep `linkly-image-sync` installed only on `golden-path`, with Actions write
   and Metadata read. It is not installed on generated service repositories.

This is a shared dispatch credential: service workflows on protected main can
use it to dispatch platform workflows. Never add this App key at repository
scope or remove the image-sync environment's main-only restriction. The
platform receiver still independently validates the source repository, successful
publish run, accepted image and current main revision before proposing an image.

Environment secret writes require [Environments write](https://docs.github.com/en/rest/actions/secrets#create-or-update-an-environment-secret).

## New requests and retries

No per-service owner setup is needed after the one-time steps above. The normal
Service Repository workflow does this before the first code push. Missing
credentials or unexpected branch/tag rules stop provisioning with an error;
setup does not silently skip notification configuration.

For an existing request such as `golden-path#121`, an independent authorised
approver can comment exactly `/retry` after the PR is merged and one-time setup
is complete. Ownership is checked against that same request before any setting
is written. The retry reuses the repository and repairs its environment without
overwriting source code or duplicating the main branch rule. If the publish
already happened, rerun its failed notification job after setup completes.

## Live acceptance

- Create a fresh service through the form and normal approval.
- Confirm its image-sync environment has only a main branch rule, the App ID,
  and the secret name (never reveal the key).
- Confirm image publishing succeeds, notification dispatch succeeds and the
  platform proposes the correct digest in GitOps without manually copying keys.
- Repeat `/retry`: no duplicate repository or branch rule and no source reset.
- Record the request, CI, notification and GitOps PR links on TEAMBRAVO-114.

Offline tests cover retry, fail-closed branch/tag restrictions, ownership,
missing source credentials, secret handling and the workflow order. Live token
creation and dispatch still require the one-time owner setup and a real request.
