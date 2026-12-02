#!/bin/sh
# Local-only Runner boundary. TLS-pinned APK enrollment establishes the
# phone -> 410 trust path; UI frames and controls stay on that LAN link.
set -eu
umask 077

STATE_DIR="${OBDCLAW_CONTROL_STATE_DIR:-/overlay/obdclaw/local-control}"
DEVICE_ID_FILE="$STATE_DIR/device_id"
SESSION_DIR="${OBDCLAW_RUNNER_SESSION_DIR:-/tmp/obdclaw-runner-sessions}"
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
MAX_REQUEST_BODY=98304
MAX_NATIVE_FRAME=131072
SESSION_TTL_SECONDS=1800
. "$(dirname "$0")/obdclaw-ui-contract.sh"
MAX_NATIVE_FRAME="$UI_MAX_FRAME_BYTES"
error_400() { printf 'Status: 400 Bad Request\r\n'; reply "{\"ok\":false,\"error\":\"$1\"}"; }

lock_dir=""
frame_snapshot_file=""
extra_file=""

reply() { printf 'Content-Type: application/json\r\nCache-Control: no-store\r\n\r\n%s\n' "$1"; exit 0; }
safe_id() { case "$1" in ''|*[!A-Za-z0-9_-]*) return 1;; esac; [ "${#1}" -le 128 ]; }
safe_share_type() { case "$1" in ''|*[!A-Za-z0-9_]*) return 1;; esac; [ "${#1}" -le 64 ]; }
safe_resource_path() { case "$1" in ''|*..*|*[!A-Za-z0-9_.-]*) return 1;; esac; [ "${#1}" -le 128 ]; }
safe_base64() { case "$1" in ''|*[!A-Za-z0-9+/=]*) return 1;; esac; [ "$((${#1} % 4))" -eq 0 ] && [ "${#1}" -le 90112 ]; }
valid_number() { case "$1" in ''|*[!0-9]*) return 1;; esac; return 0; }
valid_hash() { case "$1" in *[!0-9A-Fa-f]*|'') return 1;; esac; [ "${#1}" -eq 64 ]; }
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
auth_now() { "$AUTH_CLOCK"; }
new_session_id() {
    if [ -r /proc/sys/kernel/random/uuid ]; then
        tr -d '-' </proc/sys/kernel/random/uuid
        return
    fi
    # Keeps host-side CGI regression tests runnable without weakening OpenWrt's
    # normal kernel UUID path.
    od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n'
}

wifi_state() { ubus call network.interface.wifi_sta status 2>/dev/null | grep -q '"up": true' && printf up || printf down; }
# Kernel-owned RFCOMM bindings report `clean` after the userspace binder hands
# the DLC to the broker.  That is an established link, not a disconnect.
rfcomm_state() { rfcomm -a 2>/dev/null | grep -Eq 'rfcomm0:.*(connected|clean)' && printf connected || printf disconnected; }
runner_health() {
    runner_alive=false; frame_fresh=false; frame_age=null; exit_signal=null
    health_state="${OBDCLAW_RUNNER_STATE_FILE:-$NATIVE_FRAME_FILE.state}"
    [ -r "$health_state" ] || return 0
    health_pid="$(sed -n '1p' "$health_state")"; health_start="$(sed -n '2p' "$health_state")"
    health_boot="$(sed -n '3p' "$health_state")"; health_session="$(sed -n '4p' "$health_state")"
    health_frame="$(sed -n '5p' "$health_state")"; health_time="$(sed -n '6p' "$health_state")"
    health_status="$(sed -n '7p' "$health_state")"
    valid_number "$health_pid" && valid_number "$health_start" && valid_number "$health_time" || return 0
    [ "$health_boot" = "$(cat /proc/sys/kernel/random/boot_id)" ] && [ "$health_session" = "$session_id" ] || return 0
    signal_record="$(sed -n '9p' "$health_state")"
    if valid_number "$signal_record" && [ "$signal_record" -le 64 ]; then exit_signal="$signal_record"; fi
    if [ "$health_status" = running ] && [ -r "/proc/$health_pid/stat" ]; then
        current_start="$(sed 's/.*) //' "/proc/$health_pid/stat" | awk '{print $20}')"
        process_state="$(sed 's/.*) //' "/proc/$health_pid/stat" | awk '{print $1}')"
        [ "$current_start" != "$health_start" ] || [ "$process_state" = Z ] || runner_alive=true
    fi
    uptime_ms="$(awk '{printf "%.0f",$1*1000}' /proc/uptime)"
    if valid_number "$uptime_ms" && [ "$uptime_ms" -ge "$health_time" ]; then frame_age=$((uptime_ms-health_time)); fi
    if [ "$runner_alive" = true ] && [ -s "$NATIVE_FRAME_FILE" ]; then
        frame_fresh=null # Producer may be atomically publishing its next frame/state pair.
        file_id="$(sed -n 's/.*"nativeFrameId":"\([A-Za-z0-9_-]*\)".*/\1/p' "$NATIVE_FRAME_FILE" | head -n 1)"
        [ "$file_id" != "$health_frame" ] || frame_fresh=true
    fi
}
status_reply() {
    runner_health
    printf '{"ok":true,"sessionId":"%s","wifiSta":"%s","rfcomm0":"%s","runnerAlive":%s,"nativeFrameFresh":%s,"lastNativeFrameAgeMs":%s,"runnerExitSignal":%s}' \
        "$1" "$(wifi_state)" "$(rfcomm_state)" "$runner_alive" "$frame_fresh" "$frame_age" "$exit_signal"
}


