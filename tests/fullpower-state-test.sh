#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d /tmp/luffy-key-test.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin" "$TMP/home/.config/luffy-arm" "$TMP/home/.ssh"
chmod 700 "$TMP/home/.config/luffy-arm"
touch "$TMP/home/.ssh/luffy-arm-admin-key" "$TMP/home/.ssh/luffy-arm-admin-key.pub"

cat > "$TMP/home/.config/luffy-arm/params.sh" <<'EOF'
export SERVER="example.invalid"
export SSH_PORT="22"
export HOST_ALIAS="safe-alias"
export CC_USER="cc"
export ADMIN_ALIAS="admin-alias"
export ADMIN_USER="example-admin"
export ADMIN_KEY="$LUFFY_TEST_ROOT/home/.ssh/luffy-arm-admin-key"
export FULLPOWER_AGENT_SOCKET="$LUFFY_TEST_ROOT/home/.config/luffy-arm/fullpower-agent.sock"
EOF

python3 - "$TMP/home/.config/luffy-arm/fullpower-agent.sock" <<'PY'
import socket, sys
sock = socket.socket(socket.AF_UNIX)
sock.bind(sys.argv[1])
sock.close()  # Only its type is inspected; ssh-add below is inert.
PY

cat > "$TMP/bin/ssh" <<'EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == -G ]]; then
  echo "identityfile $LUFFY_TEST_ROOT/home/.ssh/luffy-arm-admin-key.pub"
  echo "identityagent $LUFFY_TEST_ROOT/home/.config/luffy-arm/fullpower-agent.sock"
  exit 0
fi
[[ " $* " == *" -O exit "* ]] && exit 0
[[ " $* " == *" -O check "* ]] && { echo 'No such file or directory' >&2; exit 255; }
if [[ " $* " == *" IdentitiesOnly=no "* ]]; then
  state="${MOCK_ALT_STATE:-deny}"
else
  state="${MOCK_STRICT_STATE:-deny}"
fi
case "$state" in
  allow)   echo "example-admin"; exit 0 ;;
  wrong)   echo "somebody-else"; exit 0 ;;
  deny)    echo "Permission denied (publickey)." >&2; exit 255 ;;
  unknown) echo "ssh: connect to host example.invalid port 22: Network is unreachable" >&2; exit 255 ;;
  *)       echo "bad mock state: $state" >&2; exit 99 ;;
esac
EOF

cat > "$TMP/bin/ssh-keygen" <<'EOF'
#!/usr/bin/env bash
echo "256 SHA256:admin-fingerprint luffy-arm-admin (ED25519)"
EOF

cat > "$TMP/bin/ssh-add" <<'EOF'
#!/usr/bin/env bash
[[ "${1:-}" == "-d" ]] && exit 0
if [[ "${1:-}" == "-l" && "${MOCK_KEY_LOADED:-no}" == yes ]]; then
  echo '256 SHA256:admin-fingerprint luffy-arm-admin (ED25519)'; exit 0
fi
if [[ "${1:-}" == "-t" ]]; then
  [[ "${MOCK_ADD_FAIL:-no}" == yes ]] && exit 1
  echo "$*" >> "$LUFFY_TEST_ROOT/add-calls"
  exit 0
fi
echo "The agent has no identities." >&2
exit 1
EOF
chmod +x "$TMP/bin/ssh" "$TMP/bin/ssh-keygen" "$TMP/bin/ssh-add"

run_case() {
  local strict="$1" alternate="$2"
  shift 2
  set +e
  OUTPUT="$({
    LUFFY_TEST_ROOT="$TMP" \
    LUFFY_ARM_PARAMS="$TMP/home/.config/luffy-arm/params.sh" \
    LUFFY_ARM_STATE_DIR="$TMP/home/.config/luffy-arm" \
    PATH="$TMP/bin:$PATH" \
    MOCK_STRICT_STATE="$strict" \
    MOCK_ALT_STATE="$alternate" \
    bash "$ROOT/scripts/fullpower.sh" "$@"
  } 2>&1)"
  RC=$?
  set -e
}

contains() {
  [[ "$OUTPUT" == *"$1"* ]] || {
    printf 'expected output to contain: %s\nactual output:\n%s\n' "$1" "$OUTPUT" >&2
    exit 1
  }
}

not_contains() {
  [[ "$OUTPUT" != *"$1"* ]] || {
    printf 'expected output not to contain: %s\nactual output:\n%s\n' "$1" "$OUTPUT" >&2
    exit 1
  }
}

