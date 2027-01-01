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

# Use the real CGI and starter with a controller that only records dispatch.
mkdir -p "$tmp/v2-candidates/registry" "$tmp/v2-candidates/obd-v7" "$tmp/v2-bin" "$tmp/v2-runtime/bin" \
    "$tmp/v2-runtime/vehicles/OBD/DG_OBD/V21.94" "$tmp/v2-runtime/tmp/mobile-resource"
printf '#!/bin/sh\nexit 0\n' >"$tmp/v2-candidates/launch_selected_vehicle_runner.sh"
chmod 700 "$tmp/v2-candidates/launch_selected_vehicle_runner.sh"
printf '%s\n' '{"vehicleVersionDir":"OBD/DG_OBD/V21.94"}' >"$tmp/v2-runtime/bundle_manifest.json"
printf '#!/bin/sh\nexit 1\n' >"$tmp/v2-runtime/bin/launch_real_package_runner.sh"
chmod 700 "$tmp/v2-runtime/bin/launch_real_package_runner.sh"
printf '%s\n' fixture >"$tmp/v2-runtime/vehicles/OBD/DG_OBD/V21.94/libscan.so"
sha="$(printf 'v2 fixture' | sha256sum | cut -d ' ' -f 1)"
so="$tmp/v2-candidates/obd-v7/OBD/OBD/V10.12/libscan.so"
license="$tmp/v2-candidates/obd-v7/OBD/OBD/V10.12/license.dat"
mkdir -p "$(dirname "$so")"
printf '%s\n' 'imported system SO' >"$so"
printf '%s\n' 'retained license' >"$license"
printf 'obdclaw.obd\n7\n3797458\n%s\n' "$sha" >"$tmp/v2-candidates/obd-v7/obd-v2.record"
chmod 400 "$tmp/v2-candidates/obd-v7/obd-v2.record"
so_sha="$(sha256sum "$so" | cut -d ' ' -f 1)"
license_sha="$(sha256sum "$license" | cut -d ' ' -f 1)"
checksum_text="$(printf '%s  OBD/OBD/V10.12/libscan.so\n%s  OBD/OBD/V10.12/license.dat\n%s  obd-v2.record\n' "$so_sha" "$license_sha" "$(sha256sum "$tmp/v2-candidates/obd-v7/obd-v2.record" | cut -d ' ' -f 1)")"
checksum_sha="$(printf '%s' "$checksum_text" | sha256sum | cut -d ' ' -f 1)"
printf '%s' "$checksum_text" >"$tmp/v2-candidates/obd-v7/checksums.sha256"
printf '%s\n' "$checksum_sha" >"$tmp/v2-candidates/obd-v7/verified.sha256"
chmod 600 "$tmp/v2-candidates/obd-v7/checksums.sha256" "$tmp/v2-candidates/obd-v7/verified.sha256"
printf 'obd-v7\nV10.12\nOBD/OBD/V10.12\nOBD/OBD/V10.12/EN_DATA.emdb\n%s\n%s\n' "$checksum_sha" "$so_sha" \
    >"$tmp/v2-candidates/registry/OBD"
chmod 600 "$tmp/v2-candidates/registry/OBD"
cat >"$tmp/v2-bin/stat" <<'EOF'
#!/bin/sh
# Emulate root ownership on non-root CI. Keep file permissions real.
if [ "$1" = -c ] && [ "$2" = '%u:%a' ] && [ "$3" = "$TEST_V2_REGISTRY" ]; then
    printf '0:%s\n' "$(/usr/bin/stat -c %a "$3")"
else
    exec /usr/bin/stat "$@"
fi
EOF
printf '#!/bin/sh\nprintf "rfcomm0: fixture channel 4 clean\\n"\n' >"$tmp/v2-bin/rfcomm"
cat >"$tmp/v2-bin/control" <<'EOF'
#!/bin/sh
set -eu
case "$1" in
    ready)
        [ "$#" -eq 6 ] && [ "$3" = obdclaw.obd ] && [ "$4" = 7 ]
        mode="$(/usr/bin/stat -c %a "$TEST_V2_REGISTRY")"
        [ "$mode" = 400 ] || [ "$mode" = 600 ];;
    start-v2|menu-verify-v2)
        [ "$#" -eq 7 ] && [ "$3" = obdclaw.obd ] && [ "$4" = 7 ]
        printf '%s\n' "$1" >>"$TEST_V2_DISPATCH"
        printf '{"ok":true,"pending":true}\n';;
    *) exit 1;;
