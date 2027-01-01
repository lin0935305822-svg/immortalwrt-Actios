#!/bin/sh
# Local-only Runner boundary. TLS-pinned APK enrollment establishes the
# phone -> 410 trust path; UI frames and controls stay on that LAN link.
set -eu
umask 077

# Optional native transport accelerator; canonical validation remains here.
fast_helper="${OBDCLAW_UI_FAST_HELPER:-/usr/bin/obdclaw_ui_fast}"
if [ "${OBDCLAW_FAST_DISABLE:-0}" != 1 ] && [ -x "$fast_helper" ]; then
    exec "$fast_helper" "$0"
fi

STATE_DIR="${OBDCLAW_CONTROL_STATE_DIR:-/overlay/obdclaw/local-control}"
DEVICE_ID_FILE="$STATE_DIR/device_id"
SESSION_DIR="${OBDCLAW_RUNNER_SESSION_DIR:-/tmp/obdclaw-runner-sessions}"
PHONE_PENDING_DIR="$STATE_DIR/phone-pending"
PHONE_TRUSTED_DIR="$STATE_DIR/phones"
PHONE_CHALLENGE_DIR="${OBDCLAW_PHONE_CHALLENGE_DIR:-/tmp/obdclaw-phone-challenges}"
AUTH_CLOCK="${OBDCLAW_AUTH_CLOCK:-/usr/bin/obdclaw_auth_clock}"
# The packaged Runner normally writes under /usr/share. A verified sidecar
# launched from /tmp uses its own handoff directory; follow it when present so
# the APK cannot receive a stale frame from a previous runtime.
if [ -n "${OBDCLAW_RUNNER_TMP_DIR:-}" ]; then
    RUNNER_TMP_DIR="$OBDCLAW_RUNNER_TMP_DIR"
elif [ -d /tmp/obdclaw-runner/tmp ]; then
    RUNNER_TMP_DIR=/tmp/obdclaw-runner/tmp
else
    RUNNER_TMP_DIR=/tmp/obdclaw-runner/tmp
fi
NATIVE_FRAME_FILE="${OBDCLAW_NATIVE_UI_FRAME_FILE:-$RUNNER_TMP_DIR/native-ui.json}"
NATIVE_REPLY_FILE="${OBDCLAW_NATIVE_UI_REPLY_FILE:-$RUNNER_TMP_DIR/native-ui-reply.json}"
MOBILE_RESOURCE_DIR="${OBDCLAW_MOBILE_RESOURCE_DIR:-$RUNNER_TMP_DIR/mobile-resource}"
MAX_REQUEST_BODY=6000000
MAX_NATIVE_FRAME=131072
. "$(dirname "$0")/obdclaw-ui-contract.sh"
MAX_NATIVE_FRAME="$UI_MAX_FRAME_BYTES"
error_400() { printf 'Status: 400 Bad Request\r\n'; reply "{\"ok\":false,\"error\":\"$1\"}"; }

lock_dir=""
frame_snapshot_file=""
frame_validation_file=""
UI_JSON_PROJECTION="${OBDCLAW_UI_JSON_PROJECTION:-/usr/bin/obdclaw_ui_json_projection}"
extra_file=""
auth_tmp=""
proof_tmp=""
session_id=""

