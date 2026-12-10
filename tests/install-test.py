#!/usr/bin/env python3
"""Upgrade an isolated skill installation; agent config only under a temporary HOME."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class Install(unittest.TestCase):
    def test_upgrade_removes_stale_product_and_ships_consistent_version(self):
        source = Path(__file__).resolve().parents[1]
        version = (source / 'VERSION').read_text().strip()
        self.assertEqual(json.loads((source / '.claude-plugin/plugin.json').read_text())['version'], version)
        with tempfile.TemporaryDirectory(prefix='luffy-install-') as temporary:
            root = Path(temporary)
            skills = root / 'skills'
            installed = skills / 'luffy-arm'
            installed.mkdir(parents=True)
            (installed / 'obsolete-single-server.sh').write_text('old product')
            state = root / 'state'
            state.mkdir()
            sentinel = state / 'params.sh'
            sentinel.write_text('preserve private config')
            home = root / 'home'
            (home / '.claude').mkdir(parents=True)
            (home / '.codex').mkdir()
            settings = home / '.claude/settings.json'
            settings.write_text(json.dumps({'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': []}]}}))
            # HOME is isolated: the installer registers its hook in the fake agent configs only.
            env = dict(os.environ, HOME=str(home), LUFFY_ARM_DIR=str(skills), LUFFY_ARM_NO_CLI='1',
                       LUFFY_ARM_STATE_DIR=str(state))
            result = subprocess.run(['bash', str(source / 'install.sh')], env=env,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((installed / 'obsolete-single-server.sh').exists())
            self.assertFalse((installed / 'tests').exists())
            self.assertFalse(list(installed.rglob('*.pyc')))
            self.assertEqual(sentinel.read_text(), 'preserve private config')
            result = subprocess.run(['bash', str(installed / 'scripts/luffy-arm'), 'version'],
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'luffy-arm ' + version)
            for skill in [installed, skills / 'luffy-arm-fullpower-on', skills / 'luffy-arm-fullpower-off']:
                self.assertIn('  version: "' + version + '"', (skill / 'SKILL.md').read_text())
            guard = str((installed / 'scripts/login-guard.py').resolve())
            for config in (settings, home / '.codex/hooks.json'):
                pre = json.loads(config.read_text())['hooks']['PreToolUse']
                commands = [h['command'] for e in pre for h in e['hooks']]
                self.assertEqual([c for c in commands if 'login-guard.py' in c], [commands[0]])
                self.assertTrue(commands[0].endswith(guard))
            self.assertEqual(len(json.loads(settings.read_text())['hooks']['PreToolUse']), 2)
            rerun = subprocess.run(['bash', str(source / 'install.sh')], env=env,
                                   capture_output=True, text=True, timeout=20)
            self.assertEqual(rerun.returncode, 0, rerun.stderr)
            self.assertEqual(len(json.loads(settings.read_text())['hooks']['PreToolUse']), 2)
            skipped = root / 'home2'
            (skipped / '.claude').mkdir(parents=True)
            subprocess.run(['bash', str(source / 'install.sh')], timeout=20, capture_output=True,
                           env=dict(env, HOME=str(skipped), LUFFY_ARM_NO_GUARD='1'), check=True)
            self.assertFalse((skipped / '.claude/settings.json').exists())
            for name in ('targets.py', 'power.py', 'session.py', 'lifecycle.py', 'fullpower-route.sh',
                         'login-guard.py', 'hooks.py'):
                self.assertEqual((installed / 'scripts' / name).read_bytes(), (source / 'scripts' / name).read_bytes())


if __name__ == '__main__':
    unittest.main()
