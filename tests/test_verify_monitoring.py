import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import verify_monitoring as vm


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
            "links", "link-api", "dev"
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
            "links", "link-api", "dev"
        )
        self.assertIn("[5m]", panels["cpu_usage"])
        self.assertTrue(panels["cpu_usage"].endswith("* 1000"))

    def test_memory_uses_dashboard_units(self):
        _, panels, _ = vm.workload_queries(
            "links", "link-api", "dev"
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

        self.pods = {"pod-a", "pod-b"}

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
            vm, "current_pods", return_value={"replacement-pod"}
        ):
            with self.assertRaisesRegex(
                ValueError, "Workload changed"
            ):
                vm.verify_pod_set(self.args, self.pods, 100)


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


if __name__ == "__main__":
    unittest.main()
