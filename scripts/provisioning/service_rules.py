"""Configure governance settings for generated service repositories."""

import argparse
import base64
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlencode


ORGANISATION = "golden-path-teambravo"
REQUIRED_CHECK = "build / Test and Build"

REPOSITORY_SETTINGS = {
    "allow_merge_commit": False,
    "allow_rebase_merge": False,
    "allow_squash_merge": True,
    "delete_branch_on_merge": False,
}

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

    return json.loads(result.stdout)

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

def get_required_check_app_id(repository, sha):
    """Verify the required CI check and return its application ID."""

    query = urlencode({
        "check_name": REQUIRED_CHECK,
        "filter": "latest",
    })

    endpoint = (
        f"{repository_endpoint(repository)}"
        f"/commits/{sha}/check-runs?{query}"
    )

    result = github_api(endpoint)

    matches = [
        check for check in result["check_runs"]
        if check["name"] == REQUIRED_CHECK
        and check["app"]["slug"] == "github-actions"
    ]

    if len(matches) != 1:
        raise ValueError("Expected exactly one matching GitHub Actions check.")

    check = matches[0]

    if check["conclusion"] != "success":
        raise ValueError("Required CI check has not passed.")

    return check["app"]["id"]

def verify_codeowners(repository, team_slug, sha):
    """Verify that the expected CODEOWNERS file exists and is valid."""

    endpoint = repository_endpoint(repository)

    result = github_api(
        f"{endpoint}/contents/.github/CODEOWNERS?ref={sha}"
    )

    content = base64.b64decode(result["content"]).decode("utf-8")

    if content != generate_codeowners(team_slug):
        raise ValueError("CODEOWNERS does not match the expected configuration.")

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

def configure_repository(repository, team_slug, apply=False):
    """Validate and optionally apply repository governance."""

    endpoint = repository_endpoint(repository)

    info = github_api(endpoint)

    if info["default_branch"] != "main":
        raise ValueError("Expected main as the default branch.")

    sha = github_api(f"{endpoint}/commits/main")["sha"]

    verify_codeowners(repository, team_slug, sha)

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

    github_api(
        endpoint,
        method="PATCH",
        data=REPOSITORY_SETTINGS,
    )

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

    args = parser.parse_args()

    if args.command == "render-codeowners":
        target = write_codeowners(args.directory, args.team)
        print(f"Created {target}")

    elif args.command == "configure":
        configure_repository(
            args.repository,
            args.team,
            args.apply,
        )


if __name__ == "__main__":
    main()
