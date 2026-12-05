#!/bin/sh
# Observe association, controlled-port authorization and DHCP separately.
# Only a sustained, known failure may trigger a rate-limited reassociation.
set -u

INTERFACE='wifi_sta'
WIRELESS_DEVICE='phy0-sta0'
ASSOCIATION_POLL_SECONDS=15
AUTH_SETTLE_SECONDS=60
DHCP_SETTLE_SECONDS=45
RENEW_INTERVAL_SECONDS=45
RENEWS_BEFORE_REASSOC=3
REASSOC_COOLDOWN_SECONDS=600
LOG_TAG='sta_dhcp_recover'

log() { logger -t "$LOG_TAG" "$*"; }

now_seconds() {
    # Boot-relative time is unaffected by RTC correction or NTP.
    awk '{print int($1)}' /proc/uptime
}

# Distinguish a negative observation from a failed/unsupported query.
read_link() {
    peer=''; port='unknown'; connected_seconds=''
    link_state='unknown'
    link_output=$(iw dev "$WIRELESS_DEVICE" link 2>/dev/null) || return 0
    peer=$(printf '%s\n' "$link_output" | awk '/^Connected to / {print $3; exit}')
    if [ -z "$peer" ]; then
        if printf '%s\n' "$link_output" | grep -q '^Not connected\.'; then
            link_state='unassociated'
        fi
        return 0
    fi
    link_state='associated'
    station_output=$(iw dev "$WIRELESS_DEVICE" station dump 2>/dev/null) || return 0
    # Authorization and connection age must come from the associated peer's
    # record. Missing fields must not be borrowed from a different station.
    station_output=$(printf '%s\n' "$station_output" | awk -v peer="$peer" '
        $1 == "Station" { selected = ($2 == peer) }
        selected { print }
    ')
    station_peer=$(printf '%s\n' "$station_output" | awk '$1 == "Station" {print $2; exit}')
    [ "$station_peer" = "$peer" ] || return 0
    authorization=$(printf '%s\n' "$station_output" | awk '$1 == "authorized:" {print $2; exit}')
    case "$authorization" in yes|no) port="$authorization" ;; esac
    connected_seconds=$(printf '%s\n' "$station_output" | awk '$1 == "connected" && $2 == "time:" {print $3; exit}')
    case "$connected_seconds" in ''|*[!0-9]*) connected_seconds='' ;; esac
}

# 0: address present, 1: empty address list, 2: status unknown.
has_ipv4() {
    status_output=$(ubus call "network.interface.$INTERFACE" status 2>/dev/null) || return 2
    status_output=$(printf '%s\n' "$status_output" | tr '\n' ' ')
    if printf '%s\n' "$status_output" | grep -q '"ipv4-address"[[:space:]]*:[[:space:]]*\[[[:space:]]*{'; then
        return 0
    fi
    if printf '%s\n' "$status_output" | grep -q '"ipv4-address"[[:space:]]*:[[:space:]]*\[[[:space:]]*\]'; then
        return 1
    fi
    return 2
}

enter_state() {
    [ "$state" != "$1" ] || return 0
    state="$1"; state_since=$now; renew_rounds=0
    next_renew=$((now + DHCP_SETTLE_SECONDS))
    log "$2"
}

cooldown_expired() {
    [ -z "$last_reassoc" ] || [ $((now - last_reassoc)) -ge "$REASSOC_COOLDOWN_SECONDS" ]
}

request_renew() {
    if result=$(ubus call "network.interface.$INTERFACE" renew 2>&1); then
        log "DHCP renew accepted by netifd (lease not yet confirmed): $result"
    else
        log "DHCP renew rejected: $result"
    fi
}

reassociate() {
    expected_port="$1"; expected_peer="$peer"; expected_connected="$connected_seconds"
    # Recheck just before acting: never act on an unknown or changed link.
    read_link
    [ "$link_state:$port:$peer" = "associated:$expected_port:$expected_peer" ] || return 0
    if [ -n "$connected_seconds" ] && [ -n "$expected_connected" ] &&
       [ "$connected_seconds" -lt "$expected_connected" ]; then
        return 0
    fi
    if [ "$port" = yes ]; then
        if has_ipv4; then return 0; else [ "$?" -eq 1 ] || return 0; fi
    fi
    last_reassoc=$now
    if result=$(iw dev "$WIRELESS_DEVICE" disconnect 2>&1); then
        log "Requested re-association after sustained $state failure: $result"
    else
        log "Re-association request failed: $result"
    fi
    # A fresh link receives new handshake/DHCP windows even when its transient
    # disconnect happens entirely between observations.
    state='init'; last_peer=''; previous_connected=''
}

state='init'; state_since=0; renew_rounds=0; next_renew=0
last_reassoc=''; last_peer=''; previous_connected=''

while :; do
    now=$(now_seconds)
    case "$now" in
        ''|*[!0-9]*) log 'Monotonic clock unavailable; no recovery action.'; sleep "$ASSOCIATION_POLL_SECONDS"; continue ;;
    esac
    read_link
    if [ "$link_state" != associated ]; then
        last_peer=''; previous_connected=''
        enter_state "$link_state" "STA link is $link_state; waiting for a reliable association."
    elif [ "$port" = unknown ]; then
        enter_state unknown 'STA authorization is unknown; no recovery action.'
    else
        if [ "$peer" != "$last_peer" ] || {
            [ -n "$connected_seconds" ] && [ -n "$previous_connected" ] &&
            [ "$connected_seconds" -lt "$previous_connected" ];
        }; then
            state='init'
        fi
        last_peer="$peer"; previous_connected="$connected_seconds"
        if [ "$port" = no ]; then
            enter_state authorizing 'STA is associated; allowing the WPA handshake to settle.'
            if [ $((now - state_since)) -ge "$AUTH_SETTLE_SECONDS" ] && cooldown_expired; then
                reassociate no
            fi
        elif has_ipv4; then
            enter_state leased 'STA is associated, authorized and holds an IPv4 address.'
        else
            lease_result=$?
            if [ "$lease_result" -ne 1 ]; then
                enter_state unknown 'STA DHCP status is unknown; no recovery action.'
            else
                enter_state pending 'STA is authorized without IPv4; allowing DHCP to settle.'
                if [ "$now" -ge "$next_renew" ]; then
                    if [ "$renew_rounds" -ge "$RENEWS_BEFORE_REASSOC" ] && cooldown_expired; then
                        reassociate yes
                    else
                        request_renew
                        [ "$renew_rounds" -ge "$RENEWS_BEFORE_REASSOC" ] || renew_rounds=$((renew_rounds + 1))
                        next_renew=$((now + RENEW_INTERVAL_SECONDS))
                    fi
                fi
            fi
        fi
    fi
    sleep "$ASSOCIATION_POLL_SECONDS"
done
