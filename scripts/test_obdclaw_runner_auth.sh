#!/bin/sh
set -eu

root="${1:-.}"
runner="$root/files/www/cgi-bin/obdclaw-runner.cgi"
[ -x "$runner" ] || { echo "runner CGI is not executable: $runner" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
state="$tmp/state"
mkdir -p "$state"
clock="$tmp/auth-clock"
printf '#!/bin/sh\nprintf "1700000000\\n"\n' >"$clock"
chmod 700 "$clock"
device='0123456789abcdef0123456789abcdef'
printf '%s\n' "$device" >"$state/device_id"
mkdir -p "$state/phones"
authority="$root/files/usr/bin/obdclaw_phone_authority.sh"
openssl ecparam -name prime256v1 -genkey -noout -out "$tmp/phone-key.pem"
openssl pkey -in "$tmp/phone-key.pem" -pubout -outform DER -out "$tmp/phone-key.der"
public_key="$(base64 -w0 <"$tmp/phone-key.der" | sed 's/+/%2B/g; s|/|%2F|g; s/=/%3D/g')"
fingerprint="$(sha256sum "$tmp/phone-key.der" | awk '{print $1}')"
call() {
    body="$1"
    printf '%s' "$body" | REQUEST_METHOD=POST CONTENT_LENGTH="${#body}" \
        OBDCLAW_CONTROL_STATE_DIR="$state" \
        OBDCLAW_RUNNER_SESSION_DIR="$tmp/sessions" OBDCLAW_AUTH_CLOCK="$clock" \
        OBDCLAW_NATIVE_UI_FRAME_FILE="${TEST_NATIVE_FRAME:-$tmp/no-native-ui.json}" "$runner"
}
open_session() {
    challenge_response="$(call "fingerprint=$fingerprint&publicKeyBase64=$public_key&action=PHONE_CHALLENGE")"
    challenge="$(printf '%s' "$challenge_response" | sed -n 's/.*"challenge":"\([0-9a-f]*\)".*/\1/p')"
    [ "${#challenge}" -eq 48 ] || { printf 'challenge failed: %s\n' "$challenge_response" >&2; return 1; }
    printf 'OPEN|%s|%s|%s' "$device" "$fingerprint" "$challenge" |
        openssl dgst -sha256 -sign "$tmp/phone-key.pem" -out "$tmp/phone-signature.bin"
    signature="$(base64 -w0 <"$tmp/phone-signature.bin" | sed 's/+/%2B/g; s|/|%2F|g; s/=/%3D/g')"
    call "deviceId=$device&fingerprint=$fingerprint&challenge=$challenge&signatureBase64=$signature&action=OPEN_SESSION"
}

response="$(call "deviceId=$device&action=OPEN_SESSION")"
printf '%s' "$response" | grep -Fq '"error":"malformed-phone"'
mkdir -p "$tmp/no-od"
printf '#!/bin/sh\nexit 127\n' >"$tmp/no-od/od"
chmod 700 "$tmp/no-od/od"
challenge_response="$(PATH="$tmp/no-od:$PATH" call "fingerprint=$fingerprint&publicKeyBase64=$public_key&action=PHONE_CHALLENGE")"
challenge="$(printf '%s' "$challenge_response" | sed -n 's/.*"challenge":"\([0-9a-f]*\)".*/\1/p')"
[ "${#challenge}" -eq 48 ] || { printf 'challenge requires unavailable od: %s\n' "$challenge_response" >&2; exit 1; }
challenge_response="$(call "fingerprint=$fingerprint&publicKeyBase64=$public_key&action=PHONE_CHALLENGE")"
challenge="$(printf '%s' "$challenge_response" | sed -n 's/.*"challenge":"\([0-9a-f]*\)".*/\1/p')"
printf 'PAIR|%s|%s|%s' "$device" "$fingerprint" "$challenge" |
    openssl dgst -sha256 -sign "$tmp/phone-key.pem" -out "$tmp/phone-signature.bin"
signature="$(base64 -w0 <"$tmp/phone-signature.bin" | sed 's/+/%2B/g; s|/|%2F|g; s/=/%3D/g')"
response="$(call "fingerprint=$fingerprint&publicKeyBase64=$public_key&challenge=$challenge&signatureBase64=$signature&action=PHONE_PAIR_REQUEST")"
printf '%s' "$response" | grep -Fq '"phoneAuthorization":"pending"'
response="$(open_session)"
printf '%s' "$response" | grep -Fq '"error":"phone-approval-required"'
OBDCLAW_CONTROL_STATE_DIR="$state" OBDCLAW_RUNNER_SESSION_DIR="$tmp/sessions" \
    OBDCLAW_MOBILE_RESOURCE_DIR="$tmp/resources" OBDCLAW_AUTH_CLOCK="$clock" \
    "$authority" grant "$fingerprint" | grep -Fq 'phone-granted'
response="$(open_session)"
printf '%s' "$response" | grep -Fq '"ok":true'
session="$(printf '%s' "$response" | sed -n 's/.*"sessionId":"\([A-Za-z0-9_-]*\)".*/\1/p')"
[ -n "$session" ]

response="$(call "sessionId=$session&action=NEXT_FRAME")"
printf '%s' "$response" | grep -Fq 'null'

response="$(call "sessionId=$session&nativeFrameId=platform-status&shareSeq=1&shareType=0&nativeSelection=1&action=UI_SELECT")"
printf '%s' "$response" | grep -Fq '"error":"frame-already-replied"'

# Native frames can wait for a reply with a stable Runner seq. The CGI must
# attach a new local-session sequence to every delivery while keeping the
# native share sequence used by UI_SELECT.
native_frame="$tmp/native-ui.json"
printf '%s' '{"cmd":"UI_INIT","seq":1201,"payload":{"nativeFrameId":"runner-00000001-0000000000000001","source":"runner_native_share","nativePt":4,"shareSeq":0,"shareType":"PT_MSG","title":"AUTO SCAN","requiresNativeReply":true,"buttons":[{"mask":1,"text":"OK","key":1}]}}' >"$native_frame"
call_native() {
    body="$1"
    printf '%s' "$body" | REQUEST_METHOD=POST CONTENT_LENGTH="${#body}" \
        OBDCLAW_CONTROL_STATE_DIR="$state" \
        OBDCLAW_RUNNER_SESSION_DIR="$tmp/sessions" OBDCLAW_AUTH_CLOCK="$clock" \
        OBDCLAW_NATIVE_UI_FRAME_FILE="$native_frame" OBDCLAW_NATIVE_UI_REPLY_FILE="$tmp/native-ui-reply.json" "$runner"
}
response="$(call_native "sessionId=$session&action=NEXT_FRAME")"
printf '%s' "$response" | grep -Fq '"seq":1'
printf '%s' "$response" | grep -Fq '"shareSeq":0'
response="$(call_native "sessionId=$session&action=NEXT_FRAME")"
printf '%s' "$response" | grep -Fq 'null'
response="$(TEST_NATIVE_FRAME="$native_frame" open_session)"
second_session="$(printf '%s' "$response" | sed -n 's/.*"sessionId":"\([A-Za-z0-9_-]*\)".*/\1/p')"
[ -n "$second_session" ] && [ "$second_session" != "$session" ]
response="$(call_native "sessionId=$second_session&action=NEXT_FRAME")"
printf '%s' "$response" | grep -Fq 'null'
response="$(call_native "sessionId=$second_session&nativeFrameId=runner-00000001-0000000000000001&shareSeq=0&shareType=4&nativeSelection=1&action=UI_SELECT")"
printf '%s' "$response" | grep -Fq '"error":"frame-already-replied"'
response="$(call_native "sessionId=$session&nativeFrameId=runner-00000001-0000000000000001&shareSeq=0&shareType=4&nativeSelection=1&action=UI_SELECT")"
printf '%s' "$response" | grep -Fq '"ok":true'
grep -Fq '"nativeSelection":1' "$tmp/native-ui-reply.json"

response="$(call "deviceId=wrong-device&fingerprint=$fingerprint&challenge=000000000000000000000000000000000000000000000000&signatureBase64=AAAA&action=OPEN_SESSION")"
printf '%s' "$response" | grep -Fq '"error":"wrong-device"'

printf '#!/bin/sh\nprintf "1700001801\\n"\n' >"$clock"
response="$(call "sessionId=$session&action=STATUS")"
printf '%s' "$response" | grep -Fq '"ok":true'

challenge_response="$(call "fingerprint=$fingerprint&publicKeyBase64=$public_key&action=PHONE_CHALLENGE")"
challenge="$(printf '%s' "$challenge_response" | sed -n 's/.*"challenge":"\([0-9a-f]*\)".*/\1/p')"
printf 'OPEN|%s|%s|%s' "$device" "$fingerprint" "$challenge" |
    openssl dgst -sha256 -sign "$tmp/phone-key.pem" -out "$tmp/phone-signature.bin"
signature="$(base64 -w0 <"$tmp/phone-signature.bin" | sed 's/+/%2B/g; s|/|%2F|g; s/=/%3D/g')"
response="$(call "deviceId=$device&fingerprint=$fingerprint&challenge=$challenge&signatureBase64=$signature&action=OPEN_SESSION")"
printf '%s' "$response" | grep -Fq '"ok":true'
response="$(call "deviceId=$device&fingerprint=$fingerprint&challenge=$challenge&signatureBase64=$signature&action=OPEN_SESSION")"
printf '%s' "$response" | grep -Fq '"error":"invalid-phone-proof"'

OBDCLAW_CONTROL_STATE_DIR="$state" OBDCLAW_RUNNER_SESSION_DIR="$tmp/sessions" \
    OBDCLAW_MOBILE_RESOURCE_DIR="$tmp/resources" OBDCLAW_AUTH_CLOCK="$clock" \
    "$authority" revoke "$fingerprint" | grep -Fq 'phone-revoked'
response="$(call "sessionId=$session&action=STATUS")"
printf '%s' "$response" | grep -Fq '"error":"unknown-session"'
response="$(open_session)"
printf '%s' "$response" | grep -Fq '"error":"phone-approval-required"'

echo 'obdclaw runner phone authorization tests passed.'
