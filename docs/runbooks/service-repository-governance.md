# Service Repository Governance

## Purpose

Configure consistent repository governance for service repositories generated through the Linkly Golden Path.

The governance automation is implemented in `scripts/provisioning/service_rules.py`.

## Repository controls

| Control | Configuration |
| --- | --- |
| Merge method | Squash only |
| Automatic branch deletion | Disabled |
| Protected branch | `main` |
| Independent approvals | Minimum 1 |
| CODEOWNERS review | Required |
| Stale approval dismissal | Enabled |
| Last push approval | Required |
| Branch up to date | Required |
| Review conversation resolution | Required |
| Administrator protection | Enabled |
| Linear history | Required |
| Force pushes | Disabled |
| Main branch deletion | Disabled |
| Required CI check | `build / Test and Build` |

These controls follow the Linkly Engineering Standards.

## Prerequisites

- Python 3.
- Authenticated GitHub CLI.
- Administrative permissions on the target service repository.
- A valid GitHub team with explicit write access to the target repository.
- Access to the private reusable workflows in `golden-path`.
- A successful shared CI check on the service repository's `main` branch.

The automation must only target newly provisioned service repositories.

## Service provisioning integration

The Service Repository workflow (`.github/workflows/service-repository.yml`) performs these steps for every approved request (TEAMBRAVO-113):

1. Create the service repository.
2. Generate the service template and shared CI workflow caller.
3. Establish the owning GitHub team's repository permissions.
4. Generate CODEOWNERS.
5. Push the initial service configuration.
6. Wait for the shared CI workflow to pass.
7. Validate and apply repository governance.
8. Verify the applied configuration.
9. Make the repository available to developers.

Provisioning must not report success if governance configuration fails.

In the workflow:

| Step | Command | Recorded as |
| --- | --- | --- |
| Generate CODEOWNERS before the first push | `service_rules.py render-codeowners` | part of `source_published` |
| Wait up to 15 minutes for `build / Test and Build` to pass on the starter commit | `service_rules.py wait-check` | — |
| Apply the settings and branch protection | `service_rules.py configure --apply --before-team-access` | — |
| Give the squad team write (push) access | `service_rules.py grant-team` | — |
| Read back the protections (required check bound to the GitHub Actions app), CODEOWNERS (no errors) and squad access (exactly push; maintain or admin fails). GitHub can return the old merge settings for a few seconds after a change, so they are read up to 5 times, 3 seconds apart, before Verify fails | `service_rules.py verify` | `governance_applied` |

`main` is protected **before** the squad gets write access, so nobody can push straight to `main` while the first CI run is going, and a failed setup never leaves write access on an unprotected repository. GitHub reports a team without write access as a CODEOWNERS error, so the CODEOWNERS content is checked before protection and its errors are checked in `verify`, once the squad has access.

If any step fails, the request status shows "Squad access or repository protections could not be applied" and an authorised approver can use `/retry`; every step is safe to repeat and never widens access beyond the squad's write permission.

Requirements:

- A GitHub team per squad, with the same slug as the squad: `accounts`, `analytics`, `growth`, `integrations`, `links`, `mobile`. An organisation owner creates them.
- `linkly-repo-publisher` has **Checks: read** (to read the first CI check) and organisation **Members: read** (to give the squad team access), as well as the permissions in `docs/architecture/github-app-access.md`.

### Generate CODEOWNERS

Run from the platform repository:

```bash
python3 scripts/provisioning/service_rules.py \
  render-codeowners "$SERVICE_DIRECTORY" "$TEAM_SLUG"
```

Both variables must be supplied by the provisioning workflow.

The command refuses to overwrite an existing CODEOWNERS file.

### Preview repository governance

```bash
python3 scripts/provisioning/service_rules.py \
  configure "$SERVICE_NAME" "$TEAM_SLUG"
```

This validates the generated ownership configuration and required CI check, then displays the proposed repository settings and branch protection policy.

