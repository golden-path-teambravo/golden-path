"""Configure governance settings for generated service repositories."""

import argparse
import base64
import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode


ORGANISATION = "golden-path-teambravo"
REQUIRED_CHECK = "build / Test and Build"
ACTIONS_APP_ID = 15368

# Squads that may own a service: GitHub teams with these slugs (TEAMBRAVO-113).
SQUAD_TEAMS = {"accounts", "analytics", "growth", "integrations", "links", "mobile"}

# How long provisioning waits for the first CI run on main.
CHECK_TIMEOUT_SECONDS = 900
CHECK_POLL_SECONDS = 20

REPOSITORY_SETTINGS = {
    "allow_merge_commit": False,
    "allow_rebase_merge": False,
    "allow_squash_merge": True,
    "delete_branch_on_merge": False,
}

# GitHub can return the old merge settings for a few seconds after they are
# changed (seen in the TEAMBRAVO-113 live test on request #121: Verify failed,
# a /retry with the same code passed). Verify reads them again before failing.
SETTINGS_READ_ATTEMPTS = 5
SETTINGS_READ_DELAY_SECONDS = 3

def github_api(endpoint, method="GET", data=None):
    """Execute an authenticated GitHub API request."""

    command = ["gh", "api", "--method", method, endpoint]

    if data is not None:
        command.extend(["--input", "-"])

    result = subprocess.run(
        command,
        input=json.dumps(data) if data is not None else None,
        capture_output=True,
        text=True,
        check=True,
    )

    # Some calls (PUT team access) answer 204 with no body.
    return json.loads(result.stdout) if result.stdout.strip() else {}

def repository_endpoint(repository):
    """Validate the target repository and return its API endpoint."""

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", repository):
        raise ValueError("Invalid repository name.")

    if repository.lower() in {"golden-path", "golden-path-gitops"}:
        raise ValueError("Cannot configure a platform repository.")

    return f"repos/{ORGANISATION}/{repository}"

def generate_codeowners(team_slug):
    """Generate CODEOWNERS content for the owning team."""

    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", team_slug):
        raise ValueError("Invalid GitHub team slug.")

    return f"* @{ORGANISATION}/{team_slug}\n"

def write_codeowners(service_directory, team_slug):
    """Create CODEOWNERS in a generated service repository."""

    directory = Path(service_directory)

    if not directory.is_dir():
        raise ValueError("Service directory does not exist.")

    content = generate_codeowners(team_slug)

    target = directory / ".github" / "CODEOWNERS"
    target.parent.mkdir(parents=True, exist_ok=True)

    with target.open("x", encoding="utf-8") as file:
        file.write(content)

    return target

def latest_required_check(repository, sha):
    """Select the newest matching check, including separate CI suites/retries.

    GitHub's filter=latest is per check suite, not per commit. A successful
    earlier check must never hide a newer failed or unfinished check.
    """

    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Invalid commit SHA.")

    matches = []
    page = 1
    while True:
        query = urlencode({"check_name": REQUIRED_CHECK, "filter": "latest",
                           "per_page": 100, "page": page})
        endpoint = f"{repository_endpoint(repository)}/commits/{sha}/check-runs?{query}"
        result = github_api(endpoint)
        checks = result["check_runs"]
        for check in checks:
            if (check.get("name") != REQUIRED_CHECK
                    or check.get("app", {}).get("slug") != "github-actions"
                    or check.get("app", {}).get("id") != ACTIONS_APP_ID):
                continue
            if check.get("head_sha") != sha:
                raise ValueError("Required CI check does not match the requested commit.")
            if type(check.get("id")) is not int or check["id"] <= 0:
                raise ValueError("Required CI check has an invalid ID.")
            matches.append(check)
        if len(checks) < 100:
            if result.get("total_count", len(checks)) > (page - 1) * 100 + len(checks):
                raise ValueError("Incomplete required CI check response.")
            break
        page += 1
        if page > 100:
            raise ValueError("Too many CI checks; refusing to select an incomplete result.")

    if not matches:
        return None
    return max(matches, key=lambda check: check["id"])


def get_required_check_app_id(repository, sha):
    """Require the newest trusted CI check to have completed successfully."""

    check = latest_required_check(repository, sha)
    if check is None:
        raise ValueError("No matching GitHub Actions check.")
    if check["status"] != "completed" or check["conclusion"] != "success":
        raise ValueError("Required CI check has not passed.")
    return check["app"]["id"]

