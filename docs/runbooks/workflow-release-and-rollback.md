# Reusable Workflow Release, Upgrade and Rollback

## Purpose

Reusable CI/CD workflows are released using version tags so that consuming
services can adopt workflow changes independently of changes to `main`.

This provides controlled upgrades, consistent CI behaviour and a straightforward
rollback mechanism.

## Shared workflows

| Workflow | Purpose |
| --- | --- |
| `reusable-build.yml` | Application testing, image building, vulnerability scanning and SBOM generation |
| `reusable-publish.yml` | Publishing accepted container images |

The shared workflows are located in `.github/workflows/`.

## Versioning convention

Workflow releases use annotated Git tags following this convention:

```text
workflows-vMAJOR.MINOR.PATCH
```

| Version component | Purpose |
| --- | --- |
| MAJOR | Breaking changes to the workflow interface or behaviour |
| MINOR | Backwards-compatible functionality |
| PATCH | Backwards-compatible fixes and improvements |

Release candidates may use a pre-release suffix:

```text
workflows-v0.1.1-rc.1
```

Existing release tags must not be moved, overwritten or reused.

Stable releases must reference reviewed, merged and validated commits on
`main`. Pre-release tags may be used for isolated testing before adoption.

## Initial release

The initial shared workflow release is:

```text
workflows-v0.1.0
```

It references the following commit:

```text
c4f74ea792ee767c661af8f2e3edacf98e4b99ed
```

The Go and Python example callers demonstrate consumption of this release:

- `.github/workflows/example-go-versioned.yml`
- `.github/workflows/example-python-versioned.yml`

The existing local callers remain available for validating unreleased
workflow changes.

## Release procedure

### 1. Validate the workflow changes

Before creating a stable release:

- Ensure the relevant PRs have been independently reviewed and merged.
- Confirm that required CI checks have passed.
- Review changes to workflow inputs, outputs, permissions and security controls.
- Determine whether the changes are backwards compatible.
- Select an appropriate version number.

### 2. Identify the release commit

```bash
git switch main
git pull --ff-only
git fetch origin --tags
git log -5 --oneline
git tag --list 'workflows-*' --sort=-version:refname
```

Identify the reviewed and validated commit to release.

### 3. Create and publish an annotated tag

The following commands are illustrative. Substitute the approved release version
and commit SHA before execution.

```bash
VERSION="workflows-v0.1.1"
RELEASE_COMMIT="<VALIDATED_COMMIT_SHA>"

git tag -a "$VERSION" "$RELEASE_COMMIT" \
  -m "Release shared workflows v0.1.1"

git push origin "$VERSION"
```

Do not publish a new stable version solely to test the upgrade procedure.

### 4. Verify the published tag

```bash
git ls-remote --tags origin "refs/tags/$VERSION*"
```

For an annotated tag, the reference ending in `^{}` identifies the underlying
commit.

Confirm that the published tag references the intended commit.

## Consumer upgrade procedure

Consuming services must reference an explicit workflow release rather than
the moving `main` branch.

For example:

```yaml
jobs:
  build:
    uses: golden-path-teambravo/golden-path/.github/workflows/reusable-build.yml@workflows-v0.1.0
    with:
      test_command: cd examples/go && go test ./...
      dockerfile_path: examples/go/Dockerfile
```

To upgrade:

1. Identify the intended workflow version.
2. Review the changes between the current and proposed versions.
3. Check compatibility with the service's workflow inputs, outputs and
   permissions.
4. Create a feature branch in the consuming repository.
5. Update the version reference in the caller workflow.
6. Open a PR and run the required CI checks.
7. Verify that the intended workflow version was executed.
8. Obtain independent approval and merge the PR.

A release tag must not be changed to upgrade existing consumers.

Each consumer controls when it adopts a new version.

## Consumer rollback procedure

If a new workflow version introduces a regression:

1. Identify the last successfully validated workflow version.
2. Create a fix branch in the consuming repository.
3. Restore the caller's previous workflow version reference.
4. Open a PR and run the required CI checks.
5. Verify that the previous workflow version was executed successfully.
6. Obtain independent approval and merge the rollback PR.

For example:

```diff
- uses: golden-path-teambravo/golden-path/.github/workflows/reusable-build.yml@workflows-v0.1.1
+ uses: golden-path-teambravo/golden-path/.github/workflows/reusable-build.yml@workflows-v0.1.0
```

A workflow rollback restores the CI workflow version. It does not automatically
roll back application deployments or previously published container images.

## Validation evidence

The upgrade and rollback procedure was tested on 19 December 2026 using both
the Go and Python example callers.

### Tested versions

| Version | Target commit |
| --- | --- |
| `workflows-v0.1.0` | `c4f74ea792ee767c661af8f2e3edacf98e4b99ed` |
| `workflows-v0.1.1-rc.1` | `aebd3c94cb3fcd537248c636fd9c585e08753261` |

The release candidate was created on an isolated branch and changed the
vulnerability scanning step name without modifying its scanning logic.

This provided an observable difference between workflow versions.

### Test results

| Stage | Version | Go | Python |
| --- | --- | --- | --- |
| Upgrade | `workflows-v0.1.1-rc.1` | [Passed](https://github.com/golden-path-teambravo/golden-path/actions/runs/50491419333) | [Passed](https://github.com/golden-path-teambravo/golden-path/actions/runs/50491419332) |
| Rollback | `workflows-v0.1.0` | [Passed](https://github.com/golden-path-teambravo/golden-path/actions/runs/50492555950) | [Passed](https://github.com/golden-path-teambravo/golden-path/actions/runs/50492555964) |

Workflow execution was independently distinguishable through GitHub Actions
job step metadata:

| Version | Verified step name | Result |
| --- | --- | --- |
| `workflows-v0.1.1-rc.1` | Scan Docker Image for Critical Vulnerabilities | Success |
| `workflows-v0.1.0` | Scan Docker Image | Success |

The step metadata was retrieved using:

```bash
gh run view <RUN_ID> --json jobs --jq '
  .jobs[].steps[] |
  select(.name | contains("Scan Docker Image")) |
  {name, conclusion}
'
```

Terraform checks and PR title validation also passed during the upgrade
and rollback tests.

The tests demonstrated workflow version switching for the reusable build
workflow. They did not test ECR publishing or application deployment rollback.

The validation PR was closed without merging. The release candidate was
not adopted as a stable release.

## Security considerations

- Preserve existing vulnerability scanning and SBOM requirements.
- Review changes to workflow permissions before adopting new versions.
- Continue pinning third-party GitHub Actions to commit SHAs.
- Do not rewrite published workflow tags.
- Restrict release tag creation and modification to authorised maintainers
  where repository controls support it.
- Recognise that Git tags can technically be modified unless protected.
  Full commit SHA references provide stronger immutability guarantees.

## References

- [TEAMBRAVO-58](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-58/)
- [PR #43: Versioned workflow callers](https://github.com/golden-path-teambravo/golden-path/pull/43)
- [PR #44: Upgrade and rollback validation](https://github.com/golden-path-teambravo/golden-path/pull/44)