reply() { printf 'Content-Type: application/json\r\nCache-Control: no-store\r\n\r\n%s\n' "$1"; exit 0; }
safe_id() { case "$1" in ''|*[!A-Za-z0-9_-]*) return 1;; esac; [ "${#1}" -le 128 ]; }
safe_relative() { case "$1" in ''|/*|*..*|*[!A-Za-z0-9_./+-]*) return 1;; esac; [ "${#1}" -le 256 ]; }
safe_share_type() { case "$1" in ''|*[!A-Za-z0-9_]*) return 1;; esac; [ "${#1}" -le 64 ]; }
safe_resource_path() { case "$1" in ''|*..*|*[!A-Za-z0-9_.-]*) return 1;; esac; [ "${#1}" -le 128 ]; }
safe_base64() { case "$1" in ''|*[!A-Za-z0-9+/=]*) return 1;; esac; [ "$((${#1} % 4))" -eq 0 ] && [ "${#1}" -le 360000 ]; }
decode_base64() {
    if command -v base64 >/dev/null 2>&1; then base64 -d
    else openssl base64 -d -A
    fi
}
valid_number() { case "$1" in ''|*[!0-9]*) return 1;; esac; return 0; }
valid_hash() { case "$1" in *[!0-9A-Fa-f]*|'') return 1;; esac; [ "${#1}" -eq 64 ]; }
valid_fingerprint() { case "$1" in *[!0-9a-f]*|'') return 1;; esac; [ "${#1}" -eq 64 ]; }
auth_now() { "$AUTH_CLOCK" 2>/dev/null; }
form_field() {
    field_value=""
    case "&$body&" in
        *"&$1="*) field_value="${body#*"$1="}"; field_value="${field_value%%&*}"; field_value="$(url_decode "$field_value")"; return 0;;
    esac
    return 1
}
unique_form_field() {
    case "&$body&" in
        *"&$1="*"&$1="*) return 1;;
    esac
    form_field "$1"
}
load_phone_key() {
    phone_public_b64="$1"; phone_fingerprint="$2"
    valid_fingerprint "$phone_fingerprint" && safe_base64 "$phone_public_b64" || return 1
    auth_tmp="$(mktemp "$SESSION_DIR/.phone-key.XXXXXX")" || return 1
    printf '%s' "$phone_public_b64" | decode_base64 >"$auth_tmp.der" 2>/dev/null || return 1
    openssl pkey -pubin -inform DER -in "$auth_tmp.der" -out "$auth_tmp.pem" >/dev/null 2>&1 || return 1
    openssl pkey -pubin -in "$auth_tmp.pem" -text -noout 2>/dev/null | grep -Fq 'prime256v1' || return 1
    computed_fingerprint="$(sha256sum "$auth_tmp.der" | awk '{print $1}')"
    [ "$computed_fingerprint" = "$phone_fingerprint" ] || return 1
    return 0
}
verify_phone_proof() {
    proof_key="$1"; proof_challenge="$2"; proof_signature_b64="$3"; proof_context="$4"
    safe_id "$proof_challenge" && safe_base64 "$proof_signature_b64" || return 1
    challenge_file="$PHONE_CHALLENGE_DIR/$phone_fingerprint"
    [ -r "$challenge_file" ] || return 1
    {
        IFS= read -r stored_challenge || return 1
        IFS= read -r created || return 1
    } <"$challenge_file"
    [ "$stored_challenge" = "$proof_challenge" ] || return 1
    valid_number "$created" || return 1
    now="$(auth_now)"; valid_number "$now" || return 1
    [ "$now" -ge "$created" ] && [ "$((now - created))" -le 120 ] || return 1
    proof_tmp="$(mktemp "$SESSION_DIR/.phone-proof.XXXXXX")" || return 1
    printf '%s' "$proof_signature_b64" | decode_base64 >"$proof_tmp.sig" 2>/dev/null || return 1
    printf '%s|%s|%s|%s' "$proof_context" "$(cat "$DEVICE_ID_FILE")" "$phone_fingerprint" "$proof_challenge" >"$proof_tmp.message"
    openssl dgst -sha256 -verify "$proof_key" -signature "$proof_tmp.sig" "$proof_tmp.message" >/dev/null 2>&1 || return 1
    rm -f "$challenge_file"
    return 0
}
url_hex_digit() {
    case "$1" in
        0) printf 0;; 1) printf 1;; 2) printf 2;; 3) printf 3;;
        4) printf 4;; 5) printf 5;; 6) printf 6;; 7) printf 7;;
        8) printf 8;; 9) printf 9;; A|a) printf 10;; B|b) printf 11;;
        C|c) printf 12;; D|d) printf 13;; E|e) printf 14;; F|f) printf 15;;
        *) return 1;;
    esac
}
url_decode() {
    # Android form encoding escapes Base64 '+' '/' and '='.  Decode bytes
    # with POSIX shell arithmetic so this also works with BusyBox ash, whose
    # printf does not implement the non-portable \\xHH extension.
    input="$1"
    while [ -n "$input" ]; do
        char="${input%${input#?}}"
        input="${input#?}"
        if [ "$char" = '%' ] && [ "${#input}" -ge 2 ]; then
            first="${input%${input#?}}"
            rest="${input#?}"
            second="${rest%${rest#?}}"
            if first_value="$(url_hex_digit "$first")" && second_value="$(url_hex_digit "$second")"; then
                byte_value=$((first_value * 16 + second_value))
                octal_value="$(printf '%03o' "$byte_value")"
                printf "\\$octal_value"
                input="${rest#?}"
                continue
            fi
        fi
        [ "$char" = '+' ] && char=' '
        printf '%s' "$char"
    done
}
new_session_id() {
    if [ -r /proc/sys/kernel/random/uuid ]; then
        tr -d '-' </proc/sys/kernel/random/uuid
        return
    fi
    # Keeps host-side CGI regression tests runnable without weakening OpenWrt's
    # normal kernel UUID path.
    openssl rand -hex 16 2>/dev/null
}

wifi_state() { ubus call network.interface.wifi_sta status 2>/dev/null | grep -q '"up": true' && printf up || printf down; }
# Kernel-owned RFCOMM bindings report `clean` after the userspace binder hands
# the DLC to the broker.  That is an established link, not a disconnect.
rfcomm_state() { rfcomm -a 2>/dev/null | grep -Eq 'rfcomm0:.*(connected|clean)' && printf connected || printf disconnected; }
runner_health() {
    runner_alive=false; frame_fresh=false; frame_age=null; exit_signal=null
    health_state="${OBDCLAW_RUNNER_STATE_FILE:-$NATIVE_FRAME_FILE.state}"
    [ -r "$health_state" ] || return 0
    {
        IFS= read -r health_pid && IFS= read -r health_start &&
        IFS= read -r health_boot && IFS= read -r health_session &&
        IFS= read -r health_frame && IFS= read -r health_time &&
        IFS= read -r health_status || return 0
        IFS= read -r health_exit || true
        IFS= read -r signal_record || signal_record=""
    } <"$health_state"
    valid_number "$health_pid" && valid_number "$health_start" && valid_number "$health_time" || return 0
    IFS= read -r current_boot </proc/sys/kernel/random/boot_id
    [ "$health_boot" = "$current_boot" ] && [ "$health_session" = "$session_id" ] || return 0
    if valid_number "$signal_record" && [ "$signal_record" -le 64 ]; then exit_signal="$signal_record"; fi
    if [ "$health_status" = running ] && [ -r "/proc/$health_pid/stat" ]; then
        IFS= read -r process_record <"/proc/$health_pid/stat" || return 0
        process_fields="${process_record##*) }"
        set -- $process_fields
        process_state="${1:-}"; current_start="${20:-}"
        [ "$current_start" != "$health_start" ] || [ "$process_state" = Z ] || runner_alive=true
    fi
    read -r uptime_value uptime_rest </proc/uptime
    uptime_whole="${uptime_value%%.*}"; uptime_fraction="${uptime_value#*.}000"
    uptime_milli="1${uptime_fraction%"${uptime_fraction#???}"}"
    uptime_ms=$((uptime_whole * 1000 + uptime_milli - 1000))
    if valid_number "$uptime_ms" && [ "$uptime_ms" -ge "$health_time" ]; then frame_age=$((uptime_ms-health_time)); fi
    if [ "$runner_alive" = true ] && [ -s "$NATIVE_FRAME_FILE" ]; then
        frame_fresh=null # Producer may be atomically publishing its next frame/state pair.
        file_id="$(sed -n 's/.*"nativeFrameId":"\([A-Za-z0-9_-]*\)".*/\1/p' "$NATIVE_FRAME_FILE" | head -n 1)"
        [ "$file_id" != "$health_frame" ] || frame_fresh=true
    fi
}
status_reply() {
    runner_health
    program_root="${OBDCLAW_RUNTIME_ROOT:-/overlay/obdclaw/runtime}"
    runtime_installed=false; blocker=runtime-missing
    [ ! -s "$program_root/current/checksums.sha256" ] || runtime_installed=true
    radio="$(rfcomm_state)"
    if [ "$runtime_installed" = true ]; then
        blocker=runner-stopped
        [ "$radio" = connected ] || blocker=vci-disconnected
    fi
    [ "${phone_authorization:-authorized}" != pending ] || blocker=phone-approval-required
    [ "$runner_alive" != true ] || blocker=none
    vci_helper="${OBDCLAW_VCI_MANAGER:-/usr/bin/obdclaw_vci_manage.sh}"
    vci_management=false
    if [ -x "$vci_helper" ] && "$vci_helper" available >/dev/null 2>&1; then vci_management=true;fi
    saved_vci="$(uci -q get bluetooth_a30m.settings.target_mac 2>/dev/null || true)"
    case "$saved_vci" in ??:??:??:??:??:??) ;; *) saved_vci="";; esac
    case "$saved_vci" in *[!0-9A-Fa-f:]*) saved_vci="";; esac
    printf '{"ok":true,"sessionId":"%s","wifiSta":"%s","rfcomm0":"%s","runnerAlive":%s,"nativeFrameFresh":%s,"lastNativeFrameAgeMs":%s,"runnerExitSignal":%s,"runtimeInstalled":%s,"runtimeBlocker":"%s","vciManagement":%s,"mdnsAdvertised":false,"vciTargetAddress":"%s","phoneFingerprint":"%s","phoneAuthorization":"%s"}' \
        "$1" "$(wifi_state)" "$radio" "$runner_alive" "$frame_fresh" "$frame_age" "$exit_signal" "$runtime_installed" "$blocker" "$vci_management" "$saved_vci" "$phone_fingerprint" "${phone_authorization:-authorized}"
}


