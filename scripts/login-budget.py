#!/usr/bin/env python3
"""luffy-arm agent hook: a small login budget, visible to the user.

Servers defend against brute force by banning sources that keep failing to log
in. Agents never brute-force, so they keep well inside a budget (connect.py):
two immediate attempts, then one per RETRY_GAP, STOPPED after four failures.
This hook applies it to every registered target, key or password:

  PreToolUse    one-off commands that log in directly are checked against the
                budget. Scripts, loops and background jobs must go through
                `connect.py run` (budgeted per attempt) or `session.py run`
                (reuses a live session, never logs in). Reusing a luffy socket
                without ProxyCommand=false is blocked (it falls back to a login).
                Removing the hooks or clearing the count is left to the user.
  PostToolUse   a direct command's output is classified: a login that reached the
  (+Failure)    server and failed is counted, a success clears the count.
  UserPromptSubmit and PostToolUse also show every new failure/stop event,
                including those of background jobs, to the user and the agent.

Works for Claude Code (~/.claude/settings.json) and Codex (~/.codex/hooks.json).
Commands the user runs in their own terminal (or with `!`) do not pass through it.
"""
import glob
import json
import os
from pathlib import Path
import re
import shlex
import socket
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connect  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
CLIENTS = r'ssh|scp|sftp|rsync|nc|ncat|netcat|telnet|mosh|sshfs|autossh|ssh-keyscan|sshpass'
CLIENT_RE = re.compile(r'(?<![\w./@-])(?:' + CLIENTS + r')(?![\w.-])')
OTHER_CLIENTS = re.compile(r'(?<![\w./@-])(?:scp|sftp|rsync|nc|ncat|netcat|telnet|mosh|sshfs|autossh|ssh-keyscan|sshpass)(?![\w.-])')
SAFE_REUSE = re.compile(r'ProxyCommand[= ]+["\']?false\b', re.I)
CONFIG_ONLY = re.compile(r'(?<![\w./-])ssh\s+(?:-\S+\s+)*-G\b')
WRAPPED = re.compile(r'(?:connect|session)\.py["\']?\s+run\b|\bluffy(?:-arm)?\s+(?:connect|session)\s+run\b')
LUFFY_SOCKET = re.compile(r'luffy-session')
BACKGROUND = re.compile(r'(?<![&>|])&(?![&>])\s*(?:$|[;)])|\b(?:nohup|setsid|disown)\b|'
                        r'\bscreen\s+-\w*d|\btmux\s+(?:new|send)', re.M)
LOOP = re.compile(r'\b(?:while|until|for)\b[^\n]*?(?:;|\n)\s*do\b|\bwatch\s+-|\bwatch\s+\S', re.S)
# Owner commands: only the user turns the budget off, removes its hooks or clears the count.
# Checked on parsed commands (command position and write targets), so quoted text, search
# patterns and other commands' arguments never match. Unparsable text falls back to this regex.
PROTECT_TEXT = re.compile(
    r'hooks\.py["\']?\s+(?:remove|off)\b|connect\.py["\']?\s+(?:reset|budget\s+off)\b|'
    r'\bluffy(?:-arm)?\s+connect\s+(?:reset|budget\s+off)\b|'
    r'(?:\btouch|\btee|\bcp|\bmv|\bln|>)\s[^\n]*login-budget\.off\b|'
    r'(?:\brm|\bmv|\btruncate|>)\s[^\n]*luffy-arm/attempts|'
    r'(?:\brm|\bmv|sed\s+-i|perl\s+-i|>)\s[^\n]*(?:' + re.escape(str(SCRIPTS)) + r'|skills/luffy-arm/scripts/)')
