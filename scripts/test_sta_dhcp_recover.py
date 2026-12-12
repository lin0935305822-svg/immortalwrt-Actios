#!/usr/bin/env python3
"""Run the real watcher against timed OpenWrt command substitutes."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import tempfile

MOCK = r'''#!/bin/sh
command=${0##*/}
read -r t < "$MOCK_ROOT/clock"
case "$command" in
awk)
    if [ "${2:-}" = /proc/uptime ]; then echo "$t"; else exec /usr/bin/awk "$@"; fi ;;
sleep)
    t=$((t + $1)); echo "$t" > "$MOCK_ROOT/clock"
    if [ "$t" -ge "$MOCK_END" ]; then kill -TERM "$PPID"; fi ;;
logger) printf 'log %s %s\n' "$t" "$*" >> "$MOCK_ROOT/events" ;;
date|ifup) printf 'forbidden %s %s\n' "$t" "$command" >> "$MOCK_ROOT/events"; exit 1 ;;
iw)
    case "$*" in
    *' link')
        [ "$MOCK_MODE" != link_error ] || exit 1
        if [ "$MOCK_MODE" = stale_lease ] || { [ "$MOCK_MODE" = lost_link ] && [ "$t" -ge 150 ]; }; then
            echo 'Not connected.'; exit 0
        fi
        peer=00:11:22:33:44:55
        if [ "$MOCK_MODE" = roam ] && [ "$t" -ge 75 ]; then peer=00:11:22:33:44:66; fi
        if [ "$MOCK_MODE" = link_race ] && [ "$t" -eq 180 ]; then
            n=0; [ ! -f "$MOCK_ROOT/link-race" ] || read -r n < "$MOCK_ROOT/link-race"
            echo $((n + 1)) > "$MOCK_ROOT/link-race"
            [ "$n" -eq 0 ] || peer=00:11:22:33:44:66
        fi
        echo "Connected to $peer (on phy0-sta0)" ;;
    *' station dump')
        [ "$MOCK_MODE" != station_error ] || exit 1
        if [ "$MOCK_MODE" = foreign_station_authorization ]; then
            printf '%s\n' 'Station 00:11:22:33:44:55 (on phy0-sta0)' \
                'Station 00:11:22:33:44:99 (on phy0-sta0)' \
                ' authorized: yes' ' connected time: 100 seconds'
            exit 0
        fi
        if [ "$MOCK_MODE" = authorization_race ] && [ "$t" -eq 180 ]; then
            n=0; [ ! -f "$MOCK_ROOT/authorization-race" ] || read -r n < "$MOCK_ROOT/authorization-race"
            echo $((n + 1)) > "$MOCK_ROOT/authorization-race"
            if [ "$n" -ne 0 ]; then
                printf '%s\n' 'Station 00:11:22:33:44:55 (on phy0-sta0)' ' authorized: no'
                exit 0
            fi
        fi
        if [ "$MOCK_MODE" = station_query_race ] && [ "$t" -eq 180 ]; then
            n=0; [ ! -f "$MOCK_ROOT/query-race" ] || read -r n < "$MOCK_ROOT/query-race"
            echo $((n + 1)) > "$MOCK_ROOT/query-race"
            [ "$n" -eq 0 ] || exit 1
        fi
        peer=00:11:22:33:44:55; connected=$((t + 100))
        if [ "$MOCK_MODE" = roam ] && [ "$t" -ge 75 ]; then peer=00:11:22:33:44:66; fi
        if [ "$MOCK_MODE" = same_ap_reconnect ] && [ "$t" -ge 75 ]; then connected=$((t - 75)); fi
        if [ "$MOCK_MODE" = same_ap_race ] && [ "$t" -eq 180 ]; then
            n=0; [ ! -f "$MOCK_ROOT/station-race" ] || read -r n < "$MOCK_ROOT/station-race"
            echo $((n + 1)) > "$MOCK_ROOT/station-race"
            [ "$n" -eq 0 ] || connected=0
        fi
        if [ "$MOCK_MODE" = foreign_station_first ]; then
            printf '%s\n' 'Station 00:11:22:33:44:99 (on phy0-sta0)' \
                ' authorized: no' ' connected time: 1 seconds'
        fi
        echo "Station $peer (on phy0-sta0)"
        [ "$MOCK_MODE" != missing_authorization ] || exit 0
        if [ "$MOCK_MODE" = unauthorized ] || { [ "$MOCK_MODE" = handshake ] && [ "$t" -lt 45 ]; }; then
            echo ' authorized: no'
        else echo ' authorized: yes'; fi
        echo " connected time: $connected seconds" ;;
    *' disconnect')
        printf 'disconnect %s\n' "$t" >> "$MOCK_ROOT/events"
        [ "$MOCK_MODE" != disconnect_error ] ;;
    *) exit 2 ;;
    esac ;;
ubus)
    case "${3:-}" in
    status)
        [ "$MOCK_MODE" != status_error ] || exit 1
        if [ "$MOCK_MODE" = status_query_race ] && [ "$t" -eq 180 ]; then
            n=0; [ ! -f "$MOCK_ROOT/status-query-race" ] || read -r n < "$MOCK_ROOT/status-query-race"
            echo $((n + 1)) > "$MOCK_ROOT/status-query-race"
            [ "$n" -eq 0 ] || exit 1
        fi
        if [ "$MOCK_MODE" = missing_status ]; then echo '{}'; exit 0; fi
        leased=0
        case "$MOCK_MODE" in healthy|stale_lease) leased=1;; handshake) [ "$t" -lt 45 ] || leased=1;; esac
        [ ! -f "$MOCK_ROOT/lease" ] || leased=1
        if [ "$MOCK_MODE" = lease_race ] && [ "$t" -ge 180 ]; then
            n=0; [ ! -f "$MOCK_ROOT/status-race" ] || read -r n < "$MOCK_ROOT/status-race"
            echo $((n + 1)) > "$MOCK_ROOT/status-race"
            [ "$n" -eq 0 ] || leased=1
        fi
        if [ "$leased" -eq 1 ]; then
            printf '%s\n' '{' ' "ipv4-address": [' ' {"address":"192.0.2.1"}' ' ]' '}'
        else printf '%s\n' '{' ' "ipv4-address": []' '}'; fi ;;
    renew)
        printf 'renew %s\n' "$t" >> "$MOCK_ROOT/events"
        [ "$MOCK_MODE" != renew_success ] || : > "$MOCK_ROOT/lease"
        if [ "$MOCK_MODE" = renew_error ]; then echo 'request rejected' >&2; exit 1; fi ;;
    *) exit 2 ;;
    esac ;;
*) exit 2 ;;
esac
'''


def run_case(root, temp, mode, duration):
    work = temp / mode
    bins = work / 'bin'
    bins.mkdir(parents=True)
    (work / 'clock').write_text('0\n')
    (work / 'events').write_text('')
    for name in ['awk', 'sleep', 'logger', 'date', 'ifup', 'iw', 'ubus']:
        path = bins / name
        path.write_text(MOCK)
        path.chmod(0o755)
    env = dict(os.environ, PATH=str(bins) + ':' + os.environ['PATH'],
               MOCK_ROOT=str(work), MOCK_MODE=mode, MOCK_END=str(duration))
    process = subprocess.Popen(['/bin/sh', str(root / 'files/usr/bin/sta_dhcp_recover.sh')],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise AssertionError(f'{mode}: watcher did not yield to the test clock')
    assert process.returncode == -signal.SIGTERM, (mode, process.returncode, stdout, stderr)
    events = (work / 'events').read_text().splitlines()
    assert not any(e.startswith('forbidden ') for e in events), (mode, events)
    assert not stderr, (mode, stderr)
    actions = {name: [int(e.split()[1]) for e in events if e.startswith(name + ' ')]
               for name in ['renew', 'disconnect']}
    return events, actions


def test_init(root):
    # Execute the actual init entry point without starting any native service.
    code = r'''
set -eu
. "$1"
[ "$USE_PROCD" = 1 ]
procd_open_instance() { printf 'instance %s\n' "$*"; }
procd_set_param() { printf 'param %s\n' "$*"; }
procd_close_instance() { echo close; }
start_service
start_service
'''
    result = subprocess.run(['/bin/sh', '-c', code, 'init-test', str(root / 'files/etc/init.d/sta_dhcp_recover')],
                            capture_output=True, text=True, check=True)
    lines = result.stdout.splitlines()
    assert [s for s in lines if s.startswith('instance ')] == ['instance sta_dhcp_recover'] * 2
    assert lines.count('param command /bin/sh /usr/bin/sta_dhcp_recover.sh') == 2
    assert lines.count('param respawn 3600 5 5') == 2
    assert lines.count('close') == 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    count = 0
    with tempfile.TemporaryDirectory(prefix='ufi003-dhcp-regression-') as name:
        temp = Path(name)
        for mode in ['healthy', 'stale_lease', 'handshake', 'station_error', 'missing_authorization',
                     'link_error', 'status_error', 'missing_status', 'foreign_station_authorization']:
            events, actions = run_case(root, temp, mode, 240)
            assert actions == {'renew': [], 'disconnect': []}, (mode, actions)
            if mode == 'stale_lease':
                assert not any('holds an IPv4' in e for e in events)
            count += 1
        events, actions = run_case(root, temp, 'unauthorized', 720)
        assert actions == {'renew': [], 'disconnect': [60, 660]}, actions
        count += 1
        events, actions = run_case(root, temp, 'renew_success', 240)
        assert actions == {'renew': [45], 'disconnect': []}, actions
        assert any('holds an IPv4' in e for e in events)
        count += 1
        for mode in ['pending', 'renew_error', 'disconnect_error', 'foreign_station_first']:
            events, actions = run_case(root, temp, mode, 285)
            assert actions == {'renew': [45, 90, 135, 240], 'disconnect': [180]}, (mode, actions)
            if mode == 'renew_error': assert any('renew rejected' in e for e in events)
            if mode == 'disconnect_error': assert any('Re-association request failed' in e for e in events)
            assert not any('holds an IPv4' in e for e in events)
            count += 1
        for mode in ['roam', 'same_ap_reconnect']:
            events, actions = run_case(root, temp, mode, 270)
            assert actions == {'renew': [45, 120, 165, 210], 'disconnect': [255]}, (mode, actions)
            count += 1
        for mode in ['lost_link', 'link_race', 'same_ap_race', 'lease_race',
                     'authorization_race', 'station_query_race', 'status_query_race']:
            events, actions = run_case(root, temp, mode, 195)
            assert actions == {'renew': [45, 90, 135], 'disconnect': []}, (mode, actions)
            count += 1
    test_init(root)
    print(f'STA DHCP recovery behavior tests passed ({count} timed scenarios and procd lifecycle registration).')


if __name__ == '__main__':
    main()
