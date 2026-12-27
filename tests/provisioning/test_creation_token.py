"""Creation scope and empty-installation failures must not depend on demo repos."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]

class CreationTokenTest(unittest.TestCase):
    def test_creation_inherits_installation_scope_and_publisher_stays_per_service(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/service-repository.yml').read_text())
        steps = workflow['jobs']['create']['steps']
        creation = next(x for x in steps if x.get('id') == 'create-token')['with']
        self.assertEqual({k:v for k,v in creation.items() if k.startswith('permission-')},
                         {})
        self.assertNotIn('repositories', creation)
        self.assertEqual(creation['owner'], '${{ env.ORG }}')
        guard = next(i for i,x in enumerate(steps) if x['name'] == 'Check Repository Creation Access')
        create = next(i for i,x in enumerate(steps) if x.get('id') == 'create-repository')
        self.assertLess(guard, create)
        self.assertNotIn('skip-token-revoke', creation)
        self.assertEqual(next(x for x in steps if x.get('id') == 'create-token')['uses'],
                         'actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc')
        publishing = next(x for x in steps if x.get('id') == 'publish-token')['with']
        self.assertEqual(publishing['repositories'], '${{ steps.request.outputs.service }}')

    def check(self, count, exit_code=0):
        with tempfile.TemporaryDirectory() as directory:
            gh = Path(directory)/'gh'
            gh.write_text('#!/bin/sh\nprintf "%s\\n" "$MOCK_COUNT"\nexit "$MOCK_EXIT"\n');gh.chmod(0o755)
            env = {**os.environ,'PATH':directory+os.pathsep+os.environ['PATH'],
                   'GH_TOKEN':'not-a-real-secret-123','MOCK_COUNT':count,'MOCK_EXIT':str(exit_code)}
            result = subprocess.run(['bash',str(ROOT/'scripts/provisioning/check_creation_token.sh')],env=env,capture_output=True,text=True)
            self.assertNotIn(env['GH_TOKEN'],result.stdout+result.stderr)
            return result

    def test_empty_installation_has_actionable_failure(self):
        result=self.check('0');self.assertNotEqual(result.returncode,0)
        self.assertIn('linkly-provisioning-anchor',result.stderr)
        self.assertIn('Do not grant access to all repositories',result.stderr)

    def test_one_permanent_anchor_is_enough(self):
        self.assertEqual(self.check('1').returncode,0)

    def test_additional_created_repos_do_not_require_config_changes(self):
        self.assertEqual(self.check('3').returncode,0)

    def test_api_failure_and_bad_counts_fail_closed(self):
        self.assertNotEqual(self.check('0',1).returncode,0)
        self.assertNotEqual(self.check('unknown').returncode,0)