PROTECTED = {   # path kind -> commands that may not write it (a `>` redirect never may)
    'marker': {'touch', 'tee', 'cp', 'mv', 'ln'},
    'attempts': {'rm', 'mv', 'truncate'},
    'scripts': {'rm', 'mv', 'sed -i', 'perl -i'},
}
SUBSTITUTION = re.compile(r'\$\(([^()]*)\)|`([^`]*)`')
HEREDOC = re.compile(r'<<-?\s*(\w+)[^\n]*\n.*?^\s*\1[ \t]*$', re.S | re.M)
SEPARATORS = {';', '&&', '||', '|', '|&', '&', '(', ')', '\n', ';;'}
WRITE_REDIRECTS = {'>', '>>', '>|', '&>', '&>>'}
OTHER_REDIRECTS = {'<', '<<', '<<-', '<<<', '>&', '<&', '<>'}
HOOK_NAME = re.compile(r'login-(?:budget|guard)\.py')
QUOTED_HEREDOC = re.compile(r'<<-?\s*([\'"])(\w+)\1[^\n]*\n.*?^\s*\2[ \t]*$', re.S | re.M)
HOOK_CONFIGS = re.compile(r'(?:^|/)\.(?:claude|codex)/(?:settings(?:\.local)?|hooks)\.json$')
CODE_SUFFIXES = {'.sh', '.bash', '.zsh', '.ksh', '.py', '.command', '.pl', '.rb',
                 '.js', '.mjs', '.cjs', '.ts', '.exp', '.fish'}
SHELLS = {'bash', 'sh', 'zsh', 'dash', 'ksh', 'fish', 'source', '.'}
WRAPPERS = {'env', 'nohup', 'time', 'caffeinate', 'nice', 'exec', 'command', 'stdbuf',
            'timeout', 'gtimeout', 'unbuffer', 'setsid'}
NOT_SCRIPTS = {'.md', '.markdown', '.txt', '.rst', '.json', '.yaml', '.yml', '.toml', '.csv',
               '.tsv', '.log', '.html', '.xml', '.ini', '.cfg', '.conf'}
PYTHONS = re.compile(r'^(python[0-9.]*|pypy[0-9.]*)$')
MAX_SCRIPT = 1_000_000


def state_root():
    return Path(os.environ.get('LUFFY_ARM_STATE_DIR', '~/.config/luffy-arm')).expanduser()


def resolve(host, timeout=1.5):
    found = []

    def work():
        try:
            for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
                found.append(info[4][0])
        except OSError:
            pass
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    return set(found)


def ssh_hosts(path=None, depth=0):
    """[(aliases, hostname)] from an OpenSSH client config, following Include."""
    path = Path(os.path.expanduser(path or os.environ.get('LUFFY_ARM_SSH_CONFIG', '~/.ssh/config')))
    blocks = []
    try:
        lines = path.read_text(errors='ignore').splitlines()
    except OSError:
        return blocks
    current = None
    for line in lines:
        parts = line.strip().replace('=', ' ', 1).split(None, 1)
        if len(parts) < 2 or parts[0].startswith('#'):
            continue
        key, value = parts[0].lower(), parts[1].strip()
        if key == 'host':
            current = [value.split(), None]
            blocks.append(current)
        elif key == 'match':
            current = None
        elif key == 'hostname' and current is not None and current[1] is None:
            current[1] = value.strip('"')
        elif key == 'include' and depth < 3:
            for pattern in value.split():
                pattern = os.path.expanduser(pattern)
                if not os.path.isabs(pattern):
                    pattern = os.path.join(os.path.expanduser('~/.ssh'), pattern)
                for included in sorted(glob.glob(pattern)):
                    blocks.extend(ssh_hosts(included, depth + 1))
    return [(aliases, hostname or aliases[0]) for aliases, hostname in blocks]


def registered_targets(root=None, lookup=resolve, ssh_config=None):
    """{target: {'auth', 'names', 'admin'}} for every registered target."""
    result = {}
    blocks = ssh_hosts(ssh_config)
    for path in sorted((root or state_root()).glob('targets/*.json')):
        try:
            profile = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(profile, dict) or not isinstance(profile.get('host'), str) or not profile['host']:
            continue
        host = profile['host'].lower()
        names = {host}
        if not re.fullmatch(r'[0-9.:]+', host):
            names |= {a.lower() for a in lookup(host)}
        admin = set()
        if profile.get('auth') == 'key' and isinstance(profile.get('params'), str):
            for field in ('HOST_ALIAS', 'ADMIN_ALIAS'):
                value = connect.params_value(profile['params'], field)
                if value:
                    names.add(value.lower())
                    if field == 'ADMIN_ALIAS':
                        admin.add(value)
        for aliases, hostname in blocks:
            if hostname.lower() in names:
                names |= {a.lower() for a in aliases if not re.search(r'[*?!]', a)}
        result[path.stem] = {'auth': profile.get('auth'), 'names': names, 'admin': admin}
    return result


