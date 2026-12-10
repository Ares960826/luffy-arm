#!/usr/bin/env python3
"""Register, remove or report luffy-arm's login guard in agent hook configs.

usage: hooks.py install|remove|status [--claude FILE] [--codex FILE] [--guard PATH]

Defaults: ~/.claude/settings.json when ~/.claude exists, ~/.codex/hooks.json when
~/.codex exists, and the login-guard.py next to this script. Every other setting
and hook is kept. Each changed file is backed up first and replaced atomically.
Entries are recognised by their command running luffy-arm's scripts/login-guard.py,
so reinstalling from another path replaces the old entry instead of adding a second.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import time

MARKER = '/scripts/login-guard.py'
AGENTS = {
    'claude': {'dir': '.claude', 'file': 'settings.json',
               'matcher': '^(Bash|Write|Edit|MultiEdit)$', 'status': 'luffy login guard'},
    'codex': {'dir': '.codex', 'file': 'hooks.json',
              'matcher': '^(Bash|apply_patch|Edit|Write)$', 'status': 'luffy-login-guard'},
}


def interpreter():
    # A hook outlives the shell that installed it: prefer the system Python over an env's.
    for candidate in ('/usr/bin/python3', shutil.which('python3') or ''):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return 'python3'


def guard_command(guard):
    return f'{shlex.quote(interpreter())} -B {shlex.quote(str(guard))}'


def ours(entry):
    return any(isinstance(h, dict) and MARKER in str(h.get('command', ''))
               and 'luffy' in str(h.get('command', '')) for h in entry.get('hooks', []))


def load(path):
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f'{path}: top level is not a JSON object')
    return data


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(path.name + time.strftime('.bak-luffy-arm-%Y%m%d%H%M%S'))
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write('\n')
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def entries(data):
    hooks = data.get('hooks', {})
    pre = hooks.get('PreToolUse', []) if isinstance(hooks, dict) else []
    return pre if isinstance(pre, list) else []


def install(path, agent, guard):
    data = load(path)
    hooks = data.setdefault('hooks', {})
    if not isinstance(hooks, dict):
        raise ValueError(f'{path}: "hooks" is not an object')
    pre = hooks.setdefault('PreToolUse', [])
    if not isinstance(pre, list):
        raise ValueError(f'{path}: "hooks.PreToolUse" is not a list')
    spec = AGENTS[agent]
    wanted = {'matcher': spec['matcher'], 'hooks': [{
        'type': 'command', 'command': guard_command(guard), 'timeout': 10,
        'statusMessage': spec['status']}]}
    current = [e for e in pre if isinstance(e, dict) and ours(e)]
    if current == [wanted]:
        return 'unchanged'
    hooks['PreToolUse'] = [wanted] + [e for e in pre if not (isinstance(e, dict) and ours(e))]
    save(path, data)
    return 'installed' if not current else 'updated'


def remove(path):
    if not path.exists():
        return 'absent'
    data = load(path)
    pre = entries(data)
    kept = [e for e in pre if not (isinstance(e, dict) and ours(e))]
    if len(kept) == len(pre):
        return 'absent'
    data['hooks']['PreToolUse'] = kept
    save(path, data)
    return 'removed'


def status(path):
    if not path.exists():
        return 'OFF (no config file)'
    found = [h['command'] for e in entries(load(path)) if isinstance(e, dict) and ours(e)
             for h in e.get('hooks', []) if MARKER in str(h.get('command', ''))]
    if not found:
        return 'OFF'
    missing = [c for c in found if not Path(shlex.split(c)[-1]).is_file()]
    return 'BROKEN (guard file missing): ' + missing[0] if missing else 'ON: ' + found[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('action', choices=['install', 'remove', 'status'])
    parser.add_argument('--claude', type=Path)
    parser.add_argument('--codex', type=Path)
    parser.add_argument('--guard', type=Path,
                        default=Path(__file__).resolve().parent / 'login-guard.py')
    args = parser.parse_args(argv)
    home = Path.home()
    files = {}
    for agent, spec in AGENTS.items():
        explicit = getattr(args, agent)
        if explicit:
            files[agent] = explicit.expanduser()
        elif (home / spec['dir']).is_dir():
            files[agent] = home / spec['dir'] / spec['file']
    if not files:
        print('No Claude Code or Codex config directory found; nothing to do.')
        return 0
    guard = args.guard.expanduser().resolve()
    if args.action == 'install' and not guard.is_file():
        print(f'login guard not found: {guard}', file=sys.stderr)
        return 1
    rc = 0
    for agent, path in files.items():
        try:
            if args.action == 'install':
                result = install(path, agent, guard)
            elif args.action == 'remove':
                result = remove(path)
            else:
                result = status(path)
        except (ValueError, OSError) as error:
            result, rc = f'ERROR: {error}', 1
        print(f'{agent:6} {path}: {result}')
    if args.action == 'install' and 'codex' in files and rc == 0:
        print('Codex asks you to trust a new or changed hook once; approve it when prompted.')
    return rc


if __name__ == '__main__':
    sys.exit(main())
