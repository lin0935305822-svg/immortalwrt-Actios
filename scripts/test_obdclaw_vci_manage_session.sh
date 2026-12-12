#!/bin/sh
set -eu

root="${1:-.}"
manager_script="$root/files/usr/bin/obdclaw_vci_manage.sh"
[ -r "$manager_script" ] || { echo "VCI manager script is missing: $manager_script" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
mkdir -p "$tmp/sessions" "$tmp/jobs" "$tmp/proc"
cat >"$tmp/manager" <<'EOF'
#!/bin/sh
[ "${1:-}" != running ]
EOF
cat >"$tmp/binding" <<'EOF'
pair_device() { [ "$1" = AA:BB:CC:DD:EE:FF ]; }
connect_spp() { [ "$1" = AA:BB:CC:DD:EE:FF ]; }
EOF
cat >"$tmp/uci" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod 700 "$tmp/manager" "$tmp/uci"

session='session-no-expiry'
operation='vci-session-test'
job="$tmp/jobs/$operation"
mkdir "$job"
printf '%s\n' "$session" >"$job/session"
printf '%s\n' VCI_CONNECT_BT >"$job/action"
printf '%s\n' AA:BB:CC:DD:EE:FF >"$job/address"

run_worker() {
    printf '%s\n' "$1" >"$tmp/sessions/$session"
    rm -f "$job/result" "$job/result.tmp"
    OBDCLAW_VCI_JOB_ROOT="$tmp/jobs" \
    OBDCLAW_RUNTIME_HANDOFF="$tmp/runtime" \
    OBDCLAW_RFCOMM_SERVICE="$tmp/manager" \
    OBDCLAW_RFCOMM_LIBRARY="$tmp/binding" \
    OBDCLAW_VCI_GUARD="$tmp/guard" \
    OBDCLAW_PROC_ROOT="$tmp/proc" \
    OBDCLAW_RUNNER_SESSION_DIR="$tmp/sessions" \
    OBDCLAW_AUTH_CLOCK="$tmp/no-longer-used-clock" \
    OBDCLAW_AUTH_CLOCK_STATE="$tmp/no-longer-used-state" \
    PATH="$tmp:$PATH" sh "$manager_script" worker "$session" "$operation"
    grep -Fq '"ok":true' "$job/result"
    grep -Fq '"rfcomm0":"connected"' "$job/result"
}

# Zero is the retired expiry slot used by current sessions. Past and future
# legacy timestamps are also ignored while the session record still exists.
run_worker 0
run_worker 1700000000
run_worker 1900000000

rm -f "$tmp/sessions/$session"
rm -f "$job/result" "$job/result.tmp"
OBDCLAW_VCI_JOB_ROOT="$tmp/jobs" \
OBDCLAW_RUNTIME_HANDOFF="$tmp/runtime" \
OBDCLAW_RFCOMM_SERVICE="$tmp/manager" \
OBDCLAW_RFCOMM_LIBRARY="$tmp/binding" \
OBDCLAW_VCI_GUARD="$tmp/guard" \
OBDCLAW_PROC_ROOT="$tmp/proc" \
OBDCLAW_RUNNER_SESSION_DIR="$tmp/sessions" \
PATH="$tmp:$PATH" sh "$manager_script" worker "$session" "$operation"
grep -Fq '"error":"session-expired"' "$job/result"

echo 'VCI manager accepts non-expiring sessions and still requires a live session record.'