def host_pattern(names):
    alternatives = '|'.join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(r'(?<![\w.-])(?:' + alternatives + r')(?![\w-]|\.\w)', re.I)


def direct_lines(text, targets):
    """[(line number, target or None, line)] for lines that open a login themselves.

    target None marks a luffy socket reused without ProxyCommand=false."""
    patterns = {target: host_pattern(info['names']) for target, info in targets.items()}
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if not CLIENT_RE.search(line) or SAFE_REUSE.search(line) or WRAPPED.search(line):
            continue
        if CONFIG_ONLY.search(line) and not OTHER_CLIENTS.search(line):
            continue
        for target, pattern in patterns.items():
            if pattern.search(line):
                found.append((number, target, line.strip()[:160]))
                break
        else:
            if LUFFY_SOCKET.search(line) and re.search(r'(?<![\w./-])ssh\s', line):
                found.append((number, None, line.strip()[:160]))
    return found


def fragments(command):
    for line in command.splitlines():
        for piece in re.split(r'\$\(|`|&&|\|\||[;|&()]', line):
            piece = piece.strip()
            if piece:
                try:
                    yield shlex.split(piece, comments=False)
                except ValueError:
                    yield piece.split()


def executed_scripts(command, cwd):
    """Paths of local script files this command executes."""
    for tokens in fragments(command):
        i = 0
        while i < len(tokens) and (re.match(r'^[A-Za-z_]\w*=', tokens[i])
                                   or os.path.basename(tokens[i]) in WRAPPERS):
            i += 1
            while i < len(tokens) and tokens[i].startswith('-'):
                i += 1
        tokens = tokens[i:]
        if not tokens:
            continue
        head = os.path.basename(tokens[0])
        candidates = []
        direct = False
        if head in SHELLS or PYTHONS.match(head):
            if any(re.fullmatch(r'-[a-zA-Z]*c[a-zA-Z]*', a) for a in tokens[1:3]):
                continue  # inline code is part of the command text, already scanned
            candidates = [a for a in tokens[1:] if not a.startswith('-')][:1]
        elif tokens[0].startswith(('./', '/', '~')):
            candidates, direct = [tokens[0]], True
        for candidate in candidates:
            if '\0' in candidate:
                continue
            path = Path(os.path.expanduser(candidate))
            if not path.is_absolute():
                path = Path(cwd) / path
            if path.suffix.lower() in NOT_SCRIPTS or not path.is_file():
                continue  # documents and data are never executed
            if direct and not os.access(path, os.X_OK):
                continue  # a path the shell cannot execute runs nothing
            yield path


def read_script(path):
    try:
        if path.stat().st_size > MAX_SCRIPT:
            return ''
        data = path.read_bytes()
        return '' if b'\0' in data[:4096] else data.decode(errors='ignore')  # binaries are not scripts
    except OSError:
        return ''


def script_reason(command, cwd, targets, depth=0):
    """A reason if a script this command runs opens logins itself."""
    if depth >= 2:
        return None
    for path in executed_scripts(command, cwd):
        text = read_script(path)
        lines = direct_lines(text, targets)
        if lines:
            number, target, line = lines[0]
            return f'script {path} line {number} {describe(target)}: `{line}`'
        reason = script_reason(text, str(path.parent), targets, depth + 1)
        if reason:
            return f'script {path}: {reason}'
    return None


def path_kind(arg):
    if re.search(r'login-budget\.off\b', arg):
        return 'marker'
    if 'luffy-arm/attempts' in arg:
        return 'attempts'
    if str(SCRIPTS) in arg or re.search(r'skills/luffy-arm/scripts(?:/|$)', arg):
        return 'scripts'
    return None


