#!/usr/bin/env python3
"""Verify live service monitoring (TEAMBRAVO-122)."""

import argparse
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


REPO = Path(__file__).resolve().parents[1]

TEAMS = (
    "accounts",
    "analytics",
    "growth",
    "integrations",
    "links",
    "mobile",
)

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

SQS_ALERTS = {
    "LinklyQueueBacklog",
    "LinklyQueueMessageAgeHigh",
    "LinklyDeadLetterQueueNotEmpty",
}


def load_request(team, service, env):
    path = REPO / "terraform/resources/services" / f"{service}.json"
    request = json.loads(path.read_text(encoding="utf-8"))

    if (
        not isinstance(request, dict)
        or request.get("team") != team
        or request.get("environments") not in (
            ["dev"], ["dev", "prod"]
        )
        or env not in request["environments"]
        or not isinstance(request.get("queue"), bool)
    ):
        raise ValueError("Invalid or mismatched resource request")

    return request


def dashboard_url(base, team, service, env):
    params = urlencode({
        "var-team": team,
        "var-environment": env,
        "var-namespace": f"{team}-{env}",
        "var-service": service,
    })

    return (
        f"{base.rstrip('/')}/d/linkly-service-overview"
        f"?{params}"
    )


def api(base, path, deadline, params=None):
    remaining = deadline - time.monotonic()

    if remaining <= 0:
        raise TimeoutError("Verification deadline exceeded")

    url = f"{base.rstrip('/')}/api/v1/{path}"

    if params:
        url += "?" + urlencode(params)

    with urlopen(url, timeout=min(10, remaining)) as response:
        payload = json.load(response)

    if payload.get("status") != "success":
        raise ValueError("Prometheus API returned an error")

    return payload["data"]


def query(base, expression, deadline):
    data = api(
        base,
        "query",
        deadline,
        {"query": expression},
    )

    if data.get("resultType") != "vector":
        raise ValueError("Expected an instant vector")

    results = data["result"]

    if not results:
        raise ValueError("Empty metric result")

    for result in results:
        if not math.isfinite(float(result["value"][1])):
            raise ValueError("Non-finite metric value")

    return results


def current_pods(args, deadline):
    remaining = deadline - time.monotonic()

    if remaining <= 0:
        raise TimeoutError("Verification deadline exceeded")

    command = [args.kubectl]

    if args.context:
        command += ["--context", args.context]

    command += [
        "-n", f"{args.team}-{args.env}",
        "get", "pods",
        "-l", f"app.kubernetes.io/instance={args.service}",
        "-o", "json",
    ]

    output = subprocess.check_output(
        command,
        text=True,
        timeout=min(10, remaining),
    )

    pods = json.loads(output)["items"]

    running = [
        pod for pod in pods
        if not pod["metadata"].get("deletionTimestamp")
        and pod["status"].get("phase") == "Running"
    ]

    if args.expected_digest:
        for pod in running:
            statuses = pod["status"].get(
                "containerStatuses", []
            )

            if not statuses or not all(
                container.get("imageID", "").endswith(
                    "@" + args.expected_digest
                )
                for container in statuses
            ):
                raise ValueError(
                    "Workload does not match expected image digest: "
                    + pod["metadata"]["name"]
                )

    return {
        pod["metadata"]["name"]
        for pod in running
    }


def workload_queries(team, service, env):
    namespace = f"{team}-{env}"

    labels = (
        'kube_pod_labels{'
        f'namespace="{namespace}",'
        f'label_app_kubernetes_io_instance="{service}"'
        '}'
    )

    ownership = (
        'kube_pod_labels{'
        f'namespace="{namespace}",'
        f'label_app_kubernetes_io_instance="{service}",'
        f'label_team="{team}",'
        f'label_environment="{env}"'
        '}'
    )

    metrics = {
        "ready_pods": (
            'kube_pod_status_ready{condition="true"}'
        ),
        "cpu_usage": (
            'rate(container_cpu_usage_seconds_total'
            '{container!="",container!="POD"}[5m])'
        ),
        "memory_usage": (
            'container_memory_working_set_bytes'
            '{container!="",container!="POD"}'
        ),
        "container_restarts": (
            'kube_pod_container_status_restarts_total'
        ),
    }

    panel_queries = {}
    pod_queries = {}

    for name, metric in metrics.items():
        joined = f"{metric} and on(namespace,pod) {labels}"

        expression = f"sum({joined})"

        if name == "cpu_usage":
            expression += " * 1000"
        elif name == "memory_usage":
            expression += " / 1024 / 1024"

        panel_queries[name] = expression
        pod_queries[name] = f"sum by (pod) ({joined})"

    return ownership, panel_queries, pod_queries


def sqs_queries(team, service, env):
    queue = f"linkly-{service}-{env}"

    labels = (
        'job="sqs-monitoring",'
        f'team="{team}",'
        f'service="{service}",'
        f'environment="{env}",'
    )

    main = (
        labels
        + f'dimension_QueueName="{queue}",'
        + 'queue_type="main"'
    )

    dlq = (
        labels
        + f'dimension_QueueName="{queue}-dlq",'
        + 'queue_type="dlq"'
    )

    depth = (
        "aws_sqs_approximate_number_of_messages_visible_maximum"
    )

    age = (
        "aws_sqs_approximate_age_of_oldest_message_maximum"
    )

    return {
        "sqs_exporter": 'up{job="sqs-monitoring"}',
        "sqs_queue_depth": f"{depth}{{{main}}}",
        "sqs_oldest_message_age": f"{age}{{{main}}}",
        "sqs_dlq_depth": f"{depth}{{{dlq}}}",
    }


