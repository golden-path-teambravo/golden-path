#!/usr/bin/env python3
"""Verify live service monitoring (TEAMBRAVO-122)."""

import argparse
import json
import math
import re
import subprocess
import sys
import time
from datetime import datetime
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


class KubernetesPrometheus:
    """Read Prometheus through the same Kubernetes API as the workload."""

    namespace = "monitoring"
    service = "monitoring-kube-prometheus-prometheus"

    def __init__(self, args):
        self.args = args

    def request(self, path, deadline, params=None):
        proxy = (
            f"/api/v1/namespaces/{self.namespace}/services/"
            f"http:{self.service}:9090/proxy/api/v1/{path}"
        )

        if params:
            proxy += "?" + urlencode(params)

        return json.loads(kubectl_output(
            self.args, deadline, ["get", "--raw", proxy]
        ))

    def identity(self, deadline):
        service = json.loads(kubectl_output(
            self.args, deadline, [
                "-n", self.namespace,
                "get", "service", self.service,
                "-o", "json",
            ]
        ))

        uid = service["metadata"]["uid"]

        if not isinstance(uid, str) or not uid:
            raise ValueError("Missing Prometheus Service UID")

        return {
            "transport": "kubernetes-service-proxy",
            "namespace": self.namespace,
            "service": self.service,
            "service_uid": uid,
            "context": self.args.context or "in-cluster/default",
        }


def api(base, path, deadline, params=None):
    remaining = deadline - time.monotonic()

    if remaining <= 0:
        raise TimeoutError("Verification deadline exceeded")

    if isinstance(base, KubernetesPrometheus):
        payload = base.request(path, deadline, params)
    else:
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


def kubectl_output(args, deadline, argv):
    remaining = deadline - time.monotonic()

    if remaining <= 0:
        raise TimeoutError("Verification deadline exceeded")

    command = [args.kubectl]

    if args.context:
        command += ["--context", args.context]

    command += argv

    return subprocess.check_output(
        command,
        text=True,
        timeout=min(10, remaining),
    )


def kubectl_get(args, resource, deadline):
    output = kubectl_output(args, deadline, [
        "-n", f"{args.team}-{args.env}",
        "get", resource,
        "-l", f"app.kubernetes.io/instance={args.service}",
        "-o", "json",
    ])

    return json.loads(output)["items"]


def verify_rollout(args, deadline):
    """Require a completed Golden Path service Deployment."""
    deployments = kubectl_get(args, "deployments", deadline)

    if len(deployments) != 1:
        raise ValueError("Expected exactly one service Deployment")

    deployment = deployments[0]
    metadata = deployment["metadata"]
    spec = deployment["spec"]
    status = deployment.get("status", {})
    desired = spec.get("replicas", 1)

    if (
        metadata.get("deletionTimestamp")
        or desired <= 0
        or status.get("observedGeneration", 0)
           < metadata["generation"]
        or any(
            status.get(field, 0) != desired
            for field in (
                "replicas",
                "updatedReplicas",
                "readyReplicas",
                "availableReplicas",
            )
        )
    ):
        raise ValueError("Deployment rollout is incomplete")

    containers = spec["template"]["spec"]["containers"]

    application = next(
        (c for c in containers if c["name"] == "service"),
        None,
    )

    if not application or not application.get("image", "").endswith(
        "@" + args.expected_digest
    ):
        raise ValueError(
            "Deployment does not match expected image digest"
        )

    return desired


def current_pods(args, deadline):
    desired = (
        verify_rollout(args, deadline)
        if args.expected_digest else None
    )

    pods = kubectl_get(args, "pods", deadline)

    running = [
        pod for pod in pods
        if not pod["metadata"].get("deletionTimestamp")
        and pod["status"].get("phase") == "Running"
    ]

    if args.expected_digest:
        if len(pods) != desired or len(running) != desired:
            raise ValueError("Deployment rollout is incomplete")

        for pod in running:
            name = pod["metadata"]["name"]

            if not any(
                condition.get("type") == "Ready"
                and condition.get("status") == "True"
                for condition in pod["status"].get("conditions", [])
            ):
                raise ValueError(f"Pod is not ready: {name}")

            # The shared service Helm chart names the app container
            # "service". Sidecars may legitimately use other images.
            application = next(
                (
                    c for c in pod["status"].get("containerStatuses", [])
                    if c.get("name") == "service"
                ),
                None,
            )

            if (
                not application
                or not application.get("imageID", "").endswith(
                    "@" + args.expected_digest
                )
            ):
                raise ValueError(
                    "Workload does not match expected image digest: "
                    + name
                )

    return {
        pod["metadata"]["name"]: (
            pod["metadata"]["uid"],
            datetime.fromisoformat(
                pod["metadata"]["creationTimestamp"].replace(
                    "Z", "+00:00"
                )
            ).timestamp(),
        )
        for pod in running
    }


