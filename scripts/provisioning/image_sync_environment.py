"""Configure a generated service's main-only image notification environment."""

import argparse
import json
import os
import re
import subprocess

from scripts.provisioning.service_rules import repository_endpoint


def run(command, *, input=None):
    # Never put private keys in arguments, files or exception output.
    result = subprocess.run(command, input=input, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("Image-sync setup failed. Check publisher Environments: write access and source credentials.")
    return result.stdout


def api(endpoint, method="GET", data=None):
    command = ["gh", "api", "--method", method, endpoint]
    if data is not None:
        command += ["--input", "-"]
    output = run(command, input=json.dumps(data) if data is not None else None)
    return json.loads(output) if output.strip() else {}


def check_policies(endpoint):
    result = api(f"{endpoint}/deployment-branch-policies?per_page=100")
    policies = result.get("branch_policies", [])
    if result.get("total_count", len(policies)) != len(policies):
        raise ValueError("Unexpected image-sync branch policies; review them before retrying.")
    if any(p.get("name") != "main" or p.get("type") != "branch" for p in policies):
        raise ValueError("Image-sync allows unexpected branches or tags; review them before retrying.")
    return policies


def configure(service, issue, app_id, private_key):
    endpoint = repository_endpoint(service)
    if not re.fullmatch(r"[1-9][0-9]*", str(issue)):
        raise ValueError("Invalid service request number.")
    if not re.fullmatch(r"[1-9][0-9]*", app_id or "") or not private_key.strip():
        raise ValueError("Set IMAGE_SYNC_APP_ID and IMAGE_SYNC_APP_PRIVATE_KEY in golden-path's self-service environment first.")
    run(["openssl", "pkey", "-check", "-noout"], input=private_key)
    repo = api(endpoint)
    if repo.get("description") != f"Created by service request #{issue}":
        raise ValueError("Repository does not belong to this service request.")
    environment = f"{endpoint}/environments/image-sync"
    api(environment, "PUT", {"deployment_branch_policy": {
        "protected_branches": False, "custom_branch_policies": True}})
    # Unexpected rules fail closed: no credential is copied until main is the only rule.
    if not check_policies(environment):
        api(f"{environment}/deployment-branch-policies", "POST", {"name": "main", "type": "branch"})
    policies = check_policies(environment)
    policy = api(environment).get("deployment_branch_policy", {})
    if len(policies) != 1 or policy != {"protected_branches": False, "custom_branch_policies": True}:
        raise ValueError("Image-sync must allow only the main branch.")
    full_name = endpoint.removeprefix("repos/")
    run(["gh", "variable", "set", "IMAGE_SYNC_APP_ID", "--repo", full_name,
         "--env", "image-sync", "--body", app_id])
    run(["gh", "secret", "set", "IMAGE_SYNC_APP_PRIVATE_KEY", "--repo", full_name,
         "--env", "image-sync"], input=private_key)
    if api(f"{environment}/variables/IMAGE_SYNC_APP_ID").get("value") != app_id:
        raise ValueError("Image-sync App ID read-back did not match.")
    if api(f"{environment}/secrets/IMAGE_SYNC_APP_PRIVATE_KEY").get("name") != "IMAGE_SYNC_APP_PRIVATE_KEY":
        raise ValueError("Image-sync private key metadata is missing.")
    print(f"Configured main-only image-sync environment for {full_name}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service")
    parser.add_argument("issue")
    args = parser.parse_args()
    try:
        configure(args.service, args.issue, os.environ.get("IMAGE_SYNC_APP_ID", ""),
                  os.environ.get("IMAGE_SYNC_APP_PRIVATE_KEY", ""))
    except (ValueError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
