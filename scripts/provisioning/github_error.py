"""Print bounded GitHub API error details without dumping responses or credentials."""

import argparse
import json
import os
from pathlib import Path


def report(response_path, status, curl_code, environ=None):
    environ = os.environ if environ is None else environ
    secrets = [value for key, value in environ.items()
               if any(word in key.upper() for word in ("TOKEN", "SECRET", "PRIVATE_KEY"))
               and len(value) >= 8]

    def clean(value):
        text = str(value)
        for secret in sorted(secrets, key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
        return text[:1000]

    details = {"http_status": clean(status), "curl_exit_code": clean(curl_code)}
    try:
        raw = Path(response_path).read_bytes()
        if len(raw) > 65536:
            raise ValueError("response too large")
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("not an object")
        if isinstance(body.get("message"), str):
            details["message"] = clean(body["message"])
        errors = body.get("errors", [])
        if isinstance(errors, list):
            details["errors"] = [
                {key: clean(error[key]) for key in ("resource", "field", "code", "message")
                 if key in error and isinstance(error[key], (str, int))}
                if isinstance(error, dict) else clean(error)
                for error in errors[:5] if isinstance(error, (dict, str))
            ]
    except (OSError, ValueError):
        details["message"] = "GitHub response unavailable or not valid bounded JSON; raw body omitted."
    # JSON escapes line breaks/control characters; the fixed prefix prevents
    # response text from being interpreted as a GitHub Actions command.
    print("GitHub repository creation error: " + json.dumps(details, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("response_path")
    parser.add_argument("--status", required=True)
    parser.add_argument("--curl-code", required=True)
    args = parser.parse_args()
    report(args.response_path, args.status, args.curl_code)