def scoped_metric(
    name, namespace, pod, uid, created, extra="",
    cadvisor=False, rate=False,
):
    """Select samples belonging to the current pod instance."""
    labels = (
        f'namespace={json.dumps(namespace)},'
        f'pod={json.dumps(pod)}'
    )

    if cadvisor:
        # cgroupfs uses hyphens; systemd uses underscores.
        pattern = (
            f".*pod({re.escape(uid)}|"
            f"{re.escape(uid.replace('-', '_'))})"
            "(/|[.]slice(/|$)).*"
        )
        labels += f',id=~{json.dumps(pattern)}'
    else:
        labels += f',uid={json.dumps(uid)}'

    if extra:
        labels += "," + extra

    raw = f"{name}{{{labels}}}"
    metric = f"rate({raw}[5m])" if rate else raw

    return (
        f"({metric} and "
        f"(timestamp({raw}) >= {created}))"
    )


def workload_queries(team, service, env, expected):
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

    identities = " or ".join(
        scoped_metric(
            "kube_pod_labels", namespace, pod, uid, created
        )
        for pod, (uid, created) in sorted(expected.items())
    )

    ownership += f" and on(namespace,pod,uid) ({identities})"

    metrics = {
        "ready_pods": (
            "kube_pod_status_ready",
            'condition="true"',
            False,
            False,
        ),
        "cpu_usage": (
            "container_cpu_usage_seconds_total",
            'container!="",container!="POD"',
            True,
            True,
        ),
        "memory_usage": (
            "container_memory_working_set_bytes",
            'container!="",container!="POD"',
            True,
            False,
        ),
        "container_restarts": (
            "kube_pod_container_status_restarts_total",
            "",
            False,
            False,
        ),
    }

    panel_queries = {}
    pod_queries = {}

    for name, (raw, extra, cadvisor, rate) in metrics.items():
        selector = f"{raw}{{{extra}}}" if extra else raw
        metric = f"rate({selector}[5m])" if rate else selector

        joined = f"{metric} and on(namespace,pod) {labels}"

        expression = f"sum({joined})"

        if name == "cpu_usage":
            expression += " * 1000"
        elif name == "memory_usage":
            expression += " / 1024 / 1024"

        panel_queries[name] = expression

        scoped = " or ".join(
            scoped_metric(
                raw, namespace, pod, uid, created,
                extra=extra, cadvisor=cadvisor, rate=rate,
            )
            for pod, (uid, created) in sorted(expected.items())
        )

        pod_queries[name] = f"sum by (pod) ({scoped})"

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
        "sqs_queue_discovery": f"aws_sqs_info{{{main}}}",
        "sqs_dlq_discovery": f"aws_sqs_info{{{dlq}}}",
        "sqs_queue_depth": f"{depth}{{{main}}}",
        "sqs_oldest_message_age": f"{age}{{{main}}}",
        "sqs_dlq_depth": f"{depth}{{{dlq}}}",
    }


def verify(args, request, deadline):
    checks = {}

    prometheus = (
        KubernetesPrometheus(args)
        if getattr(args, "prometheus_via_kubernetes", False)
        else args.prometheus_url
    )

    identity = (
        prometheus.identity(deadline)
        if isinstance(prometheus, KubernetesPrometheus)
        else None
    )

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
            prometheus,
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
        expected,
    )

    def coverage(expression):
        observed = {
            row["metric"].get("pod")
            for row in metric(expression)
        }

        missing = set(expected) - observed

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
                prometheus,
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

    if identity is not None:
        def verify_identity():
            if prometheus.identity(deadline) != identity:
                raise ValueError(
                    "Prometheus Service changed during verification"
                )

            return identity

        check("prometheus_cluster_identity", verify_identity)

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

    identity = report.get("cluster_identity")

    if identity:
        lines.extend([
            "",
            "### Kubernetes monitoring identity",
            "",
            f"- Transport: {identity['transport']}",
            f"- Context: {identity['context']}",
            f"- Prometheus Service UID: {identity['service_uid']}",
        ])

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
    transport = parser.add_mutually_exclusive_group()

    transport.add_argument(
        "--prometheus-url",
        default="http://localhost:9090",
    )

    transport.add_argument(
        "--prometheus-via-kubernetes",
        action="store_true",
    )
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
        "cluster_identity": (
            checks["prometheus_cluster_identity"]["detail"]
            if checks.get("prometheus_cluster_identity", {}).get("pass")
            else None
        ),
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