release_session_lock() {
    [ -z "$frame_snapshot_file" ] || rm -f "$frame_snapshot_file"
    [ -z "$extra_file" ] || rm -f "$extra_file"
    if [ -n "$lock_dir" ]; then
        rmdir "$lock_dir" 2>/dev/null || true
        lock_dir=""
    fi
}
trap release_session_lock EXIT HUP INT TERM

acquire_session_lock() {
    mkdir -p "$SESSION_DIR/.locks"
    lock_dir="$SESSION_DIR/.locks/$1"
    mkdir "$lock_dir" 2>/dev/null || { lock_dir=""; reply '{"ok":false,"error":"session-busy"}'; }
}

# Session files are rewritten atomically while the matching lock directory is
# held. Fields after sequence bind one delivered native frame to one reply.
write_session() {
    session_tmp="${session_file}.tmp.$$"
    printf '%s\n%s\n%s\n%s\n%s\n%s\n%s\n%s\n%s\n' \
        "$expires_at" "$sequence" "$frame_id" "$frame_share_seq" \
        "$frame_share_type" "$frame_native_type" "$frame_hash" "$frame_replied" "${frame_delivered:-1}" >"$session_tmp"
    chmod 0600 "$session_tmp" && mv "$session_tmp" "$session_file" || {
        rm -f "$session_tmp"
        reply '{"ok":false,"error":"session-write-failed"}'
    }
}

read_session() {
    expires_at="$(sed -n '1p' "$session_file")"
    sequence="$(sed -n '2p' "$session_file")"
    frame_id="$(sed -n '3p' "$session_file")"
    frame_share_seq="$(sed -n '4p' "$session_file")"
    frame_share_type="$(sed -n '5p' "$session_file")"
    frame_native_type="$(sed -n '6p' "$session_file")"
    frame_hash="$(sed -n '7p' "$session_file")"
    frame_replied="$(sed -n '8p' "$session_file")"
    frame_delivered="$(sed -n '9p' "$session_file")"; frame_delivered="${frame_delivered:-1}"
    valid_number "$expires_at" && valid_number "$sequence" &&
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
    metadata="$(LC_ALL=C awk -v mode=metadata -f "$(dirname "$0")/obdclaw-ui-json.awk" "$frame_snapshot_file")" || error_400 invalid-native-frame
    frame_id="$(printf '%s\n' "$metadata" | sed -n '1p')"
    frame_share_seq="$(printf '%s\n' "$metadata" | sed -n '2p')"
    frame_share_type="$(printf '%s\n' "$metadata" | sed -n '3p')"
    frame_native_type="$(printf '%s\n' "$metadata" | sed -n '4p')"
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
    safe_id "$resource_session" && valid_number "$resource_request_id" &&
        safe_resource_path "$resource_path" && valid_number "$resource_block_index"
}

[ "${REQUEST_METHOD:-}" = POST ] || reply '{"ok":false,"error":"method-not-allowed"}'
content_length="${CONTENT_LENGTH:-0}"
valid_number "$content_length" || reply '{"ok":false,"error":"invalid-length"}'
[ "$content_length" -le "$MAX_REQUEST_BODY" ] || reply '{"ok":false,"error":"body-too-large"}'
body="$(dd bs=1 count="$content_length" 2>/dev/null)"

action="${body##*&action=}"
if [ "$action" = OPEN_SESSION ]; then
    case "$body" in deviceId=*'&'action=OPEN_SESSION) ;; *) reply '{"ok":false,"error":"malformed-request"}';; esac
    [ -s "$DEVICE_ID_FILE" ] || reply '{"ok":false,"error":"identity-not-ready"}'
    device_id="${body#deviceId=}"
    device_id="${device_id%%&*}"
    device_id="$(url_decode "$device_id")"
    safe_id "$device_id" || reply '{"ok":false,"error":"malformed-device"}'
    [ "$device_id" = "$(cat "$DEVICE_ID_FILE")" ] || reply '{"ok":false,"error":"wrong-device"}'
    now="$(auth_now)"; valid_number "$now" || reply '{"ok":false,"error":"clock-unavailable"}'
    session_id="$(new_session_id)"; safe_id "$session_id" || reply '{"ok":false,"error":"session-unavailable"}'
    mkdir -p "$SESSION_DIR"
    mkdir -p "$MOBILE_RESOURCE_DIR"
    chmod 0700 "$MOBILE_RESOURCE_DIR"
    session_file="$SESSION_DIR/$session_id"
    expires_at=$((now + SESSION_TTL_SECONDS)); sequence=0; frame_id=""; frame_share_seq=0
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

