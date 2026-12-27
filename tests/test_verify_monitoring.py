import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import verify_monitoring as vm


POD_UID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SECOND_UID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
CREATED = 1700000000.0

PODS = {
    "pod-a": (POD_UID, CREATED),
    "pod-b": (SECOND_UID, CREATED),
}


def sample(value, pod=None):
    return {
        "metric": {"pod": pod} if pod else {},
        "value": [1700000000, str(value)],
    }


class QueryTests(unittest.TestCase):
    def run_query(self, results, result_type="vector"):
        with patch.object(vm, "api", return_value={
            "resultType": result_type,
            "result": results,
        }):
            return vm.query("http://localhost:9090", "test", 100)

    def test_positive_value(self):
        self.assertEqual(
            self.run_query([sample(10)]),
            [sample(10)],
        )

    def test_zero_is_valid(self):
        self.assertEqual(
            self.run_query([sample(0)]),
            [sample(0)],
        )

    def test_empty_result_fails(self):
        with self.assertRaisesRegex(ValueError, "Empty metric"):
            self.run_query([])

    def test_nan_fails(self):
        with self.assertRaisesRegex(ValueError, "Non-finite"):
            self.run_query([sample(math.nan)])

    def test_infinity_fails(self):
        with self.assertRaisesRegex(ValueError, "Non-finite"):
            self.run_query([sample(math.inf)])

    def test_wrong_result_type_fails(self):
        with self.assertRaisesRegex(ValueError, "instant vector"):
            self.run_query([], result_type="matrix")