def verify(args, request, deadline):
    checks = {}

    def check(name, operation):
        try:
            detail = operation()
            checks[name] = {"pass": True, "detail": detail}
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ) as error:
            checks[name] = {
                "pass": False,
                "detail": str(error),
            }

    def metric(expression):
        return query(
            args.prometheus_url,
            expression,
            deadline,
        )

    def values(expression):
        return [
            float(row["value"][1])
            for row in metric(expression)
        ]

    expected = current_pods(args, deadline)

    if not expected:
        raise ValueError("No running workload pods found")

    ownership, panels, per_pod = workload_queries(
        args.team,
        args.service,
        args.env,
    )

    def coverage(expression):
        observed = {
            row["metric"].get("pod")
            for row in metric(expression)
        }

        missing = expected - observed

        if missing:
            raise ValueError(
                f"Missing pods: {', '.join(sorted(missing))}"
            )

        return sorted(expected)

    check("ownership_labels", lambda: coverage(ownership))

    for name, expression in panels.items():
        check(name, lambda expr=expression: values(expr))

    for name, expression in per_pod.items():
        check(
            f"{name}_pod_coverage",
            lambda expr=expression: coverage(expr),
        )

    if request["queue"]:
        for name, expression in sqs_queries(
            args.team, args.service, args.env
        ).items():
            check(name, lambda expr=expression: values(expr))

        def exporter():
            observed = values('up{job="sqs-monitoring"}')

            if not all(value == 1 for value in observed):
                raise ValueError("SQS exporter is unavailable")

            return observed

        check("sqs_exporter", exporter)

        def alerts():
            data = api(
                args.prometheus_url,
                "rules",
                deadline,
                {"type": "alert"},
            )

            healthy = {
                rule["name"]
                for group in data["groups"]
                for rule in group["rules"]
                if rule.get("health") == "ok"
            }

            missing = SQS_ALERTS - healthy

            if missing:
                raise ValueError(
                    "Missing or unhealthy alerts: "
                    + ", ".join(sorted(missing))
                )

            return sorted(SQS_ALERTS)

        check("sqs_alert_rules", alerts)

    check(
        "workload_unchanged",
        lambda: verify_pod_set(args, expected, deadline),
    )

    return checks


def verify_pod_set(args, expected, deadline):
    if current_pods(args, deadline) != expected:
        raise ValueError("Workload changed during verification")

    return sorted(expected)


def markdown(report):
    lines = [
        "## Monitoring verification",
        "",
        f"Result: **{report['result'].upper()}**",
        "",
        f"[Service dashboard]({report['dashboard_url']})",
        "",
        "| Check | Result |",
        "|---|---|",
    ]

    for name, check in report["checks"].items():
        status = "PASS" if check["pass"] else "FAIL"
        lines.append(f"| {name} | {status} |")

    for name, check in report["checks"].items():
        if not check["pass"]:
            lines.append(f"\n- {name}: {check['detail']}")

    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--team", required=True, choices=TEAMS)
    parser.add_argument("--service", required=True)
    parser.add_argument("--env", required=True, choices=("dev", "prod"))
    parser.add_argument("--context")
    parser.add_argument("--kubectl", default="kubectl")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--prometheus-url", default="http://localhost:9090")
    parser.add_argument("--grafana-url", default="http://localhost:3000")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--expected-digest")

    args = parser.parse_args()

    if args.expected_digest and not re.fullmatch(
        r"sha256:[0-9a-f]{64}", args.expected_digest
    ):
        parser.error("Invalid expected image digest")

    if not NAME_RE.fullmatch(args.service):
        parser.error("Invalid service name")

    if args.timeout <= 0 or args.interval <= 0:
        parser.error("Timeout and interval must be positive")

    try:
        request = load_request(
            args.team, args.service, args.env
        )
    except (OSError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    deadline = time.monotonic() + args.timeout
    checks = {}
    passed = False

    while time.monotonic() < deadline:
        try:
            checks = verify(args, request, deadline)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ) as error:
            checks = {
                "verification": {
                    "pass": False,
                    "detail": str(error),
                }
            }

        passed = (
            bool(checks)
            and all(check["pass"] for check in checks.values())
            and time.monotonic() < deadline
        )

        if passed:
            break

        remaining = deadline - time.monotonic()

        if remaining > 0:
            time.sleep(min(args.interval, remaining))

    report = {
        "team": args.team,
        "service": args.service,
        "environment": args.env,
        "namespace": f"{args.team}-{args.env}",
        "result": "pass" if passed else "fail",
        "sqs_required": request["queue"],
        "dashboard_url": dashboard_url(
            args.grafana_url,
            args.team,
            args.service,
            args.env,
        ),
        "checks": checks,
        "expected_digest": args.expected_digest,
    }

    output = json.dumps(report, indent=2) + "\n"
    print(output, end="")

    if args.report:
        args.report.write_text(output, encoding="utf-8")

    if args.markdown:
        args.markdown.write_text(
            markdown(report),
            encoding="utf-8",
        )

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