case "$action" in STATUS|NEXT_FRAME|ACK_FRAME|REJECT_FRAME|CANCEL|UI_SELECT|RESOURCE_NEXT|RESOURCE_REPLY) ;; *) reply '{"ok":false,"error":"malformed-request"}';; esac
session_id="${body#sessionId=}"
session_id="${session_id%%&*}"
session_id="$(url_decode "$session_id")"
safe_id "$session_id" || reply '{"ok":false,"error":"malformed-session"}'
session_file="$SESSION_DIR/$session_id"
[ -r "$session_file" ] || reply '{"ok":false,"error":"unknown-session"}'
acquire_session_lock "$session_id"
read_session
now="$(auth_now)"; valid_number "$now" || reply '{"ok":false,"error":"clock-unavailable"}'
[ "$expires_at" -ge "$now" ] || { rm -f "$session_file"; reply '{"ok":false,"error":"session-expired"}'; }

case "$action" in
    STATUS) reply "$(status_reply "$session_id")" ;;
    CANCEL)
        rm -f "$session_file"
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
                printf '%s' "$encoded" | base64 -d >"$extra_file" 2>/dev/null || error_400 invalid-reply-payload
                ;;
            *) printf '{"nativeParams":[%s]}' "$params_csv" >"$extra_file";;
        esac
        if [ "$share_type" = 13 ]; then
            case "$selection" in 65530|65532) ;; *) error_400 invalid-list-action;; esac
        fi
        validation_error="${extra_file}.error"
        params_json="$(LC_ALL=C awk -v mode=action -v pt="$share_type" -v sel="$selection" -f "$(dirname "$0")/obdclaw-ui-json.awk" "$frame_snapshot_file" "$extra_file" 2>"$validation_error")" || {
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
            reply "{\"protocol\":\"obdclaw.mobile-resource.v1\",\"sessionId\":\"$resource_session\",\"requestId\":$resource_request_id,\"path\":\"$resource_path\",\"blockIndex\":$resource_block_index}"
        fi
        reply 'null'
        ;;
    RESOURCE_REPLY)
        reply_request_id="${body#*requestId=}"; reply_request_id="${reply_request_id%%&*}"; reply_request_id="$(url_decode "$reply_request_id")"
        reply_resource_path="${body#*path=}"; reply_resource_path="${reply_resource_path%%&*}"; reply_resource_path="$(url_decode "$reply_resource_path")"
        reply_block_index="${body#*blockIndex=}"; reply_block_index="${reply_block_index%%&*}"; reply_block_index="$(url_decode "$reply_block_index")"
        reply_payload="${body#*payloadBase64=}"; reply_payload="${reply_payload%%&*}"
        # A data block is roughly 5.5 KB of Base64. The generic POSIX-shell
        # decoder loops per character and can outlive uhttpd's CGI deadline,
        # leaving the session locked. Android's form encoder escapes only
        # '+', '/' and '=' in this alphabet; reject any other escape below.
        reply_payload="$(printf '%s' "$reply_payload" | sed -e 's|%2[Bb]|+|g' -e 's|%2[Ff]|/|g' -e 's|%3[Dd]|=|g')"
        valid_number "$reply_request_id" && safe_resource_path "$reply_resource_path" &&
            valid_number "$reply_block_index" && safe_base64 "$reply_payload" ||
            reply '{"ok":false,"error":"invalid-resource-reply"}'
        read_mobile_resource_request && [ "$resource_session" = "$session_id" ] &&
            [ "$reply_request_id" = "$resource_request_id" ] &&
            [ "$reply_resource_path" = "$resource_path" ] &&
            [ "$reply_block_index" = "$resource_block_index" ] ||
            reply '{"ok":false,"error":"stale-resource-request"}'
        resource_tmp="$MOBILE_RESOURCE_DIR/response.tmp.$$"
        printf '%s\n%s\n%s\n%s\n%s\n' "$session_id" "$reply_request_id" "$reply_resource_path" "$reply_block_index" "$reply_payload" >"$resource_tmp"
        chmod 0600 "$resource_tmp" && mv "$resource_tmp" "$MOBILE_RESOURCE_DIR/response" || {
            rm -f "$resource_tmp"
            reply '{"ok":false,"error":"resource-response-unavailable"}'
        }
        reply '{"ok":true}'
        ;;
esac
