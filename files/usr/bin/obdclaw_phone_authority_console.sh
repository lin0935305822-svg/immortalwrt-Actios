#!/bin/sh
set -eu

TTY_INPUT="${OBDCLAW_PHONE_TTY_INPUT:-/dev/ttyGS0}"
TTY_OUTPUT="${OBDCLAW_PHONE_TTY_OUTPUT:-$TTY_INPUT}"
AUTHORITY="${OBDCLAW_PHONE_AUTHORITY:-/usr/bin/obdclaw_phone_authority.sh}"

emit() {
    printf '%s\r\n' "$1" >>"$TTY_OUTPUT"
}

valid_fingerprint() {
    case "$1" in *[!0-9a-f]*|'') return 1;; esac
    [ "${#1}" -eq 64 ]
}

handle_line() {
    line="$1"
    carriage_return="$(printf '\r')"
    case "$line" in *"$carriage_return") line="${line%"$carriage_return"}";; esac
    case "$line" in
        'phone list')
            "$AUTHORITY" list >>"$TTY_OUTPUT" 2>&1 || emit 'phone error: list-failed'
            ;;
        'phone grant '*)
            fingerprint="${line#phone grant }"
            valid_fingerprint "$fingerprint" || { emit 'phone error: invalid-fingerprint'; return; }
            "$AUTHORITY" grant "$fingerprint" >>"$TTY_OUTPUT" 2>&1 || emit 'phone error: grant-failed'
            ;;
        'phone revoke '*)
            fingerprint="${line#phone revoke }"
            valid_fingerprint "$fingerprint" || { emit 'phone error: invalid-fingerprint'; return; }
            "$AUTHORITY" revoke "$fingerprint" >>"$TTY_OUTPUT" 2>&1 || emit 'phone error: revoke-failed'
            ;;
        *) emit 'phone error: use phone list, phone grant <64-char-fingerprint>, or phone revoke <64-char-fingerprint>';;
    esac
}

[ -r "$TTY_INPUT" ] || { sleep 5; exit 1; }
while IFS= read -r line; do
    [ "${#line}" -le 96 ] || { emit 'phone error: command-too-long'; continue; }
    handle_line "$line"
done <"$TTY_INPUT"
