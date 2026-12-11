#!/usr/bin/env python3
"""hooks.py registers the login guard without disturbing other config. Local only."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parents[1] / 'scripts/hooks.py'
spec = importlib.util.spec_from_file_location('hooks', SCRIPT)
hooks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hooks)

OTHER = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'other-guard'}]}


class Hooks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='luffy-hooks-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.guard = self.root / 'a/luffy-arm/scripts/login-guard.py'
        self.guard.parent.mkdir(parents=True)
        self.guard.write_text('#')
        self.claude = self.root / 'settings.json'
        self.claude.write_text(json.dumps({'model': 'x', 'hooks': {
            'PreToolUse': [OTHER], 'Stop': [OTHER]}}))
        self.codex = self.root / 'hooks.json'

    def main(self, *args):
        return hooks.main([*args, '--claude', str(self.claude), '--codex', str(self.codex)])

    def pre(self, path):
        return json.loads(path.read_text())['hooks']['PreToolUse']

    def test_install_keeps_everything_else_and_is_idempotent(self):
        self.assertEqual(self.main('install', '--guard', str(self.guard)), 0)
        data = json.loads(self.claude.read_text())
        self.assertEqual(data['model'], 'x')
        self.assertEqual(data['hooks']['Stop'], [OTHER])
        pre = data['hooks']['PreToolUse']
        self.assertEqual(len(pre), 2)
        self.assertIn(OTHER, pre)
        self.assertEqual(pre[0]['matcher'], '^(Bash|Write|Edit|MultiEdit)$')
        self.assertTrue(pre[0]['hooks'][0]['command'].endswith(str(self.guard.resolve())))
        self.assertEqual(self.pre(self.codex)[0]['matcher'], '^(Bash|apply_patch|Edit|Write)$')
        events = json.loads(self.claude.read_text())['hooks']
        self.assertEqual(events['PostToolUse'][0]['matcher'], '^Bash$')
        self.assertEqual(events['PostToolUseFailure'][0]['matcher'], '^Bash$')
        self.assertNotIn('matcher', events['UserPromptSubmit'][0])
        self.assertEqual(set(json.loads(self.codex.read_text())['hooks']),
                         {'PreToolUse', 'PostToolUse', 'UserPromptSubmit'})
        backups = list(self.root.glob('settings.json.bak-luffy-arm-*'))
        self.assertEqual(len(backups), 1)
        before = self.claude.read_bytes()
        self.assertEqual(hooks.install(self.claude, 'claude', self.guard.resolve()), 'unchanged')
        self.assertEqual(self.claude.read_bytes(), before)

    def test_reinstall_from_another_path_replaces_the_entry(self):
        self.main('install', '--guard', str(self.guard))
        moved = self.root / 'b/luffy-arm/scripts/login-guard.py'
        moved.parent.mkdir(parents=True)
        moved.write_text('#')
        self.assertEqual(hooks.install(self.claude, 'claude', moved), 'updated')
        for event in ('PreToolUse', 'PostToolUse', 'UserPromptSubmit'):
            entries = json.loads(self.claude.read_text())['hooks'][event]
            commands = [h['command'] for e in entries for h in e['hooks']]
            self.assertEqual(sum('login-guard.py' in c for c in commands), 1)
        self.assertTrue(any(c.endswith(str(moved)) for c in commands))

    def test_status_and_remove(self):
        self.assertEqual(hooks.status(self.claude, 'claude'), 'OFF')
        self.main('install', '--guard', str(self.guard))
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('ON: '))
        data = json.loads(self.claude.read_text())
        del data['hooks']['UserPromptSubmit']
        self.claude.write_text(json.dumps(data))
        self.assertIn('PARTIAL', hooks.status(self.claude, 'claude'))
        self.main('install', '--guard', str(self.guard))
        self.guard.unlink()
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('BROKEN'))
        self.assertEqual(self.main('remove'), 0)
        self.assertEqual(self.pre(self.claude), [OTHER])
        self.assertEqual(self.pre(self.codex), [])
        self.assertEqual(json.loads(self.claude.read_text())['hooks']['UserPromptSubmit'], [])
        self.assertEqual(hooks.remove(self.claude), 'absent')

    def test_invalid_config_is_left_untouched(self):
        self.claude.write_text('{not json')
        self.assertEqual(self.main('install', '--guard', str(self.guard)), 1)
        self.assertEqual(self.claude.read_text(), '{not json')

    def test_missing_guard_refuses_install(self):
        self.assertEqual(self.main('install', '--guard', str(self.root / 'nope.py')), 1)
        self.assertFalse(self.codex.exists())


if __name__ == '__main__':
    unittest.main()
