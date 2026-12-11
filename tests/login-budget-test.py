#!/usr/bin/env python3
"""login-budget.py: agents keep a small, visible login budget per target. Local only."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parents[1] / 'scripts/login-budget.py'
# Example bad commands are data, kept out of this file so running it is not a login script.
FIXTURES = Path(__file__).parent / 'fixtures'
spec = importlib.util.spec_from_file_location('login_budget', SCRIPT)
budget = importlib.util.module_from_spec(spec)
spec.loader.exec_module(budget)

HOST = 'login.hpc.example.ac.uk'
ADDRESSES = {'192.0.2.21', '192.0.2.22'}

# The background watcher that kept an IP banned (stale socket, plain ssh -S).
STALE_WATCHER = f'''#!/bin/bash
S="$(ls -d /tmp/luffy-session-*/ | head -1)control"; miss=0
while true; do
  out=$(ssh -S "$S" -o ControlMaster=no -o ConnectTimeout=30 {HOST} "squeue -u me -h")
  sleep 60
done
'''
# A transport that only reuses the live session (no login possible).
SAFE_TRANSPORT = '''#!/usr/bin/env python3
import os, sys
sys.path.insert(0, '/x/luffy-arm/scripts')
import session as S
s = S.Session('remote', recorded=True)
cmd = s.reuse(s.read()['socket'])[:-1]
os.execvp(cmd[0], cmd + sys.argv[1:])
'''


class Guard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='luffy-budget-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'targets').mkdir()
        (self.root / 'targets/remote.json').write_text(json.dumps(
            {'host': HOST, 'user': 'me', 'port': 22, 'auth': 'password'}))
        params = self.root / 'params.sh'
        params.write_text('export SERVER=10.9.9.9\nexport HOST_ALIAS=lab-box\nexport ADMIN_ALIAS="lab-box-admin"\n')
        (self.root / 'targets/lab.json').write_text(json.dumps(
            {'host': '10.9.9.9', 'user': 'me', 'port': 22, 'auth': 'key', 'params': str(params)}))
        self.ssh_config = self.root / 'ssh_config'
        self.ssh_config.write_text(f'Host cluster\n  HostName {HOST}\nHost other *.x\n  HostName 10.1.1.1\n')
        self.targets = budget.registered_targets(self.root, lookup=lambda host: set(ADDRESSES),
                                                ssh_config=self.ssh_config)
        self.clock = 1000.0
        self.ledger = budget.connect.Ledger(self.root, now=lambda: self.clock)
        self.gate = False
        original = budget.connect.gate_closed
        budget.connect.gate_closed = lambda alias: self.gate
        self.addCleanup(setattr, budget.connect, 'gate_closed', original)
        os.environ['LUFFY_ARM_NO_NOTIFY'] = '1'
        self.work = self.root / 'work'
        self.work.mkdir()

    def bash(self, command, **extra):
        return budget.pre({'tool_name': 'Bash', 'cwd': str(self.work),
                          'tool_input': {'command': command, **extra}}, self.targets, self.ledger)

    def write(self, name, content):
        return budget.pre({'tool_name': 'Write', 'tool_input': {
            'file_path': str(self.work / name), 'content': content}}, self.targets, self.ledger)

    def post(self, command, output, event='PostToolUse'):
        key = 'error' if event == 'PostToolUseFailure' else 'tool_response'
        budget.post({'hook_event_name': event, 'tool_name': 'Bash',
                    'tool_input': {'command': command}, key: output}, self.targets, self.ledger)

    def test_every_registered_target_with_its_aliases(self):
        self.assertEqual(set(self.targets), {'remote', 'lab'})
        self.assertEqual(self.targets['remote']['names'], {HOST, 'cluster'} | ADDRESSES)
        self.assertEqual(self.targets['lab']['names'], {'10.9.9.9', 'lab-box', 'lab-box-admin'})
        self.assertEqual(self.targets['lab']['admin'], {'lab-box-admin'})
        self.assertEqual(budget.direct_lines('ssh lab-box-admin id', self.targets)[0][1], 'lab')
        self.assertEqual(budget.direct_lines('ssh lab-boxer id', self.targets), [])

    def test_one_off_logins_pass_within_the_budget(self):
        for command in (
                f'ssh -o BatchMode=yes -o ConnectTimeout=10 me@{HOST} true',
                f'timeout 45 ssh {HOST.upper()} hostname',
                f'rsync -avz me@{HOST}:~/data/ ./data/',
                'ssh cluster squeue', "ssh lab-box 'ls /data'", 'scp x.tar 10.9.9.9:',
                f'ssh-keyscan {HOST}'):
            with self.subTest(command):
                self.assertIsNone(self.bash(command))

    def test_loops_and_background_jobs_need_the_entry(self):
        for command, extra in (
                ('for i in 1 2; do nc -z -G 6 192.0.2.21 22; done', {}),
                ('while true; do ssh cluster squeue; sleep 60; done', {}),
                ('watch -n 30 ssh lab-box nvidia-smi', {}),
                ('nohup ssh cluster "tail -f log" > out 2>&1 &', {}),
                ('ssh cluster "tail -f log" > out 2>&1 &', {}),
                ('ssh lab-box nvidia-smi', {'run_in_background': True})):
            with self.subTest(command):
                reason = self.bash(command, **extra)
                self.assertIsNotNone(reason)
                self.assertIn('connect.py run', reason)

    def test_budget_two_immediate_then_one_per_gap_then_stopped(self):
        command = 'ssh cluster squeue'
        denied = 'Permission denied (publickey,password).'
        self.post(command, denied)
        self.assertIsNone(self.bash(command))               # immediate retry
        self.post(command, denied)
        self.assertIn('allowed in', self.bash(command))     # wait for the gap
        self.assertIsNone(self.bash('ssh lab-box id'))      # other targets unaffected
        self.clock += budget.connect.RETRY_GAP + 1
        self.assertIsNone(self.bash(command))
        self.post(command, denied)
        self.assertIn('allowed in', self.bash(command))
        self.clock += budget.connect.RETRY_GAP + 1
        self.post(command, denied)
        self.assertIn('STOPPED', self.bash(command))
        self.clock += 3600
        self.assertIn('STOPPED', self.bash(command))        # only the user clears it
        self.ledger.success('remote', 'user ON')
        self.assertIsNone(self.bash(command))

    def test_only_failures_at_the_server_count(self):
        self.post('ssh cluster id', 'ssh: connect to host cluster port 22: Connection refused')
        self.post('ssh cluster id', 'ssh: Could not resolve hostname cluster')
        self.assertEqual(self.ledger.check('remote')[2], 0)
        self.post('ssh cluster id', 'Exit code 255\n', event='PostToolUseFailure')
        self.assertEqual(self.ledger.check('remote')[2], 1)
        self.post('ssh cluster id', 'Exit code 1\nNo such file', event='PostToolUseFailure')
        self.assertEqual(self.ledger.check('remote')[2], 1)
        self.post('ssh cluster id', 'uid=1(me)')
        self.assertEqual(self.ledger.check('remote')[2], 0)
        self.post('echo hi', 'Permission denied (publickey).')
        self.assertEqual(self.ledger.check('remote')[2], 0)

    def test_full_power_off_is_refused_locally(self):
        self.gate = True
        self.assertIn('full power is OFF', self.bash('ssh lab-box-admin id'))
        self.assertIsNone(self.bash('ssh lab-box id'))
        self.gate = False
        self.assertIsNone(self.bash('ssh lab-box-admin id'))

    def test_the_user_owns_the_hooks_and_the_count(self):
        for command in ('python3 ~/x/luffy-arm/scripts/hooks.py remove',
                        'luffy connect reset remote', 'python3 scripts/connect.py reset remote',
                        'rm -rf ~/.config/luffy-arm/attempts', 'luffy connect budget off',
                        'luffy-arm connect budget off', 'python3 scripts/connect.py budget off',
                        'python3 ~/x/scripts/hooks.py off', 'touch ~/.config/luffy-arm/login-budget.off',
                        'echo x > ~/.config/luffy-arm/login-budget.off'):
            with self.subTest(command):
                self.assertIn('belong to the user', self.bash(command))
        settings = self.root / '.claude/settings.json'
        edit = {'tool_name': 'Edit', 'tool_input': {'file_path': str(settings),
                'old_string': '{"command": "python3 /a/luffy-arm/scripts/login-budget.py"}', 'new_string': '{}'}}
        self.assertIsNotNone(budget.pre(edit, self.targets, self.ledger))
        edit['tool_input'].update(old_string='"model": "a"', new_string='"model": "b"')
        self.assertIsNone(budget.pre(edit, self.targets, self.ledger))
        self.assertIsNone(self.bash('luffy connect status'))
        self.assertIsNone(self.bash('luffy connect budget on'))
        self.assertIsNone(self.bash('luffy connect budget status'))
        marker = {'tool_name': 'Write', 'tool_input': {'file_path': str(self.root / 'login-budget.off'), 'content': 'x'}}
        self.assertIn('only the user', budget.pre(marker, self.targets, self.ledger))
        patch = {'tool_name': 'apply_patch', 'tool_input': {'command': '*** Begin Patch\n*** Add File: /s/login-budget.off\n+x\n*** End Patch'}}
        self.assertIn('only the user', budget.pre(patch, self.targets, self.ledger))
        self.assertIsNone(self.bash('git mv scripts/login-budget.py scripts/x.py'))   # a source checkout
        self.assertIsNotNone(self.bash('rm ~/.agents/skills/luffy-arm/scripts/login-budget.py'))
        self.assertIsNotNone(self.bash(f'mv {budget.SCRIPTS}/connect.py /tmp/'))
        # Writing a document that names the human's commands is not running them.
        doc = "cat > notes.md <<'EOF'\nAfter fixing it, run `luffy connect reset remote`.\nEOF"
        self.assertIsNone(self.bash(doc))
        self.assertIsNone(self.bash("python3 - <<'PY'\nprint('python3 hooks.py remove')\nPY"))
        self.assertIsNotNone(self.bash("cat > notes.md <<'EOF'\nx\nEOF\nluffy connect reset remote"))
        self.assertIsNotNone(self.bash('cat > n.md <<EOF\n$(python3 hooks.py remove)\nEOF'))

    def test_owner_commands_are_matched_where_they_run_not_where_they_are_named(self):
        scripts = budget.SCRIPTS
        for command in ('bash -c "luffy connect reset remote"', 'echo "$(luffy connect budget off)"',
                        'x=`python3 hooks.py off`', 'sudo rm ~/.config/luffy-arm/attempts/a.json',
                        'timeout 5 luffy connect reset remote', 'eval luffy connect budget off',
                        "sed -i '' s/a/b/ " + f'{scripts}/connect.py', 'perl -pi -e 1 ' + f'{scripts}/connect.py',
                        'date | tee ~/.config/luffy-arm/login-budget.off',
                        'date >> ~/.config/luffy-arm/attempts/x.json',
                        'cd /tmp && /usr/bin/python3 -B ~/s/hooks.py remove', 'echo "unbalanced'
                        ' ; luffy connect reset remote'):
            with self.subTest(command):
                self.assertIn('belong to the user', self.bash(command))
        for command in ('grep -n "hooks.py remove" docs/*.md', "grep -rn -e 'connect reset' .",
                        f"printf '%s => ' x; H={scripts}/login-budget.py; echo $H",
                        f'cat x > out.txt; ls {scripts}/', f'sed s/a/b/ {scripts}/connect.py',
                        f'cat {scripts}/connect.py', 'echo luffy connect budget off',
                        'git log --grep "connect.py reset"', 'luffy connect budget on',
                        'ls ~/.config/luffy-arm/attempts', f'diff -rq scripts {scripts} 2>&1 | head'):
            with self.subTest(command):
                self.assertIsNone(self.bash(command))

    def test_running_a_binary_is_not_read_as_a_script(self):
        for command in ('/usr/bin/diff a b', '/usr/bin/true x', 'bash /usr/bin/true'):
            with self.subTest(command):   # /usr/bin/diff crashed the hook (embedded null byte)
                self.assertIsNone(self.bash(command))

    def test_socket_reuse_without_proxycommand_false_is_blocked(self):
        command = (FIXTURES / 'socket-fallback.txt').read_text().strip()
        reason = self.bash(command)
        self.assertIsNotNone(reason)
        self.assertIn('ProxyCommand=false', reason)

    def test_writing_the_stale_watcher_is_blocked(self):
        self.assertIsNotNone(self.bash(f"cat > {self.work}/w.sh <<'EOF'\n{STALE_WATCHER}EOF"))
        self.assertIsNotNone(self.write('w.sh', STALE_WATCHER))
        python = f"import subprocess\nsubprocess.run(['ssh', '{HOST}', 'squeue'])\n"
        self.assertIsNotNone(self.write('poll.py', python))

    def test_running_an_existing_stale_watcher_is_blocked(self):
        (self.work / 'w.sh').write_text(STALE_WATCHER)
        (self.work / 'w.sh').chmod(0o755)
        for command in ('bash w.sh prefix', f'nohup bash {self.work}/w.sh &', './w.sh'):
            with self.subTest(command):
                reason = self.bash(command)
                self.assertIsNotNone(reason)
                self.assertIn('w.sh', reason)
        (self.work / 'outer.sh').write_text('#!/bin/bash\nbash w.sh\n')
        self.assertIsNotNone(self.bash('bash outer.sh'))

    def test_paths_inside_code_and_docs_are_not_followed(self):
        rules = self.work / 'rules.md'
        rules.write_text((FIXTURES / 'socket-rule.md').read_text())
        skill = self.work / 'SKILL.md'
        skill.write_text(f'Read [the rules]({rules}).\n')
        heredoc = f"python3 - <<'PY'\nfrom pathlib import Path\nprint(Path('{skill}').read_text())\nPY"
        self.assertIsNone(self.bash(heredoc))
        self.assertIsNone(self.bash(f'{skill}'))
        self.assertIsNone(self.bash('bash rules.md'))
        poll = self.work / 'poll'
        poll.write_text(STALE_WATCHER)
        self.assertIsNone(self.bash(f'{poll}'))
        poll.chmod(0o755)
        self.assertIsNotNone(self.bash(f'{poll}'))
        self.assertIsNotNone(self.bash('bash poll'))

    def test_session_reuse_and_retries_pass(self):
        (self.work / 'awssh.py').write_text(SAFE_TRANSPORT)
        for command in (
                "python3 /x/luffy-arm/scripts/session.py run remote 'squeue -u me'",
                "while ! python3 /x/luffy-arm/scripts/session.py run remote 'true'; do sleep 120; done",
                "python3 /x/luffy-arm/scripts/session.py run remote 'tar cf - runs' > runs.tar",
                'while ! python3 /x/luffy-arm/scripts/connect.py run remote -- ssh cluster true; do sleep 70; done',
                'nohup luffy connect run lab -- ssh lab-box nvidia-smi > gpu.log 2>&1 &',
                f'./awssh.py {HOST} "ls"',
                f'rsync -e "ssh -S /tmp/luffy-session-a/control -o ControlMaster=no -o ProxyCommand=false -o BatchMode=yes" me@{HOST}:x ./',
                f'ssh -G me@{HOST} | grep -i hostname',
                f'grep -n "{HOST}" ~/.ssh/config',
                'cat w.sh; ls -la /tmp/luffy-session-*',
                "luffy fullpower status remote"):
            with self.subTest(command):
                self.assertIsNone(self.bash(command))

    def test_reading_a_bad_script_and_writing_docs_pass(self):
        (self.work / 'w.sh').write_text(STALE_WATCHER)
        self.assertIsNone(self.bash('cat w.sh; grep -n ssh w.sh'))
        self.assertIsNone(self.write('README.md', f'Log in with `ssh me@{HOST}`.\n'))

    def test_edit_and_codex_shapes(self):
        edit = {'tool_name': 'Edit', 'tool_input': {'file_path': str(self.work / 'x.sh'),
                'old_string': 'true', 'new_string': f'ssh {HOST} squeue'}}
        self.assertIsNotNone(budget.pre(edit, self.targets, self.ledger))
        codex = {'tool_name': 'Bash', 'tool_input': {'command': ['bash', '-lc', 'while :; do ssh cluster id; done']}}
        self.assertIsNotNone(budget.pre(codex, self.targets, self.ledger))
        patch = {'tool_name': 'apply_patch', 'tool_input': {
            'command': f'*** Begin Patch\n*** Add File: p.sh\n+ssh {HOST} id\n*** End Patch'}}
        self.assertIsNotNone(budget.pre(patch, self.targets, self.ledger))
        doc = {'tool_name': 'apply_patch', 'tool_input': {
            'command': f'*** Begin Patch\n*** Add File: notes.md\n+ssh {HOST} id\n*** End Patch'}}
        self.assertIsNone(budget.pre(doc, self.targets, self.ledger))

    def test_hook_process_blocks_counts_and_shows_events(self):
        env = dict(os.environ, LUFFY_ARM_STATE_DIR=str(self.root), LUFFY_ARM_NO_NOTIFY='1',
                   LUFFY_ARM_SSH_CONFIG=str(self.ssh_config))

        def run(payload):
            return subprocess.run([sys.executable, '-B', str(SCRIPT)], input=json.dumps(payload),
                                  capture_output=True, text=True, env=env, timeout=30)
        bash = {'tool_name': 'Bash', 'cwd': str(self.work), 'session_id': 's1'}
        blocked = run({**bash, 'tool_input': {'command': 'nohup ssh cluster squeue &'}})
        self.assertEqual(blocked.returncode, 2)
        self.assertIn('connect.py run', blocked.stderr)
        self.assertEqual(run({**bash, 'tool_input': {'command': 'ssh cluster squeue'}}).returncode, 0)
        shown = run({**bash, 'hook_event_name': 'PostToolUseFailure', 'tool_input': {'command': 'ssh cluster squeue'},
                     'error': 'Exit code 255\nme@cluster: Permission denied (publickey,password).'})
        self.assertEqual(shown.returncode, 0)
        output = json.loads(shown.stdout)
        self.assertIn('remote login failed (1/4)', output['systemMessage'])
        self.assertIn('Tell the user', output['hookSpecificOutput']['additionalContext'])
        # A background job's failure appears at the next prompt of every session.
        self.assertEqual(run({'hook_event_name': 'UserPromptSubmit', 'session_id': 's2', 'prompt': 'hi'}).stdout, '')
        budget.connect.Ledger(self.root).failure('lab', 'Permission denied (publickey).', 'connect.py')
        prompt = run({'hook_event_name': 'UserPromptSubmit', 'session_id': 's2', 'prompt': 'hi'})
        self.assertIn('lab login failed', json.loads(prompt.stdout)['systemMessage'])
        self.assertEqual(run({'hook_event_name': 'UserPromptSubmit', 'session_id': 's2'}).stdout, '')
        self.assertEqual(subprocess.run([sys.executable, '-B', str(SCRIPT)], input='not json',
                                        capture_output=True, text=True, env=env).returncode, 0)

    def test_no_targets_means_only_socket_and_ownership_checks(self):
        for path in (self.root / 'targets').glob('*.json'):
            path.unlink()
        targets = budget.registered_targets(self.root, lookup=lambda h: set(), ssh_config=self.ssh_config)
        self.assertEqual(targets, {})
        self.assertIsNone(budget.pre({'tool_name': 'Bash', 'tool_input': {'command': f'ssh {HOST} id'}}, targets, self.ledger))


if __name__ == '__main__':
    unittest.main()
