#!/bin/sh
set -eu

root="${1:-.}"
console="$root/files/usr/bin/obdclaw_phone_authority_console.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT HUP INT TERM

cat >"$tmp/authority" <<'MOCK'
#!/bin/sh
printf '%s %s\n' "$1" "${2:-}" >>"$CALLS"
case "$1" in list) echo 'phone pending fingerprint=fixture';; esac
MOCK
chmod 700 "$tmp/authority"
fingerprint=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
printf 'phone list\r\nphone grant %s\r\nphone revoke %s\r\nphone grant bad\r\nphone grant $(touch %s)\r\n' \
    "$fingerprint" "$fingerprint" "$tmp/injected" >"$tmp/input"
CALLS="$tmp/calls" OBDCLAW_PHONE_AUTHORITY="$tmp/authority" \
    OBDCLAW_PHONE_TTY_INPUT="$tmp/input" OBDCLAW_PHONE_TTY_OUTPUT="$tmp/output" \
    "$console"

grep -Fxq 'list ' "$tmp/calls"
grep -Fxq "grant $fingerprint" "$tmp/calls"
grep -Fxq "revoke $fingerprint" "$tmp/calls"
[ "$(wc -l <"$tmp/calls")" -eq 3 ]
[ ! -e "$tmp/injected" ]
grep -Fq 'phone error: invalid-fingerprint' "$tmp/output"
grep -Fq 'phone pending fingerprint=fixture' "$tmp/output"

echo 'SVCI USB phone authority console tests passed.'
