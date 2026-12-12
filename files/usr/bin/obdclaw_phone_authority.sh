#!/bin/sh
set -eu
umask 077

state="${OBDCLAW_CONTROL_STATE_DIR:-/overlay/obdclaw/local-control}"
pending="$state/phone-pending"
trusted="$state/phones"
sessions="${OBDCLAW_RUNNER_SESSION_DIR:-/tmp/obdclaw-runner-sessions}"
resources="${OBDCLAW_MOBILE_RESOURCE_DIR:-/tmp/obdclaw-runner/tmp/mobile-resource}"
auth_clock="${OBDCLAW_AUTH_CLOCK:-/usr/bin/obdclaw_auth_clock}"

valid_fingerprint() {
    case "$1" in *[!0-9a-f]*|'') return 1;; esac
    [ "${#1}" -eq 64 ]
}

action="${1:-}"
fingerprint="${2:-}"
case "$action" in
    list)
        for group in pending trusted; do
            dir="$pending"; [ "$group" != trusted ] || dir="$trusted"
            [ ! -d "$dir" ] || for key in "$dir"/*.pem; do
                [ -f "$key" ] || continue
                printf 'phone %s fingerprint=%s\n' "$group" "${key##*/}" | sed 's/\.pem$//'
            done
        done
        exit 0
        ;;
    grant|revoke) ;;
    *) echo 'usage: obdclaw_phone_authority.sh list|grant|revoke <sha256>' >&2; exit 2;;
esac
valid_fingerprint "$fingerprint" || { echo 'invalid-phone-fingerprint'; exit 1; }

if [ "$action" = grant ]; then
    source="$pending/$fingerprint.pem"
    [ -s "$source" ] || { echo 'phone-pairing-not-pending'; exit 1; }
    created_file="$pending/$fingerprint.created"
    created="$(cat "$created_file" 2>/dev/null || true)"
    now="$("$auth_clock" 2>/dev/null || true)"
    case "$created:$now" in *[!0-9:]*|:*) echo 'phone-pairing-expired'; exit 1;; esac
    [ "$now" -ge "$created" ] && [ "$((now - created))" -le 300 ] || {
        rm -f "$source" "$created_file"
        echo 'phone-pairing-expired'
        exit 1
    }
    mkdir -p "$trusted"
    target="$trusted/$fingerprint.pem"
    [ ! -e "$target" ] || { echo 'phone-already-authorized'; exit 1; }
    tmp="$target.tmp.$$"
    cp "$source" "$tmp"
    chmod 600 "$tmp"
    mv "$tmp" "$target"
    rm -f "$source" "$created_file"
    echo "phone-granted fingerprint=$fingerprint"
    exit 0
fi

target="$trusted/$fingerprint.pem"
[ -e "$target" ] || { echo 'phone-not-authorized'; exit 1; }
rm -f "$target"
# Removing the session files makes their Runner supervisors terminate on the
# next active-session check. No vehicle command is sent by this revocation.
for session in "$sessions"/*; do
    [ -f "$session" ] || continue
    owner="$(sed -n '10p' "$session" 2>/dev/null || true)"
    [ "$owner" = "$fingerprint" ] || continue
    session_id="${session##*/}"
    rm -f "$session"
    if [ "$(cat "$resources/active-session" 2>/dev/null || true)" = "$session_id" ]; then
        rm -f "$resources/active-session" "$resources/request" "$resources/response"
    fi
done
echo "phone-revoked fingerprint=$fingerprint"