def simple_commands(text):
    """Yield (argv, write targets) for each simple command, or raise ValueError."""
    lexer = shlex.shlex(text.replace('`', ' '), posix=True, punctuation_chars='();<>|&\n')
    lexer.whitespace, lexer.whitespace_split = ' \t\r', True
    argv, writes, tokens = [], [], list(lexer)
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in SEPARATORS:
            if argv or writes:
                yield argv, writes
            argv, writes = [], []
        elif token in WRITE_REDIRECTS or token in OTHER_REDIRECTS:
            if token in WRITE_REDIRECTS and i + 1 < len(tokens):
                writes.append(tokens[i + 1])
            i += 1
        else:
            argv.append(token)
        i += 1
    if argv or writes:
        yield argv, writes


def strip_prefix(argv):
    """Drop assignments, sudo and wrappers (with their options) before the real command."""
    i = 0
    while i < len(argv):
        word = argv[i]
        if re.match(r'^[A-Za-z_]\w*=', word):
            i += 1
        elif os.path.basename(word) in WRAPPERS | {'sudo', 'xargs'}:
            i += 1
            while i < len(argv) and (argv[i].startswith('-') or re.fullmatch(r'\d+(?:\.\d+)?[smhd]?', argv[i])):
                i += 1
        else:
            break
    return argv[i:]


def owner_reason(command, depth=0):
    """Why this command is the user's to run (turning the budget off, clearing the count)."""
    if depth > 3:
        return None
    for match in SUBSTITUTION.finditer(command):
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        if owner_reason(inner, depth + 1):
            return 'owner'
    text = HEREDOC.sub('<<DATA', command)   # unquoted bodies: only their substitutions run
    try:
        commands = list(simple_commands(text))
    except ValueError:
        return 'owner' if PROTECT_TEXT.search(text) else None
    for argv, writes in commands:
        if any(path_kind(w) for w in writes):
            return 'owner'
        argv = strip_prefix(argv)
        if not argv:
            continue
        head = os.path.basename(argv[0])
        if head in SHELLS - {'source', '.'} or head == 'eval':
            code = argv[argv.index('-c') + 1] if '-c' in argv[:-1] else (' '.join(argv[1:]) if head == 'eval' else None)
            if code and owner_reason(code, depth + 1):
                return 'owner'
            continue
        if PYTHONS.match(head):
            rest = [a for a in argv[1:] if not a.startswith('-')]
            if not rest:
                continue
            argv, head = rest, os.path.basename(rest[0])
        args = argv[1:]
        if head == 'hooks.py' and args[:1] in (['remove'], ['off']):
            return 'owner'
        if head == 'connect.py' and (args[:1] == ['reset'] or args[:2] == ['budget', 'off']):
            return 'owner'
        if head in ('luffy', 'luffy-arm') and args[:1] == ['connect'] and (
                args[1:2] == ['reset'] or args[1:3] == ['budget', 'off']):
            return 'owner'
        verb = head
        if head in ('sed', 'perl') and any(re.fullmatch(r'-\w*i\S*', a) for a in args):
            verb = head + ' -i'
        for arg in args:
            kind = path_kind(arg)
            if kind and verb in PROTECTED[kind]:
                return 'owner'
    return None


def describe(target):
    return f'logs in to `{target}` directly' if target else 'reuses a luffy socket without ProxyCommand=false'


def is_code_file(file_path, text):
    path = Path(file_path or '')
    if path.suffix.lower() in CODE_SUFFIXES or path.name in ('Makefile', 'Justfile'):
        return True
    return path.suffix == '' and text.startswith('#!')


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def command_of(tool_input):
    command = tool_input.get('command') if isinstance(tool_input, dict) else None
    if isinstance(command, list):
        command = shlex.join(str(c) for c in command)
    return command if isinstance(command, str) and command.strip() else None


