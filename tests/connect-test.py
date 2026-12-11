#!/usr/bin/env python3
"""connect.py: the per-target login budget and its entry point. Local only."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parents[1] / 'scripts/connect.py'
spec = importlib.util.spec_from_file_location('connect', SCRIPT)
connect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(connect)
os.environ['LUFFY_ARM_NO_NOTIFY'] = '1'


def fake(stderr, code, marker=None):
    """A command that prints stderr, optionally touches a marker file, and exits with code."""
    touch = f'touch {marker}; ' if marker else ''
    return ['sh', '-c', f'{touch}printf "%s\\n" "{stderr}" >&2; exit {code}']


class Connect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='luffy-connect-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clock = 5000.0
        self.ledger = connect.Ledger(self.root, now=lambda: self.clock)
        self.marker = self.root / 'ran'

    def run_once(self, stderr, code):
        self.marker.unlink(missing_ok=True)
        result = connect.run('box', fake(stderr, code, self.marker), root=self.root, ledger=self.ledger)
        return result, self.marker.exists()

    def test_classify(self):
        self.assertEqual(connect.classify('ssh: connect to host h port 22: Connection refused'), 'network')
        self.assertEqual(connect.classify('ssh: Could not resolve hostname h: nodename nor servname'), 'network')
        self.assertEqual(connect.classify('me@h: Permission denied (publickey,password).'), 'reached')
        self.assertEqual(connect.classify('Received disconnect from 1.2.3.4 port 22:2: Too many authentication failures'), 'reached')
        self.assertEqual(connect.classify('Host key verification failed.'), 'reached')
        self.assertIsNone(connect.classify('rsync: some files vanished'))

    def test_budget_sequence(self):
        denied = 'me@h: Permission denied (publickey).'
        self.assertEqual(self.run_once(denied, 255), (255, True))
        self.assertEqual(self.run_once(denied, 255), (255, True))       # immediate retry allowed
        self.assertEqual(self.run_once(denied, 255), (connect.EXIT_WAIT, False))
        self.clock += connect.RETRY_GAP
        self.assertEqual(self.run_once(denied, 255), (255, True))
        self.assertEqual(self.run_once(denied, 255), (connect.EXIT_WAIT, False))
        self.clock += connect.RETRY_GAP
        self.assertEqual(self.run_once(denied, 255), (255, True))
        self.clock += 86400
        self.assertEqual(self.run_once(denied, 255), (connect.EXIT_STOPPED, False))
        kinds = [json.loads(l)['kind'] for l in (self.root / 'attempts/events.jsonl').read_text().splitlines()]
        self.assertEqual(kinds, ['failure'] * 3 + ['stopped'])

    def test_network_failures_and_remote_errors_do_not_count_and_success_clears(self):
        self.assertEqual(self.run_once('ssh: connect to host h port 22: Operation timed out', 255)[0], 255)
        self.assertEqual(self.run_once('ls: x: No such file or directory', 2)[0], 2)
        self.assertEqual(self.ledger.check('box')[2], 0)
        self.run_once('Permission denied (publickey).', 255)
        self.assertEqual(self.ledger.check('box')[2], 1)
        self.assertEqual(self.run_once('', 0)[0], 0)
        self.assertEqual(self.ledger.check('box')[2], 0)

    def test_unclassified_ssh_255_counts(self):
        connect.run('box', ['sh', '-c', 'exit 255'], root=self.root, ledger=self.ledger)
        self.assertEqual(self.ledger.check('box')[2], 0)   # not an ssh client: unknown, not counted
        ssh = self.root / 'ssh'
        ssh.write_text('#!/bin/sh\necho "mux_client_request_session: read from master failed" >&2\nexit 255\n')
        ssh.chmod(0o755)
        connect.run('box', [str(ssh), 'h', 'id'], root=self.root, ledger=self.ledger)
        self.assertEqual(self.ledger.check('box')[2], 1)

    def test_full_power_off_is_refused_before_connecting(self):
        params = self.root / 'params.sh'
        params.write_text('export ADMIN_ALIAS=box-admin\n')
        (self.root / 'targets').mkdir()
        (self.root / 'targets/box.json').write_text(json.dumps({'auth': 'key', 'params': str(params)}))
        original = connect.gate_closed
        self.addCleanup(setattr, connect, 'gate_closed', original)
        connect.gate_closed = lambda alias: True
        result = connect.run('box', fake('x', 0, self.marker)[:2] + [f'touch {self.marker} # box-admin'],
                             root=self.root, ledger=self.ledger)
        self.assertEqual(result, connect.EXIT_WAIT)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.ledger.check('box')[2], 0)

    def test_unseen_events_per_session(self):
        self.assertEqual(self.ledger.unseen('a'), [])
        self.ledger.failure('box', 'Permission denied (publickey).', 'test')
        self.assertEqual([e['kind'] for e in self.ledger.unseen('a')], ['failure'])
        self.assertEqual(self.ledger.unseen('a'), [])
        self.assertEqual(self.ledger.unseen('b'), [])    # a new session starts at the end

    def test_cli_reset_and_status(self):
        for _ in range(connect.LIMIT):
            self.ledger.failure('box', 'Permission denied', 'test')
            self.clock += connect.RETRY_GAP
        self.assertIn('STOPPED', self.ledger.describe('box'))
        self.ledger.reset('box')
        self.assertIn('0/4', self.ledger.describe('box'))
        with self.assertRaises(ValueError):
            self.ledger.path('../x')


if __name__ == '__main__':
    unittest.main()