release_session_lock() {
    [ -z "$frame_snapshot_file" ] || rm -f "$frame_snapshot_file"
    [ -z "$frame_validation_file" ] || rm -f "$frame_validation_file"
    [ -z "$extra_file" ] || rm -f "$extra_file"
    [ -z "$auth_tmp" ] || rm -f "$auth_tmp" "$auth_tmp.der" "$auth_tmp.pem" "$auth_tmp.sig" "$auth_tmp.message"
    [ -z "$proof_tmp" ] || rm -f "$proof_tmp" "$proof_tmp.sig" "$proof_tmp.message"
    if [ -n "$lock_dir" ]; then
        rmdir "$lock_dir" 2>/dev/null || true
        lock_dir=""
    fi
}
trap release_session_lock EXIT HUP INT TERM

acquire_session_lock() {
    mkdir -p "$SESSION_DIR/.locks"
    lock_dir="$SESSION_DIR/.locks/$1"
    attempts=0
    until mkdir "$lock_dir" 2>/dev/null; do
        # UI replies and starts must get a turn among the phone's continuous
        # status and resource polls. A failed mkdir has run no action.
        case "$action" in
            UI_SELECT|ACK_FRAME|START_PACKAGE|START_MENU_VERIFY|START_PACKAGE_V2|START_MENU_VERIFY_V2|RESOURCE_REPLY) ;;
            *) lock_dir=""; reply '{"ok":false,"error":"session-busy"}';;
        esac
        attempts=$((attempts + 1))
        [ "$attempts" -lt 3 ] || { lock_dir=""; reply '{"ok":false,"error":"session-busy"}'; }
        # BusyBox on this image rejects fractional sleep. With set -e that
        # used to exit before HTTP headers, leaving the phone to time out.
        sleep 1
    done
}

# Session files are rewritten atomically while the matching lock directory is
# held. Fields after sequence bind one delivered native frame to one reply.
write_session() {
    session_tmp="${session_file}.tmp.$$"
    printf '%s\n%s\n%s\n%s\n%s\n%s\n%s\n%s\n%s\n%s\n' \
        0 "$sequence" "$frame_id" "$frame_share_seq" \
        "$frame_share_type" "$frame_native_type" "$frame_hash" "$frame_replied" "${frame_delivered:-1}" "$phone_fingerprint" >"$session_tmp"
    chmod 0600 "$session_tmp" && mv "$session_tmp" "$session_file" || {
        rm -f "$session_tmp"
        reply '{"ok":false,"error":"session-write-failed"}'
    }
}

read_session() {
    {
        # Keep the retired timestamp slot for the native transport file layout.
        IFS= read -r reserved || true; IFS= read -r sequence || true
        IFS= read -r frame_id || true; IFS= read -r frame_share_seq || true
        IFS= read -r frame_share_type || true; IFS= read -r frame_native_type || true
        IFS= read -r frame_hash || true; IFS= read -r frame_replied || true
        IFS= read -r frame_delivered || true; IFS= read -r phone_fingerprint || true
    } <"$session_file"
    frame_delivered="${frame_delivered:-1}"
    valid_number "$sequence" &&
        valid_number "$frame_share_seq" && valid_number "$frame_share_type" &&
        { [ "$frame_replied" = 0 ] || [ "$frame_replied" = 1 ]; } ||
        reply '{"ok":false,"error":"invalid-session"}'
}

# Capture metadata and a content hash at delivery time. UI_SELECT is accepted
# only while this exact native frame is still current.
capture_native_frame() {
    [ -s "$NATIVE_FRAME_FILE" ] || return 1
    [ -z "$frame_snapshot_file" ] || rm -f "$frame_snapshot_file"
    frame_snapshot_file="$(mktemp "$SESSION_DIR/.native-frame.XXXXXX")" || return 1
    cat "$NATIVE_FRAME_FILE" >"$frame_snapshot_file" || return 1
    frame_size="$(wc -c <"$frame_snapshot_file" 2>/dev/null || true)"
    valid_number "$frame_size" && [ "$frame_size" -gt 1 ] || error_400 invalid-native-frame
    [ "$frame_size" -le "$MAX_NATIVE_FRAME" ] || error_400 native-frame-too-large
    [ -z "$frame_validation_file" ] || rm -f "$frame_validation_file"
    frame_validation_file="$(mktemp "$SESSION_DIR/.native-validation.XXXXXX")" || return 1
    # The helper validates the complete document before projecting display-only
    # CDS fields. AWK remains the control authority; unknown input falls back.
    if ! { [ -x "$UI_JSON_PROJECTION" ] && "$UI_JSON_PROJECTION" <"$frame_snapshot_file" >"$frame_validation_file" && [ -s "$frame_validation_file" ]; }; then
        cat "$frame_snapshot_file" >"$frame_validation_file" || return 1
    fi
    metadata="$(LC_ALL=C awk -v mode=metadata -f "$(dirname "$0")/obdclaw-ui-json.awk" "$frame_validation_file")" || error_400 invalid-native-frame
    {
        IFS= read -r frame_id; IFS= read -r frame_share_seq
        IFS= read -r frame_share_type; IFS= read -r frame_native_type
    } <<SVCI_NATIVE_METADATA
$metadata
SVCI_NATIVE_METADATA
    expected_type="$(expected_native_type "$frame_native_type")" || error_400 native-type-mismatch
    [ "$frame_share_type" = "$expected_type" ] || error_400 native-type-mismatch
    frame_hash="$(sha256sum "$frame_snapshot_file" | awk '{print $1}')"
    safe_id "$frame_id" && valid_number "$frame_share_seq" && valid_number "$frame_share_type" &&
        safe_share_type "$frame_native_type" && valid_hash "$frame_hash" || return 1
    [ "$(sha256sum "$NATIVE_FRAME_FILE" | awk '{print $1}')" = "$frame_hash" ] || return 1
    return 0
}