class ExpressionTests(unittest.TestCase):
    def test_workload_labels(self):
        ownership, panels, per_pod = vm.workload_queries(
            "links", "link-api", "dev", PODS
        )

        self.assertIn('namespace="links-dev"', ownership)
        self.assertIn('label_team="links"', ownership)
        self.assertIn('label_environment="dev"', ownership)
        self.assertIn(
            'label_app_kubernetes_io_instance="link-api"',
            ownership,
        )

        self.assertEqual(set(panels), {
            "ready_pods",
            "cpu_usage",
            "memory_usage",
            "container_restarts",
        })

        self.assertEqual(set(panels), set(per_pod))

    def test_cpu_uses_dashboard_units(self):
        _, panels, _ = vm.workload_queries(
            "links", "link-api", "dev", PODS
        )
        self.assertIn("[5m]", panels["cpu_usage"])
        self.assertTrue(panels["cpu_usage"].endswith("* 1000"))

    def test_memory_uses_dashboard_units(self):
        _, panels, _ = vm.workload_queries(
            "links", "link-api", "dev", PODS
        )
        self.assertTrue(
            panels["memory_usage"].endswith("/ 1024 / 1024")
        )

    def test_sqs_queue_names(self):
        queries = vm.sqs_queries(
            "analytics", "click-worker", "prod"
        )

        self.assertIn(
            'dimension_QueueName="linkly-click-worker-prod"',
            queries["sqs_queue_depth"],
        )

        self.assertIn(
            'dimension_QueueName="linkly-click-worker-prod-dlq"',
            queries["sqs_dlq_depth"],
        )

        self.assertIn(
            'environment="prod"',
            queries["sqs_queue_depth"],
        )

    def test_dashboard_link(self):
        url = vm.dashboard_url(
            "http://localhost:3000",
            "links",
            "link-api",
            "dev",
        )

        self.assertEqual(
            url,
            "http://localhost:3000/d/linkly-service-overview"
            "?var-team=links"
            "&var-environment=dev"
            "&var-namespace=links-dev"
            "&var-service=link-api",
        )


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            team="links",
            service="link-api",
            env="dev",
            prometheus_url="http://localhost:9090",
        )

        self.pods = PODS.copy()

    def successful_query(self, base, expression, deadline):
        if expression.startswith("up{"):
            return [sample(1)]

        if expression.startswith("aws_sqs"):
            return [sample(0)]

        if (
            expression.startswith("sum by (pod)")
            or expression.startswith("kube_pod_labels")
        ):
            return [
                sample(1, "pod-a"),
                sample(1, "pod-b"),
            ]

        return [sample(0)]

    def run_verification(
        self,
        queue=False,
        query=None,
        alerts=None,
    ):
        rules = [
            {"name": name, "health": "ok"}
            for name in vm.SQS_ALERTS
        ]

        with (
            patch.object(
                vm, "current_pods", return_value=self.pods
            ),
            patch.object(
                vm, "query",
                side_effect=query or self.successful_query,
            ),
            patch.object(
                vm, "api",
                return_value={
                    "groups": [{
                        "rules": rules if alerts is None else alerts
                    }]
                },
            ),
        ):
            return vm.verify(
                self.args,
                {"queue": queue},
                100,
            )

    def test_prometheus_identity_unchanged(self):
        identity = {"service_uid": "current-service"}

        self.args.prometheus_via_kubernetes = True

        with patch.object(
            vm.KubernetesPrometheus, "identity",
            return_value=identity,
        ):
            checks = self.run_verification()

        self.assertTrue(checks["prometheus_cluster_identity"]["pass"])

    def test_changed_prometheus_identity_fails(self):
        self.args.prometheus_via_kubernetes = True

        with patch.object(
            vm.KubernetesPrometheus, "identity",
            side_effect=[
                {"service_uid": "original"},
                {"service_uid": "replacement"},
            ],
        ):
            checks = self.run_verification()

        self.assertFalse(checks["prometheus_cluster_identity"]["pass"])

    def test_workload_passes(self):
        checks = self.run_verification()

        self.assertTrue(all(c["pass"] for c in checks.values()))

    def test_no_sqs_checks_without_queue(self):
        checks = self.run_verification()

        self.assertFalse(
            any(name.startswith("sqs_") for name in checks)
        )

    def test_missing_pod_metrics_fail(self):
        def missing_pod(base, expression, deadline):
            if expression.startswith("sum by (pod)"):
                return [sample(1, "pod-a")]

            return self.successful_query(
                base, expression, deadline
            )

        checks = self.run_verification(query=missing_pod)

        self.assertFalse(
            checks["cpu_usage_pod_coverage"]["pass"]
        )
        self.assertIn(
            "pod-b",
            checks["cpu_usage_pod_coverage"]["detail"],
        )

    def test_missing_ownership_labels_fail(self):
        def missing_labels(base, expression, deadline):
            if expression.startswith("kube_pod_labels"):
                return [sample(1, "pod-a")]

            return self.successful_query(
                base, expression, deadline
            )

        checks = self.run_verification(query=missing_labels)

        self.assertFalse(checks["ownership_labels"]["pass"])

    def test_sqs_checks_pass(self):
        checks = self.run_verification(queue=True)

        self.assertTrue(all(c["pass"] for c in checks.values()))

        for name in (
            "sqs_exporter",
            "sqs_queue_discovery",
            "sqs_dlq_discovery",
            "sqs_queue_depth",
            "sqs_oldest_message_age",
            "sqs_dlq_depth",
            "sqs_alert_rules",
        ):
            self.assertTrue(checks[name]["pass"])

    def test_missing_sqs_metrics_fail(self):
        def missing_queue(base, expression, deadline):
            if expression.startswith("aws_sqs"):
                raise ValueError("Empty metric result")

            return self.successful_query(
                base, expression, deadline
            )

        checks = self.run_verification(
            queue=True,
            query=missing_queue,
        )

        self.assertFalse(checks["sqs_queue_depth"]["pass"])
        self.assertFalse(checks["sqs_dlq_depth"]["pass"])

    def test_missing_discovery_fails(self):
        def missing_discovery(base, expression, deadline):
            if expression.startswith("aws_sqs_info"):
                raise ValueError("Empty metric result")

            return self.successful_query(
                base, expression, deadline
            )

        checks = self.run_verification(
            queue=True,
            query=missing_discovery,
        )

        self.assertFalse(checks["sqs_queue_discovery"]["pass"])
        self.assertFalse(checks["sqs_dlq_discovery"]["pass"])
        self.assertTrue(checks["sqs_queue_depth"]["pass"])

    def test_discovered_queue_without_datapoints_fails(self):
        def discovery_only(base, expression, deadline):
            if expression.startswith("aws_sqs_") and not (
                expression.startswith("aws_sqs_info")
            ):
                raise ValueError("Empty metric result")

            return self.successful_query(
                base, expression, deadline
            )

        checks = self.run_verification(
            queue=True,
            query=discovery_only,
        )

        self.assertTrue(checks["sqs_queue_discovery"]["pass"])
        self.assertTrue(checks["sqs_dlq_discovery"]["pass"])
        self.assertFalse(checks["sqs_queue_depth"]["pass"])
        self.assertFalse(checks["sqs_oldest_message_age"]["pass"])
        self.assertFalse(checks["sqs_dlq_depth"]["pass"])

    def test_unavailable_exporter_fails(self):
        def exporter_down(base, expression, deadline):
            if expression.startswith("up{"):
                return [sample(0)]

            return self.successful_query(
                base, expression, deadline
            )

        checks = self.run_verification(
            queue=True,
            query=exporter_down,
        )

        self.assertFalse(checks["sqs_exporter"]["pass"])

    def test_missing_alert_rules_fail(self):
        checks = self.run_verification(
            queue=True,
            alerts=[],
        )

        self.assertFalse(checks["sqs_alert_rules"]["pass"])

    def test_unhealthy_alert_rules_fail(self):
        checks = self.run_verification(
            queue=True,
            alerts=[
                {"name": name, "health": "err"}
                for name in vm.SQS_ALERTS
            ],
        )

        self.assertFalse(checks["sqs_alert_rules"]["pass"])

    def test_changed_workload_fails(self):
        with patch.object(
            vm, "current_pods", return_value={"replacement-pod": (SECOND_UID, CREATED)}
        ):
            with self.assertRaisesRegex(
                ValueError, "Workload changed"
            ):
                vm.verify_pod_set(self.args, self.pods, 100)


