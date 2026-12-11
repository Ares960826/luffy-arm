#!/usr/bin/env python3
"""Register, remove or report luffy-arm's login-budget hooks in agent hook configs.

usage: hooks.py install|remove|status|on|off [--claude FILE] [--codex FILE] [--script PATH]

The hooks are on by default: install.sh registers them. Only a human turns them
off (an agent running `off` or `remove` is blocked by the hook itself), and turning
them off is not recommended: a login loop that fails out of sight gets the user's
address banned.
  off      remove the hooks and remember the choice: install.sh (and updates) leave
           them off until `on`
  on       forget that choice and register the hooks again
  remove   remove the hooks for now; the next install.sh or update registers them again
One script serves every
event: PreToolUse (budget and script checks), PostToolUse(+Failure) (counting)
and UserPromptSubmit (showing failure/stop events in the conversation).

Defaults: ~/.claude/settings.json when ~/.claude exists, ~/.codex/hooks.json when
~/.codex exists, and the login-budget.py next to this script. Every other setting
and hook is kept. Each changed file is backed up first and replaced atomically.
Entries are recognised by their command running luffy-arm's scripts/login-budget.py
(or login-guard.py, its name before 1.11.2, which install replaces),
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

OFF_NOTE = ('turning it off is not recommended: an agent loop that keeps failing to log in '
            'then goes unseen and gets your address banned')
MARKERS = ('/scripts/login-budget.py', '/scripts/login-guard.py')  # current, before 1.11.2
AGENTS = {
    'claude': {'dir': '.claude', 'file': 'settings.json', 'events': {
        'PreToolUse': '^(Bash|Write|Edit|MultiEdit)$',
        'PostToolUse': '^Bash$',
        'PostToolUseFailure': '^Bash$',
        'UserPromptSubmit': None}, 'status': 'luffy login budget'},
    'codex': {'dir': '.codex', 'file': 'hooks.json', 'events': {
        'PreToolUse': '^(Bash|apply_patch|Edit|Write)$',
        'PostToolUse': '^Bash$',
        'UserPromptSubmit': None}, 'status': 'luffy-login-budget'},
}


def off_marker():
    root = Path(os.environ.get('LUFFY_ARM_STATE_DIR', '~/.config/luffy-arm')).expanduser()
    return root / 'login-budget.off'


def turned_off():
    """When the user turned the hooks off, as 'YYYY-MM-DD HH:MM', else None."""
    marker = off_marker()
    if not marker.is_file():
        return None
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(marker.stat().st_mtime))


def interpreter():
    # A hook outlives the shell that installed it: prefer the system Python over an env's.
    for candidate in ('/usr/bin/python3', shutil.which('python3') or ''):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return 'python3'


def hook_command(script):
    return f'{shlex.quote(interpreter())} -B {shlex.quote(str(script))}'


def is_ours(command):
    return any(marker in command for marker in MARKERS) and 'luffy' in command


def ours(entry):
    return any(isinstance(h, dict) and is_ours(str(h.get('command', ''))) for h in entry.get('hooks', []))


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


def event_list(data, event):
    hooks = data.get('hooks', {})
    found = hooks.get(event, []) if isinstance(hooks, dict) else []
    return found if isinstance(found, list) else []


def wanted_entry(agent, event, script):
    spec = AGENTS[agent]
    entry = {'hooks': [{'type': 'command', 'command': hook_command(script),
                        'timeout': 5 if event == 'UserPromptSubmit' else 10,
                        'statusMessage': spec['status']}]}
    if spec['events'][event] is not None:
        entry = {'matcher': spec['events'][event], **entry}
    return entry


def install(path, agent, script):
    data = load(path)
    hooks = data.setdefault('hooks', {})
    if not isinstance(hooks, dict):
        raise ValueError(f'{path}: "hooks" is not an object')
    changed = fresh = False
    for event in AGENTS[agent]['events']:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f'{path}: "hooks.{event}" is not a list')
        wanted = wanted_entry(agent, event, script)
        current = [e for e in entries if isinstance(e, dict) and ours(e)]
        if current == [wanted]:
            continue
        fresh = fresh or not current
        hooks[event] = [wanted] + [e for e in entries if not (isinstance(e, dict) and ours(e))]
        changed = True
    if not changed:
        return 'unchanged'
    save(path, data)
    return 'installed' if fresh else 'updated'


def remove(path):
    if not path.exists():
        return 'absent'
    data = load(path)
    changed = False
    for event in list(data.get('hooks', {}) if isinstance(data.get('hooks'), dict) else []):
        entries = event_list(data, event)
        kept = [e for e in entries if not (isinstance(e, dict) and ours(e))]
        if len(kept) != len(entries):
            data['hooks'][event] = kept
            changed = True
    if not changed:
        return 'absent'
    save(path, data)
    return 'removed'


def status(path, agent):
    off = turned_off()
    if off:
        state = status_of(path, agent)
        if state.startswith('OFF'):
            return f'OFF (you turned the login budget off on {off}; `luffy connect budget on` turns it back on)'
        return state + f' (marked off on {off}; rerun `luffy connect budget off` or `on`)'
    return status_of(path, agent)


def status_of(path, agent):
    if not path.exists():
        return 'OFF (no config file)'
    data = load(path)
    found, missing_events = [], []
    for event in AGENTS[agent]['events']:
        commands = [h['command'] for e in event_list(data, event) if isinstance(e, dict) and ours(e)
                    for h in e.get('hooks', []) if is_ours(str(h.get('command', '')))]
        found += commands
        if not commands:
            missing_events.append(event)
    if not found:
        return 'OFF'
    missing = [c for c in found if not Path(shlex.split(c)[-1]).is_file()]
    if missing:
        return 'BROKEN (hook script missing): ' + missing[0]
    if any(MARKERS[0] not in c for c in found):
        return 'OUTDATED (rerun install.sh): ' + found[0]
    if missing_events:
        return 'PARTIAL (missing ' + ', '.join(missing_events) + '; rerun install.sh): ' + found[0]
    return 'ON: ' + found[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('action', choices=['install', 'remove', 'status', 'on', 'off'])
    parser.add_argument('--claude', type=Path)
    parser.add_argument('--codex', type=Path)
    parser.add_argument('--script', type=Path,
                        default=Path(__file__).resolve().parent / 'login-budget.py')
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
    script = args.script.expanduser().resolve()
    action = args.action
    if action == 'install' and turned_off():
        print(f'Not registered: you turned the login budget off on {turned_off()}. '
              f'`luffy connect budget on` turns it back on ({OFF_NOTE}).')
        return 0
    if action == 'on':
        if not script.is_file():
            print(f'login-budget hook not found: {script}', file=sys.stderr)
            return 1
        off_marker().unlink(missing_ok=True)
        action = 'install'
    elif action == 'off':
        marker = off_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text('The user turned the luffy-arm login budget off. '
                          'Run `luffy connect budget on` to turn it back on.\n')
        action = 'remove'
    if action == 'install' and not script.is_file():
        print(f'login-budget hook not found: {script}', file=sys.stderr)
        return 1
    rc = 0
    for agent, path in files.items():
        try:
            if action == 'install':
                result = install(path, agent, script)
            elif action == 'remove':
                result = remove(path)
            else:
                result = status(path, agent)
        except (ValueError, OSError) as error:
            result, rc = f'ERROR: {error}', 1
        print(f'{agent:6} {path}: {result}')
    if action == 'install' and 'codex' in files and rc == 0:
        print('Codex asks you to trust a new or changed hook once; approve it when prompted.')
    if args.action == 'off':
        print(f'The login budget is OFF and stays off across updates; {OFF_NOTE}. '
              f'`luffy connect budget on` turns it back on.')
    elif args.action == 'remove' and not turned_off():
        print('Removed for now; the next install.sh or `luffy update` registers them again '
              '(`luffy connect budget off` keeps the login budget off).')
    return rc


if __name__ == '__main__':
    sys.exit(main())
