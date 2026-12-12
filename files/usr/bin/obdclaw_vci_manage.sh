#!/bin/sh
# Session-bound, serialized Bluetooth settings. Never emits a VCI/OBD packet.
set -eu
job_root="${OBDCLAW_VCI_JOB_ROOT:-/tmp/obdclaw-vci-settings}"
runtime="${OBDCLAW_RUNTIME_HANDOFF:-/tmp/obdclaw-runner}"
manager="${OBDCLAW_RFCOMM_SERVICE:-/etc/init.d/rfcomm_a30m}"
binding="${OBDCLAW_RFCOMM_LIBRARY:-/usr/bin/rfcomm_a30m_bind.sh}"
guard="${OBDCLAW_VCI_GUARD:-$runtime/bin/obdclaw_vci_radio_guard}"
proc_root="${OBDCLAW_PROC_ROOT:-/proc}"
safe() { case "$1" in ''|*[!A-Za-z0-9_-]*) return 1;; esac; [ "${#1}" -le 128 ]; }
mac_ok() { printf '%s' "$1" | grep -Eq '^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$'; }
busy() {
    for fd in "$proc_root"/[0-9]*/fd/*; do
        [ "$(readlink "$fd" 2>/dev/null || true)" != /dev/rfcomm0 ] || return 0
    done
    return 1
}
failure() { printf '{"ok":false,"error":"%s"}\n' "$1"; }
write_result() { printf '%s\n' "$1" >"$job/result.tmp"; mv "$job/result.tmp" "$job/result"; }
case "${1:-}" in
 available) [ -x "$guard" ] && [ "$(cat "${OBDCLAW_VCI_PROTOCOL_FILE:-$runtime/bin/../radio-lock-protocol}" 2>/dev/null || true)" = 1 ] && [ -r "$binding" ] && grep -q 'RFCOMM_A30M_LIBRARY_ONLY' "$binding" && [ -x "$manager" ] && command -v bluetoothctl >/dev/null && command -v sdptool >/dev/null && command -v rfcomm >/dev/null && command -v uci >/dev/null; exit $?;;
 poll)
    sid="${2:-}";op="${3:-}";safe "$sid" && safe "$op" || { failure invalid-operation; exit; }
    job="$job_root/$op"
    [ "$(cat "$job/session" 2>/dev/null || true)" = "$sid" ] || { failure unknown-operation; exit; }
    if [ -f "$job/result" ]; then cat "$job/result"; else printf '{"ok":true,"pending":true,"operationId":"%s"}\n' "$op"; fi
    exit;;
 start)
    sid="${2:-}";action="${3:-}";address="${4:-}"
    safe "$sid" || { failure invalid-session; exit; }
    case "$action" in VCI_DISCONNECT) ;; VCI_CONNECT_BT) mac_ok "$address" || { failure invalid-bt-address; exit; };; *) failure unsupported-action; exit;; esac
    "$0" available >/dev/null 2>&1 || { failure vci-management-unavailable; exit; }
    busy && { failure diagnosis-active; exit; }
    umask 077;mkdir -p "$job_root"
    if ! mkdir "$job_root/active" 2>/dev/null; then
        old="$(cat "$job_root/active/operation" 2>/dev/null || true)"
        safe "$old" || { failure vci-settings-busy;exit; }
        if [ ! -f "$job_root/$old/result" ]; then
            owner="$(cat "$job_root/$old/supervisor" 2>/dev/null || true)"
            case "$owner" in ''|*[!0-9]*) failure vci-settings-busy;exit;; esac
            if kill -0 "$owner" 2>/dev/null; then failure vci-settings-busy;exit;fi
            printf '{"ok":false,"error":"operation-interrupted"}\n' >"$job_root/$old/result"
        fi
        rm -f "$job_root/active/operation";rmdir "$job_root/active";mkdir "$job_root/active" || { failure vci-settings-busy;exit; }
    fi
    op="vci-$(date +%s)-$$";job="$job_root/$op";mkdir "$job"
    printf '%s\n' "$sid" >"$job/session";printf '%s\n' "$op" >"$job_root/active/operation"
    printf '%s\n' "$$" >"$job/supervisor"
    printf '%s\n' "$action" >"$job/action";printf '%s\n' "$address" >"$job/address"
    # CGI waits for no child; the guard owns a hard deadline and lifetime lock.
    ( trap '' HUP; exec /bin/sh "$0" supervise "$sid" "$op" ) </dev/null >"$job/log" 2>&1 &
    printf '%s\n' "$!" >"$job/supervisor"
    count=0
    for previous in $(ls -dt "$job_root"/vci-* 2>/dev/null); do
        count=$((count+1));[ "$count" -le 12 ] && continue
        [ -f "$previous/result" ] || continue
        name="${previous##*/}";safe "$name" || continue
        rm -f "$previous/session" "$previous/action" "$previous/address" "$previous/result" "$previous/log" "$previous/supervisor" "$previous/scan" "$previous/scan.error" "$previous/was-running"
        rmdir "$previous" 2>/dev/null || true
    done
    printf '{"ok":true,"pending":true,"operationId":"%s"}\n' "$op";exit;;
 supervise)
    sid="$2";op="$3";safe "$sid" && safe "$op" || exit 1;job="$job_root/$op"
    code=0;"$guard" /bin/sh "$0" worker "$sid" "$op" || code=$?
    if [ "$code" != 0 ] && [ "$(cat "$job/was-running" 2>/dev/null || true)" = 1 ] && [ "$(uci -q get bluetooth_a30m.settings.enabled 2>/dev/null || true)" != 0 ]; then
        "$manager" start >/dev/null 2>&1 || true
    fi
    if [ ! -f "$job/result" ]; then
        case "$code" in 75) reason=diagnosis-active;;124) reason=operation-timeout;;*) reason=vci-operation-failed;;esac
        write_result "$(failure "$reason")"
    fi
    exit;;
 worker) sid="$2";op="$3";safe "$sid" && safe "$op" || exit 1;job="$job_root/$op";;
 *) failure unsupported-action;exit;;