class PodIdentityTests(unittest.TestCase):
    def test_same_name_replacement_fails(self):
        original = {"pod-a": (POD_UID, CREATED)}
        replacement = {"pod-a": (SECOND_UID, CREATED + 60)}

        with patch.object(
            vm, "current_pods", return_value=replacement
        ):
            with self.assertRaisesRegex(ValueError, "Workload changed"):
                vm.verify_pod_set(None, original, 100)

    def test_same_identity_passes(self):
        with patch.object(
            vm, "current_pods", return_value=PODS.copy()
        ):
            self.assertEqual(
                vm.verify_pod_set(None, PODS, 100),
                ["pod-a", "pod-b"],
            )

    def test_ownership_uses_current_uid(self):
        ownership, _, _ = vm.workload_queries(
            "links", "link-api", "dev", PODS
        )

        self.assertIn("on(namespace,pod,uid)", ownership)
        self.assertIn(f'uid="{POD_UID}"', ownership)

    def test_kubernetes_metrics_use_uid(self):
        _, _, coverage = vm.workload_queries(
            "links", "link-api", "dev", PODS
        )

        for name in ("ready_pods", "container_restarts"):
            with self.subTest(metric=name):
                self.assertIn(
                    f'uid="{POD_UID}"',
                    coverage[name],
                )
                self.assertIn("timestamp(", coverage[name])

    def test_cadvisor_metrics_use_current_cgroup(self):
        _, _, coverage = vm.workload_queries(
            "links", "link-api", "dev", PODS
        )

        for name in ("cpu_usage", "memory_usage"):
            with self.subTest(metric=name):
                self.assertIn("id=~", coverage[name])
                self.assertIn(
                    POD_UID.replace("-", "_"),
                    coverage[name],
                )

    def test_metric_freshness_uses_creation_timestamp(self):
        _, _, coverage = vm.workload_queries(
            "links", "link-api", "dev", PODS
        )

        for expression in coverage.values():
            self.assertIn("timestamp(", expression)
            self.assertIn(f">= {CREATED}", expression)


class PrometheusProxyTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            kubectl="kubectl",
            context="linkly-eks",
        )

    def test_query_uses_selected_kubernetes_context(self):
        import json

        proxy = vm.KubernetesPrometheus(self.args)

        payload = {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [sample(1)],
            },
        }

        with (
            patch.object(vm.time, "monotonic", return_value=0),
            patch.object(
                vm.subprocess, "check_output",
                return_value=json.dumps(payload),
            ) as kubectl,
        ):
            self.assertEqual(
                vm.query(proxy, "up", 100),
                [sample(1)],
            )

        kubectl.assert_called_once_with(
            [
                "kubectl", "--context", "linkly-eks",
                "get", "--raw",
                "/api/v1/namespaces/monitoring/services/"
                "http:monitoring-kube-prometheus-prometheus:9090"
                "/proxy/api/v1/query?query=up",
            ],
            text=True,
            timeout=10,
        )

    def test_service_identity_records_uid(self):
        import json

        proxy = vm.KubernetesPrometheus(self.args)

        with (
            patch.object(vm.time, "monotonic", return_value=0),
            patch.object(
                vm.subprocess, "check_output",
                return_value=json.dumps({
                    "metadata": {"uid": "test-service-uid"},
                }),
            ),
        ):
            identity = proxy.identity(100)

        self.assertEqual(
            identity["transport"], "kubernetes-service-proxy"
        )
        self.assertEqual(identity["service_uid"], "test-service-uid")
        self.assertEqual(identity["context"], "linkly-eks")

    def test_missing_service_identity_is_refused(self):
        proxy = vm.KubernetesPrometheus(self.args)

        with patch.object(
            vm, "kubectl_output",
            return_value='{"metadata":{"uid":""}}',
        ):
            with self.assertRaisesRegex(ValueError, "Missing Prometheus Service UID"):
                proxy.identity(100)


class DeadlineTests(unittest.TestCase):
    def test_expired_api_deadline(self):
        with patch.object(
            vm.time, "monotonic", return_value=101
        ):
            with self.assertRaises(TimeoutError):
                vm.api(
                    "http://localhost:9090",
                    "query",
                    100,
                )


