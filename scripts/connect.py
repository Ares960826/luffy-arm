#!/usr/bin/env python3
"""Login-attempt budget for agent connections to registered targets.

Servers ban or lock out sources that keep failing to log in (fail2ban, sshd
penalties, account lockout). Agents never brute-force, so they keep a small
budget far below those thresholds. Only attempts that reach the server and fail
there count (authentication refused, host key rejected, connection closed during
the handshake). Network failures, refused connections and local refusals (session
OFF, full power OFF) cost the server nothing and do not count. A success clears
the count, as does the user reopening the target.

Budget per target, counted from the last success:
  attempts 1 and 2   right away (a mistyped credential gets one immediate retry)
  attempts 3 and 4   each at least RETRY_GAP seconds after the previous failure
  after 4 failures   STOPPED: every attempt is refused locally until the user acts

Every counted failure and every stop is written to an event log that the
luffy-arm hooks show in the agent conversation, and raises a desktop notification,
so a background loop can never fail out of sight.

usage:
  connect.py run TARGET -- COMMAND [ARGS...]   run one connection command under the budget
  connect.py status [TARGET]                   show each target's count and the hooks
  connect.py reset TARGET                      human only: clear a STOPPED target
  connect.py budget on|off|status              human only: switch the login budget (on by
                                               default; off is not recommended and stays
                                               off across updates)
Exit codes of run: the command's own code; 75 = refused locally, retry later
(nothing was sent); 77 = STOPPED, stop retrying and tell the user.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time

IMMEDIATE = 2       # failures allowed back to back
LIMIT = 4           # failures before STOPPED
RETRY_GAP = 65      # seconds between later attempts (keeps any 60 s window at <= 2)
EXIT_WAIT = 75
EXIT_STOPPED = 77

NETWORK = re.compile(
    r'Could not resolve hostname|Name or service not known|nodename nor servname|'
    r'Temporary failure in name resolution|Connection refused|Connection timed out|'
    r'Operation timed out|No route to host|Network is unreachable|Host is down|'
    r'connect to host \S+ port \d+: ', re.I)
REACHED = re.compile(
    r'Permission denied \(|Too many authentication failures|Authentication failed|'
    r'Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED|'
    r'kex_exchange_identification|Connection closed by \S+ port \d+|'
    r'Connection reset by \S+ port \d+|Received disconnect from|banner exchange|'
    r'Unable to negotiate with', re.I)


def state_root():
    return Path(os.environ.get('LUFFY_ARM_STATE_DIR', str(Path.home() / '.config/luffy-arm')))


def classify(text):
    """'network' (never reached the login), 'reached' (reached it and failed), or None."""
    if NETWORK.search(text or ''):
        return 'network'
    if REACHED.search(text or ''):
        return 'reached'
    return None


class Ledger:
    def __init__(self, root=None, now=time.time):
        self.root = Path(root or state_root()) / 'attempts'
        self.now = now

    @contextlib.contextmanager
    def locked(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.root / '.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def path(self, target):
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,47}', target):
            raise ValueError(f'invalid target id: {target}')
        return self.root / f'{target}.json'

    def read(self, target):
        try:
            data = json.loads(self.path(target).read_text())
            failures = [float(t) for t in data.get('failures', [])]
            return {'failures': failures, 'last_error': str(data.get('last_error', ''))}
        except (OSError, ValueError, TypeError, AttributeError):
            return {'failures': [], 'last_error': ''}

    def write(self, target, data):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f'.{target}.')
        with os.fdopen(fd, 'w') as handle:
            json.dump(data, handle)
        os.replace(tmp, self.path(target))

    def check(self, target):
        """(allowed, wait_seconds, failures) without changing anything."""
        failures = self.read(target)['failures']
        if len(failures) >= LIMIT:
            return False, None, len(failures)
        if len(failures) >= IMMEDIATE:
            wait = failures[-1] + RETRY_GAP - self.now()
            if wait > 0:
                return False, int(wait) + 1, len(failures)
        return True, 0, len(failures)

    def failure(self, target, detail, source):
        with self.locked():
            data = self.read(target)
            data['failures'] = (data['failures'] + [self.now()])[-LIMIT:]
            data['last_error'] = detail[-300:]
            self.write(target, data)
            count = len(data['failures'])
        stopped = count >= LIMIT
        if stopped:
            message = (f'luffy-arm: {target} STOPPED after {count} failed logins. Nothing more is '
                       f'sent to the server until the user checks the cause and runs '
                       f'`luffy connect reset {target}` or reopens the target. Last error: {detail[-160:]}')
        elif count < IMMEDIATE:
            message = (f'luffy-arm: {target} login failed ({count}/{LIMIT}); one immediate retry '
                       f'is allowed. Error: {detail[-160:]}')
        else:
            message = (f'luffy-arm: {target} login failed ({count}/{LIMIT}); next attempt allowed in '
                       f'{RETRY_GAP} s, then the target stops. Error: {detail[-160:]}')
        self.event(target, 'stopped' if stopped else 'failure', message, source)
        notify(message)
        return message

    def success(self, target, source):
        with self.locked():
            data = self.read(target)
            if not data['failures']:
                return None
            self.write(target, {'failures': [], 'last_error': ''})
        message = f'luffy-arm: {target} logged in; failed-login count cleared.'
        self.event(target, 'cleared', message, source)
        return message

    def reset(self, target):
        with self.locked():
            self.path(target).unlink(missing_ok=True)

    def event(self, target, kind, message, source):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        line = json.dumps({'ts': self.now(), 'target': target, 'kind': kind,
                           'source': source, 'message': message}) + '\n'
        with open(self.root / 'events.jsonl', 'a') as handle:
            handle.write(line)

    def unseen(self, session):
        """Events appended since this agent session last looked; first look starts at the end."""
        log = self.root / 'events.jsonl'
        mark = self.root / 'seen' / (re.sub(r'[^A-Za-z0-9_-]', '_', session or 'default')[:80])
        size = log.stat().st_size if log.exists() else 0
        try:
            offset = int(mark.read_text())
        except (OSError, ValueError):
            offset = None
        mark.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        mark.write_text(str(size))
        if offset is None or offset >= size:
            return []
        with open(log) as handle:
            handle.seek(offset)
            events = []
            for line in handle:
                with contextlib.suppress(ValueError):
                    events.append(json.loads(line))
        return events

    def describe(self, target):
        allowed, wait, count = self.check(target)
        if not allowed and wait is None:
            return f'{target}: STOPPED after {count} failed logins ({self.read(target)["last_error"][-120:]})'
        if not allowed:
            return f'{target}: {count}/{LIMIT} failed; next attempt in {wait} s'
        return f'{target}: {count}/{LIMIT} failed logins; attempts allowed'


def notify(message):
    if os.environ.get('LUFFY_ARM_NO_NOTIFY'):
        return
    text = message[:220]
    try:
        if sys.platform == 'darwin':
            script = f'display notification {json.dumps(text)} with title "luffy-arm"'
            subprocess.Popen(['osascript', '-e', script], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        elif os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'):
            subprocess.Popen(['notify-send', 'luffy-arm', text], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def params_value(params, name):
    try:
        text = Path(params).read_text()
    except OSError:
        return None
    match = re.search(rf'^\s*(?:export\s+)?{name}=(["\']?)([^"\'\s#]+)\1', text, re.M)
    return match.group(2) if match else None


def gate_closed(alias):
    """True when the alias's identity is a public key missing from its dedicated agent.

    Checked locally: such an attempt would reach the server and fail authentication."""
    try:
        config = subprocess.run(['ssh', '-G', alias], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    options = {}
    for line in config.splitlines():
        key, _, value = line.partition(' ')
        options.setdefault(key.lower(), []).append(value)
    agent = (options.get('identityagent') or ['none'])[0]
    keys = []
    for name in options.get('identityfile', []):
        path = Path(os.path.expanduser(name))
        if path.suffix == '.pub' and path.is_file():
            parts = path.read_text().split()
            if len(parts) >= 2:
                keys.append(parts[1])
    if not keys or agent in ('none', 'SSH_AUTH_SOCK'):
        return False
    env = dict(os.environ, SSH_AUTH_SOCK=os.path.expanduser(agent))
    try:
        listed = subprocess.run(['ssh-add', '-L'], capture_output=True, text=True, env=env, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return not any(key in listed for key in keys)


def admin_aliases(target, root=None):
    try:
        profile = json.loads((Path(root or state_root()) / 'targets' / f'{target}.json').read_text())
    except (OSError, ValueError):
        return set()
    alias = params_value(profile.get('params', ''), 'ADMIN_ALIAS') if profile.get('auth') == 'key' else None
    return {alias} if alias else set()


def run(target, command, root=None, ledger=None):
    ledger = ledger or Ledger(root)
    words = set(re.findall(r'[\w.@:-]+', ' '.join(command)))
    for alias in admin_aliases(target, root):
        if alias in words and gate_closed(alias):
            print(f'luffy-arm: {target}: full power is OFF ({alias} has no key loaded); nothing was '
                  f'sent. Waiting locally is fine; the user turns it on with '
                  f'`luffy fullpower on {target}`.', file=sys.stderr)
            return EXIT_WAIT
    allowed, wait, count = ledger.check(target)
    if not allowed and wait is None:
        print(f'luffy-arm: {target} is STOPPED after {count} failed logins; nothing was sent. '
              f'Stop retrying and tell the user (they run `luffy connect reset {target}`).', file=sys.stderr)
        return EXIT_STOPPED
    if not allowed:
        print(f'luffy-arm: {target}: {count}/{LIMIT} failed logins; next attempt allowed in {wait} s. '
              f'Nothing was sent.', file=sys.stderr)
        return EXIT_WAIT
    process = subprocess.Popen(command, stderr=subprocess.PIPE)
    captured = []
    for raw in process.stderr:
        sys.stderr.buffer.write(raw)
        sys.stderr.buffer.flush()
        captured.append(raw.decode(errors='replace'))
        captured = captured[-200:]
    code = process.wait()
    text = ''.join(captured)
    kind = classify(text)
    if kind == 'reached' or (code == 255 and kind is None and command and
                             os.path.basename(command[0]) in ('ssh', 'scp', 'sftp')):
        detail = next((l for l in reversed(text.splitlines()) if l.strip()), f'exit {code}')
        print(ledger.failure(target, detail.strip(), 'connect.py'), file=sys.stderr)
    elif kind is None and code != 255:
        ledger.success(target, 'connect.py')
    return code


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ledger = Ledger()
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(__doc__)
        return 0
    action = argv.pop(0)
    try:
        if action == 'run':
            if len(argv) < 3 or argv[1] != '--':
                print('usage: connect.py run TARGET -- COMMAND [ARGS...]', file=sys.stderr)
                return 2
            command = argv[2:]
            if len(command) == 1 and ' ' in command[0]:
                command = shlex.split(command[0])
            return run(argv[0], command, ledger=ledger)
        if action == 'status':
            names = argv or sorted(p.stem for p in (state_root() / 'targets').glob('*.json'))
            for name in names:
                print(ledger.describe(name))
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import hooks
            print('Hooks that enforce it:')
            return hooks.main(['status'])
        if action == 'budget' and len(argv) == 1 and argv[0] in ('on', 'off', 'status'):
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import hooks
            return hooks.main(argv)
        if action == 'reset' and len(argv) == 1:
            ledger.reset(argv[0])
            ledger.event(argv[0], 'cleared', f'luffy-arm: {argv[0]} failed-login count cleared by the user.', 'reset')
            print(f'{argv[0]}: failed-login count cleared')
            return 0
    except ValueError as error:
        print(f'connect.py: {error}', file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