read_mobile_resource_request() {
    resource_request="$MOBILE_RESOURCE_DIR/request"
    [ -r "$resource_request" ] || return 1
    resource_session="$(sed -n '1p' "$resource_request")"
    resource_request_id="$(sed -n '2p' "$resource_request")"
    resource_path="$(sed -n '3p' "$resource_request")"
    resource_block_index="$(sed -n '4p' "$resource_request")"
    resource_max_blocks="$(sed -n '5p' "$resource_request")";resource_max_blocks="${resource_max_blocks:-1}"
    resource_prefetch_hint="$(sed -n '6p' "$resource_request")"
    resource_hint_json=""
    if [ -n "$resource_prefetch_hint" ]; then
        case "$resource_prefetch_hint" in *[!0-9,]*) return 1;; esac
        resource_hint_count=1;resource_hint_tail="$resource_prefetch_hint";resource_hint_seen=""
        while [ "${resource_hint_tail#*,}" != "$resource_hint_tail" ]; do resource_hint_count=$((resource_hint_count+1));resource_hint_tail="${resource_hint_tail#*,}";done
        [ "$resource_hint_count" -eq "$resource_max_blocks" ] && [ "$resource_hint_count" -le 64 ] || return 1
        if [ "$resource_hint_count" -le 4 ]; then [ "${resource_prefetch_hint%%,*}" = "$resource_block_index" ] || return 1; fi
        old_ifs="$IFS";IFS=,;set -- $resource_prefetch_hint;IFS="$old_ifs"
        [ "$#" -eq "$resource_hint_count" ] || return 1
        resource_hint_position=0
        for resource_hint_item do
            valid_number "$resource_hint_item" || return 1
            case ",$resource_hint_seen," in *",$resource_hint_item,"*) return 1;; esac
            if [ "$resource_hint_count" -gt 4 ] && [ "$resource_hint_item" -ne "$resource_hint_position" ]; then return 1; fi
            resource_hint_seen="${resource_hint_seen:+$resource_hint_seen,}$resource_hint_item"
            resource_hint_position=$((resource_hint_position+1))
        done
        resource_hint_json=",\"prefetchHint\":[${resource_prefetch_hint}]"
    fi
    safe_id "$resource_session" && valid_number "$resource_request_id" &&
        safe_resource_path "$resource_path" && valid_number "$resource_block_index" &&
        valid_number "$resource_max_blocks" && [ "$resource_max_blocks" -ge 1 ] && [ "$resource_max_blocks" -le 64 ]
}

[ "${REQUEST_METHOD:-}" = POST ] || reply '{"ok":false,"error":"method-not-allowed"}'
content_length="${CONTENT_LENGTH:-0}"
valid_number "$content_length" || reply '{"ok":false,"error":"invalid-length"}'
[ "$content_length" -le "$MAX_REQUEST_BODY" ] || reply '{"ok":false,"error":"body-too-large"}'
body="$(head -c "$content_length" 2>/dev/null)"
if [ "$content_length" -gt 98304 ] &&
    { [ "${OBDCLAW_FAST_DISABLE:-0}" = 1 ] || [ ! -x "$fast_helper" ]; }; then
    reply '{"ok":false,"error":"native-resource-helper-required"}'
fi

action="${body##*&action=}"
if [ "$action" = PHONE_CHALLENGE ]; then
    form_field fingerprint && requested_fingerprint="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    form_field publicKeyBase64 && requested_public_key="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    valid_fingerprint "$requested_fingerprint" || reply '{"ok":false,"error":"malformed-phone"}'
    mkdir -p "$SESSION_DIR" "$PHONE_CHALLENGE_DIR"
    if load_phone_key "$requested_public_key" "$requested_fingerprint"; then
        challenge="$(openssl rand -hex 24 2>/dev/null)" || reply '{"ok":false,"error":"challenge-unavailable"}'
        case "$challenge" in ''|*[!0-9a-f]*) reply '{"ok":false,"error":"challenge-unavailable"}';; esac
        [ "${#challenge}" -eq 48 ] || reply '{"ok":false,"error":"challenge-unavailable"}'
        now="$(auth_now)"; valid_number "$now" || reply '{"ok":false,"error":"authorization-clock-unavailable"}'
        printf '%s\n%s\n' "$challenge" "$now" >"$PHONE_CHALLENGE_DIR/$requested_fingerprint.tmp.$$"
        chmod 0600 "$PHONE_CHALLENGE_DIR/$requested_fingerprint.tmp.$$"
        mv "$PHONE_CHALLENGE_DIR/$requested_fingerprint.tmp.$$" "$PHONE_CHALLENGE_DIR/$requested_fingerprint"
        rm -f "$auth_tmp" "$auth_tmp.der" "$auth_tmp.pem" "$proof_tmp" "$proof_tmp.sig" "$proof_tmp.message"; auth_tmp=""; proof_tmp=""
        reply "{\"ok\":true,\"challenge\":\"$challenge\"}"
    fi
    reply '{"ok":false,"error":"invalid-phone-key"}'
fi
if [ "$action" = PHONE_PAIR_REQUEST ]; then
    form_field fingerprint && phone_fingerprint="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    form_field publicKeyBase64 && requested_public_key="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    form_field challenge && requested_challenge="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    form_field signatureBase64 && requested_signature="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    [ -s "$DEVICE_ID_FILE" ] || reply '{"ok":false,"error":"identity-not-ready"}'
    mkdir -p "$SESSION_DIR" "$PHONE_CHALLENGE_DIR" "$PHONE_PENDING_DIR" "$PHONE_TRUSTED_DIR"
    load_phone_key "$requested_public_key" "$phone_fingerprint" || reply '{"ok":false,"error":"invalid-phone-key"}'
    verify_phone_proof "$auth_tmp.pem" "$requested_challenge" "$requested_signature" PAIR || reply '{"ok":false,"error":"invalid-phone-proof"}'
    if [ -s "$PHONE_TRUSTED_DIR/$phone_fingerprint.pem" ]; then
        phone_authorization=authorized
        rm -f "$auth_tmp" "$auth_tmp.der" "$auth_tmp.pem" "$proof_tmp" "$proof_tmp.sig" "$proof_tmp.message"; auth_tmp=""; proof_tmp=""
        reply "$(status_reply "")"
    fi
    target="$PHONE_PENDING_DIR/$phone_fingerprint.pem"
    if [ ! -e "$target" ]; then
        tmp="$target.tmp.$$"
        cp "$auth_tmp.pem" "$tmp"; chmod 0600 "$tmp"; mv "$tmp" "$target"
        auth_now >"$PHONE_PENDING_DIR/$phone_fingerprint.created"
    fi
    rm -f "$auth_tmp" "$auth_tmp.der" "$auth_tmp.pem" "$proof_tmp" "$proof_tmp.sig" "$proof_tmp.message"; auth_tmp=""; proof_tmp=""
    phone_authorization=pending
    reply "$(status_reply "")"
fi
if [ "$action" = PHONE_STATUS ]; then
    form_field fingerprint && phone_fingerprint="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    valid_fingerprint "$phone_fingerprint" || reply '{"ok":false,"error":"malformed-phone"}'
    if [ -s "$PHONE_TRUSTED_DIR/$phone_fingerprint.pem" ]; then reply "{\"ok\":true,\"phoneAuthorization\":\"authorized\",\"phoneFingerprint\":\"$phone_fingerprint\"}"; fi
    if [ -s "$PHONE_PENDING_DIR/$phone_fingerprint.pem" ]; then reply "{\"ok\":true,\"phoneAuthorization\":\"pending\",\"phoneFingerprint\":\"$phone_fingerprint\"}"; fi
    reply "{\"ok\":true,\"phoneAuthorization\":\"unpaired\",\"phoneFingerprint\":\"$phone_fingerprint\"}"