class ReleaseBindingTests(unittest.TestCase):
    def setUp(self):
        self.digest = "sha256:" + "a" * 64
        self.args = SimpleNamespace(
            team="links",
            service="link-api",
            env="dev",
            kubectl="kubectl",
            context=None,
            expected_digest=self.digest,
        )

        self.deployment = {
            "metadata": {"generation": 2},
            "spec": {
                "replicas": 1,
                "template": {
                    "spec": {
                        "containers": [{
                            "name": "service",
                            "image": "registry.example/service@" + self.digest,
                        }],
                    },
                },
            },
            "status": {
                "observedGeneration": 2,
                "replicas": 1,
                "updatedReplicas": 1,
                "readyReplicas": 1,
                "availableReplicas": 1,
            },
        }

        self.pod = {
            "metadata": {
                "name": "pod-a",
                "uid": POD_UID,
                "creationTimestamp": "2023-11-14T22:13:20Z",
            },
            "status": {
                "phase": "Running",
                "conditions": [
                    {"type": "Ready", "status": "True"},
                ],
                "containerStatuses": [{
                    "name": "service",
                    "imageID": "registry.example/service@" + self.digest,
                }],
            },
        }

    def current_pods(self, pods=None):
        with patch.object(
            vm,
            "kubectl_get",
            side_effect=[
                [self.deployment],
                [self.pod] if pods is None else pods,
            ],
        ):
            return vm.current_pods(self.args, 100)

    def test_expected_digest_passes(self):
        self.assertEqual(self.current_pods(), {"pod-a": (POD_UID, CREATED)})

    def test_wrong_digest_fails(self):
        self.pod["status"]["containerStatuses"][0]["imageID"] = (
            "registry.example/service@sha256:" + "b" * 64
        )

        with self.assertRaisesRegex(ValueError, "expected image digest"):
            self.current_pods()

    def test_wrong_deployment_digest_fails(self):
        container = self.deployment["spec"]["template"]["spec"]["containers"][0]
        container["image"] = "registry.example/service@sha256:" + "b" * 64

        with self.assertRaisesRegex(ValueError, "expected image digest"):
            self.current_pods()

    def test_pending_pod_fails(self):
        pending = {
            "metadata": {"name": "pod-b"},
            "status": {"phase": "Pending"},
        }

        with self.assertRaisesRegex(ValueError, "rollout is incomplete"):
            self.current_pods([self.pod, pending])

    def test_terminating_pod_fails(self):
        self.pod["metadata"]["deletionTimestamp"] = "2026-12-27T12:00:00Z"

        with self.assertRaisesRegex(ValueError, "rollout is incomplete"):
            self.current_pods()

    def test_incomplete_rollout_fails(self):
        self.deployment["status"]["updatedReplicas"] = 0

        with self.assertRaisesRegex(ValueError, "rollout is incomplete"):
            self.current_pods()

    def test_stale_generation_fails(self):
        self.deployment["status"]["observedGeneration"] = 1

        with self.assertRaisesRegex(ValueError, "rollout is incomplete"):
            self.current_pods()

    def test_unready_pod_fails(self):
        self.pod["status"]["conditions"][0]["status"] = "False"

        with self.assertRaisesRegex(ValueError, "Pod is not ready"):
            self.current_pods()

    def test_different_sidecar_digest_passes(self):
        self.pod["status"]["containerStatuses"].append({
            "name": "logging-sidecar",
            "imageID": "registry.example/logger@sha256:" + "c" * 64,
        })

        self.assertEqual(self.current_pods(), {"pod-a": (POD_UID, CREATED)})

    def test_missing_application_container_fails(self):
        self.pod["status"]["containerStatuses"] = []

        with self.assertRaisesRegex(ValueError, "expected image digest"):
            self.current_pods()


class RetryTests(unittest.TestCase):
    def execute(self, results):
        clock = [0]

        def sleep(seconds):
            clock[0] += seconds

        argv = [
            "verify_monitoring.py",
            "--team", "links",
            "--service", "link-api",
            "--env", "dev",
            "--timeout", "30",
            "--interval", "15",
        ]

        with (
            patch.object(vm.sys, "argv", argv),
            patch.object(
                vm, "load_request", return_value={"queue": False}
            ),
            patch.object(
                vm.time, "monotonic", side_effect=lambda: clock[0]
            ),
            patch.object(vm.time, "sleep", side_effect=sleep),
            patch.object(vm, "verify", side_effect=results) as verify,
            patch("builtins.print"),
        ):
            rc = vm.main()
            return rc, verify.call_count, clock[0]

    def test_missing_metrics_can_recover(self):
        failed = {
            "cpu": {"pass": False, "detail": "Empty metric result"}
        }
        passed = {"cpu": {"pass": True, "detail": [0]}}

        self.assertEqual(
            self.execute([failed, passed]), (0, 2, 15)
        )

    def test_missing_metrics_exhaust_deadline(self):
        failed = {
            "cpu": {"pass": False, "detail": "Empty metric result"}
        }

        self.assertEqual(
            self.execute([failed, failed]), (1, 2, 30)
        )


if __name__ == "__main__":
    unittest.main()