esac
[ "$(cat "$job/session")" = "$sid" ] || exit 1
session_root="${OBDCLAW_RUNNER_SESSION_DIR:-/tmp/obdclaw-runner-sessions}"
[ -r "$session_root/$sid" ] || { write_result "$(failure session-expired)";exit; }
# Phone Runner sessions have no time limit. The first session-file line is a
# retired expiry slot retained for the session file format; it is normally 0.
# Requiring it to be a future epoch made every VCI operation fail as expired.
busy && { write_result "$(failure diagnosis-active)";exit; }
action="$(cat "$job/action")";address="$(cat "$job/address")"
was_running=0;"$manager" running >/dev/null 2>&1 && was_running=1
printf '%s\n' "$was_running" >"$job/was-running"
restore_manager() { if [ "$was_running" = 1 ] && [ "$(uci -q get bluetooth_a30m.settings.enabled 2>/dev/null || true)" != 0 ]; then "$manager" start >/dev/null 2>&1 || true; fi; }
trap restore_manager EXIT
trap 'write_result "$(failure operation-interrupted)";exit 1' HUP INT TERM
if [ "$was_running" = 1 ]; then "$manager" stop >/dev/null 2>&1; fi
busy && { write_result "$(failure diagnosis-active)";exit; }
case "$action" in
 VCI_CONNECT_BT)
    mac_ok "$address" || { write_result "$(failure invalid-bt-address)";exit; }
    # An unreachable peer's repeated SDP attempts reproduced Wi-Fi beacon loss
    # on the physical board. Phone-owned settings use one explicit attempt;
    # even success must not restart a separate automatic retry loop. The
    # kernel RFCOMM binding survives without that userspace manager.
    uci set bluetooth_a30m.settings.enabled=0;uci commit bluetooth_a30m
    was_running=0;printf '0\n' >"$job/was-running"
    RFCOMM_A30M_LIBRARY_ONLY=1;export RFCOMM_A30M_LIBRARY_ONLY
    . "$binding"
    RFCOMM_DEV_INDEX=0;RFCOMM_NODE=/dev/rfcomm0;SCAN_TRANSPORT=bredr;SCAN_COMMAND='scan bredr';SPP_UUID='00001101-0000-1000-8000-00805f9b34fb'
    if pair_device "$address" && connect_spp "$address"; then
        uci set "bluetooth_a30m.settings.target_mac=$address";uci commit bluetooth_a30m
        write_result '{"ok":true,"pending":false,"rfcomm0":"connected"}'
    else write_result "$(failure pairing-or-sdp-connect-failed)";fi;;
 VCI_DISCONNECT)
    uci set bluetooth_a30m.settings.enabled=0;uci commit bluetooth_a30m
    "$manager" stop >/dev/null 2>&1;was_running=0
    write_result '{"ok":true,"pending":false,"rfcomm0":"disconnected"}';;
esac
