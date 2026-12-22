"""Authorise an approval or exact /retry against the current service request."""

import json
import os
import re
from pathlib import Path

REPOSITORY = "golden-path-teambravo/golden-path"
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


def authorize(event_name, event, current, approvers):
    """Return the current request body and requester, or fail closed."""
    try:
        original = event["issue"]
        actor = event["sender"]["login"]
        requester = current["user"]["login"]
        labels = {item["name"] for item in current["labels"]}
        allowed = {name.casefold() for name in re.split(r"[,\s]+", approvers) if name}
        if (
            event["repository"]["full_name"] != REPOSITORY
            or original["number"] != current["number"]
            or not isinstance(current["number"], int)
            or current["number"] < 1
            or original["user"]["login"].casefold() != requester.casefold()
            or original.get("body") != current.get("body")
            or current["state"] != "open"
            or "pull_request" in current
            or "pull_request" in original
            or not {"approved", "service-request"} <= labels
            or not LOGIN.fullmatch(actor)
            or not LOGIN.fullmatch(requester)
            or actor.casefold() == requester.casefold()
            or actor.casefold() not in allowed
        ):
            raise ValueError("Request not authorised")

        approval = (
            event_name == "issues"
            and event["action"] == "labeled"
            and event.get("label", {}).get("name") == "approved"
        )
        retry = (
            event_name == "issue_comment"
            and event["action"] == "created"
            and event.get("comment", {}).get("body") == "/retry"
            and event["comment"]["user"]["login"].casefold() == actor.casefold()
        )
        if not (approval or retry) or not isinstance(current["body"], str):
            raise ValueError("Request not authorised")

        return current["body"], requester
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Request not authorised") from error


def main():
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        directory = Path(os.environ["RUNNER_TEMP"])
        current = json.loads((directory / "current-issue.json").read_text())
        if str(current.get("number")) != os.environ["ISSUE"]:
            raise ValueError("Request not authorised")

        body, requester = authorize(
            os.environ["GITHUB_EVENT_NAME"], event, current,
            os.environ.get("APPROVERS", ""),
        )
        (directory / "request.md").write_text(body, encoding="utf-8")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"requester={requester}\n")
        print("Service request action authorised.")
    except (ValueError, KeyError, TypeError, OSError):
        raise SystemExit("Error: Service request action not authorised.")


if __name__ == "__main__":
    main()
