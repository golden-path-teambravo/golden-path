# Service request flow: end-to-end test

Tests the front door from an issue to a ready service repository, for one web
service and one worker. It covers invalid inputs, repeated requests,
concurrent runs and a failure halfway through setup.

No AWS resources are created. The flow creates GitHub repositories and opens
PRs, which are cleaned up afterwards.

## Before testing

- [ ] PRs #67, #68 and #69 (duplicate prevention, `/retry`, status comment) are merged.
- [ ] `SERVICE_REQUEST_APPROVERS` is set (Settings → Secrets and variables → Actions → Variables).
- [ ] `golden-path` Settings → Actions → General → Access is "Accessible from repositories in the golden-path-teambravo organization".
- [ ] One requester and one different approver are available.

## Requests used

| Request | Issue | Service | Type |
|---|---|---|---|
| Worker | #58 | `test-worker` | Go worker |
| Web | new | `test-web` | Go web service |

## Tests

Pass means every item in "Expected" is true. Record the run link and the result.

### Invalid inputs

| ID | Test | How | Expected | Result |
|---|---|---|---|---|
| T1 | Invalid name | Open a request named `Test_Web!!` | Validation fails, the issue gets an error comment, nothing is created | |
| T2 | Reserved name | Open a request named `argocd` | Validation fails, nothing is created | |
| T3 | Name owned by another request | Open a new request named `test-worker` (already created by #58), then approve it | The run stops with "belongs to a different request" and `test-worker` is unchanged | |

### Approval and retry rules

| ID | Test | How | Expected | Result |
|---|---|---|---|---|
| T4 | Self-approval | The requester adds `approved` to their own request | The run stops at Check Approval, nothing is created | |
| T5 | Retry by the requester | The requester comments `/retry` | The run stops at Check Approval | |
| T6 | Not an exact command | An approver comments `/retry please` | No setup run starts | |

### Happy path

| ID | Test | How | Expected | Result |
|---|---|---|---|---|
| T7 | Worker request | An approver adds `approved` to #58 | Run is green. `test-worker` is private, has description "Created by service request #58" and topics `linkly-service` and `team-<team>`. An ECR PR is opened. The status comment shows each step and its links | |
| T8 | Web request | An approver adds `approved` to the `test-web` request | Same as T7, using the web template | |
| T9 | Generated CI | Open the Actions tab of `test-worker` and `test-web` | The CI run from the first push is green | |

### Repeats and concurrency

| ID | Test | How | Expected | Result |
|---|---|---|---|---|
| T10 | Repeated approval | Remove `approved` from #58 and add it again | Run is green and reuses everything: one repository with only its first commit, the same ECR PR, and one status comment that is updated, not duplicated | |
| T11 | Concurrent runs | An approver posts `/retry` twice on #58 within a few seconds | The second run waits for the first (one concurrency group per request). Both end green with no duplicates | |

### Failure halfway and resume

| ID | Test | How | Expected | Result |
|---|---|---|---|---|
| T12 | Real failure halfway | Before approving a new web request named `test-resume`, push a branch `feat/ecr-request-test-resume` from `main` with one extra file, `docs/testing/blocker.txt`. Then approve the request | Run fails in "Propose ECR Infrastructure" because the branch has a change other than the service's ECR file. `test-resume` is created with its code and topics. The status comment shows setup done, the ECR step failed with its reason and next step, and the run link. No ECR PR exists | |
| T13 | Retry completes it | Delete the `feat/ecr-request-test-resume` branch. An approver comments `/retry` on the request | Run is green. The repository is reused (still only its first commit) and code is not regenerated. One ECR PR is opened. The same status comment is updated to show the ECR step done (no second comment). The progress record still holds the original repository step | |

## Defects found

Track each as its own ticket and link it here.

| ID | Defect | Ticket |
|---|---|---|
| D1 | Generated service repositories cannot publish images. The ECR push role still only trusts `golden-path` (`terraform/foundation/main.tf`, `ecr_publishers`), and the templates' CI only builds and scans |[TEAMBRAVO-108](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-108/) |
| D2 | The ECR PR is opened with `GITHUB_TOKEN`, so it may not trigger Terraform CI (raised by Feras on PR #67) | |

## Clean-up

- Close the test ECR PRs and delete their branches.
- An org owner deletes the `test-worker`, `test-web` and `test-resume` repositories.
- Close the test issues.
- Delete the `feat/ecr-request-test-resume` branch if T13 was not run.

## Results summary

Date: · Tester: · Approver:

Fill in when the tests have run: how many passed, and the defect tickets raised.