fi
if [ "$action" = OPEN_SESSION ]; then
    form_field deviceId && device_id="$field_value" || reply '{"ok":false,"error":"malformed-request"}'
    form_field fingerprint && phone_fingerprint="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    form_field challenge && requested_challenge="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    form_field signatureBase64 && requested_signature="$field_value" || reply '{"ok":false,"error":"malformed-phone"}'
    [ -s "$DEVICE_ID_FILE" ] || reply '{"ok":false,"error":"identity-not-ready"}'
    safe_id "$device_id" || reply '{"ok":false,"error":"malformed-device"}'
    [ "$device_id" = "$(cat "$DEVICE_ID_FILE")" ] || reply '{"ok":false,"error":"wrong-device"}'
    valid_fingerprint "$phone_fingerprint" || reply '{"ok":false,"error":"malformed-phone"}'
    public_key="$PHONE_TRUSTED_DIR/$phone_fingerprint.pem"
    [ -s "$public_key" ] || reply '{"ok":false,"error":"phone-approval-required"}'
    mkdir -p "$PHONE_CHALLENGE_DIR"
    verify_phone_proof "$public_key" "$requested_challenge" "$requested_signature" OPEN || reply '{"ok":false,"error":"invalid-phone-proof"}'
    session_id="$(new_session_id)"; safe_id "$session_id" || reply '{"ok":false,"error":"session-unavailable"}'
    mkdir -p "$SESSION_DIR"
    mkdir -p "$MOBILE_RESOURCE_DIR"
    chmod 0700 "$MOBILE_RESOURCE_DIR"
    session_file="$SESSION_DIR/$session_id"
    sequence=0; frame_id=""; frame_share_seq=0
    frame_share_type=0; frame_native_type=""; frame_hash=""; frame_replied=1
    # A previous Runner may have left its last UI_INIT on disk. A new phone
    # session may only receive a frame whose content changes after OPEN_SESSION.
    if [ -s "$NATIVE_FRAME_FILE" ]; then
        frame_hash="$(sha256sum "$NATIVE_FRAME_FILE" | awk '{print $1}')"
        valid_hash "$frame_hash" || reply '{"ok":false,"error":"native-frame-unavailable"}'
    fi
    ( set -C; write_session ) 2>/dev/null || reply '{"ok":false,"error":"session-unavailable"}'
    printf '%s\n' "$session_id" >"$MOBILE_RESOURCE_DIR/active-session.tmp.$$" &&
        chmod 0600 "$MOBILE_RESOURCE_DIR/active-session.tmp.$$" &&
        mv "$MOBILE_RESOURCE_DIR/active-session.tmp.$$" "$MOBILE_RESOURCE_DIR/active-session" ||
        reply '{"ok":false,"error":"resource-session-unavailable"}'
    reply "$(status_reply "$session_id")"
fi

case "$action" in STATUS|DIAGNOSTIC_TRACE|NEXT_FRAME|ACK_FRAME|REJECT_FRAME|CANCEL|UI_SELECT|RESOURCE_NEXT|RESOURCE_REPLY|VCI_CONNECT_BT|VCI_DISCONNECT|VCI_OPERATION|PACKAGE_LIST|START_PACKAGE|START_MENU_VERIFY|START_PACKAGE_V2|START_MENU_VERIFY_V2) ;; *) reply '{"ok":false,"error":"malformed-request"}';; esac
session_id="${body#sessionId=}"
session_id="${session_id%%&*}"
session_id="$(url_decode "$session_id")"
safe_id "$session_id" || reply '{"ok":false,"error":"malformed-session"}'
session_file="$SESSION_DIR/$session_id"
[ -r "$session_file" ] || reply '{"ok":false,"error":"unknown-session"}'
acquire_session_lock "$session_id"
read_session
valid_fingerprint "$phone_fingerprint" && [ -s "$PHONE_TRUSTED_DIR/$phone_fingerprint.pem" ] || reply '{"ok":false,"error":"phone-revoked"}'

