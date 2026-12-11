#!/usr/bin/env python3
"""login-guard.py: agents never start a login to a password target. Local only."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parents[1] / 'scripts/login-guard.py'
spec = importlib.util.spec_from_file_location('login_guard', SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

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
        tmp = tempfile.TemporaryDirectory(prefix='luffy-guard-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'targets').mkdir()
        (self.root / 'targets/remote.json').write_text(json.dumps(
            {'host': HOST, 'user': 'me', 'port': 22, 'auth': 'password'}))
        (self.root / 'targets/lab.json').write_text(json.dumps(
            {'host': '10.9.9.9', 'user': 'me', 'port': 22, 'auth': 'key'}))
        self.targets = guard.guarded_targets(self.root, lookup=lambda host: set(ADDRESSES))
        self.work = self.root / 'work'
        self.work.mkdir()

    def bash(self, command):
        return guard.check({'tool_name': 'Bash', 'cwd': str(self.work),
                            'tool_input': {'command': command}}, self.targets)

    def write(self, name, content):
        return guard.check({'tool_name': 'Write', 'tool_input': {
            'file_path': str(self.work / name), 'content': content}}, self.targets)

    def test_only_password_targets_are_guarded(self):
        self.assertEqual(set(self.targets), {'remote'})
        self.assertEqual(self.targets['remote'], {HOST} | ADDRESSES)
        self.assertIsNone(self.bash("ssh -o BatchMode=yes 10.9.9.9 'ls'"))

    def test_direct_logins_and_probes_are_blocked(self):
        for command in (
                f'ssh -o BatchMode=yes -o ConnectTimeout=10 me@{HOST} true',
                f'ssh -v -F /dev/null -l me -o BatchMode=yes {HOST} true 2>&1 | grep Connecting',
                f'timeout 45 ssh {HOST.upper()} hostname',
                f'rsync -avz me@{HOST}:~/data/ ./data/',
                f'scp ./x.tar me@{HOST}:',
                'for ip in 21 22; do nc -z -G 6 192.0.2.$ip 22; done; nc -z -G 6 192.0.2.21 22',
                f'ssh-keyscan {HOST}',
                f"ssh lab-admin 'rsync -a /data/x me@{HOST}:x/'",
                'ssh -S /tmp/luffy-session-abcd/control -o ControlMaster=no "$H" squeue'):
            with self.subTest(command):
                self.assertIsNotNone(self.bash(command))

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
        rules.write_text('No `ssh -S` with a socket path copied from `/tmp/luffy-session-*`.\n')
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
        self.assertIsNotNone(guard.check(edit, self.targets))
        codex = {'tool_name': 'Bash', 'tool_input': {'command': ['bash', '-lc', f'ssh {HOST} id']}}
        self.assertIsNotNone(guard.check(codex, self.targets))
        patch = {'tool_name': 'apply_patch', 'tool_input': {
            'command': f'*** Begin Patch\n*** Add File: p.sh\n+ssh {HOST} id\n*** End Patch'}}
        self.assertIsNotNone(guard.check(patch, self.targets))

    def test_hook_process_exit_codes(self):
        env = dict(os.environ, LUFFY_ARM_STATE_DIR=str(self.root))

        def run(command):
            payload = json.dumps({'tool_name': 'Bash', 'cwd': str(self.work),
                                  'tool_input': {'command': command}})
            return subprocess.run([sys.executable, '-B', str(SCRIPT)], input=payload,
                                  capture_output=True, text=True, env=env, timeout=30)
        blocked = run(f'ssh -o BatchMode=yes me@{HOST} true')
        self.assertEqual(blocked.returncode, 2)
        self.assertIn('session.py run', blocked.stderr)
        self.assertEqual(run("python3 session.py run remote 'id'").returncode, 0)
        self.assertEqual(subprocess.run([sys.executable, '-B', str(SCRIPT)], input='not json',
                                        capture_output=True, text=True, env=env).returncode, 0)

    def test_no_password_targets_means_no_blocking(self):
        (self.root / 'targets/remote.json').unlink()
        self.assertEqual(guard.guarded_targets(self.root, lookup=lambda h: set()), {})


if __name__ == '__main__':
    unittest.main()