esac
EOF
chmod 700 "$tmp/v2-bin/stat" "$tmp/v2-bin/rfcomm" "$tmp/v2-bin/control"
chmod 600 "$tmp/v2-bin/control"
call_v2() {
    OBDCLAW_DIAGNOSTIC_STARTER="$root/files/usr/bin/obdclaw_local_diagnostic_start.sh" \
    OBDCLAW_DIAGNOSTIC_BASE="$tmp/v2-runtime" OBDCLAW_VEHICLE_CANDIDATES="$tmp/v2-candidates" \
    OBDCLAW_EMDB_V2_CONTROLLER="$tmp/v2-bin/control" TEST_V2_DISPATCH="$tmp/v2-dispatch" \
    TEST_V2_REGISTRY="$tmp/v2-candidates/obd-v7/obd-v2.record" PATH="$tmp/v2-bin:$PATH" call "$1"
}
printf '%s\n' "$second_session" >"$tmp/v2-runtime/tmp/mobile-resource/active-session"
fields='packageId=OBD&expectedTarget=OBD%2FOBD&expectedVersion=V10.12&expectedResourcePath=OBD%2FOBD%2FV10.12%2FEN_DATA.emdb&assetPackageId=obdclaw.obd&resourceId=obd.mdb.en_data&cipherPath=OBD-v7.emdb&cipherSize=3797458'
v2="sessionId=$second_session&$fields&issueSerial=7&cipherSha256=$sha"
cat >"$tmp/route-starter" <<'EOF'
#!/bin/sh
set -eu
[ "$3" = obdclaw.europe.vw ]
printf '%s %s %s\n' "$1" "$OBDCLAW_V2_ENTRY" "$OBDCLAW_V2_SOURCE_VERSION"
EOF
chmod 700 "$tmp/route-starter"
vw_form="sessionId=$second_session&packageId=VW&expectedTarget=Europe%2FVW&expectedVersion=V10.12&expectedResourcePath=Europe%2FVW%2FV10.12%2FEN_DATA.emdb&assetPackageId=obdclaw.europe.vw&resourceId=vehicle.europe.vw.mdb.en_data&cipherPath=Europe%2FVW%2FV10.12%2FEN_DATA.emdb&cipherSize=1024&issueSerial=1&cipherSha256=$sha"
for entry in DG_AUDI DG_VW; do
    route="$vw_form&entry=Europe%2F$entry&sourceVersion=V15.60"
    response="$(OBDCLAW_DIAGNOSTIC_STARTER="$tmp/route-starter" call "$route&action=START_PACKAGE_V2")"
    printf '%s' "$response" | grep -Fq "start-v2 Europe/$entry V15.60"
    response="$(OBDCLAW_DIAGNOSTIC_STARTER="$tmp/route-starter" call "$route&action=START_MENU_VERIFY_V2")"
    printf '%s' "$response" | grep -Fq "menu-verify-v2 Europe/$entry V15.60"
done
for invalid in '' 'entry=Europe%2FDG_AUDI' 'entry=Europe%2FDG_SEAT&sourceVersion=V15.60' \
    'entry=Europe%2FDG_AUDI&sourceVersion=V10.12' 'entry=Europe%2FDG_AUDI&entry=Europe%2FDG_VW&sourceVersion=V15.60' \
    'entry=Europe%2FDG_VW&sourceVersion=V15.60&sourceVersion=V15.60'; do
    response="$(call "$vw_form&$invalid&action=START_PACKAGE_V2")"
    printf '%s' "$response" | grep -Fq '"error":"invalid-v2-selection"'
done
response="$(call_v2 "sessionId=$second_session&action=PACKAGE_LIST")"
printf '%s' "$response" | grep -Fq '"id":"DG_OBD"'
case "$response" in *'"resourceIdentity"'*) exit 1;; esac
response="$(call_v2 "$v2&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"error":"v2-start-unavailable"'
chmod 700 "$tmp/v2-bin/control"
response="$(call_v2 "sessionId=$second_session&action=PACKAGE_LIST")"
printf '%s' "$response" | grep -Fq "\"resourceIdentity\":{\"formatVersion\":2,\"packageId\":\"obdclaw.obd\",\"resourceId\":\"obd.mdb.en_data\",\"issueSerial\":7,\"size\":3797458,\"sha256\":\"$sha\"}"
response="$(call_v2 "$v2&issueSerial=7&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"error":"invalid-v2-selection"'
response="$(call_v2 "sessionId=$second_session&$fields&issueSerial=6&cipherSha256=$sha&action=START_PACKAGE_V2")"
printf '%s' "$response" | grep -Fq '"error":"package-selection-changed"'
wrong_sha="$(printf 'wrong snapshot' | sha256sum | cut -d ' ' -f 1)"
response="$(call_v2 "sessionId=$second_session&$fields&issueSerial=7&cipherSha256=$wrong_sha&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"error":"package-selection-changed"'
response="$(call_v2 "sessionId=$session&$fields&issueSerial=7&cipherSha256=$sha&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"error":"stale-session"'
response="$(call_v2 "sessionId=$second_session&packageId=OBD&action=START_PACKAGE")"
printf '%s' "$response" | grep -Fq '"error":"v2-selection-required"'
[ ! -e "$tmp/v2-dispatch" ]
response="$(call_v2 "$v2&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"pending":true'
[ "$(cat "$tmp/v2-dispatch")" = menu-verify-v2 ]
cp "$tmp/v2-candidates/registry/OBD" "$tmp/v2-registry-backup"
sed '6s/.*/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/' \
    "$tmp/v2-registry-backup" >"$tmp/v2-candidates/registry/OBD"
response="$(call_v2 "$v2&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"error":"v2-start-unavailable"'
[ "$(wc -l <"$tmp/v2-dispatch")" -eq 1 ]
cp "$tmp/v2-registry-backup" "$tmp/v2-candidates/registry/OBD"
chmod 644 "$tmp/v2-candidates/obd-v7/obd-v2.record"
response="$(call_v2 "$v2&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"error":"v2-start-unavailable"'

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
response="$(call_v2 "$v2&action=START_MENU_VERIFY_V2")"
printf '%s' "$response" | grep -Fq '"error":"unknown-session"'
[ "$(wc -l <"$tmp/v2-dispatch")" -eq 1 ]
response="$(open_session)"
printf '%s' "$response" | grep -Fq '"error":"phone-approval-required"'

echo 'obdclaw runner phone authorization tests passed.'
