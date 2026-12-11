#!/usr/bin/env python3
"""PreToolUse hook: agents never start a login to a password target.

Agents hold no password, so any login they start against a registered password
target can only fail; failed logins get the user's IP banned (fail2ban) or the
account locked. Agent access to such a target rides the user's live session via
`session.py run TARGET '...'`. This hook blocks everything else: plain ssh/scp/
sftp/rsync/nc/... to the target's host or addresses, and `ssh -S` reuse of a
luffy socket without `ProxyCommand=false` (which silently falls back to a fresh
login when the socket is gone).

Works for Claude Code (~/.claude/settings.json) and Codex (~/.codex/hooks.json):
reads the hook JSON on stdin; exits 2 with a reason on stderr to block.
Commands the human runs in their own terminal (or with `!` in Claude Code) do not
pass through this hook.
"""
import json
import os
from pathlib import Path
import re
import shlex
import socket
import sys
import threading

CLIENTS = r'ssh|scp|sftp|rsync|nc|ncat|netcat|telnet|mosh|sshfs|autossh|ssh-keyscan|sshpass'
CLIENT_RE = re.compile(r'(?<![\w./@-])(?:' + CLIENTS + r')(?![\w.-])')
SAFE_REUSE = re.compile(r'ProxyCommand[= ]+["\']?false\b', re.I)
CONFIG_ONLY = re.compile(r'(?<![\w./-])ssh\s+(?:-\S+\s+)*-G\b')
LUFFY_SOCKET = re.compile(r'luffy-session')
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


def guarded_targets(root=None, lookup=resolve):
    """{target_id: set of host names/addresses} for registered password targets."""
    result = {}
    for path in sorted((root or state_root()).glob('targets/*.json')):
        try:
            profile = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(profile, dict) or profile.get('auth') != 'password':
            continue
        host = profile.get('host')
        if not isinstance(host, str) or not host:
            continue
        names = {host.lower()}
        if not re.fullmatch(r'[0-9.:]+', host):
            names |= lookup(host)
        result[path.stem] = names
    return result


def host_pattern(names):
    alternatives = '|'.join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(r'(?<![\w.-])(?:' + alternatives + r')(?![\w-]|\.\w)', re.I)


def scan_text(text, targets):
    """Return a reason if any line starts a raw login/probe against a guarded target."""
    patterns = {target: host_pattern(names) for target, names in targets.items()}
    for number, line in enumerate(text.splitlines(), 1):
        if not CLIENT_RE.search(line) or SAFE_REUSE.search(line):
            continue
        if CONFIG_ONLY.search(line) and not re.search(r'(?<![\w./@-])(?:scp|sftp|rsync|nc|ncat|netcat|telnet|mosh|sshfs|autossh|ssh-keyscan|sshpass)(?![\w.-])', line):
            continue
        shown = line.strip()[:160]
        for target, pattern in patterns.items():
            if pattern.search(line):
                return f'line {number} connects to password target `{target}` directly: `{shown}`'
        if LUFFY_SOCKET.search(line) and re.search(r'(?<![\w./-])ssh\s', line):
            return f'line {number} reuses a luffy socket without ProxyCommand=false: `{shown}`'
    return None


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
        return path.read_text(errors='ignore')
    except OSError:
        return ''


def check_command(command, cwd, targets, depth=0):
    reason = scan_text(command, targets)
    if reason or depth >= 2:
        return reason
    for path in executed_scripts(command, cwd):
        text = read_script(path)
        reason = scan_text(text, targets)
        if not reason:
            reason = check_command(text, str(path.parent), targets, depth + 1)
            if reason:
                return reason
        if reason:
            return f'script {path}: {reason}'
    return None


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


def check(data, targets):
    tool_input = data.get('tool_input')
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get('command')
    if isinstance(command, list):
        command = shlex.join(str(c) for c in command)
    if isinstance(command, str) and command.strip():
        cwd = tool_input.get('workdir') or tool_input.get('cwd') or data.get('cwd') or os.getcwd()
        return check_command(command, cwd, targets)
    file_path = tool_input.get('file_path') or tool_input.get('path')
    if isinstance(file_path, str):
        new_text = [tool_input.get(k) for k in ('content', 'new_string') if isinstance(tool_input.get(k), str)]
        for edit in tool_input.get('edits') or []:
            if isinstance(edit, dict) and isinstance(edit.get('new_string'), str):
                new_text.append(edit['new_string'])
        text = '\n'.join(new_text)
        if text and is_code_file(file_path, text):
            reason = scan_text(text, targets)
            return f'writing {file_path}: {reason}' if reason else None
        return None
    # Other tools (e.g. a patch tool): scan every string argument.
    return scan_text('\n'.join(strings(tool_input)), targets)


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    targets = guarded_targets()
    if not targets:
        return 0
    reason = check(data, targets)
    if not reason:
        return 0
    sys.stderr.write(
        'BLOCKED by luffy-arm login guard: ' + reason + '.\n'
        'You hold no password for this target, so a direct login can only fail, and failed '
        'logins get the user\'s IP banned (fail2ban) or the account locked. Every action on a '
        'password target rides the user\'s live session: '
        '`python3 ~/.agents/skills/luffy-arm/scripts/session.py run TARGET \'...\'`; a tool that '
        'needs its own ssh command reuses the session with `-o ControlMaster=no -o '
        'ProxyCommand=false -o BatchMode=yes`. Retries go through `session.py run` too (it fails '
        'locally while the session is OFF). If the session is OFF or NOT VERIFIED, tell the user; '
        'only the user runs `luffy fullpower on TARGET --password`. Do not rewrite '
        'the command to slip past this guard; if it is a false positive, ask the user.\n')
    return 2


if __name__ == '__main__':
    sys.exit(main())