ENTRY = (f'Scripts, loops and background jobs reach a registered server only through '
         f'`python3 {SCRIPTS}/connect.py run TARGET -- <ssh/scp/rsync command>`, which counts '
         f'every attempt (exit 75: wait, nothing sent; exit 77: STOPPED, end the loop and tell '
         f'the user), or through `python3 {SCRIPTS}/session.py run TARGET \'...\'` for a live '
         f'password session (never logs in).')


def config_edit_reason(file_path, tool_input):
    if Path(file_path).name == 'login-budget.off':
        return 'only the user turns the login budget off (`luffy connect budget off`)'
    if not HOOK_CONFIGS.search(file_path):
        return None
    removed = [tool_input.get('old_string')] + [e.get('old_string') for e in tool_input.get('edits') or [] if isinstance(e, dict)]
    added = [tool_input.get('new_string')] + [e.get('new_string') for e in tool_input.get('edits') or [] if isinstance(e, dict)]
    removed_text = '\n'.join(s for s in removed if isinstance(s, str))
    added_text = '\n'.join(s for s in added if isinstance(s, str))
    if isinstance(tool_input.get('content'), str):
        try:
            removed_text = Path(file_path).expanduser().read_text()
        except OSError:
            removed_text = ''
        added_text = tool_input['content']
    if len(HOOK_NAME.findall(removed_text)) > len(HOOK_NAME.findall(added_text)):
        return f'editing {file_path} would remove the luffy-arm login-budget hooks'
    return None


def pre(data, targets, ledger):
    tool_input = data.get('tool_input')
    if not isinstance(tool_input, dict):
        return None
    command = command_of(tool_input)
    if command and (data.get('tool_name') == 'apply_patch' or command.lstrip().startswith('*** Begin Patch')):
        command = None  # a Codex patch: checked below as file content, not run as a command
    if command:
        # A quoted heredoc body is data to the shell (often a document being written).
        if owner_reason(QUOTED_HEREDOC.sub("<<'DATA'", command)):
            return ('the login budget and the failed-login count belong to the user; agents do not '
                    'turn the budget off, remove its hooks or clear the count. Ask the user')
        cwd = tool_input.get('workdir') or tool_input.get('cwd') or data.get('cwd') or os.getcwd()
        reason = script_reason(command, cwd, targets)
        if reason:
            return reason + '. ' + ENTRY
        lines = direct_lines(command, targets)
        if not lines:
            return None
        number, target, line = lines[0]
        if target is None:
            return f'line {number} {describe(None)}: `{line}`; it falls back to a fresh login once the session is gone. ' + ENTRY
        if tool_input.get('run_in_background') or BACKGROUND.search(command) or LOOP.search(command):
            return f'a background job or loop {describe(target)} (`{line}`). ' + ENTRY
        for number, target, line in lines:
            for alias in targets[target]['admin']:
                if re.search(r'(?<![\w.-])' + re.escape(alias) + r'(?![\w-])', line) and connect.gate_closed(alias):
                    return (f'full power is OFF for `{target}` ({alias} has no key loaded), so this login '
                            f'would reach the server and fail. Wait locally or ask the user to run '
                            f'`luffy fullpower on {target}`')
            allowed, wait, count = ledger.check(target)
            if not allowed and wait is None:
                return (f'`{target}` is STOPPED after {count} failed logins. Stop retrying, tell the user '
                        f'what failed; the user clears it with `luffy connect reset {target}` or by '
                        f'reopening the target')
            if not allowed:
                return (f'`{target}` has {count}/{connect.LIMIT} failed logins; the next attempt is allowed '
                        f'in {wait} s. Nothing was sent')
        return None
    file_path = tool_input.get('file_path') or tool_input.get('path')
    if isinstance(file_path, str):
        reason = config_edit_reason(file_path, tool_input)
        if reason:
            return reason + '; the hooks belong to the user. Ask the user'
        new_text = [tool_input.get(k) for k in ('content', 'new_string') if isinstance(tool_input.get(k), str)]
        for edit in tool_input.get('edits') or []:
            if isinstance(edit, dict) and isinstance(edit.get('new_string'), str):
                new_text.append(edit['new_string'])
        text = '\n'.join(new_text)
        if text and is_code_file(file_path, text):
            lines = direct_lines(text, targets)
            if lines:
                number, target, line = lines[0]
                return f'writing {file_path}: line {number} {describe(target)}: `{line}`. ' + ENTRY
        return None
    # A patch tool (Codex apply_patch): check added lines of code files.
    text = '\n'.join(strings(tool_input))
    if HOOK_NAME.search('\n'.join(l for l in text.splitlines() if l.startswith('-'))) and HOOK_CONFIGS.search(text):
        return 'this patch would remove the luffy-arm login-budget hooks; ask the user'
    if re.search(r'^\*\*\* (?:Add|Update|Delete) File: \S*login-budget\.off\s*$', text, re.M):
        return 'only the user turns the login budget off (`luffy connect budget off`); ask the user'
    current, added = None, []
    for line in text.splitlines():
        header = re.match(r'\*\*\* (?:Add|Update) File: (.+)', line)
        if header:
            current = header.group(1).strip()
        elif current and Path(current).suffix.lower() in CODE_SUFFIXES and line.startswith('+'):
            added.append(line[1:])
    lines = direct_lines('\n'.join(added), targets)
    if lines:
        number, target, line = lines[0]
        return f'patch adds a line that {describe(target)}: `{line}`. ' + ENTRY
    return None