def verify_codeowners(repository, team_slug, sha, check_errors=True):
    """Verify that the expected CODEOWNERS file exists and is valid.

    GitHub reports a team without write access as a CODEOWNERS error, so
    provisioning checks the content before the squad has access and the
    errors once access is granted (check_errors=False, then verify_setup).
    """

    endpoint = repository_endpoint(repository)

    result = github_api(
        f"{endpoint}/contents/.github/CODEOWNERS?ref={sha}"
    )

    content = base64.b64decode(result["content"]).decode("utf-8")

    if content != generate_codeowners(team_slug):
        raise ValueError("CODEOWNERS does not match the expected configuration.")

    if not check_errors:
        return

    result = github_api(
        f"{endpoint}/codeowners/errors?ref={sha}"
    )

    if result["errors"]:
        raise ValueError(f"Invalid CODEOWNERS: {result['errors']}")

def branch_protection(check_name, app_id):
    """Define the required main branch protection policy."""

    return {
        "required_status_checks": {
            "strict": True,
            "checks": [
                {
                    "context": check_name,
                    "app_id": app_id,
                }
            ],
        },
        "enforce_admins": True,
        "required_pull_request_reviews": {
            "dismiss_stale_reviews": True,
            "require_code_owner_reviews": True,
            "required_approving_review_count": 1,
            "require_last_push_approval": True,
        },
        "restrictions": None,
        "required_linear_history": True,
        "allow_force_pushes": False,
        "allow_deletions": False,
        "required_conversation_resolution": True,
    }

def verify_setup(repository, team_slug):
    """Check the finished setup: protections, valid CODEOWNERS and squad access."""

    verify_governance(repository)

    sha = github_api(f"{repository_endpoint(repository)}/commits/main")["sha"]
    verify_codeowners(repository, team_slug, sha)

    verify_squad_push_only(repository, team_slug)

def verify_squad_push_only(repository, team_slug):
    """Require the squad team to have exactly push (write) access.

    maintain or admin is refused too: admin could change the protection this
    setup just applied, and the agreed rule is push only.
    """

    teams = github_api(f"{repository_endpoint(repository)}/teams")
    granted = [team for team in teams if team["slug"] == team_slug]

    if len(granted) != 1 or granted[0].get("permission") != "push":
        raise ValueError(
            "Team write access could not be verified: "
            f"{team_slug} must have push access, and nothing higher."
        )

def grant_team_access(repository, team_slug):
    """Give the owning squad team write (push) access, and nothing more.

    Safe to repeat. Only this team's access to this repository is set; other
    teams, collaborators and settings are left unchanged.
    """

    repository_endpoint(repository)

    if team_slug not in SQUAD_TEAMS:
        raise ValueError("Team is not an approved squad.")

    try:
        github_api(f"orgs/{ORGANISATION}/teams/{team_slug}")
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"GitHub team {team_slug} does not exist or cannot be read. "
            "Ask an organisation owner to create it."
        ) from error

    github_api(
        f"orgs/{ORGANISATION}/teams/{team_slug}/repos/{ORGANISATION}/{repository}",
        method="PUT",
        data={"permission": "push"},
    )

    verify_squad_push_only(repository, team_slug)

def wait_for_required_check(repository, sha, timeout=CHECK_TIMEOUT_SECONDS,
                            poll=CHECK_POLL_SECONDS, sleep=time.sleep,
                            clock=time.monotonic):
    """Wait for the required CI check on a commit to finish, then require success."""

    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Invalid commit SHA.")

    deadline = clock() + timeout

    while True:
        check = latest_required_check(repository, sha)
        if check is not None and check["status"] == "completed":
            if check["conclusion"] != "success":
                raise ValueError("The latest CI check on main did not pass.")
            return

        if clock() >= deadline:
            raise ValueError("Timed out waiting for the first CI run on main.")

        sleep(poll)

def settings_differences(info):
    """Repository settings in a GitHub response that are not the agreed values."""

    return [setting for setting, expected in REPOSITORY_SETTINGS.items()
            if info.get(setting) != expected]

def read_repository_settings(endpoint, sleep=None,
                             attempts=SETTINGS_READ_ATTEMPTS,
                             delay=SETTINGS_READ_DELAY_SECONDS):
    """Read the repository settings, allowing GitHub a few seconds to catch up.

    Returns the settings that are still not the agreed values after the last
    attempt (an empty list when all are). A weaker setting still fails, just
    after the retries.
    """

    sleep = sleep or time.sleep
    for attempt in range(attempts):
        problems = settings_differences(github_api(endpoint))
        if not problems:
            return []
        if attempt < attempts - 1:
            sleep(delay)
    return problems