case "$action" in
    STATUS) reply "$(status_reply "$session_id")" ;;
    DIAGNOSTIC_TRACE)
        # Report only bounded stage markers. Never send raw protocol frames,
        # encrypted resources, authority material, or arbitrary log lines.
        trace_root="${OBDCLAW_RUNNER_LOG_DIR:-${RUNNER_TMP_DIR%/tmp}/logs}"
        broker_log="$trace_root/vci-broker.log"
        runner_log="$trace_root/runner.log"
        trace_broker_attached=false; trace_preflight=false; trace_preflight_failed=false
        trace_type_relay=false; trace_resource_requested=false; trace_resource_failed=false
        trace_serial=unknown
        if [ -r "$broker_log" ]; then
            tail -n 1200 "$broker_log" | grep -Fq 'VCI broker runner attached' && trace_broker_attached=true || true
            tail -n 1200 "$broker_log" | grep -Fq 'VCI platform preflight complete version=1/1 type=1/1 state=1/1' && trace_preflight=true || true
            tail -n 1200 "$broker_log" | grep -Fq 'VCI platform preflight failed' && trace_preflight_failed=true || true
            tail -n 1200 "$broker_log" | grep -Fq 'VCI RX_LICENSED_TYPE ' && trace_type_relay=true || true
        fi
        if [ -r "$runner_log" ]; then
            trace_seed="$(tail -n 1200 "$runner_log" | grep -F 'headless seeded PT_START apk_contract' | tail -n 1 || true)"
            case "$trace_seed" in
                *' serial=A30M-WF3BW9P '*) trace_serial=attested;;
                *' serial= '*) trace_serial=empty;;
            esac
            tail -n 1200 "$runner_log" | grep -Fq 'mobile-resource/request.' && trace_resource_requested=true || true
            tail -n 1200 "$runner_log" | grep -Fq 'EN_DATA.MDB open failed' && trace_resource_failed=true || true
        fi
        reply "{\"ok\":true,\"brokerAttached\":$trace_broker_attached,\"preflightComplete\":$trace_preflight,\"preflightFailed\":$trace_preflight_failed,\"typeRelayed\":$trace_type_relay,\"runnerSerial\":\"$trace_serial\",\"resourceRequested\":$trace_resource_requested,\"resourceOpenFailed\":$trace_resource_failed}"
        ;;
    PACKAGE_LIST|START_PACKAGE|START_MENU_VERIFY)
        starter="${OBDCLAW_DIAGNOSTIC_STARTER:-/usr/bin/obdclaw_local_diagnostic_start.sh}"
        [ -x "$starter" ] || reply '{"ok":false,"error":"package-start-unavailable"}'
        if [ "$action" = PACKAGE_LIST ];then reply "$("$starter" list "$session_id")";fi
        package_id="${body#*packageId=}";package_id="${package_id%%&*}";package_id="$(url_decode "$package_id")"
        safe_id "$package_id" || error_400 invalid-package
        expected_target="";expected_version=""
        case "$body" in
            *'&expectedTarget='*'&expectedVersion='*'&action='*)
                expected_target="${body#*expectedTarget=}";expected_target="${expected_target%%&*}";expected_target="$(url_decode "$expected_target")"
                expected_version="${body#*expectedVersion=}";expected_version="${expected_version%%&*}";expected_version="$(url_decode "$expected_version")"
                ;;
        esac
        runner_health
        [ "$runner_alive" != true ] || reply '{"ok":false,"error":"diagnosis-active"}'
        if [ "$action" = START_MENU_VERIFY ];then
            reply "$("$starter" menu-verify "$session_id" "$package_id" "$expected_target" "$expected_version")"
        fi
        reply "$("$starter" start "$session_id" "$package_id" "$expected_target" "$expected_version")"
        ;;
    START_PACKAGE_V2|START_MENU_VERIFY_V2)
        [ "$content_length" -le 2048 ] || error_400 invalid-v2-selection
        unique_form_field sessionId && [ "$field_value" = "$session_id" ] || error_400 invalid-v2-selection
        unique_form_field action && [ "$field_value" = "$action" ] || error_400 invalid-v2-selection
        unique_form_field packageId && requested_v2_package="$field_value" || error_400 invalid-v2-selection
        safe_id "$requested_v2_package" || error_400 invalid-v2-selection
        unique_form_field expectedTarget && requested_v2_target="$field_value" || error_400 invalid-v2-selection
        safe_relative "$requested_v2_target" || error_400 invalid-v2-selection
        unique_form_field expectedVersion && requested_v2_version="$field_value" || error_400 invalid-v2-selection
        safe_relative "$requested_v2_version" || error_400 invalid-v2-selection
        unique_form_field expectedResourcePath && requested_v2_resource="$field_value" || error_400 invalid-v2-selection
        safe_relative "$requested_v2_resource" || error_400 invalid-v2-selection
        unique_form_field cipherPath && requested_v2_cipher="$field_value" || error_400 invalid-v2-selection
        safe_relative "$requested_v2_cipher" || error_400 invalid-v2-selection
        unique_form_field assetPackageId && asset_package_id="$field_value" || error_400 invalid-v2-selection
        case "$asset_package_id" in ''|*[!a-z0-9_.]*) error_400 invalid-v2-selection;; esac
        [ "${#asset_package_id}" -le 128 ] || error_400 invalid-v2-selection
        unset OBDCLAW_V2_ENTRY OBDCLAW_V2_SOURCE_VERSION
        if [ "$asset_package_id" = obdclaw.europe.vw ]; then
            [ "$requested_v2_target" = Europe/VW ] && [ "$requested_v2_version" = V10.12 ] ||
                error_400 invalid-v2-selection
            unique_form_field entry || error_400 invalid-v2-selection
            case "$field_value" in
                Europe/DG_VW|Europe/DG_AUDI) export OBDCLAW_V2_ENTRY="$field_value";;
                *) error_400 invalid-v2-selection;;
            esac
            unique_form_field sourceVersion && [ "$field_value" = V15.60 ] || error_400 invalid-v2-selection
            export OBDCLAW_V2_SOURCE_VERSION="$field_value"
        fi
        unique_form_field resourceId && requested_v2_resource_id="$field_value" || error_400 invalid-v2-selection
        case "$requested_v2_resource_id" in ''|*[!a-z0-9_.]*) error_400 invalid-v2-selection;; esac
        unique_form_field issueSerial && issue_serial="$field_value" && valid_number "$issue_serial" || error_400 invalid-v2-selection
        unique_form_field cipherSize && cipher_size="$field_value" && valid_number "$cipher_size" || error_400 invalid-v2-selection
        unique_form_field cipherSha256 && cipher_sha256="$field_value" && valid_hash "$cipher_sha256" || error_400 invalid-v2-selection
        [ "${#issue_serial}" -le 16 ] && [ "${#cipher_size}" -le 16 ] || error_400 invalid-v2-selection
        runner_health
        [ "$runner_alive" != true ] || reply '{"ok":false,"error":"diagnosis-active"}'
        starter="${OBDCLAW_DIAGNOSTIC_STARTER:-/usr/bin/obdclaw_local_diagnostic_start.sh}"
        [ -x "$starter" ] || reply '{"ok":false,"error":"package-start-unavailable"}'
        mode=start-v2
        [ "$action" != START_MENU_VERIFY_V2 ] || mode=menu-verify-v2
        response="$(OBDCLAW_V2_APP_ID="$requested_v2_package" OBDCLAW_V2_PACKAGE_ID="$asset_package_id" OBDCLAW_V2_TARGET="$requested_v2_target" \
            OBDCLAW_V2_VERSION="$requested_v2_version" OBDCLAW_V2_RESOURCE_PATH="$requested_v2_resource" \
            OBDCLAW_V2_RESOURCE_ID="$requested_v2_resource_id" OBDCLAW_V2_CIPHER_PATH="$requested_v2_cipher" \
            "$starter" "$mode" "$session_id" "$asset_package_id" "$issue_serial" "$cipher_size" "$cipher_sha256")" ||
            reply '{"ok":false,"error":"v2-start-unavailable"}'
        [ -n "$response" ] || reply '{"ok":false,"error":"v2-start-unavailable"}'
        reply "$response"
        ;;
    VCI_CONNECT_BT|VCI_DISCONNECT|VCI_OPERATION)
        vci_helper="${OBDCLAW_VCI_MANAGER:-/usr/bin/obdclaw_vci_manage.sh}"
        [ -x "$vci_helper" ] || reply '{"ok":false,"error":"vci-management-unavailable"}'
        if [ "$action" = VCI_OPERATION ]; then
            operation="${body#*operationId=}";operation="${operation%%&*}";operation="$(url_decode "$operation")"
            safe_id "$operation" || error_400 invalid-operation
            reply "$("$vci_helper" poll "$session_id" "$operation")"
        fi
        address=""
        if [ "$action" = VCI_CONNECT_BT ]; then address="${body#*address=}";address="${address%%&*}";address="$(url_decode "$address")";fi
        reply "$("$vci_helper" start "$session_id" "$action" "$address")"
        ;;
    CANCEL)
        rm -f "$session_file"
        if [ -d /tmp/obdclaw-claw ]; then
            "${OBDCLAW_EMDB_V2_CONTROLLER:-/usr/libexec/obdclaw-emdb-v2-control}" \
                discard-vw-dat "$session_id" >/dev/null || echo "Claw session cleanup failed" >&2
        fi
        [ "$(cat "$MOBILE_RESOURCE_DIR/active-session" 2>/dev/null || true)" != "$session_id" ] || rm -f "$MOBILE_RESOURCE_DIR/active-session" "$MOBILE_RESOURCE_DIR/request" "$MOBILE_RESOURCE_DIR/response"
        reply '{"ok":true,"cancelled":true}'
        ;;
    NEXT_FRAME)
        # A previous producer epoch can leave a valid-looking JSON file behind.
        if [ -r "${OBDCLAW_RUNNER_STATE_FILE:-$NATIVE_FRAME_FILE.state}" ]; then
            runner_health
            [ "$runner_alive" = true ] || reply '{"ok":false,"error":"runner-disconnected"}'
            [ "$frame_fresh" = true ] || reply 'null'
        fi
        # A previously validated/delivered byte-identical frame requires no
        # JSON parse, temporary snapshot, or rewrite of the session record.
        if [ "$frame_delivered" = 1 ] && [ -s "$NATIVE_FRAME_FILE" ]; then
            unchanged_hash="$(sha256sum "$NATIVE_FRAME_FILE")"
            if [ "${unchanged_hash%% *}" = "$frame_hash" ]; then
                if [ "${health_frame:-}" = "$frame_id" ]; then reply 'null'; fi
                unchanged_id="$(sed -n 's/.*"nativeFrameId":"\([A-Za-z0-9_-]*\)".*/\1/p' "$NATIVE_FRAME_FILE")"
                [ "$unchanged_id" != "$frame_id" ] || reply 'null'
            fi
        fi
        prior_frame_hash="$frame_hash"
        prior_frame_id="$frame_id"
        if capture_native_frame; then
            # Polling must not reopen a frame that has already been replied
            # to. Runner must emit a changed native frame before another UI
            # control can be accepted for this session.
            if [ "$frame_hash" = "$prior_frame_hash" ] && { [ -z "$prior_frame_id" ] || [ "$frame_id" = "$prior_frame_id" ]; }; then
                [ "$frame_delivered" = 0 ] || reply 'null'
            else
                sequence=$((sequence + 1)); frame_replied=0
                case "&$body" in *'&deliveryMode=explicit&'*) frame_delivered=0;; *) frame_delivered=1;; esac
                write_session
            fi
            native_response="$(sed "s/\"seq\":[0-9][0-9]*/\"seq\":$sequence/" "$frame_snapshot_file")"
            reply "$native_response"
        fi
        # Only the original library/Runner may create a diagnostic UI frame.
        reply 'null'
        ;;
    ACK_FRAME|REJECT_FRAME)
        requested_id="${body#*nativeFrameId=}"; requested_id="${requested_id%%&*}"; requested_id="$(url_decode "$requested_id")"
        requested_seq="${body#*deliverySeq=}"; requested_seq="${requested_seq%%&*}"
        [ "$requested_id" = "$frame_id" ] && [ "$requested_seq" = "$sequence" ] || error_400 stale-delivery
        frame_delivered=1
        [ "$action" != REJECT_FRAME ] || frame_replied=1
        write_session; reply '{"ok":true}'
        ;;
    UI_SELECT)
        native_frame_id="${body#*nativeFrameId=}"; native_frame_id="${native_frame_id%%&*}"; native_frame_id="$(url_decode "$native_frame_id")"
        share_seq="${body#*shareSeq=}"; share_seq="${share_seq%%&*}"; share_seq="$(url_decode "$share_seq")"
        share_type="${body#*shareType=}"; share_type="${share_type%%&*}"; share_type="$(url_decode "$share_type")"
        selection="${body#*nativeSelection=}"; selection="${selection%%&*}"; selection="$(url_decode "$selection")"
        safe_id "$native_frame_id" && valid_number "$share_seq" && valid_number "$share_type" || reply '{"ok":false,"error":"invalid-ui-reply"}'
        if [ "$selection" != -2 ] || { [ "$share_type" != 10 ] && [ "$share_type" != 11 ] && [ "$share_type" != 12 ] && [ "$share_type" != 37 ]; }; then
            valid_number "$selection" && [ "$selection" -le 65535 ] || reply '{"ok":false,"error":"invalid-ui-reply"}'
        fi
        [ "$frame_replied" = 0 ] || reply '{"ok":false,"error":"frame-already-replied"}'
        [ "$native_frame_id" = "$frame_id" ] && [ "$share_seq" = "$frame_share_seq" ] &&
            [ "$share_type" = "$frame_share_type" ] || reply '{"ok":false,"error":"stale-frame"}'
        delivered_id="$frame_id"; delivered_seq="$frame_share_seq"; delivered_type="$frame_share_type"
        delivered_native_type="$frame_native_type"; delivered_hash="$frame_hash"
        capture_native_frame && [ "$frame_id" = "$delivered_id" ] &&
            [ "$frame_share_seq" = "$delivered_seq" ] && [ "$frame_share_type" = "$delivered_type" ] &&
            [ "$frame_native_type" = "$delivered_native_type" ] && [ "$frame_hash" = "$delivered_hash" ] ||
            reply '{"ok":false,"error":"stale-frame"}'
        if [ -e "$SESSION_DIR/.menu-verify-$session_id" ]; then
            # The original SO waits for its display acknowledgement before
            # publishing the menu. Permit only that declared PT_MSG progress
            # acknowledgement; all operator controls remain read-only.
            if [ "$share_type:$selection" = 4:65529 ]; then
                grep -Eq '"bridgeAck"[[:space:]]*:[[:space:]]*\{[[:space:]]*"nativeSelection"[[:space:]]*:[[:space:]]*65529([[:space:]]*[,}])' "$frame_validation_file" ||
                    reply '{"ok":false,"error":"menu-verify-read-only"}'
            elif [ "$share_type:$selection" = 4:1 ]; then
                # These network notices precede a vehicle menu. Acknowledge
                # only their declared OK button; menu items stay read-only.
                grep -Eq '"message":"(Attention! Please confirm that the network is connected normally, otherwise the diagnostic function will not work properly!|Note: In order to ensure the normal use of the software, please keep the network connection throughout the process!)"' "$frame_validation_file" ||
                    reply '{"ok":false,"error":"menu-verify-read-only"}'
            else
                reply '{"ok":false,"error":"menu-verify-read-only"}'
            fi
            case "&$body" in *'&nativeParams='*)
                reply '{"ok":false,"error":"menu-verify-read-only"}';; esac
        fi
        case "&$body" in *'&submitValue='*|*'&submitValues='*) error_400 typed-reply-payload-required;; esac
        params_json=""
        params_csv=""
        case "&$body" in
            *'&nativeParams='*) params_csv="${body#*nativeParams=}"; params_csv="${params_csv%%&*}"; params_csv="$(url_decode "$params_csv")";;
        esac
        case "$params_csv" in *[!0-9,]*|,*|*,|*,,*) error_400 invalid-native-params;; esac
        extra_file="$(mktemp "$SESSION_DIR/.reply-extra.XXXXXX")"
        case "&$body" in
            *'&replyPayloadBase64='*)
                encoded="${body#*replyPayloadBase64=}"; encoded="${encoded%%&*}"
                encoded="$(printf '%s' "$encoded" | sed -e 's|%2[Bb]|+|g' -e 's|%2[Ff]|/|g' -e 's|%3[Dd]|=|g')"
                safe_base64 "$encoded" || error_400 invalid-reply-payload
                printf '%s' "$encoded" | decode_base64 >"$extra_file" 2>/dev/null || error_400 invalid-reply-payload
                ;;
            *) printf '{"nativeParams":[%s]}' "$params_csv" >"$extra_file";;
        esac
        if [ -e "$SESSION_DIR/.menu-verify-$session_id" ]; then
            [ "$(cat "$extra_file")" = '{}' ] ||
                reply '{"ok":false,"error":"menu-verify-read-only"}'
        fi
        if [ "$share_type" = 13 ]; then
            case "$selection" in 65530|65532) ;; *) error_400 invalid-list-action;; esac
        fi
        validation_error="${extra_file}.error"
        params_json="$(LC_ALL=C awk -v mode=action -v pt="$share_type" -v sel="$selection" -f "$(dirname "$0")/obdclaw-ui-json.awk" "$frame_validation_file" "$extra_file" 2>"$validation_error")" || {
            reason="$(cat "$validation_error")"; rm -f "$validation_error"; error_400 "$reason"
        }
        rm -f "$validation_error"
        if [ "$share_type:$selection" = 13:65530 ]; then
            printf '%s' "$params_json" | grep -q '"nativeParams":\[[0-9]' || error_400 empty-list-selection
        fi
        reply_tmp="${NATIVE_REPLY_FILE}.tmp.$$"
        printf '{"cmd":"NATIVE_SHARE_REPLY","nativeSelection":%s,"shareSeq":%s,"shareType":"%s","nativeFrameId":"%s"%s}' \
            "$selection" "$delivered_seq" "$delivered_native_type" "$delivered_id" "$params_json" >"$reply_tmp"
        chmod 0600 "$reply_tmp" && mv "$reply_tmp" "$NATIVE_REPLY_FILE" || {
            rm -f "$reply_tmp"
            reply '{"ok":false,"error":"local-410-unavailable"}'
        }
        frame_id="$delivered_id"; frame_share_seq="$delivered_seq"; frame_share_type="$delivered_type"
        frame_native_type="$delivered_native_type"; frame_hash="$delivered_hash"
        if [ "$selection" != -2 ]; then frame_replied=1; fi
        write_session
        reply '{"ok":true}'
        ;;
    RESOURCE_NEXT)
        if read_mobile_resource_request && [ "$resource_session" = "$session_id" ]; then
            resource_extra="";[ "$resource_max_blocks" = 1 ] || resource_extra=",\"maxBlocks\":$resource_max_blocks"
            [ -n "$resource_hint_json" ] && resource_extra=",\"maxBlocks\":$resource_max_blocks$resource_hint_json"
            reply "{\"protocol\":\"obdclaw.mobile-resource.v1\",\"sessionId\":\"$resource_session\",\"requestId\":$resource_request_id,\"path\":\"$resource_path\",\"blockIndex\":$resource_block_index$resource_extra}"
        fi
        reply 'null'
        ;;
    RESOURCE_REPLY)
        reply_request_id="${body#*requestId=}"; reply_request_id="${reply_request_id%%&*}"; reply_request_id="$(url_decode "$reply_request_id")"
        reply_resource_path="${body#*path=}"; reply_resource_path="${reply_resource_path%%&*}"; reply_resource_path="$(url_decode "$reply_resource_path")"
        reply_block_index="${body#*blockIndex=}"; reply_block_index="${reply_block_index%%&*}"; reply_block_index="$(url_decode "$reply_block_index")"
        reply_payload="${body#*payloadBase64=}"; reply_payload="${reply_payload%%&*}"
        reply_blocks=1
        case "&$body" in *'&blockCount='*)reply_blocks="${body#*blockCount=}";reply_blocks="${reply_blocks%%&*}";;esac
        reply_block_bytes=0
        case "&$body" in *'&blockBytes='*)reply_block_bytes="${body#*blockBytes=}";reply_block_bytes="${reply_block_bytes%%&*}";;esac
        reply_block_indices=""
        case "&$body" in *'&blockIndices='*)reply_block_indices="${body#*blockIndices=}";reply_block_indices="${reply_block_indices%%&*}";reply_block_indices="$(printf '%s' "$reply_block_indices" | sed -e 's|%2[Cc]|,|g')";;esac
        valid_number "$reply_blocks" && [ "$reply_blocks" -ge 1 ] || reply '{"ok":false,"error":"invalid-resource-reply"}'
        if [ "$reply_blocks" -gt 4 ] || [ "${#reply_payload}" -gt 360000 ]; then
            reply '{"ok":false,"error":"native-resource-helper-required"}'
        fi
        # A data block is roughly 5.5 KB of Base64. The generic POSIX-shell
        # decoder loops per character and can outlive uhttpd's CGI deadline,
        # leaving the session locked. Android's form encoder escapes only
        # '+', '/' and '=' in this alphabet; reject any other escape below.
        reply_payload="$(printf '%s' "$reply_payload" | sed -e 's|%2[Bb]|+|g' -e 's|%2[Ff]|/|g' -e 's|%3[Dd]|=|g')"
        valid_number "$reply_request_id" && safe_resource_path "$reply_resource_path" &&
            valid_number "$reply_block_index" && safe_base64 "$reply_payload" &&
            valid_number "$reply_blocks" && [ "$reply_blocks" -ge 1 ] && [ "$reply_blocks" -le 64 ] ||
            reply '{"ok":false,"error":"invalid-resource-reply"}'
        valid_number "$reply_block_bytes" && [ "$reply_block_bytes" -le 65564 ] &&
            { [ "$reply_blocks" -eq 1 ] || [ "$reply_block_bytes" -ge 29 ]; } || reply '{"ok":false,"error":"invalid-resource-reply"}'
        read_mobile_resource_request && [ "$resource_session" = "$session_id" ] &&
            [ "$reply_request_id" = "$resource_request_id" ] &&
            [ "$reply_resource_path" = "$resource_path" ] &&
            [ "$reply_block_index" = "$resource_block_index" ] && [ "$reply_blocks" -le "$resource_max_blocks" ] ||
            reply '{"ok":false,"error":"stale-resource-request"}'
        if [ -n "$resource_prefetch_hint" ]; then
            [ "$reply_block_indices" = "$resource_prefetch_hint" ] && [ "$reply_blocks" = "$resource_max_blocks" ] || reply '{"ok":false,"error":"stale-resource-request"}'
        fi
        if [ -z "$resource_prefetch_hint" ] && [ -n "$reply_block_indices" ]; then reply '{"ok":false,"error":"stale-resource-request"}'; fi
        resource_tmp="$MOBILE_RESOURCE_DIR/response.tmp.$$"
        printf '%s\n%s\n%s\n%s\n%s\n%s\n%s\n%s\n' "$session_id" "$reply_request_id" "$reply_resource_path" "$reply_block_index" "$reply_payload" "$reply_blocks" "$reply_block_bytes" "$reply_block_indices" >"$resource_tmp"
        chmod 0600 "$resource_tmp" && mv "$resource_tmp" "$MOBILE_RESOURCE_DIR/response" || {
            rm -f "$resource_tmp"
            reply '{"ok":false,"error":"resource-response-unavailable"}'
        }
        reply '{"ok":true}'
        ;;
esac