def post(data, targets, ledger):
    """Count the outcome of a one-off direct login."""
    command = command_of(data.get('tool_input'))
    if not command or WRAPPED.search(command):
        return
    touched = {target for _, target, _ in direct_lines(command, targets) if target}
    if not touched:
        return
    output = '\n'.join(strings({k: data.get(k) for k in ('tool_response', 'error', 'tool_output')}))
    kind = connect.classify(output)
    failed = data.get('hook_event_name') == 'PostToolUseFailure'
    exit_255 = re.match(r'\s*Exit code 255\b', str(data.get('error') or ''))
    for target in sorted(touched):
        if kind == 'reached' or (kind is None and exit_255):
            detail = next((l for l in reversed(output.splitlines()) if connect.classify(l) == 'reached'),
                          'ssh exit 255')
            ledger.failure(target, detail.strip(), 'agent command')
        elif kind is None and not failed:
            ledger.success(target, 'agent command')


def notices(events):
    messages = [e.get('message', '') for e in events if e.get('kind') in ('failure', 'stopped', 'cleared')]
    return '\n'.join(m for m in messages if m)


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    event = data.get('hook_event_name') or 'PreToolUse'
    ledger = connect.Ledger(state_root())
    try:
        if event == 'UserPromptSubmit':
            text = notices(ledger.unseen(data.get('session_id')))
            if text:
                print(json.dumps({'systemMessage': text, 'hookSpecificOutput': {
                    'hookEventName': event,
                    'additionalContext': text + '\nTell the user about these luffy-arm login events.'}}))
            return 0
        targets = registered_targets()
        if event in ('PostToolUse', 'PostToolUseFailure'):
            seen = ledger.unseen(data.get('session_id'))
            if targets:
                post(data, targets, ledger)
            text = notices(seen + ledger.unseen(data.get('session_id')))
            if text:
                print(json.dumps({'systemMessage': text, 'hookSpecificOutput': {
                    'hookEventName': event,
                    'additionalContext': text + '\nTell the user about these luffy-arm login events.'}}))
            return 0
        reason = pre(data, targets, ledger)
    except Exception as error:  # a broken hook must not take the agent's tools down
        print(f'luffy-arm login budget error: {error}', file=sys.stderr)
        return 0
    if not reason:
        return 0
    sys.stderr.write(
        'BLOCKED by luffy-arm login budget: ' + reason + '.\n'
        'Failed logins get the user\'s IP banned or the account locked, so agents keep a small '
        f'budget per server: {connect.IMMEDIATE} immediate attempts, then one every '
        f'{connect.RETRY_GAP} s, STOPPED after {connect.LIMIT} failures; failures and stops are '
        'shown to the user. Do not rewrite the command to slip past this check; if it is a false '
        'positive, ask the user.\n')
    return 2


if __name__ == '__main__':
    sys.exit(main())
