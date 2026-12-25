"""Offline acceptance tests for automatic notification credentials on new repos."""

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts.provisioning import image_sync_environment as sync


class EnvironmentSetup(unittest.TestCase):
    def setUp(self):
        self.policies = []
        self.calls = []
        self.policy = {"protected_branches": False, "custom_branch_policies": True}
        self.description = "Created by service request #121"
        self.app_id = "6378136"

    def api(self, endpoint, method="GET", data=None):
        self.calls.append((endpoint, method, data))
        if endpoint.endswith('/orders'):
            return {"description": self.description}
        if 'deployment-branch-policies?' in endpoint:
            return {"branch_policies": self.policies, "total_count": len(self.policies)}
        if endpoint.endswith('/deployment-branch-policies'):
            self.policies.append(dict(data))
            return {}
        if endpoint.endswith('/variables/IMAGE_SYNC_APP_ID'):
            return {"value": self.app_id}
        if endpoint.endswith('/secrets/IMAGE_SYNC_APP_PRIVATE_KEY'):
            return {"name": "IMAGE_SYNC_APP_PRIVATE_KEY"}
        return {"deployment_branch_policy": self.policy}

    def configure(self):
        with patch.object(sync, 'api', side_effect=self.api), patch.object(sync, 'run') as run:
            sync.configure('orders', '121', '6378136', 'test-key-never-print')
        return run

    def test_new_repo_is_main_only_before_key_is_copied(self):
        run = self.configure()
        self.assertEqual(self.policies, [{"name": "main", "type": "branch"}])
        secret = next(c for c in run.call_args_list if c.args[0][:3] == ['gh', 'secret', 'set'])
        self.assertNotIn('test-key-never-print', secret.args[0])
        self.assertEqual(secret.kwargs['input'], 'test-key-never-print')
        self.assertIn('--env', secret.args[0])
        self.assertIn('image-sync', secret.args[0])
        self.assertTrue(any('/secrets/' in e for e, _, _ in self.calls))

    def test_retry_does_not_duplicate_main_rule(self):
        self.configure()
        self.configure()
        self.assertEqual(sum(method == 'POST' for _, method, _ in self.calls), 1)

    def test_unexpected_branch_or_tag_never_receives_key(self):
        for policy in [{'name': '*', 'type': 'branch'}, {'name': 'main', 'type': 'tag'}]:
            self.policies = [policy]
            with patch.object(sync, 'api', side_effect=self.api), patch.object(sync, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'unexpected'):
                    sync.configure('orders', '121', '6378136', 'secret')
                self.assertEqual(len(run.call_args_list), 1)  # Local PEM validation only.

    def test_no_settings_written_to_another_requests_repo(self):
        self.description = 'Created by service request #99'
        with self.assertRaisesRegex(ValueError, 'does not belong'):
            self.configure()
        self.assertFalse(any(method != 'GET' for _, method, _ in self.calls))

    def test_missing_source_credentials_fail_before_api_calls(self):
        for app_id, key in [('', 'key'), ('6378136', ''), ('not-an-id', 'key')]:
            with patch.object(sync, 'api') as api, self.assertRaisesRegex(ValueError, 'self-service'):
                sync.configure('orders', '121', app_id, key)
            api.assert_not_called()

    def test_platform_repos_rejected(self):
        for repo in ['golden-path', 'golden-path-gitops', '../orders']:
            with patch.object(sync, 'api') as api, self.assertRaises(ValueError):
                sync.configure(repo, '121', '6378136', 'key')
            api.assert_not_called()

    def test_readback_failure_stops_setup(self):
        self.app_id = '123'
        with self.assertRaisesRegex(ValueError, 'read-back'):
            self.configure()

    def test_api_error_does_not_echo_private_key(self):
        result = subprocess.CompletedProcess([], 1, stdout='private-value', stderr='private-value')
        with patch.object(sync.subprocess, 'run', return_value=result):
            with self.assertRaises(RuntimeError) as error:
                sync.run(['gh', 'secret', 'set'], input='private-value')
        self.assertNotIn('private-value', str(error.exception))

    def test_workflow_prepares_environment_before_first_push(self):
        workflow = yaml.safe_load(Path('.github/workflows/service-repository.yml').read_text())
        steps = workflow['jobs']['create']['steps']
        ids = [s.get('id') for s in steps]
        step = steps[ids.index('image-sync-environment')]
        self.assertLess(ids.index('repo'), ids.index('image-sync-environment'))
        self.assertLess(ids.index('image-sync-environment'), ids.index('publish-source'))
        self.assertNotIn('if', step)
        self.assertNotIn('continue-on-error', step)
        self.assertEqual(steps[ids.index('publish-token')]['with']['permission-environments'], 'write')
        self.assertEqual(step['env']['IMAGE_SYNC_APP_PRIVATE_KEY'], '${{ secrets.IMAGE_SYNC_APP_PRIVATE_KEY }}')


if __name__ == '__main__':
    unittest.main()