def verify_governance(repository, sleep=None):
    """Read the live settings back and fail on anything weaker than the policy."""

    endpoint = repository_endpoint(repository)
    problems = read_repository_settings(endpoint, sleep=sleep)

    protection = github_api(f"{endpoint}/branches/main/protection")
    checks = protection.get("required_status_checks") or {}
    reviews = protection.get("required_pull_request_reviews") or {}

    # The required check must be bound to the GitHub Actions app that ran it,
    # not to any app (app_id -1) or another app that could report the same name.
    sha = github_api(f"{endpoint}/commits/main")["sha"]
    actions_app_id = get_required_check_app_id(repository, sha)
    bindings = [
        check for check in checks.get("checks", [])
        if check.get("context") == REQUIRED_CHECK
    ]

    def enabled(name):
        return (protection.get(name) or {}).get("enabled")

    expectations = {
        "required status check": (
            len(bindings) == 1 and bindings[0].get("app_id") == actions_app_id
        ),
        "branch up to date": checks.get("strict") is True,
        "administrator protection": enabled("enforce_admins") is True,
        "approvals": (reviews.get("required_approving_review_count") or 0) >= 1,
        "CODEOWNERS review": reviews.get("require_code_owner_reviews") is True,
        "stale approval dismissal": reviews.get("dismiss_stale_reviews") is True,
        "last push approval": reviews.get("require_last_push_approval") is True,
        "linear history": enabled("required_linear_history") is True,
        "force pushes disabled": enabled("allow_force_pushes") is False,
        "deletion disabled": enabled("allow_deletions") is False,
        "conversation resolution": enabled("required_conversation_resolution") is True,
    }
    problems.extend(name for name, ok in expectations.items() if not ok)

    if problems:
        raise ValueError(f"Repository governance is not in place: {', '.join(problems)}.")

def configure_repository(repository, team_slug, apply=False, before_team_access=False):
    """Validate and optionally apply repository governance.

    before_team_access: protect main before the squad gets write access
    (TEAMBRAVO-113). CODEOWNERS errors are then checked by verify_setup.
    """

    endpoint = repository_endpoint(repository)

    info = github_api(endpoint)

    if info["default_branch"] != "main":
        raise ValueError("Expected main as the default branch.")

    sha = github_api(f"{endpoint}/commits/main")["sha"]

    verify_codeowners(repository, team_slug, sha, check_errors=not before_team_access)

    app_id = get_required_check_app_id(repository, sha)

    protection = branch_protection(REQUIRED_CHECK, app_id)

    print("Repository settings:")
    print(json.dumps(REPOSITORY_SETTINGS, indent=2))

    print("\nBranch protection:")
    print(json.dumps(protection, indent=2))

    if not apply:
        print("\nDry run: no changes applied.")
        return

    if github_api(f"{endpoint}/commits/main")["sha"] != sha:
        raise ValueError("main changed during validation.")

    # GitHub answers the change with the repository as it now is, so a setting
    # it did not accept fails here, before main is protected.
    updated = github_api(
        endpoint,
        method="PATCH",
        data=REPOSITORY_SETTINGS,
    )
    rejected = settings_differences(updated)
    if rejected:
        raise ValueError(f"GitHub did not accept the repository settings: {', '.join(rejected)}.")

    github_api(
        f"{endpoint}/branches/main/protection",
        method="PUT",
        data=protection,
    )

    print("\nRepository governance applied.")

def main():
    """Command-line interface for service repository governance."""

    parser = argparse.ArgumentParser(description=__doc__)

    commands = parser.add_subparsers(dest="command", required=True)

    render = commands.add_parser("render-codeowners")
    render.add_argument("directory")
    render.add_argument("team")

    configure = commands.add_parser("configure")
    configure.add_argument("repository")
    configure.add_argument("team")
    configure.add_argument("--apply", action="store_true")
    configure.add_argument("--before-team-access", action="store_true",
                           help="protect main before the squad has access")

    grant = commands.add_parser("grant-team")
    grant.add_argument("repository")
    grant.add_argument("team")

    wait = commands.add_parser("wait-check")
    wait.add_argument("repository")
    wait.add_argument("sha")

    verify = commands.add_parser("verify")
    verify.add_argument("repository")
    verify.add_argument("team")

    args = parser.parse_args()

    if args.command == "render-codeowners":
        target = write_codeowners(args.directory, args.team)
        print(f"Created {target}")

    elif args.command == "configure":
        configure_repository(
            args.repository,
            args.team,
            args.apply,
            args.before_team_access,
        )

    elif args.command == "grant-team":
        grant_team_access(args.repository, args.team)
        print(f"{args.team} has write access to {args.repository}.")

    elif args.command == "wait-check":
        wait_for_required_check(args.repository, args.sha)
        print(f"{REQUIRED_CHECK} passed on {args.sha}.")

    elif args.command == "verify":
        verify_setup(args.repository, args.team)
        print("Repository setup verified.")


if __name__ == "__main__":
    main()
