#!/usr/bin/env python3
"""hooks.py registers the login-budget hooks without disturbing other config. Local only."""
import importlib.util
import json
import os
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
        self.script = self.root / 'a/luffy-arm/scripts/login-budget.py'
        self.script.parent.mkdir(parents=True)
        self.script.write_text('#')
        self.claude = self.root / 'settings.json'
        self.claude.write_text(json.dumps({'model': 'x', 'hooks': {
            'PreToolUse': [OTHER], 'Stop': [OTHER]}}))
        self.codex = self.root / 'hooks.json'
        old = os.environ.get('LUFFY_ARM_STATE_DIR')
        os.environ['LUFFY_ARM_STATE_DIR'] = str(self.root / 'state')
        self.addCleanup(lambda: os.environ.pop('LUFFY_ARM_STATE_DIR') if old is None
                        else os.environ.__setitem__('LUFFY_ARM_STATE_DIR', old))

    def main(self, *args):
        return hooks.main([*args, '--claude', str(self.claude), '--codex', str(self.codex)])

    def pre(self, path):
        return json.loads(path.read_text())['hooks']['PreToolUse']

    def test_install_keeps_everything_else_and_is_idempotent(self):
        self.assertEqual(self.main('install', '--script', str(self.script)), 0)
        data = json.loads(self.claude.read_text())
        self.assertEqual(data['model'], 'x')
        self.assertEqual(data['hooks']['Stop'], [OTHER])
        pre = data['hooks']['PreToolUse']
        self.assertEqual(len(pre), 2)
        self.assertIn(OTHER, pre)
        self.assertEqual(pre[0]['matcher'], '^(Bash|Write|Edit|MultiEdit)$')
        self.assertTrue(pre[0]['hooks'][0]['command'].endswith(str(self.script.resolve())))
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
        self.assertEqual(hooks.install(self.claude, 'claude', self.script.resolve()), 'unchanged')
        self.assertEqual(self.claude.read_bytes(), before)

    def test_reinstall_from_another_path_replaces_the_entry(self):
        self.main('install', '--script', str(self.script))
        moved = self.root / 'b/luffy-arm/scripts/login-budget.py'
        moved.parent.mkdir(parents=True)
        moved.write_text('#')
        self.assertEqual(hooks.install(self.claude, 'claude', moved), 'updated')
        for event in ('PreToolUse', 'PostToolUse', 'UserPromptSubmit'):
            entries = json.loads(self.claude.read_text())['hooks'][event]
            commands = [h['command'] for e in entries for h in e['hooks']]
            self.assertEqual(sum('/scripts/login-' in c for c in commands), 1)
        self.assertTrue(any(c.endswith(str(moved)) for c in commands))

    def test_status_and_remove(self):
        self.assertEqual(hooks.status(self.claude, 'claude'), 'OFF')
        self.main('install', '--script', str(self.script))
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('ON: '))
        data = json.loads(self.claude.read_text())
        del data['hooks']['UserPromptSubmit']
        self.claude.write_text(json.dumps(data))
        self.assertIn('PARTIAL', hooks.status(self.claude, 'claude'))
        self.main('install', '--script', str(self.script))
        self.script.unlink()
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('BROKEN'))
        self.assertEqual(self.main('remove'), 0)
        self.assertEqual(self.pre(self.claude), [OTHER])
        self.assertEqual(self.pre(self.codex), [])
        self.assertEqual(json.loads(self.claude.read_text())['hooks']['UserPromptSubmit'], [])
        self.assertEqual(hooks.remove(self.claude), 'absent')

    def test_invalid_config_is_left_untouched(self):
        self.claude.write_text('{not json')
        self.assertEqual(self.main('install', '--script', str(self.script)), 1)
        self.assertEqual(self.claude.read_text(), '{not json')

    def test_missing_guard_refuses_install(self):
        self.assertEqual(self.main('install', '--script', str(self.root / 'nope.py')), 1)
        self.assertFalse(self.codex.exists())


    def test_entries_from_before_the_rename_are_replaced(self):
        old = self.root / 'a/luffy-arm/scripts/login-guard.py'
        old.write_text('#')
        entry = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': f'/usr/bin/python3 -B {old}'}]}
        self.claude.write_text(json.dumps({'hooks': {'PreToolUse': [entry, OTHER]}}))
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('OUTDATED'))
        hooks.install(self.claude, 'claude', self.script.resolve())   # also adds the other events
        commands = [h['command'] for e in self.pre(self.claude) for h in e['hooks']]
        self.assertEqual(commands, [hooks.hook_command(self.script.resolve()), 'other-guard'])
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('ON: '))

    def test_off_is_kept_across_installs_until_on(self):
        self.main('install', '--script', str(self.script))
        self.assertEqual(self.main('off'), 0)
        self.assertEqual(self.pre(self.claude), [OTHER])
        self.assertIn('you turned the login budget off', hooks.status(self.claude, 'claude'))
        self.assertEqual(self.main('install', '--script', str(self.script)), 0)   # an update
        self.assertEqual(self.pre(self.claude), [OTHER])
        self.assertEqual(self.main('on', '--script', str(self.script)), 0)
        self.assertFalse(hooks.off_marker().exists())
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('ON: '))
        self.main('remove')                                                       # for now only
        self.main('install', '--script', str(self.script))
        self.assertTrue(hooks.status(self.claude, 'claude').startswith('ON: '))


if __name__ == '__main__':
    unittest.main()