No GitHub configuration changes are made.

### Apply repository governance

```bash
python3 scripts/provisioning/service_rules.py \
  configure "$SERVICE_NAME" "$TEAM_SLUG" --apply
```

The command applies repository settings followed by main branch protection.

The provisioning workflow must stop if either operation fails.

## Shared CI workflow

Generated service repositories must call the centrally maintained reusable CI workflow.

The caller must run on every pull request targeting `main` and support the initial CI run on `main` before governance is applied.

The expected required check is:

```text
build / Test and Build
```

Verify this check name against a real generated repository before enabling protection.

Third-party actions must remain pinned to full commit SHAs, and workflow permissions must follow the principle of least privilege.

Do not expose administrative credentials to service CI workflows.

## Security considerations

- Use scoped, short-lived credentials for automated repository configuration.
- Restrict administrative permissions to the target service repository where supported.
- Perform administrative operations from trusted provisioning code.
- Do not execute untrusted service code with repository administration credentials.
- The script rejects the `golden-path` and `golden-path-gitops` repositories.
- CODEOWNERS and CI check validation must succeed before branch protection is applied.
- Existing branch protection configuration is replaced by the protection policy.
- Repository settings and branch protection are applied through separate API requests and are not atomic.
- Keep developer access restricted until repository configuration succeeds.

## Local validation

Run the unit tests from the platform repository root:

```bash
python3 -B -m unittest discover \
  -s tests/provisioning \
  -p "test_*.py" \
  -v
```

Expected result:

```text
Ran 11 tests

OK
```

Unit tests use mocked GitHub API responses and do not modify live repositories.

## Live acceptance testing

Use a disposable private service repository and an independent reviewer.

| Test | Expected result |
| --- | --- |
| Passing CI without approval | Merge blocked |
| Failing CI with approval | Merge blocked |
| Passing CI with independent approval | Merge permitted |
| New commit following approval | Previous approval dismissed |

### Inspect repository settings

```bash
gh api "repos/golden-path-teambravo/$SERVICE_NAME" \
  --jq '{
    allow_squash_merge,
    allow_merge_commit,
    allow_rebase_merge,
    delete_branch_on_merge
  }'
```

### Inspect branch protection

```bash
gh api "repos/golden-path-teambravo/$SERVICE_NAME/branches/main/protection"
```

### Inspect pull request checks

```bash
gh pr checks "$PR_NUMBER" \
  --repo "golden-path-teambravo/$SERVICE_NAME"
```

### Inspect merge eligibility

```bash
gh pr view "$PR_NUMBER" \
  --repo "golden-path-teambravo/$SERVICE_NAME" \
  --json url,headRefOid,reviewDecision,mergeStateStatus,statusCheckRollup
```

Record the relevant PR URLs, workflow runs, review decisions and merge-blocking evidence.

Do not claim successful live enforcement solely from unit test results or API configuration responses.

Remove the disposable test repository after validation and evidence collection, subject to team approval.

## References

- [TEAMBRAVO-59](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-59/): Enforce review and workflow rules on service repos.
- [TEAMBRAVO-66](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-66/): Set up scoped GitHub access for the front door.
- [TEAMBRAVO-67](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-67/): Generate a service repo from an approved request.
- [Reusable Workflow Release, Upgrade and Rollback](workflow-release-and-rollback.md)

### Multiple CI checks for one commit

GitHub may return more than one `build / Test and Build` check for a commit
when CI is dispatched again or runs in separate check suites. `filter=latest`
only removes older checks within each suite. Setup and verification therefore
select the highest check-run ID for the exact requested commit, required check
name and GitHub Actions App (ID `15368`). All result pages are considered.
A newer failed check blocks setup; a newer queued or running check makes setup
wait. An older passing check never overrides it. Required branch protections
are unchanged. After this fix is merged, an independent approver can comment
`/retry` on the existing approved request to resume provisioning.
