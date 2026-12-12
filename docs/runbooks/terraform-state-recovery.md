# Terraform state recovery

How to recover a previous version of a Terraform state file from the versioned S3 backend, and how the procedure is tested on a disposable state (TEAMBRAVO-50).

Live recovery affects shared infrastructure. Follow [Recovering live state](#recovering-live-state) only with team approval.

## Objectives and acceptance criteria

The test practises restoring a previous S3 version of a **disposable** state key. Live bootstrap, foundation (IAM) and platform state stay untouched.

The ticket is done when:

- The test state is recovered and its contents are verified.
- All test artefacts are removed.
- The recovery steps are documented. No state is committed.

The test needs the London backend and coordination with TEAMBRAVO-23 (foundation teardown) before any write to the bucket.

## Backend

| Setting | Value |
|---|---|
| Account / region | `264724983119` / `eu-west-2` |
| Bucket | `linkly-tfstate-264724983119-eu-west-2` |
| Live state keys | `bootstrap/terraform.tfstate`, `foundation/terraform.tfstate`, `platform/terraform.tfstate` |
| Locking | Native S3 lockfile, `<key>.tflock` |
| Versioning | Enabled. MFA Delete is not configured. |
| Encryption / public access | SSE-S3 (AES256) / all four blocks on |
| Lifecycle rules | None, so previous versions are kept indefinitely |
| Object Lock / bucket policy | None |

Two things follow from this:

- **Any version can be restored**, because nothing expires old versions.
- **Versioning is not a complete backup.** Anyone with `s3:DeleteObjectVersion` in the account can permanently delete versions. There is no Object Lock or MFA Delete to prevent it.

## How recovery works

A restore **copies** a known-good version back on top of the key with `copy-object`. S3 stores the copy as a new current version and keeps every older version, including the bad one, for investigation. Recovery never deletes versions.

- **Corrupted state:** the newest version is unreadable or wrong. Restore the last good version.
- **Lost state:** the object was deleted, so a delete marker is now the newest version and Terraform finds no state. `terraform state list` exits `1` with only `No state file was found!` and its explanation, and `terraform plan` would create everything. Any other error, such as access denied or expired credentials, is a different problem: stop and investigate it before restoring. Restore the last good version.

## Recovering live state

**Before you start:**

1. Stop every change to the affected root, and tell the team in the team thread who is operating:
   - No `Terraform Apply` runs (`.github/workflows/terraform-apply.yml`). Its `terraform-platform` concurrency group only queues pipeline runs behind each other; it does not cover local Terraform, `scripts/teardown.sh` or this procedure.
   - No merges to `main` that touch `terraform/platform/**`, `terraform/modules/**`, `terraform/foundation/**` or `.github/workflows/terraform-apply.yml`. Each one starts a Final Plan automatically.
   - No `scripts/teardown.sh` runs and no local `terraform` commands against the root.
   - Check that no run of either Terraform workflow is queued, running or waiting. Paste this into Git Bash. It prints `STOP` and returns a non-zero status if `gh` is not signed in, GitHub cannot be reached, any query fails or any run is found:

     ```bash
     tf_workflows_idle() {
       local wf s out busy=0
       gh auth status --hostname github.com > /dev/null 2>&1 ||
         { echo "STOP: gh is not installed or not signed in to github.com"; return 1; }
       for wf in terraform-apply.yml terraform-ci.yml; do
         for s in queued in_progress waiting requested pending; do
           if ! out="$(gh run list --repo golden-path-teambravo/golden-path --workflow "$wf" \
               --status "$s" --json databaseId,event,createdAt \
               --jq '.[] | "\(.databaseId) \(.event) \(.createdAt)"')"; then
             echo "STOP: could not list $wf runs with status $s"; return 1
           fi
           [[ -z "$out" ]] || { echo "STOP: $wf has runs with status $s:"; echo "$out"; busy=1; }
         done
       done
       [[ $busy -eq 0 ]] || return 1
       echo "OK: no queued, running or waiting run of either workflow"
     }
     tf_workflows_idle
     ```

     A clean result only shows that GitHub has nothing queued or running at that moment. It does not replace the team's agreement in the thread: get that agreement first, then run the check again just before you start.

2. Read [Safety precautions](#safety-precautions-and-rollback).
3. Run every command from Git Bash with the `linkly` profile.

**Steps:**

1. Set the variables, then check the environment and the account. Continue only if the check prints `OK`:

   ```bash
   export AWS_PROFILE=linkly AWS_REGION=eu-west-2 AWS_PAGER="" AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true
   export TF_WORKSPACE=default      # Terraform must read the same key as the S3 commands
   ACCOUNT=264724983119
   BUCKET=linkly-tfstate-264724983119-eu-west-2
   KEY=platform/terraform.tfstate   # the affected state
   S3=(--bucket "$BUCKET" --expected-bucket-owner "$ACCOUNT")
   recovery_env_ok() {
     local v s acct
     for v in $(compgen -e); do
       case "$v" in
         AWS_ACCESS_KEY_ID | AWS_SECRET_ACCESS_KEY | AWS_SESSION_TOKEN | TF_CLI_ARGS | TF_CLI_ARGS_* | TF_DATA_DIR | \
           TF_LOG | TF_LOG_* | AWS_ENDPOINT_URL | AWS_ENDPOINT_URL_* | AWS_S3_ENDPOINT | AWS_STS_ENDPOINT | \
           AWS_IAM_ENDPOINT | AWS_DYNAMODB_ENDPOINT | AWS_SSO_ENDPOINT)
           echo "STOP: unset $v"; return 1 ;;
         *) ;;
       esac
     done
     for s in endpoint_url services; do
       [[ -z "$(aws configure get "$s" --profile linkly 2>/dev/null)" ]] ||
         { echo "STOP: the linkly profile sets $s"; return 1; }
     done
     acct="$(aws sts get-caller-identity --query Account --output text)" || { echo "STOP: no valid AWS session"; return 1; }
     acct="${acct//$'\r'/}"
     [[ "$acct" == "$ACCOUNT" ]] || { echo "STOP: signed in to account $acct, expected $ACCOUNT"; return 1; }
     echo "OK: account $ACCOUNT; no credential, Terraform or endpoint overrides"
   }
   recovery_env_ok
   ```

   The check stops on credentials in environment variables, on inherited Terraform settings that change what `init`, `plan` or `apply` do or where Terraform keeps its data and logs, and on any custom AWS endpoint, including an `endpoint_url` or `services` setting in the `linkly` profile. Unset the variable or remove the profile setting, then run it again.

2. Confirm nobody holds the lock. The command must fail with `(404)`. Any other error means you can't tell, so stop.

   ```bash
   aws s3api head-object "${S3[@]}" --key "$KEY.tflock"
   ```

3. List the key's history, newest first:

   ```bash
   aws s3api list-object-versions "${S3[@]}" --prefix "$KEY" --output table --query \
     "[(Versions||\`[]\`)[?Key=='$KEY'].[LastModified,VersionId,Size,IsLatest], (DeleteMarkers||\`[]\`)[?Key=='$KEY'].[LastModified,VersionId,'DELETE-MARKER',IsLatest]][]"
   ```

4. Record the current version ID, for rollback. Then download the candidate version into a private local folder and check it:

   ```bash
   GOOD='<version id to restore>'                       # replace with the ID from step 3
   CURRENT='<current version id or delete marker id>'   # replace; needed for rollback
   umask 077; SAFE="$(mktemp -d)"
   aws s3api get-object "${S3[@]}" --key "$KEY" --version-id "$GOOD" "$SAFE/candidate.tfstate" >/dev/null
   python -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print("serial",d["serial"],"lineage",d["lineage"],"resources",len(d["resources"]))' "$SAFE/candidate.tfstate"
   sha256sum "$SAFE/candidate.tfstate"
   ```

   The lineage must match the root's lineage. Live state can contain secrets: never print it, share it or commit it.

5. Restore by copying the good version back. The key and version ID must be URL-encoded in `--copy-source`.

   ```bash
   enc() { python -I -c 'import sys,urllib.parse as u;print(u.quote(sys.argv[1],safe=sys.argv[2]))' "$1" "$2"; }
   NEW="$(aws s3api copy-object "${S3[@]}" --key "$KEY" \
     --copy-source "$BUCKET/$(enc "$KEY" /)?versionId=$(enc "$GOOD" '')" \
     --expected-source-bucket-owner "$ACCOUNT" --server-side-encryption AES256 \
     --query VersionId --output text)"; NEW="${NEW//$'\r'/}"; echo "new current version: $NEW"
   ```

6. Verify the restore from the affected root, in the same terminal as step 1:

   ```bash
   restore_verified() {
     local now got want ws
     [[ -n "$NEW" ]] || { echo "STOP: no new version ID from step 5"; return 1; }
     now="$(aws s3api head-object "${S3[@]}" --key "$KEY" --query VersionId --output text)" ||
       { echo "STOP: cannot read the current version of $KEY"; return 1; }
     [[ "${now//$'\r'/}" == "$NEW" ]] || { echo "STOP: the current version is not $NEW"; return 1; }
     aws s3api get-object "${S3[@]}" --key "$KEY" --version-id "$NEW" "$SAFE/restored.tfstate" >/dev/null ||
       { echo "STOP: cannot download version $NEW"; return 1; }
     got="$(sha256sum < "$SAFE/restored.tfstate")" || { echo "STOP: cannot hash restored.tfstate"; return 1; }
     want="$(sha256sum < "$SAFE/candidate.tfstate")" || { echo "STOP: cannot hash candidate.tfstate"; return 1; }
     got="${got%% *}"; want="${want%% *}"
     [[ "$got" =~ ^[0-9a-f]{64}$ && "$want" =~ ^[0-9a-f]{64}$ ]] || { echo "STOP: missing or invalid SHA-256"; return 1; }
     [[ "$got" == "$want" ]] || { echo "STOP: the restored object does not match candidate.tfstate"; return 1; }
     ws="$(terraform workspace show)" || { echo "STOP: terraform workspace show failed"; return 1; }
     [[ "${ws//$'\r'/}" == default ]] || { echo "STOP: Terraform workspace is not default"; return 1; }
     echo "OK: $NEW is the current version, SHA-256 $got matches candidate.tfstate, workspace default"
   }
   restore_verified && terraform state list && terraform plan -input=false
   ```

   `terraform state list` and `terraform plan` run only if every check passes. On `STOP`, do not continue: the restore is unverified. Find the cause, and roll back to `CURRENT` if needed (see [Safety precautions](#safety-precautions-and-rollback)).

   - The check prints `OK`: the restored version is current, both SHA-256 values are valid and equal, and the workspace is `default`. Any other workspace stores its state under `env:/<workspace>/`, not under `$KEY`, so its results say nothing about the restored object.
   - `terraform state list` shows the expected resources.
   - `terraform plan` (never `apply`) shows no unexpected changes. Review every change it does show with the team before any apply.

7. Delete the local copies (`rm -rf "$SAFE"`), post the outcome, then tell the team that applies, merges and teardown can resume.

## Practice test on a disposable state

The test runs the procedure above end to end on a throwaway key. It uses [`tb50.sh`](#appendix-test-script), kept in this runbook so nothing permanent is added to the repository.

### Test key

Each run uses a unique key that cannot collide with live state:

```text
recovery-test/teambravo-50/<UTC timestamp>-<6 hex characters>/terraform.tfstate
```

The script checks the key against that exact pattern and against the three live keys before any AWS call that uses it.

### Prerequisites

- **Terraform 1.16.2**, the repository pin, installed separately. See [Terraform 1.16.2 verification](#terraform-1162-verification).
- **AWS CLI v2, Python 3 and Git Bash**, signed in with `aws login --profile linkly`.
- **No credentials or overrides in environment variables.** The script refuses to run if `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` or `AWS_SESSION_TOKEN` is set, or if any of these is exported: `TF_CLI_ARGS`, `TF_CLI_ARGS_*`, `TF_DATA_DIR`, `TF_LOG`, `TF_LOG_*`, `AWS_ENDPOINT_URL`, `AWS_ENDPOINT_URL_*` or the older `AWS_S3_ENDPOINT`, `AWS_STS_ENDPOINT`, `AWS_IAM_ENDPOINT`, `AWS_DYNAMODB_ENDPOINT` and `AWS_SSO_ENDPOINT`. It also refuses an `endpoint_url` or `services` setting in the `linkly` profile, and sets `AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true` so that only the default AWS endpoints are used.
- **A local evidence folder outside every Git repository**, passed as `WORK`. Nothing in it is deleted automatically.
- **TEAMBRAVO-23 coordinated and the test window posted in the team thread.** During the window there are no `Terraform Apply` runs, no `scripts/teardown.sh` runs and no merges that start the pipeline, as in step 1 of [Recovering live state](#recovering-live-state). The test writes only under `recovery-test/`, but `tb50.sh` stops if live state metadata changes, so any live change ends the run early.

### Disposable configuration

`create` writes this to `$WORK/root/main.tf`. It uses Terraform's built-in `terraform_data` resource, so it creates no AWS resources and downloads no provider. After `init`, and again at the start of `corrupt` and `lose`, the script reads the backend record in `$WORK/root/.terraform/` and stops unless it is exactly this configuration with the run's key: no other setting, such as an endpoint, credentials or a workspace prefix, may be present, and the workspace must be `default`.

```hcl
terraform {
  required_version = "= 1.16.2"
  backend "s3" {
    bucket              = "linkly-tfstate-264724983119-eu-west-2"
    region              = "eu-west-2"
    profile             = "linkly"
    encrypt             = true
    use_lockfile        = true
    allowed_account_ids = ["264724983119"]
    # key is passed at init and must be under recovery-test/teambravo-50/
  }
}

variable "marker" {
  type = string
}

resource "terraform_data" "recovery_test" {
  input = var.marker
}
```

### Running the test

Run each phase separately and review its output before the next:

```bash
export TF_BIN="$HOME/tools/terraform-1.16.2/terraform.exe"   # path to Terraform 1.16.2
WORK="<evidence folder>/run-$(date -u +%Y%m%dT%H%M%SZ)"; export WORK
bash tb50.sh preflight        # read-only checks
bash tb50.sh create           # writes v1, v2, v3 of the test state
bash tb50.sh corrupt          # corrupt, then restore v3 and verify
bash tb50.sh lose             # delete (marker only), then restore v3 and verify
bash tb50.sh cleanup-list     # read-only: lists what cleanup would delete
#   review $WORK/delete-list.tsv before continuing
bash tb50.sh cleanup-delete   # permanently deletes the listed test versions only
```

| Phase | What it does | Writes to S3 |
|---|---|---|
| `preflight` | Checks the account, bucket owner, region, versioning and the Terraform version. Records live state metadata (HEAD only). | No |
| `create` | Records a live-state baseline and checks the run prefix is empty. Checks the initialised backend, then applies the configuration with markers `v1`, `v2` and `v3`. Saves each version's ID, SHA-256, serial and lineage. | Test key |
| `corrupt` | Checks the initialised backend. Uploads a truncated copy of v3, so `terraform plan` must fail. Restores v3 with `copy-object`, then verifies. | Test key |
| `lose` | Checks the initialised backend. Deletes the object without a version ID, which only adds a delete marker. Checks that the marker is the newest entry of the test key, that no current version remains and that `head-object` returns 404. `state list` must then report no state: exit 1 with exactly the `No state file was found!` message, or exit 0 with an empty list. Any other result stops the test. `plan -detailed-exitcode` must return 2. Restores v3, then verifies. | Test key |
| `cleanup-list` | Lists every version and delete marker of exactly the test state and its lockfile. Stops if the run prefix holds anything else. Saves the list's SHA-256. | No |
| `cleanup-delete` | Before the first delete, checks every listed key and version ID and confirms that every listed version still exists. Then deletes them one at a time, re-checking the lock and the version before each. Confirms the run prefix is empty. | Test key and lockfile (permanent) |
| `rebaseline` | Records a new live-state baseline, only after a change has been investigated | No |

### Verification

After each restore, the script aborts unless all of these hold:

- The SHA-256 of the current object equals the SHA-256 of v3.
- The serial and lineage equal v3's, and the stored marker is `v3`.
- `terraform state list` exits 0 with nothing on stderr and returns exactly `terraform_data.recovery_test`.
- `terraform plan -detailed-exitcode` returns `0` (no changes).

Corruption must make `plan` fail. Loss must make it propose recreating the resource (exit `2`), and that plan is never applied.

### Cleanup

Only `cleanup-delete` deletes anything, and it deletes only:

- versions and delete markers whose key is **exactly** the run's `terraform.tfstate` or `terraform.tfstate.tflock`;
- entries listed by `cleanup-list` and reviewed by the operator. It stops if the list file changed after review.

Before the first delete, every entry must have exactly two columns, one of those two keys and a well-formed version ID: ASCII letters, digits and `. _ ~ + / = -`, at most 1,024 characters. No entry may appear twice, and every listed version must still exist. Otherwise nothing is deleted. Version IDs are compared in Bash and never put into an S3 query. Just before each delete, the script checks again that the test lock is absent and that the version appears exactly once in a fresh listing of that key's versions and delete markers. Afterwards the run prefix must be empty, and live state metadata must equal the baseline. Keep the `WORK` folder until the evidence has been recorded on the ticket, then delete it.

## Safety precautions and rollback

- **Never write, restore or delete live state during the test.** The script reads live state with HEAD requests only, never downloading contents. It stops if live metadata changes, or if any check cannot tell a missing object (404) from an access problem (403).
- **Every write checks first that the test lock is absent.**
- **Inherited overrides are refused, not overridden.** The script and the step 1 check stop on Terraform argument, data-directory and logging variables and on custom AWS endpoints, so Terraform and the AWS CLI always use the same bucket, key and default AWS endpoints.
- **Credentials come only from the `linkly` profile.** Logs hold only the script's own messages, version IDs, hashes and AWS error codes. Terraform output stays in `WORK`.
- **Never commit state, plans, version lists or the `WORK` folder.**
- **Never delete versions to recover.** Always copy the good version forward.
- **Rollback of a restore:** copy the version recorded as `CURRENT` back the same way as in step 5. If `CURRENT` was a delete marker, roll back with `aws s3api delete-object "${S3[@]}" --key "$KEY"`, which adds a new delete marker.
- **If a test phase fails:** stop. The evidence stays in `WORK`. Check `evidence.log`, then either re-run the phase or go straight to `cleanup-list` and `cleanup-delete`. If live metadata changed, find out who changed it before running `rebaseline`.

## Terraform 1.16.2 verification

Install the pinned version in its own folder without changing `PATH` or replacing other Terraform installs. Check both the signature and the checksum:

```bash
V=1.16.2; OS=windows_amd64   # or linux_amd64, darwin_arm64, darwin_amd64
B="https://releases.hashicorp.com/terraform/$V"
curl -fsSL --proto '=https' --remote-name-all \
  "$B/terraform_${V}_${OS}.zip" "$B/terraform_${V}_SHA256SUMS" "$B/terraform_${V}_SHA256SUMS.sig"
GNUPGHOME="$(mktemp -d)"; export GNUPGHOME   # throwaway keyring
curl -fsSL --proto '=https' https://www.hashicorp.com/.well-known/pgp-key.txt | gpg --batch --import
gpg --batch --fingerprint security@hashicorp.com   # must show C874 011F 0AB4 0511 0D02 1055 3436 5D94 72D7 468F
gpg --batch --verify "terraform_${V}_SHA256SUMS.sig" "terraform_${V}_SHA256SUMS"
grep "terraform_${V}_${OS}.zip" "terraform_${V}_SHA256SUMS" | sha256sum -c -
mkdir -p "$HOME/tools/terraform-$V" && unzip -q -n "terraform_${V}_${OS}.zip" -d "$HOME/tools/terraform-$V"
"$HOME/tools/terraform-$V/terraform" version   # must report Terraform v1.16.2
```

Confirm the fingerprint against a second source, such as HashiCorp's [security page](https://www.hashicorp.com/en/trust/security) or `keys.openpgp.org`.

## Evidence

### Read-only preflight (2026-12-10, 18:59 UTC)

| Check | Result |
|---|---|
| Profile and account | `linkly`, `264724983119` |
| Bucket owner and region | Owned by `264724983119`, `eu-west-2` |
| Versioning | `Enabled` (MFA Delete not configured) |
| Encryption / public access | AES256 / all four blocks on |
| Lifecycle / Object Lock / bucket policy | None / none / none |
| `recovery-test/teambravo-50/` | Empty: no versions or delete markers |
| Live state metadata (HEAD only) | All three keys present. Nothing was downloaded or changed. |

### Terraform 1.16.2 (2026-12-10)

| Check | Result |
|---|---|
| Signing key fingerprint | `C874011F0AB405110D02105534365D9472D7468F`. It matched in HashiCorp's `.well-known` key, `keys.openpgp.org` and HashiCorp's security page. |
| `SHA256SUMS` signature | Good signature from HashiCorp Security (signing subkey `C820C6D5CD27AB87`) |
| `terraform_1.16.2_windows_amd64.zip` | SHA-256 `6ef140ce1d399dc43b8315194176ddc2dfb5c21d607968e82ef20a55cfff40d0`, matches `SHA256SUMS` |
| Binary | Reports `Terraform v1.16.2` |

### Script checks (2026-12-12, local only)

Run on the appendix script with Terraform 1.16.2. Nothing contacted AWS: Terraform used a local S3 stub or a local backend, and AWS CLI calls were mocked.

| Suite | Result | What it covers |
|---|---|---|
| Syntax and lint | Pass | `bash -n` on the script and every `bash` block in this runbook; ShellCheck 0.12.0 at default and style severity |
| Recovery regression | 47/47 | Missing-state detection against real Terraform output, access and credential errors, delete-marker checks and version ID validation |
| Workspace | 9/9 | An inherited `TF_WORKSPACE` is overridden, and Terraform reads exactly the test key |
| Overrides and backend | 65/65 | Inherited Terraform, credential and endpoint variables and profile endpoint settings stop the script before any AWS call. Real `init` records with a different bucket, key, region, endpoint, profile, lock setting or workspace fail the backend check. Invalid, injected, duplicate or missing versions, including a missing version after a valid first entry, stop `cleanup-delete` before any delete. A version that disappears, or a lock that appears, stops it before the next delete. |
| Manual steps | 20/20 | The step 1 check stops on a wrong account, a missing session, overrides and a profile endpoint. The step 6 check stops, without running `state list` or `plan`, on a missing new version ID, a failed HEAD request or download, a failed, empty or malformed SHA-256, a mismatch, another current version or a non-default workspace. |
| Workflow check | 18/18 | `tf_workflows_idle` stops when `gh` is missing or signed out, a query fails, or any run is queued, running or waiting |

The overrides suite also confirms that an evidence folder inside a Git repository is refused, and that phases that need an existing run stop when there isn't one.

### Live test (2026-12-12, 21:06–21:35 UTC)

Run `20261212T212522Z-0eb4f0`, in the testing window agreed with the team. It used the appendix script at commit `9f95203` and Terraform 1.16.2 against the London bucket. Live state was read with HEAD requests only, and was never written, restored or downloaded.

| # | Checkpoint | Result |
|---|---|---|
| 1 | Workflow check and preflight, run at 21:06 and repeated at 21:25 | Pass. No queued, running or waiting runs of either Terraform workflow. Account, bucket owner, region, versioning and Terraform version correct. Test prefix empty. |
| 2 | Three disposable versions | Pass. Backend record verified: bucket, test key, region, profile, `default` workspace and no other settings. v1–v3 written with serials 1–3 and a single lineage. |
| 3 | Corruption | Pass. A truncated upload made `plan` fail with "Unsupported state file format". v3 was restored as a new version, and the step 6 checks passed: SHA-256 equal to v3, serial 3, the same lineage and a no-change plan. |
| 4 | Loss | Pass. A delete marker became the newest entry. `state list` reported exactly "No state file was found!", and `plan` proposed recreating the resource; the plan was not applied. v3 was restored and the same checks passed. |
| 5 | Independent verification | Pass. A separate read-only check of the current test object agreed: SHA-256, serial and lineage. |
| 6 | Cleanup | Pass. 27 entries were listed: 6 state versions and 1 delete marker, plus 10 lockfile versions and 10 lockfile delete markers. The list was reviewed and approved, and its checksum was unchanged before deletion. All 27 were deleted, matching the approved list exactly. No versions or delete markers remain under the run prefix or under `recovery-test/teambravo-50/`. |
| 7 | Live state | Pass. The bootstrap, foundation and platform state files were unchanged after every phase and after cleanup: version ID, ETag, last-modified time and size identical to the baseline taken before the first write. |

The sanitised logs are kept outside the repository, for the TEAMBRAVO-50 ticket. They contain no credentials or state contents.

## Acceptance-test checklist

- [x] London backend verified: account, owner, region and versioning (read-only)
- [x] Terraform 1.16.2 verified by signature and checksum
- [x] Test procedure, safety checks and cleanup documented
- [x] TEAMBRAVO-23 coordination confirmed and test window posted
- [x] Unique test prefix confirmed empty before the first write
- [x] Three test state versions created
- [x] Corruption detected; previous version restored; checksum, serial, lineage and plan verified
- [x] Loss detected; previous version restored; checksum, serial, lineage and plan verified
- [x] Test state and lockfile versions and delete markers removed; run prefix empty
- [x] Live state metadata unchanged from baseline
- [ ] Evidence recorded on TEAMBRAVO-50, with no state contents

## Appendix: test script

Save as `tb50.sh` outside the repository and run it as shown in [Running the test](#running-the-test).

```bash
#!/usr/bin/env bash
# TEAMBRAVO-50: practise restoring a previous S3 version of a disposable
# Terraform state. Live bootstrap, foundation and platform state are never
# written, restored or downloaded; only their metadata is read (HEAD).
#
# Usage: tb50.sh <preflight|create|corrupt|lose|cleanup-list|cleanup-delete|rebaseline>
# Inputs (environment):
#   TF_BIN  path to Terraform 1.16.2
#   WORK    local evidence folder outside every Git repository; never deleted
set -Eeuo pipefail
umask 077

# Credentials come only from the linkly profile. Environment keys would
# silently override it, so they are refused.
for v in AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN; do
  [[ -z "${!v:-}" ]] || { echo "ABORT: unset $v; only AWS_PROFILE=linkly is allowed" >&2; exit 1; }
done
# Inherited settings that could send Terraform or the AWS CLI to another
# bucket, key, endpoint or log file are refused, never silently overridden.
for v in $(compgen -e); do
  case "$v" in
    TF_CLI_ARGS | TF_CLI_ARGS_* | TF_DATA_DIR | TF_LOG | TF_LOG_* | AWS_ENDPOINT_URL | AWS_ENDPOINT_URL_* | \
      AWS_S3_ENDPOINT | AWS_STS_ENDPOINT | AWS_IAM_ENDPOINT | AWS_DYNAMODB_ENDPOINT | AWS_SSO_ENDPOINT)
      echo "ABORT: unset $v; inherited Terraform and AWS endpoint settings are not allowed" >&2; exit 1 ;;
    *) ;;
  esac
done
for s in endpoint_url services; do
  [[ -z "$(aws configure get "$s" --profile linkly 2>/dev/null)" ]] ||
    { echo "ABORT: the linkly profile sets $s; only the default AWS endpoints are allowed" >&2; exit 1; }
done
# AWS_IGNORE_CONFIGURED_ENDPOINT_URLS also makes the AWS CLI and Terraform
# ignore any endpoint set in the environment or AWS config files.
export AWS_PROFILE=linkly AWS_REGION=eu-west-2 AWS_PAGER="" AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true
# Terraform must use the default workspace. A TF_WORKSPACE left set in the
# terminal would make Terraform use env:/<workspace>/<key> in S3 while the
# recovery commands below check <key> itself.
export TF_WORKSPACE=default

ACCOUNT=264724983119
REGION=eu-west-2
BUCKET=linkly-tfstate-264724983119-eu-west-2
BASE_PREFIX=recovery-test/teambravo-50/
LIVE_KEYS=(bootstrap/terraform.tfstate foundation/terraform.tfstate platform/terraform.tfstate)
PHASE="${1:?usage: tb50.sh <preflight|create|corrupt|lose|cleanup-list|cleanup-delete|rebaseline>}"
TF_BIN="${TF_BIN:?set TF_BIN to Terraform 1.16.2}"
WORK="${WORK:?set WORK to a local evidence folder outside every repository}"
parent="$(dirname "$WORK")"
[[ -d "$parent" ]] || { echo "ABORT: parent folder of WORK does not exist" >&2; exit 1; }
if git -C "$parent" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "ABORT: WORK is inside a Git repository" >&2; exit 1
fi
mkdir -p "$WORK"
EVIDENCE="$WORK/evidence.log"
S3=(--bucket "$BUCKET" --expected-bucket-owner "$ACCOUNT")

# Logs hold only our own messages and AWS error codes: never command output
# that could contain credentials or state contents.
log()   { printf '%s [%s] %s\n' "$(date -u +%FT%TZ)" "$PHASE" "$*" | tee -a "$EVIDENCE"; }
abort() { log "ABORT: $*"; exit 1; }
trap 'log "ERROR at line $LINENO (exit $?)"' ERR
trap 'rc=$?; [[ $rc -eq 0 ]] || log "phase failed (exit $rc); evidence kept in WORK"' EXIT
awst()  { aws "$@" --output text | tr -d '\r'; }
sha()   { sha256sum < "$1" | cut -d' ' -f1; }
# Reduce an AWS CLI error to its HTTP status or error code only.
errcode() { grep -oE '\((40[0-9]|50[0-9])\)|\(([A-Za-z]+)\)|Not Found|Forbidden' <<<"$1" | head -1; }
facts() { # serial, lineage and the test marker of a test state file
  python -I -c 'import json,sys
d=json.load(open(sys.argv[1]))
m=[i["attributes"]["input"]["value"] for r in d.get("resources",[]) if r["type"]=="terraform_data" for i in r["instances"]]
print(d["serial"], d["lineage"], m[0] if m else "-")' "$1"
}
urlenc() { python -I -c 'import sys,urllib.parse as u;print(u.quote(sys.argv[1],safe=sys.argv[2]))' "$1" "$2"; }
# S3 version IDs are opaque, URL-ready strings of at most 1,024 bytes; older ones
# also use "+", "/" and "=". IDs are only compared in Bash, never put in a query.
# The ASCII set is spelt out because letter ranges can match accented letters in
# some locales; the length is checked apart because {1,1024} exceeds RE_DUP_MAX.
VERSION_ID_RE='^[ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~+/=-]+$'
valid_vid() { [[ "$1" != None && "$1" =~ $VERSION_ID_RE && ${#1} -le 1024 ]]; }
count_versions() { # versions plus delete markers under a prefix
  # shellcheck disable=SC2016 # backticks are JMESPath literals, not shell
  awst s3api list-object-versions "${S3[@]}" --prefix "$1" \
    --query 'length([Versions||`[]`, DeleteMarkers||`[]`][])'
}

# --- Checks that abort immediately ---------------------------------------------
preflight() {
  [[ "$(awst sts get-caller-identity --query Account)" == "$ACCOUNT" ]] || abort "wrong AWS account"
  aws s3api head-bucket "${S3[@]}" >/dev/null 2>&1 || abort "bucket missing, wrong owner or no access"
  [[ "$(awst s3api get-bucket-location "${S3[@]}" --query LocationConstraint)" == "$REGION" ]] || abort "bucket not in $REGION"
  [[ "$(awst s3api get-bucket-versioning "${S3[@]}" --query Status)" == "Enabled" ]] || abort "versioning not Enabled"
  local v; v="$("$TF_BIN" version | head -1 | tr -d '\r')"
  [[ "$v" == "Terraform v1.16.2" ]] || abort "TF_BIN is '$v', expected Terraform v1.16.2"
  log "preflight PASS: profile $AWS_PROFILE, account $ACCOUNT, owner, region $REGION, versioning Enabled, $v"
}

live_metadata() { # HEAD only. 404 = absent; anything else (e.g. 403) aborts.
  local k out code
  for k in "${LIVE_KEYS[@]}"; do
    if out="$(aws s3api head-object "${S3[@]}" --key "$k" \
        --query '[VersionId,ETag,LastModified,ContentLength]' --output text 2>&1)"; then
      printf '%s %s\n' "$k" "$(tr -d '\r' <<<"$out")"
    else
      code="$(errcode "$out")"
      case "$code" in
        "(404)" | "Not Found") printf '%s ABSENT\n' "$k" ;;
        *) abort "cannot read metadata of $k: ${code:-unknown error} (permission or access problem, not absence)" ;;
      esac
    fi
  done
}

live_unchanged() { # stop if live state changed since the baseline
  [[ -s "$WORK/live-before.txt" ]] || abort "no live-state baseline; run create first"
  live_metadata > "$WORK/live-now.txt"
  if ! diff -q "$WORK/live-before.txt" "$WORK/live-now.txt" >/dev/null; then
    diff "$WORK/live-before.txt" "$WORK/live-now.txt" | tee -a "$EVIDENCE" || true
    abort "live state metadata changed since baseline; stop and investigate (then run: rebaseline)"
  fi
  log "live state metadata unchanged"
}

no_test_lock() { # the lock must be confirmed absent (404), not merely unreadable
  local out code
  if out="$(aws s3api head-object "${S3[@]}" --key "$LOCK_KEY" 2>&1)"; then
    abort "active test lock $LOCK_KEY"
  fi
  code="$(errcode "$out")"
  [[ "$code" == "(404)" || "$code" == "Not Found" ]] || abort "cannot confirm lock absence: ${code:-unknown error}"
}

# --- Run identity and keys -------------------------------------------------------
if [[ "$PHASE" == create ]]; then
  [[ ! -e "$WORK/run.env" ]] || abort "WORK already holds a run; use a new WORK folder"
  printf 'RUN_ID=%s-%s\n' "$(date -u +%Y%m%dT%H%M%SZ)" "$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')" > "$WORK/run.env"
fi
if [[ "$PHASE" != preflight ]]; then
  [[ -s "$WORK/run.env" ]] || abort "no run in WORK; run create first"
  # shellcheck source=/dev/null
  source "$WORK/run.env"
  RUN_PREFIX="${BASE_PREFIX}${RUN_ID}/"
  TEST_KEY="${RUN_PREFIX}terraform.tfstate"
  LOCK_KEY="${TEST_KEY}.tflock"
  [[ "$TEST_KEY" =~ ^recovery-test/teambravo-50/[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}/terraform\.tfstate$ ]] ||
    abort "unexpected test key $TEST_KEY"
  for k in "${LIVE_KEYS[@]}"; do [[ "$TEST_KEY" != "$k" ]] || abort "test key equals a live key"; done
fi
TF() { "$TF_BIN" -chdir="$WORK/root" "$@"; }
tfq() { # run Terraform, keep its output in WORK only, return its exit code
  local out="$1"; shift
  local rc=0
  TF "$@" > "$WORK/$out" 2>&1 || rc=$?
  return "$rc"
}
state_list() { # "terraform state list": stdout and stderr to separate files in WORK, returns its exit code
  local rc=0
  TF state list -no-color > "$WORK/$1.out" 2> "$WORK/$1.err" || rc=$?
  return "$rc"
}
backend_ok() { # Terraform must use exactly the disposable backend with this run's key
  local ws out
  [[ "${TF_WORKSPACE:-}" == default ]] || abort "TF_WORKSPACE is not default"
  ws="$(TF workspace show | tr -d '\r')" || abort "terraform workspace show failed"
  [[ "$ws" == default ]] || abort "Terraform workspace is '$ws', expected default"
  # Prints setting names only, never values.
  out="$(python -I -c 'import json,sys
f,bucket,key,region,acct=sys.argv[1:6]
try:
    b=json.load(open(f)).get("backend") or {}
except (OSError,ValueError):
    sys.exit("no initialised backend record")
c=b.get("config") or {}
want={"bucket":bucket,"key":key,"region":region,"profile":"linkly",
      "encrypt":True,"use_lockfile":True,"allowed_account_ids":[acct]}
def unset(v):
    return v is None or v is False or v in ("",[]) or (isinstance(v,dict) and all(unset(x) for x in v.values()))
bad=[k for k in want if c.get(k)!=want[k]]+[k for k in sorted(c) if k not in want and not unset(c[k])]
if b.get("type")!="s3" or bad:
    sys.exit("backend type %s; unexpected settings: %s" % (b.get("type"), ", ".join(bad) or "none"))' \
    "$WORK/root/.terraform/terraform.tfstate" "$BUCKET" "$TEST_KEY" "$REGION" "$ACCOUNT" 2>&1)" ||
    abort "initialised backend is not the test backend: $out"
  log "backend verified: s3, $BUCKET, $TEST_KEY, $REGION, profile linkly, workspace default, no other settings"
}

# Complete stderr of "terraform state list -no-color" (Terraform 1.16.2) when
# the backend holds no state. Access, credential and backend errors also exit
# 1, so only an exact match of the whole message counts as missing state.
STATE_NOT_FOUND='No state file was found!

State management commands require a state file. Run this command
in a directory where Terraform has been run or use the -state flag
to point the command to a specific state location.'

verify_good() { # aborts on any mismatch
  local s l m gs gl gm rc list
  no_test_lock
  aws s3api get-object "${S3[@]}" --key "$TEST_KEY" "$WORK/current.tfstate" >/dev/null 2>&1 ||
    abort "cannot download current test state"
  [[ "$(sha "$WORK/current.tfstate")" == "$GOOD_SHA" ]] || abort "checksum mismatch"
  read -r s l m <<<"$(facts "$WORK/current.tfstate")"
  read -r gs gl gm <<<"$(facts "$WORK/v3.tfstate")"
  [[ "$s" == "$gs" ]] || abort "serial $s != $gs"
  [[ "$l" == "$gl" ]] || abort "lineage mismatch"
  [[ "$m" == "v3" && "$gm" == "v3" ]] || abort "marker $m, expected v3"
  rc=0; state_list state-list-verify || rc=$?
  [[ $rc -eq 0 && ! -s "$WORK/state-list-verify.err" ]] ||
    abort "terraform state list failed after restore (exit $rc, see state-list-verify.err)"
  list="$(tr -d '\r' < "$WORK/state-list-verify.out")"
  [[ "$list" == "terraform_data.recovery_test" ]] || abort "unexpected state list"
  rc=0; tfq plan-verify.txt plan -input=false -lock-timeout=30s -var marker=v3 -detailed-exitcode || rc=$?
  [[ $rc -eq 0 ]] || abort "plan exit $rc after restore, expected 0 (see plan-verify.txt)"
  log "verify PASS: sha256 $GOOD_SHA, serial $s, lineage $l, marker $m, plan exit 0"
}

restore_good() { # copy the known-good version back as the newest version
  local new out
  no_test_lock
  out="$(aws s3api head-object "${S3[@]}" --key "$TEST_KEY" --version-id "$GOOD_VID" 2>&1)" ||
    abort "good version $GOOD_VID unavailable: $(errcode "$out")"
  new="$(awst s3api copy-object "${S3[@]}" --key "$TEST_KEY" \
    --copy-source "${BUCKET}/$(urlenc "$TEST_KEY" /)?versionId=$(urlenc "$GOOD_VID" '')" \
    --expected-source-bucket-owner "$ACCOUNT" --server-side-encryption AES256 \
    --query VersionId 2>/dev/null)" || abort "copy-object restore failed"
  log "restored version $GOOD_VID as new current version $new"
}

version_listed() { # $1 = test key or lockfile key (checked by the caller), $2 = version ID
  # True if the ID appears exactly once among the key's versions and delete markers.
  # The ID is compared in Bash; only the fixed key is put in the query.
  local ids
  ids="$(awst s3api list-object-versions "${S3[@]}" --prefix "$1" \
    --query "[(Versions||\`[]\`)[?Key=='${1}'].VersionId, (DeleteMarkers||\`[]\`)[?Key=='${1}'].VersionId][]")" ||
    abort "cannot list the versions of $1"
  [[ "$(tr '\t' '\n' <<<"$ids" | grep -cxF -- "$2" || true)" == 1 ]]
}

load_good() {
  read -r _ GOOD_VID GOOD_SHA < <(grep '^v3 ' "$WORK/versions.tsv") || abort "no v3 record"
  valid_vid "$GOOD_VID" || abort "unexpected v3 version id in versions.tsv"
}

# --- Used only by "lose", after its deliberate delete -----------------------------
marker_is_latest() { # $1 = delete-object output "<DeleteMarker> <VersionId>"
  local flag id extra latest n out code
  read -r flag id extra <<<"$1"
  [[ "$flag" == True ]] || abort "delete-object did not report a delete marker"
  if [[ -n "$extra" ]] || ! valid_vid "$id"; then abort "unexpected delete marker id"; fi
  latest="$(awst s3api list-object-versions "${S3[@]}" --prefix "$TEST_KEY" \
    --query "(DeleteMarkers||\`[]\`)[?Key=='${TEST_KEY}' && IsLatest].VersionId")" ||
    abort "cannot list the delete markers of the test key"
  [[ "$latest" == "$id" ]] || abort "delete marker $id is not the latest entry of the test key"
  n="$(awst s3api list-object-versions "${S3[@]}" --prefix "$TEST_KEY" \
    --query "length((Versions||\`[]\`)[?Key=='${TEST_KEY}' && IsLatest])")" ||
    abort "cannot list the versions of the test key"
  [[ "$n" == "0" ]] || abort "the test key still has a current version"
  if out="$(aws s3api head-object "${S3[@]}" --key "$TEST_KEY" 2>&1)"; then
    abort "the test key is still readable after the delete"
  fi
  code="$(errcode "$out")"
  [[ "$code" == "(404)" || "$code" == "Not Found" ]] || abort "cannot confirm the test key is gone: ${code:-unknown error}"
  log "delete marker $id verified: newest entry of the test key, no current version, HEAD 404"
}

state_is_lost() { # Terraform must report no state; any other error aborts
  local rc=0 out err
  state_list state-list-lost || rc=$?
  out="$(tr -d '\r' < "$WORK/state-list-lost.out")"
  err="$(tr -d '\r' < "$WORK/state-list-lost.err")"
  if [[ $rc -eq 0 && -z "$err" ]]; then
    [[ -z "$out" ]] || abort "state still visible after delete (see state-list-lost.out)"
    log "terraform state list: exit 0, no resources"
  elif [[ $rc -eq 1 && -z "$out" && "$err" == "$STATE_NOT_FOUND" ]]; then
    log "terraform state list: exit 1, 'No state file was found!' (expected after the delete)"
  else
    abort "terraform state list failed (exit $rc, see state-list-lost.err)"
  fi
}

case "$PHASE" in
preflight)
  preflight
  [[ "$(count_versions "$BASE_PREFIX")" == "0" ]] || log "NOTE: earlier runs exist under $BASE_PREFIX"
  live_metadata | tee -a "$EVIDENCE"
  ;;
create)
  preflight
  live_metadata > "$WORK/live-before.txt"
  cat "$WORK/live-before.txt" >> "$EVIDENCE"
  [[ "$(count_versions "$RUN_PREFIX")" == "0" ]] || abort "run prefix $RUN_PREFIX is not empty"
  log "run prefix $RUN_PREFIX is empty; test key $TEST_KEY"
  mkdir -p "$WORK/root"
  cat > "$WORK/root/main.tf" <<'EOF'
terraform {
  required_version = "= 1.16.2"
  backend "s3" {
    bucket              = "linkly-tfstate-264724983119-eu-west-2"
    region              = "eu-west-2"
    profile             = "linkly"
    encrypt             = true
    use_lockfile        = true
    allowed_account_ids = ["264724983119"]
    # key is passed at init and must be under recovery-test/teambravo-50/
  }
}

variable "marker" {
  type = string
}

resource "terraform_data" "recovery_test" {
  input = var.marker
}
EOF
  tfq init.txt init -input=false -backend-config="key=${TEST_KEY}" || abort "terraform init failed (see init.txt)"
  backend_ok
  for v in v1 v2 v3; do
    no_test_lock
    tfq "plan-$v.txt" plan -input=false -lock-timeout=30s -var "marker=$v" -out="$WORK/$v.tfplan" ||
      abort "plan $v failed (see plan-$v.txt)"
    tfq "apply-$v.txt" apply -input=false -lock-timeout=30s "$WORK/$v.tfplan" ||
      abort "apply $v failed (see apply-$v.txt)"
    vid="$(awst s3api head-object "${S3[@]}" --key "$TEST_KEY" --query VersionId)"
    valid_vid "$vid" || abort "unexpected version id for $v"
    aws s3api get-object "${S3[@]}" --key "$TEST_KEY" --version-id "$vid" "$WORK/$v.tfstate" >/dev/null 2>&1 ||
      abort "cannot download $v"
    printf '%s %s %s\n' "$v" "$vid" "$(sha "$WORK/$v.tfstate")" >> "$WORK/versions.tsv"
    log "$v version $vid sha256 $(sha "$WORK/$v.tfstate") serial/lineage/marker $(facts "$WORK/$v.tfstate")"
  done
  live_unchanged
  ;;
corrupt)
  preflight; live_unchanged; load_good; backend_ok; no_test_lock
  head -c 120 "$WORK/v3.tfstate" > "$WORK/corrupt.tfstate"
  bad="$(awst s3api put-object "${S3[@]}" --key "$TEST_KEY" --body "$WORK/corrupt.tfstate" \
    --server-side-encryption AES256 --query VersionId 2>/dev/null)" || abort "upload of corrupt state failed"
  log "uploaded truncated state as version $bad"
  rc=0; tfq plan-corrupt.txt plan -input=false -lock-timeout=30s -var marker=v3 || rc=$?
  [[ $rc -ne 0 ]] || abort "corruption was not detected (plan exit 0)"
  log "corruption detected: plan exit $rc"
  restore_good; verify_good; live_unchanged
  ;;
lose)
  preflight; live_unchanged; load_good; backend_ok; no_test_lock
  dm="$(awst s3api delete-object "${S3[@]}" --key "$TEST_KEY" --query '[DeleteMarker,VersionId]' 2>/dev/null)" ||
    abort "delete (marker) failed"
  log "deleted current object without a version id"
  marker_is_latest "$dm"
  state_is_lost
  rc=0; tfq plan-lost.txt plan -input=false -lock-timeout=30s -var marker=v3 -detailed-exitcode || rc=$?
  [[ $rc -eq 2 ]] || abort "plan exit $rc after loss, expected 2 (would create)"
  log "loss detected: state empty, plan would recreate (not applied)"
  restore_good; verify_good; live_unchanged
  ;;
cleanup-list)
  preflight; live_unchanged; no_test_lock
  q="[(Versions||\`[]\`)[?Key=='${TEST_KEY}'||Key=='${LOCK_KEY}'].[Key,VersionId], (DeleteMarkers||\`[]\`)[?Key=='${TEST_KEY}'||Key=='${LOCK_KEY}'].[Key,VersionId]][]"
  awst s3api list-object-versions "${S3[@]}" --prefix "$TEST_KEY" --query "$q" > "$WORK/delete-list.tsv"
  total="$(count_versions "$RUN_PREFIX")"
  [[ "$total" == "$(wc -l < "$WORK/delete-list.tsv" | tr -d ' ')" ]] ||
    abort "run prefix holds $total entries but only the listed ones are allowed; not deleting"
  sha "$WORK/delete-list.tsv" > "$WORK/delete-list.sha256"
  log "$total versions and delete markers listed for deletion; review delete-list.tsv"
  cat "$WORK/delete-list.tsv"
  ;;
cleanup-delete)
  preflight; live_unchanged; no_test_lock
  [[ "$(sha "$WORK/delete-list.tsv")" == "$(cat "$WORK/delete-list.sha256")" ]] || abort "delete list changed since review"
  # 1. Nothing is deleted until every entry has passed: the key is exactly the
  #    test state or its lockfile, the version ID is well formed and listed once
  #    in delete-list.tsv, and that version still exists.
  keys=(); vids=(); seen=" "
  while IFS=$'\t' read -r key vid extra; do
    [[ "$key" == "$TEST_KEY" || "$key" == "$LOCK_KEY" ]] || abort "refusing key $key"
    if [[ -n "$extra" ]] || ! valid_vid "$vid"; then abort "unexpected version id for $key in delete-list.tsv"; fi
    [[ "$seen" != *" $key/$vid "* ]] || abort "duplicate entry for $key version $vid in delete-list.tsv"
    seen+="$key/$vid "; keys+=("$key"); vids+=("$vid")
  done < "$WORK/delete-list.tsv"
  for i in "${!keys[@]}"; do
    version_listed "${keys[$i]}" "${vids[$i]}" ||
      abort "version ${vids[$i]} of ${keys[$i]} not found exactly once; nothing deleted"
  done
  log "${#keys[@]} entries checked: exact keys, valid unique version IDs, every version present"
  # 2. Delete one at a time, re-checking the lock and the version just before each delete.
  for i in "${!keys[@]}"; do
    key="${keys[$i]}"; vid="${vids[$i]}"
    no_test_lock
    version_listed "$key" "$vid" || abort "version $vid of $key not found exactly once"
    aws s3api delete-object "${S3[@]}" --key "$key" --version-id "$vid" >/dev/null 2>&1 ||
      abort "delete of $key version $vid failed"
    log "permanently deleted $key version $vid"
  done
  [[ "$(count_versions "$RUN_PREFIX")" == "0" ]] || abort "versions or markers remain under $RUN_PREFIX"
  log "cleanup PASS: run prefix empty"
  live_unchanged
  ;;
rebaseline) # only after a live-state change has been investigated and explained
  preflight
  cp "$WORK/live-before.txt" "$WORK/live-before.$(date -u +%Y%m%dT%H%M%SZ).txt"
  live_metadata > "$WORK/live-before.txt"
  log "new live-state baseline recorded after investigation"
  ;;
*) abort "unknown phase $PHASE" ;;
esac
log "phase $PHASE complete"
```

## References

- [Terraform S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3)
- [Restoring previous versions in S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/RestoringPreviousVersions.html)
- [Deleting object versions](https://docs.aws.amazon.com/AmazonS3/latest/userguide/DeletingObjectVersions.html)
- [Verifying HashiCorp downloads](https://www.hashicorp.com/en/trust/security)
