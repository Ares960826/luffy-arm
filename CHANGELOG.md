# Changelog

All notable changes to luffy-arm. Format follows [Keep a Changelog](https://keepachangelog.com/);
versions follow [SemVer](https://semver.org/). Versions before 1.2.0 are tagged retroactively.

## [1.14.0] — 2026-12-21

### Added
- `session.py rsh TARGET` prints the ssh command that reuses a password session, for
  `rsync -e "$RSH"` and sync scripts that take a transport. Projects had been building these
  options by hand and leaving out `ProxyCommand=false`, so a transfer after the session closed
  would have become a fresh login. With the session closed, `rsh` prints `false`: the transfer
  fails instead. Example in `references/user-sessions.md`.

## [1.13.0] — 2026-12-14

Back to 1.9.0, plus one rule.

### Removed
- Everything added in 1.10.0–1.12.1: the login-budget / login-guard hooks for Claude
  Code and Codex, `scripts/login-budget.py`, `scripts/hooks.py`, `scripts/connect.py`
  (`luffy connect ...`), and the TCP probe after a failed password ON. The hooks matched
  command text (any line holding `ssh` and a server name), so they blocked notes, docs and
  remote command text while missing logins whose host sat in a variable. Callers of
  `connect.py run` must switch to `session.py run` or plain ssh.

### Fixed
- Password ON asks for the password exactly once: keyboard-interactive only (what
  ArchieWest uses) with `NumberOfPasswordPrompts=1`. Before, one ON could prompt up to
  three times per method (keyboard-interactive, then password), so a changed password
  typed the old way hit the server's ban threshold (fail2ban: 3 failures in 60 s) within
  a single run. A failed ON now says to check the password and wait at least a minute;
  agents do not retry. A server that offers only the `password` method is not supported
  by password ON any more.

### Kept
- The lesson of 2026-12-10, as a rule in `SKILL.md` and `references/user-sessions.md`:
  agents reach a password session only through `session.py run`, scripts and watchers
  included, and never reuse its socket with plain `ssh -S`, which falls back to a fresh
  login once the session is gone.

## [1.12.2] — 2026-12-14

### Changed
- Login events (failures, stops, cleared counts) appear in a conversation only with a
  command that uses luffy: one that reaches a registered target, or `connect.py run` /
  `session.py run`. It then shows the events since that session's last such command,
  its background jobs' included. Prompts and unrelated tool calls show nothing, so
  sessions that never touch a server no longer receive other sessions' events. The
  desktop notification for each failure and stop is unchanged.
- The UserPromptSubmit hook is no longer registered; install and `luffy update` remove
  the old entry.

## [1.12.1] — 2026-12-11

### Fixed
- The check that keeps agents from turning the login budget off or clearing the count
  now parses the command and looks only at what runs: the command itself (also inside
  `$(...)`, backticks, `bash -c` and `eval`, after `sudo`, `env` or `timeout`) and the
  paths it writes (`rm`, `mv`, `sed -i`, `>` and the like). Naming those commands or
  paths as text no longer blocks: a `grep` for `hooks.py remove`, an `echo`, a `printf`
  format holding `>`, or a later command on the same line that lists the installed
  scripts. Text the shell cannot parse is still checked the old way.
- The hook no longer crashes on a command that runs a binary such as `/usr/bin/diff`
  (it read the binary as a script and failed on a NUL byte); such commands were let
  through unchecked before.

## [1.12.0] — 2026-12-11

### Added
- A switch for the login budget, on by default: `luffy connect budget off|on`
  (also `hooks.py off|on`). Off removes its hooks and is remembered, so reinstalls and
  `luffy update` leave them off until `on`; `luffy connect status` shows when they were
  turned off. Turning them off is not recommended, and the command and help say so.
  Agents cannot flip it: the hook blocks `connect budget off`, `hooks.py off` and writes
  to the `login-budget.off` marker. `hooks.py remove` still removes them only until the
  next install.

## [1.11.2] — 2026-12-11

### Changed
- The login budget is one mechanism with one name. `scripts/login-guard.py` is now
  `scripts/login-budget.py`; `install.sh` replaces hook entries that still point to the
  old name, and `hooks.py status` reports such entries as OUTDATED. `luffy guard` is gone:
  `luffy connect status` shows each target's count and whether the hooks are registered.
- The check that keeps agents from deleting or moving the hooks now covers the installed
  scripts and the failure count only, not a source checkout being renamed.

## [1.11.1] — 2026-12-11

### Fixed
- The check that keeps agents from turning off the guard or clearing the count no longer
  reads the body of a quoted heredoc (`<<'EOF'`). Writing a document that names the
  human's commands, such as the reset command, was blocked as if it ran them.

## [1.11.0] — 2026-12-11

A small login budget for agents, in plain sight, on every registered target.

### Changed
- The login guard covers every registered target, key or password, and knows each by
  host, resolved addresses, params aliases and `~/.ssh/config` Host entries.
- Agents may try to log in, inside a budget per target: two immediate attempts, then one
  per 65 s, STOPPED after four failures until the user reopens the target or runs
  `luffy connect reset TARGET`. Only failures at the server count (authentication refused,
  host key rejected, handshake closed); network failures, refused connections, a dead
  session and full power OFF do not. A success clears the count.
- Scripts, loops and background jobs connect through `luffy connect run TARGET -- CMD`
  (`scripts/connect.py`), which keeps the count per attempt (exit 75: wait, nothing sent;
  exit 77: STOPPED) or through `session.py run`. One-off commands may log in directly;
  the hook checks the budget before and counts the outcome after.
- A key target's admin alias is refused locally while its key is not loaded.
- The guard is always on: `install.sh` registers it unconditionally, `luffy guard on|off`
  and `LUFFY_ARM_NO_GUARD` are gone, and the hook blocks agents from removing it, editing
  it out of agent configs or clearing the count. The human removes it with
  `scripts/hooks.py remove` in their own terminal.

### Added
- Every counted failure and every stop is shown in the conversation (PostToolUse,
  PostToolUseFailure and UserPromptSubmit hooks, for the user and the agent) and as a
  desktop notification, so a background loop cannot fail out of sight.
- `luffy connect status [TARGET]` shows each target's count.

## [1.10.1] — 2026-12-11

### Fixed
- `login-guard.py` no longer follows paths that only appear in a command. Documents and
  data files (`.md`, `.txt`, `.json`, `.yaml`, ...) are never treated as scripts, and a path
  used as the command is followed only when it is executable. Before, a heredoc that merely
  named a skill file was blocked because the guard followed the file's links into the
  rule text that quotes the forbidden pattern.

## [1.10.0] — 2026-12-10

Agents never start logins to password targets.

- `scripts/login-guard.py`: PreToolUse hook for Claude Code and Codex, registered by
  `install.sh` by default (`LUFFY_ARM_NO_GUARD=1` skips) and managed with
  `luffy guard status|on|off` (`scripts/hooks.py`; other hooks and settings are kept,
  the config is backed up first). For registered password targets (host plus resolved
  addresses) it blocks agent commands, executed scripts and written code files that run
  ssh/scp/sftp/rsync/nc/ssh-keyscan/... against them, or reuse a luffy socket, without
  `ProxyCommand=false`. `session.py` calls, safe
  reuse wrappers and `ssh -G` pass; retries are allowed only through `session.py run`.
- Skill: "Agent conduct" for password targets (`references/user-sessions.md`, pointer in
  `SKILL.md`). Every agent action, retries included, rides the live session via
  `session.py run`; no plain `ssh`/`ssh -S`, test logins or probes; only the human runs ON.
  A background script using plain `ssh -S` with a stale socket fell back to a fresh login
  every minute and kept a server's fail2ban banning the user's IP.
- Password-session ON: when SSH exits 255, probe each resolved address of the target once
  by plain TCP (no SSH, no credentials) and say whether every address refused (server or
  network side, often a fail2ban ban after failed logins: wait, then retry once) or the
  server accepts connections (the failure was authentication, host key or cancellation).

## [1.9.0] — 2026-10-31

- Add `fullpower extend [TARGET] DURATION` (adds to the time left) and
  `fullpower reset [TARGET] [DURATION]` (restarts the countdown from now). The
  connection stays up. Password targets need no new password; key targets re-add the
  key, so the human types the passphrase and a failure leaves the expiry unchanged.
- Key-gate status now shows the recorded time left. Repeated ON still never renews.

## [1.8.0] — 2026-09-26

- Unify key and password targets under `target add`, `target default`, and `tlist`.
  All registered targets share one parser and scoped ON/OFF/status behavior.
- Accept target plus duration, including `on TARGET --password 120000` and
  `on TARGET 120000 --password`. Bad flags/durations and unknown IDs get actionable errors.
- Timed password sessions have a detached elapsed-time expiry worker. Early OFF
  removes its record and the worker exits; generation checks protect replacement
  sessions. Untimed sessions remain available until OFF/disconnect.

- Password login now uses OpenSSH's native authentication-then-background flow.
  The terminal may close after verified ON; repeated ON explicitly reports reuse.
- Add `fullpower off --all` and `fullpower status --all` for registered sessions
  and registered key gates. Cleanup is scoped, partial failures remain visible,
  and shared ssh-agent/unrelated SSH processes are never killed.
- Serialize lifecycle changes with kernel locks. Repeated key-gate ON reuses the
  loaded credential without resetting its TTL. Lifecycle commands now require
  Python 3; no permanent background service is installed.

- Add optional per-target, user-authenticated SSH sessions with `fullpower on TARGET
  --password`, `fullpower status TARGET`, `fullpower off TARGET` and `session run`.
  Existing default key-gate commands and their duration arguments remain compatible.
  Password targets show a corrected command when `--password` is omitted.
  The human types credentials directly into
  OpenSSH; agents reuse the selected socket without authentication fallback.
- Add explicit attachment of an existing user-authenticated socket for migration.
  Existing key-based and Full Power commands retain their behavior. Password sessions use the existing account
  permissions; they do not add server-side permission isolation.

- Ship a canonical `VERSION` file and supported skill `metadata.version`; updates
  stay within the selected installation directory and preserve external target config.

## [1.7.1] — 2026-08-26

Patch release correcting the security meaning of the Full Power switch.

### Fixed

- **Credential gate is no longer confused with effective permission.** `fullpower status` now
  reports the dedicated `luffy-arm-admin` key gate separately from the authenticated remote
  identity and from alternate non-interactive SSH access with `IdentitiesOnly=no`. If another
  key reaches the same `ADMIN_USER`, the result explicitly says effective user access remains;
  it never claims Safe Mode merely because the dedicated key is OFF.
- **OFF is honest about residual access.** `fullpower off` removes and verifies the dedicated key,
  then probes for alternate credentials. It exits with status 4 when the gate is OFF but another
  key still reaches `ADMIN_USER`, because personal keys are outside the luffy-arm switch.
- **Permission language is identity-based.** Successful authentication is reported as the actual
  remote user. Exact path write access and sudo are left to target-specific verification instead
  of being inferred from the key filename.

### Tests

- Added layered-state regression coverage for dedicated ON, dedicated OFF plus alternate access,
  complete denial, remote-identity mismatch, and transport-unknown cases.

## [1.7.0] — 2026-08-07

Full-power is now a dependable, intent-shaped product operation across normal shells and
sandboxed agents.

### Added

- **Independent `luffy-arm-fullpower-on` and `luffy-arm-fullpower-off` skills.** Each has its own
  trigger surface and a thin wrapper around the existing `scripts/fullpower.sh`; the installer
  places them beside the main skill and the plugin manifest exposes all three skills. UI metadata
  labels the pair as Luffy Arm companion operations because current skill hosts do not expose a
  native parent/sub-skill relationship.
- **Human CLI parity:** `luffy-arm fullpower-on [seconds]` and `luffy-arm fullpower-off` remain
  thin aliases over the existing full-power switch.
- **Product-only install allowlist:** installation copies only the shipped skill, scripts,
  references, license, changelog, and user documentation; unrelated local development artifacts
  are excluded by default.

### Fixed

- **Sandbox-safe full-power state.** `status`, `off`, and `verify-fullpower.sh` now distinguish
  `ON`, explicit authentication-denied `OFF`, and transport/agent-inaccessible `UNKNOWN`.
  Sandbox or network failures are no longer reported as OFF.
- **Host-first SSH execution for sandboxed agents.** Once a runtime is known to isolate SSH or
  ssh-agent, the skill requests narrowly scoped, user-approved host execution from the first
  probe instead of repeating a known-blocked sandbox check or asking the user to re-arm the key.
- **Full-power verification uses the live admin alias as authority** instead of requiring the
  current process to see the user's login-session ssh-agent.
- **Full-power now works across separate conversations.** The interactive ON command publishes a
  stable, user-private agent socket reference, and the admin SSH alias uses that reference instead
  of whichever `SSH_AUTH_SOCK` a particular process happened to inherit. No key material or
  passphrase is copied, and the existing TTL remains authoritative.
- **ON preflight** checks that the passphrased admin key exists and that the admin SSH alias uses
  it before asking the user to load it.
- **ON is idempotent across conversations.** The ON skill now checks host status before prompting:
  it reuses an already-ON gate, preserves UNKNOWN without demanding a re-arm, and asks for the
  passphrase command only after verified OFF. A remote task included with the switch continues
  under the main luffy-arm skill once ON is confirmed.

### Upgrade note

After updating an existing installation, run `luffy-arm ssh-config` once. It adds the shared
`IdentityAgent` entry to the existing admin alias while leaving its connection fields unchanged.

### Repository

- Removed development-only CI and contribution workflow files from the published product tree.

## [1.6.0] — 2026-07-17

Security fix: the read-exclusion carve-out now actually hides world-readable secret dirs.

### Fixed

- **`READ_EXCLUDES` are now enforced with explicit deny (`setfacl -m u:cc:---`), not a removed
  grant (`setfacl -x u:cc`).** Removing cc's ACL entry lets it fall back to the file's **"other"
  read bit**, so on any **world-readable** secret dir (mode `o+r` — common for `.claude`,
  `.claude-mem`, `.agents`, `.codex`) the old `-x` carve-out **silently failed to hide it**. A
  named-user entry is checked before "other", so `u:cc:---` denies cc even when everyone else can
  read. Found in live testing: cc could still read `.agents`/`.claude-mem` after a `-x` exclude.
  Fixed in `scripts/gen-server-setup.sh`, `scripts/grant.sh`, and `references/server-setup.md`.
- **`references/security-model.md`** documents the trap ("How the carve-out is enforced").

### Note

- If you set up a server with an earlier version, re-run your exclusions with the new form (or
  `bash scripts/grant.sh ro <read-root>` prints them), then verify with
  `[ -r /home/<you>/.claude ] && echo LEAK || echo ok` as the cc account.

## [1.5.0] — 2026-07-17

One command instead of long script paths — a thin, human-only convenience layer.

### Added

- **Unified `luffy-arm` command.** `scripts/luffy-arm` is a thin dispatcher that forwards each
  subcommand to the matching `scripts/*.sh`: `luffy-arm keygen | ssh-config | setup | verify |
  grant | admin-keygen | fullpower | verify-fullpower | audit-gen | update | check-update |
  version | help`. It adds **no logic** and **bypasses no gate** — `fullpower on` still makes
  you type the passphrase, `audit-gen`'s output still needs your sudo on the server. It resolves
  its own path through symlinks, so it works when linked onto your PATH.
- **`install.sh` PATH shortcut (opt-in surface).** After installing the skill, the installer
  symlinks the dispatcher to `~/.local/bin/luffy-arm` (tracks updates automatically; remove with
  `rm ~/.local/bin/luffy-arm`) and, if `~/.local/bin` isn't on PATH, prints the one line to add
  it. Purely a human convenience.

### Notes

- **Naming.** The canonical command is `luffy-arm` (collision-free). The installer also adds a
  shorter `luffy` alias for convenience — but **only if no other `luffy` already exists on your
  PATH** (a maintained Homebrew CLI, a movie/TV streamer, ships a `luffy` binary), so it never
  clobbers someone else's tool. If the name is taken, the installer prints that it skipped the
  alias and you keep `luffy-arm`.
- **Agent behavior is unchanged.** SKILL.md still directs the agent to call `scripts/*.sh`
  directly (PATH-independent, stable). The `luffy-arm`/`luffy` command is documented for humans only.

## [1.4.0] — 2026-07-17

Optional command auditing — the server-side answer to the one thing a local machine can't see.

### Added

- **Opt-in command auditing.** `scripts/gen-audit-setup.sh` (run locally, no secrets) emits an
  idempotent `luffy-arm-audit-setup.sh` with `enable | disable | status | show [N]`. `enable`
  installs a one-file `sshd` `ForceCommand` wrapper scoped to `Match User <cc>` that logs every
  `ssh <alias> "<cmd>"` (as `$SSH_ORIGINAL_COMMAND`) to the root-owned system journal, then
  execs it transparently — so the unprivileged `cc` account cannot erase its own trail. This
  closes the *visibility* half of the "ssh command string is invisible to the local machine"
  blind spot, from the only place it can live: the server.
- **Safety.** Off by default; nothing changes until the **user** runs `enable` with their own
  sudo (INV-3 — the agent never runs it). The block is appended at the end of `sshd_config`
  (can't bleed into unrelated config), backed up once, and `sshd -t`-validated **before** any
  reload, so a bad edit can't lock you out. `disable` is a full clean removal.
- **`references/audit-logging.md`** — mechanism, how to read the log, honest limits (detect not
  prevent; command string not per-process; `cc` can add noise but not delete; safe-mode only;
  modern-`scp` caveat), and an **auditd** alternative for kernel-level, per-`execve` coverage.

### Changed

- `security-model.md` documents auditing as an optional **fifth**, complementary layer on top
  of the four preventing nets, and points the "unavoidable blind spot" section at it as the
  server-side way to gain visibility. SKILL.md gains a short opt-in "command auditing" section.

## [1.3.0] — 2026-07-17

Two headline features: one-command guided setup, and real update paths for every agent.

### Added

- **One-command guided setup.** `scripts/gen-server-setup.sh` turns your params + public key
  into a single, self-contained, idempotent `luffy-arm-server-setup.sh`. Everything local is
  automated by the agent; the server side collapses from ~8 copy-paste commands to one
  `bash luffy-arm-server-setup.sh` you run with your own sudo. The generated script also
  installs the optional full-power admin key under *your own* account (no sudo). SKILL.md's
  INSTALL mode is rewritten as a guided wizard that drives this end to end.
- **Update paths.** `scripts/update.sh` (git pull or re-run the installer) upgrades luffy-arm
  in place for Codex/Cursor/OpenCode/curl users; `scripts/check-update.sh` prints a
  non-fatal "newer version available" nudge, and `verify.sh` runs it at the end.
- **Claude Code plugin marketplace.** `.claude-plugin/plugin.json` makes the repo installable
  as a plugin; the companion `ares-agent-toolkit` marketplace lets Claude Code users
  `/plugin install luffy-arm@ares-toolkit` and `/plugin update`. README documents enabling
  auto-update (per-user via the `/plugin` UI toggle; org-wide via managed settings).

### Changed

- Full-power mode documentation hardened: SKILL.md now spells out that the passphrase-in-
  ssh-agent IS the gate, and that the agent must NEVER auto-load the key, make it
  passphrase-less, or enable the mode on the user's behalf.
- `install.sh` also excludes `.claude-plugin/` from the standalone skill copy.

## [1.2.0] — 2026-07-17

Security-hardening + token-economy release, prepared for the public launch.

### Security

- **Full-power admin alias no longer multiplexes SSH connections** (`ControlMaster no`).
  Previously a cached master connection could keep admin access alive *past the ssh-agent TTL*
  — the auto-off guarantee now holds. Existing setups: re-run `scripts/ssh-config.sh` after
  removing the old admin Host block, or add `ControlMaster no` to it manually.
- `fullpower.sh off` now **verifies** the admin alias really no longer authenticates and fails
  loudly if the key survives in another ssh-agent or a cached connection; `status` performs the
  same reality check instead of trusting the local agent's key list.
- `admin-keygen.sh` now **enforces** a non-empty passphrase (an empty one silently removed the
  entire full-power on/off gate). Newly generated empty-passphrase keys are deleted;
  pre-existing ones get in-place `ssh-keygen -p` instructions.
- `READ_EXCLUDES` default list greatly expanded: Docker/npm/PyPI/Cargo/RubyGems/Maven/Gradle/
  Composer registry tokens, Terraform/Vault/sops, `pass`/keyrings, plus **server-side AI-agent
  config dirs** (`.claude`, `.codex`, `.cursor`, `.config/opencode`). `.cache/huggingface` was
  narrowed to just its `token` file so datasets/models stay explorable.
- Generated Host blocks use `StrictHostKeyChecking accept-new` (no TOFU hang, still detects key
  changes); `~/.ssh/config` is created with mode 600.

### Fixed

- `verify.sh` / `grant.sh` no longer crash on empty `WORK_DIRS=()` / `READ_EXCLUDES=()` under
  stock macOS bash 3.2 (`set -u` + empty-array expansion).
- `verify.sh` uses `BatchMode` + `ConnectTimeout` — a broken setup now fails fast with ❌
  instead of hanging on a password prompt; the write-denied probe cleans up after itself if the
  ACL is misconfigured.
- `keygen.sh` / `admin-keygen.sh` create `~/.ssh` (mode 700) when missing.
- `ssh-config.sh`: exact-match duplicate detection (aliases with `.` no longer false-match) and
  an explicit warning that an existing block is not updated when params change.
- `install.sh`: clone failures now print the git error; temp clone dir is cleaned on exit; the
  no-rsync fallback ships only product files and removes stale files on upgrade.
- TUTORIAL: expected `verify.sh` output corrected (checks scale with your roots/dirs — the old
  text hardcoded `passed 9`).

### Changed

- `install.sh` no longer copies `assets/` (~3.3 MB of README images) or `.github/` into each
  agent's skills directory.
- Docs deduplicated (~12% fewer words; SKILL.md ~15% leaner **per activation**):
  `references/server-setup.md` is now the single source of privileged server commands;
  `references/setup-guide.md` repositioned as terse checklist + canonical troubleshooting;
  canonical rationale lives in `references/security-model.md`.
- SKILL.md frontmatter: added `version`, plus routing triggers ("luffy-arm", data-download
  phrasings).

### Added

- `.github/`: bug-report & feature-request issue forms (with redaction guidance) and SECURITY.md
  (private vulnerability reporting).
- This CHANGELOG; version/license badges and "When you need this" + Prerequisites sections
  in README.

## [1.1.0] — 2026-07-03 (retroactive tag)

- Agent-agnostic: one skill serving Claude Code / Codex / Cursor / OpenCode.
- Opt-in **full-power mode** (passphrase-gated admin key via ssh-agent + TTL) ported into the
  skill with `verify-fullpower.sh` self-check.
- One-command auto-detecting `install.sh` (`curl | bash` supported); path-agnostic docs.
- Architecture diagram; data-download (scp/rsync) documentation.

## [1.0.0] — 2026-06-23 (retroactive tag)

- Initial release (born "tentacle", renamed luffy-arm): safe mode — dedicated unprivileged
  `cc` account, ACL read-only roots + `READ_EXCLUDES` carve-outs, writable `WORK_DIRS`,
  sudo password gate; `keygen/ssh-config/verify/grant` scripts; full TUTORIAL.