run_case allow deny status
[[ $RC -eq 0 ]]
contains "DEDICATED GATE: ON"
contains "REMOTE IDENTITY: example-admin"

run_case deny allow status
[[ $RC -eq 0 ]]
contains "DEDICATED GATE: OFF"
contains "EFFECTIVE USER ACCESS: AVAILABLE"
contains "does not remove this capability or reduce it to Safe Mode"
not_contains "safe mode only"

run_case deny allow off
[[ $RC -eq 4 ]]
contains "DEDICATED GATE: OFF"
contains "personal/other SSH keys are outside this switch"

run_case deny deny status
[[ $RC -eq 0 ]]
contains "DEDICATED GATE: OFF"
contains "EFFECTIVE USER ACCESS: NOT FOUND"

run_case deny wrong status
[[ $RC -eq 3 ]]
contains "EFFECTIVE USER ACCESS: UNKNOWN"
contains "authenticated as 'somebody-else'"

run_case unknown allow status
[[ $RC -eq 3 ]]
contains "DEDICATED GATE: UNKNOWN"
not_contains "DEDICATED GATE: OFF"

export MOCK_KEY_LOADED=yes
run_case allow deny on
[[ $RC -eq 0 ]]
contains "ALREADY ON"
contains "expiry unchanged"
[[ ! -e "$TMP/add-calls" ]]

run_case unknown deny on
[[ $RC -eq 3 ]]
contains "no reload or renewal"
[[ ! -e "$TMP/add-calls" ]]

export MOCK_KEY_LOADED=no
run_case allow deny on
[[ $RC -eq 0 ]]
contains "DEDICATED GATE: ON"
[[ $(wc -l < "$TMP/add-calls") -eq 1 ]]
# Publishing the previously shared socket must never make it a self-referential link.
[[ -S "$TMP/home/.config/luffy-arm/fullpower-agent.sock" ]]
[[ ! -L "$TMP/home/.config/luffy-arm/fullpower-agent.sock" ]]

# --- extend / reset
last_ttl() { tail -1 "$TMP/add-calls" | awk '{print $2}'; }
run_case deny deny off
[[ $RC -eq 0 ]]
rm -f "$TMP/add-calls"

export MOCK_KEY_LOADED=no
run_case deny deny extend 1h
[[ $RC -eq 1 ]]
contains "nothing to extend"
[[ ! -e "$TMP/add-calls" ]]

export MOCK_KEY_LOADED=yes
run_case allow deny extend 1h
[[ $RC -eq 1 ]]
contains "not recorded"
[[ ! -e "$TMP/add-calls" ]]

run_case allow deny extend
[[ $RC -eq 2 ]]
run_case allow deny reset nonsense
[[ $RC -eq 2 ]]
[[ ! -e "$TMP/add-calls" ]]

run_case allow deny reset 1h
[[ $RC -eq 0 ]]
contains "LIFETIME RESET"
[[ "$(last_ttl)" == 3600 ]]

run_case allow deny status
[[ $RC -eq 0 ]]
contains "remaining; expires"

run_case allow deny extend 1h30m
[[ $RC -eq 0 ]]
contains "LIFETIME EXTENDED"
ttl="$(last_ttl)"
(( ttl > 8990 && ttl <= 9000 ))

# Failed re-add: reports unchanged and keeps the recorded expiry.
before="$(cat "$TMP/home/.config/luffy-arm/key-gates/"*)"
export MOCK_ADD_FAIL=yes
run_case allow deny reset 60
[[ $RC -eq 1 ]]
contains "Lifetime unchanged"
unset MOCK_ADD_FAIL
[[ "$(cat "$TMP/home/.config/luffy-arm/key-gates/"*)" == "$before" ]]

# Bare reset restores the last chosen duration, not the extended total.
run_case allow deny reset
[[ $RC -eq 0 ]]
[[ "$(last_ttl)" == 3600 ]]

# Repeated ON still leaves the lifetime alone.
calls="$(wc -l < "$TMP/add-calls")"
run_case allow deny on
contains "ALREADY ON"
contains "remaining; expires"
[[ "$(wc -l < "$TMP/add-calls")" == "$calls" ]]

export MOCK_KEY_LOADED=no
run_case deny deny off
[[ -z "$(ls -A "$TMP/home/.config/luffy-arm/key-gates")" ]]

echo "fullpower layered-state regression tests: passed"
