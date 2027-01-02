#!/bin/sh
# Source-stage gate for SVCI UFI003 release builds.
set -eu

script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
control_root="$(dirname "$script_dir")"
root=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        --control-root) control_root="$2"; shift 2 ;;
        --rootfs-root) root="$2"; shift 2 ;;
        *) [ -z "$root" ] || { echo "unexpected argument: $1" >&2; exit 2; }; root="$1"; shift ;;
    esac
done

[ -n "$root" ] || { echo 'missing rootfs root' >&2; exit 2; }
cd "$root"

require_file() {
    [ -f "$1" ] || { echo "missing required file: $1" >&2; exit 1; }
}

require_exec() {
    [ -x "$1" ] || { echo "required script is not executable: $1" >&2; exit 1; }
}

require_config_once() {
    value="$1"
    config_file="config/ufi003.config"
    [ "$(tr -d '\r' < "$config_file" | grep -cx "$value")" -eq 1 ] || {
        echo "missing or duplicated UFI003 config: $value" >&2
        exit 1
    }
}

verify_all_custom_scripts_executable() {
    for directory in files/etc/init.d files/etc/uci-defaults files/etc/hotplug.d files/usr/bin files/usr/sbin files/www/cgi-bin; do
        [ -d "$directory" ] || { echo "missing custom script directory: $directory" >&2; exit 1; }
        non_executable="$(find "$directory" -type f ! -perm -0100 -print -quit)"
        [ -z "$non_executable" ] || {
            echo "custom script is not executable: $non_executable" >&2
            exit 1
        }
        # Permissions alone do not make a Windows-edited script runnable.
        # Parse the actual staged bytes, including extensionless init scripts.
        find "$directory" -type f -exec /bin/sh -c '
            for script do
                IFS= read -r header < "$script" || true
                case "$header" in
                    "#!/bin/sh"*)
                        cr=$(printf "\r")
                        if grep -q "$cr" "$script"; then
                            echo "CRLF/CR in custom shell script: $script" >&2
                            exit 1
                        fi
                        /bin/sh -n "$script" || exit 1
                        ;;
                esac
            done
        ' syntax-check {} + || {
            echo "custom shell script failed syntax validation in $directory" >&2
            exit 1
        }
    done
}

# This check runs before the machine profile is moved into OpenWrt's .config.
if [ -f config/ufi003.config ]; then
    require_config_once 'CONFIG_PACKAGE_kmod-bluetooth=y'
    require_config_once 'CONFIG_PACKAGE_kmod-btqcomsmd=y'
    require_config_once 'CONFIG_PACKAGE_bluez-daemon=y'
    require_config_once 'CONFIG_PACKAGE_bluez-utils=y'
    require_config_once 'CONFIG_PACKAGE_bluez-libs=y'
    require_config_once 'CONFIG_PACKAGE_dbus=y'
    require_config_once 'CONFIG_PACKAGE_python3-light=y'
    require_config_once 'CONFIG_PACKAGE_python3-asyncio=y'
    require_config_once 'CONFIG_PACKAGE_python3-cryptodomex=y'
    require_config_once 'CONFIG_PACKAGE_python3-pynacl=y'
    ! tr -d '\r' < config/ufi003.config | grep -Fx 'CONFIG_PACKAGE_python3-cryptography=y'
    require_config_once 'CONFIG_PACKAGE_python3-dbus-fast=y'
    require_config_once 'CONFIG_PACKAGE_python3-logging=y'
    require_config_once 'CONFIG_PACKAGE_avahi-nodbus-daemon=y'
    require_config_once 'CONFIG_PACKAGE_uhttpd=y'
    require_config_once 'CONFIG_PACKAGE_libuhttpd-openssl=y'
    require_config_once 'CONFIG_PACKAGE_openssl-util=y'
    require_config_once 'CONFIG_PACKAGE_dropbear=y'
    ! tr -d '\r' < config/ufi003.config | grep -Fx '# CONFIG_PACKAGE_openssl-util is not set'
    ! tr -d '\r' < config/ufi003.config | grep -Fx 'CONFIG_PACKAGE_kmod-hci-uart=y'
    ! tr -d '\r' < config/ufi003.config | grep -Fx 'CONFIG_PACKAGE_kmod-btusb=y'
fi

verify_all_custom_scripts_executable

require_file files/usr/sbin/obdclaw_led_status
require_file files/usr/bin/bluetooth_spp_manager.sh
require_file files/usr/bin/rfcomm_a30m_bind.sh
require_file files/usr/bin/obdclaw_bt_coex_test.sh
require_file files/usr/bin/usb_console_debug.sh
require_file files/usr/bin/sta_dhcp_recover.sh
require_file files/usr/bin/obdclaw_local_control_setup.sh
require_file files/usr/bin/obdclaw_runner_authority_install.sh
require_file files/www/cgi-bin/obdclaw-device-identity.cgi
require_file files/www/cgi-bin/obdclaw-control.cgi
require_file files/www/cgi-bin/obdclaw-runner.cgi
require_file files/etc/config/uhttpd
require_file files/etc/config/wireless
require_file files/etc/config/network
require_file files/etc/avahi/services/obdclaw.service
require_exec files/usr/bin/svci-set-sta-hotspot
require_exec files/usr/bin/obdclaw_ble_provision
require_exec files/usr/bin/obdclaw-ble-label
require_exec files/usr/bin/obdclaw-ble-capability
require_exec files/etc/init.d/obdclaw_ble_provision
for module in obdclaw_emdb_v2_control.py svci_claw_device.py; do
    path="files/usr/libexec/$module"
    require_file "$path"
    cmp -s "$control_root/$path" "$path" || {
        echo "staged controller module mismatch: $module" >&2
        exit 1
    }
    python3 -B -c 'import pathlib, sys; p = pathlib.Path(sys.argv[1]); compile(p.read_bytes(), str(p), "exec")' "$path"
done
require_exec files/usr/libexec/obdclaw-emdb-v2-control
require_file files/usr/lib/svci_sta_profile.py
require_file files/usr/lib/svci_ble_protocol.py
grep -Fq '<type>_obdclaw._tcp</type>' files/etc/avahi/services/obdclaw.service
grep -Fq '<port>8443</port>' files/etc/avahi/services/obdclaw.service
require_file files/etc/config/dropbear
require_file files/etc/uci-defaults/92-obdclaw-tls-firewall

require_exec files/etc/init.d/obdclaw_led_status
require_exec files/etc/init.d/usb_acm_console
require_exec files/etc/init.d/bluetooth_spp_service
require_exec files/etc/init.d/rfcomm_a30m
require_exec files/usr/sbin/obdclaw_led_status
require_exec files/usr/bin/bluetooth_spp_manager.sh
require_exec files/usr/bin/rfcomm_a30m_bind.sh
require_exec files/usr/bin/usb_console_debug.sh
require_exec files/usr/bin/sta_dhcp_recover.sh
require_exec files/etc/init.d/sta_dhcp_recover
require_exec files/etc/init.d/obdclaw_local_control
require_exec files/etc/init.d/obdclaw_uhttpd_watchdog
require_exec files/etc/uci-defaults/92-obdclaw-tls-firewall
require_exec files/usr/bin/obdclaw_local_control_setup.sh
require_exec files/usr/bin/obdclaw_runner_authority_install.sh
require_exec files/www/cgi-bin/obdclaw-device-identity.cgi
require_exec files/www/cgi-bin/obdclaw-control.cgi
require_exec files/www/cgi-bin/obdclaw-runner.cgi

grep -Fq 'set_timer "$red" 700 700' files/usr/sbin/obdclaw_led_status
grep -Fq 'set_timer "$red" 120 120' files/usr/sbin/obdclaw_led_status
grep -Fq 'set_timer "$blue" 120 120' files/usr/sbin/obdclaw_led_status
grep -Fq 'set_timer "$blue" 1000 1000' files/usr/sbin/obdclaw_led_status
/bin/sh "$control_root/scripts/verify_ufi003_sta_profile.sh" --rootfs-root .
/bin/sh "$control_root/scripts/verify_ufi003_sta_recovery.sh" --control-root "$control_root" --rootfs-root files
/bin/sh "$control_root/scripts/verify_ufi003_vci_boot_policy.sh" --rootfs-root files
grep -Fq 'modprobe btqca' files/usr/bin/bluetooth_spp_manager.sh
grep -Fq 'modprobe btqcomsmd' files/usr/bin/bluetooth_spp_manager.sh
grep -Fq '/etc/init.d/bluetoothd start' files/usr/bin/bluetooth_spp_manager.sh
grep -Fq 'Pairing successful' files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq 'sdptool browse' files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq 'rfcomm -i hci0 bind' files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq "LOCK_DIR='/tmp/rfcomm_a30m.lock'" files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq "SCAN_COMMAND='scan bredr'" files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq "printf '%s\\n' \"\$SCAN_COMMAND\"" files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq 'bluez_control_ready()' files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq 'bluetoothctl show' files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq 'Deferring pairing for $mac until BlueZ is ready.' files/usr/bin/rfcomm_a30m_bind.sh
grep -Fq 'emit_vci_status()' files/usr/bin/usb_console_debug.sh
grep -Fq 'emit_sta_status()' files/usr/bin/usb_console_debug.sh
grep -Fq 'sta status' files/usr/bin/usb_console_debug.sh
grep -Fq 'sta status rc=' files/usr/bin/usb_console_debug.sh
grep -Fq "INTERFACE='wifi_sta'" files/usr/bin/sta_dhcp_recover.sh
grep -Fq "WIRELESS_DEVICE='phy0-sta0'" files/usr/bin/sta_dhcp_recover.sh
grep -Fq 'DHCP_SETTLE_SECONDS=45' files/usr/bin/sta_dhcp_recover.sh
grep -Fq 'AUTH_SETTLE_SECONDS=60' files/usr/bin/sta_dhcp_recover.sh
grep -Fq 'RENEW_INTERVAL_SECONDS=45' files/usr/bin/sta_dhcp_recover.sh
grep -Fq '/proc/uptime' files/usr/bin/sta_dhcp_recover.sh
grep -Fq 'while :' files/usr/bin/sta_dhcp_recover.sh
grep -Fq 'ubus call "network.interface.$INTERFACE" renew' files/usr/bin/sta_dhcp_recover.sh
grep -Fq "link_state='unknown'" files/usr/bin/sta_dhcp_recover.sh
if grep -Eq '(^|[^[:alnum:]_])wifi[[:space:]]+(down|reload)|ifdown' files/usr/bin/sta_dhcp_recover.sh; then
    echo 'STA recovery must not tear down a wireless interface' >&2
    exit 1
fi
grep -Fq 'vci target=' files/usr/bin/usb_console_debug.sh
grep -Fq 'vci rfcomm' files/usr/bin/usb_console_debug.sh
grep -Fq '/tmp/rfcomm_a30m_sdp.log' files/usr/bin/usb_console_debug.sh
grep -Fq "list listen_https '0.0.0.0:8443'" files/etc/config/uhttpd
if grep -Eq '^[[:space:]]*(list|option)[[:space:]]+listen_http[[:space:]]' files/etc/config/uhttpd; then
    echo 'unencrypted local control listener found' >&2
    exit 1
fi
grep -Fq 'replayed-token' files/www/cgi-bin/obdclaw-control.cgi
grep -Fq 'unsupported-action' files/www/cgi-bin/obdclaw-control.cgi
grep -Fq 'form_field deviceId' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'PHONE_CHALLENGE' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'PHONE_PAIR_REQUEST' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'phone-approval-required' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'wrong-device' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq "tr -d '-' </proc/sys/kernel/random/uuid" files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'capture_native_frame' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq "reply 'null'" files/www/cgi-bin/obdclaw-runner.cgi
if grep -Fq 'platform-status' files/www/cgi-bin/obdclaw-runner.cgi; then
    echo 'Runner CGI must not synthesize a diagnostic UI frame' >&2
    exit 1
fi
grep -Fq 'obdclaw-ui-json.awk' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'undeclared-control' files/www/cgi-bin/obdclaw-ui-json.awk
grep -Fq 'disabled-control' files/www/cgi-bin/obdclaw-ui-json.awk
grep -Fq 'native-type-mismatch' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'native-frame-too-large' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq 'UI_MAX_FRAME_BYTES=131072' files/www/cgi-bin/obdclaw-ui-contract.sh
grep -Fq 'stale-frame' files/www/cgi-bin/obdclaw-runner.cgi
grep -Fq '"clockUnix"' files/www/cgi-bin/obdclaw-device-identity.cgi
grep -Fq 'authority key must be Ed25519' files/usr/bin/obdclaw_runner_authority_install.sh
grep -Fq 'openssl req -x509' files/usr/bin/obdclaw_local_control_setup.sh
grep -Fq '/etc/init.d/obdclaw_local_control start' files/etc/uci-defaults/99-modem-led-status
grep -Fq '/etc/init.d/uhttpd restart' files/etc/uci-defaults/99-modem-led-status
grep -Fq '/etc/init.d/obdclaw_uhttpd_watchdog enable' files/etc/uci-defaults/99-modem-led-status
grep -Fq 'Status: 404 Not Found' files/www/cgi-bin/obdclaw-debug.cgi
grep -Fq "firewall.wifi_sta_control.name='wifi_sta'" files/etc/uci-defaults/92-obdclaw-tls-firewall
grep -Fq "firewall.obdclaw_dev_sidecar_ssh.src='wifi_sta'" files/etc/uci-defaults/92-obdclaw-tls-firewall
grep -Fq "firewall.obdclaw_dev_sidecar_ssh.src_ip='192.168.0.0/24'" files/etc/uci-defaults/92-obdclaw-tls-firewall
grep -Fq "firewall.obdclaw_dev_sidecar_ssh.dest_port='22'" files/etc/uci-defaults/92-obdclaw-tls-firewall
grep -Fq "option enable '1'" files/etc/config/dropbear
grep -Fq "option Port '22'" files/etc/config/dropbear
grep -Fq '/etc/init.d/dropbear enable' files/etc/uci-defaults/99-modem-led-status
grep -Fq '/etc/init.d/dropbear start' files/etc/uci-defaults/99-modem-led-status
if grep -Eq 'dropbear\.@dropbear\[0\]\.(DirectInterface|Interface)' files/etc/uci-defaults/92-obdclaw-tls-firewall; then
    echo 'Dropbear must not bind directly to wifi_sta' >&2
    exit 1
fi
if grep -Fq 'firewall.obdclaw_tls_control.src_ip=' files/etc/uci-defaults/92-obdclaw-tls-firewall; then
    echo 'TLS control must accept the current STA DHCP subnet' >&2
    exit 1
fi
grep -Fq "firewall.obdclaw_tls_control.dest_port='8443'" files/etc/uci-defaults/92-obdclaw-tls-firewall
grep -Fq "firewall.obdclaw_tls_control.target='ACCEPT'" files/etc/uci-defaults/92-obdclaw-tls-firewall
grep -Fq "firewall.obdclaw_mdns.src='wifi_sta'" files/etc/uci-defaults/92-obdclaw-tls-firewall
grep -Fq "firewall.obdclaw_mdns.dest_port='5353'" files/etc/uci-defaults/92-obdclaw-tls-firewall

if grep -Eq 'hciattach|ttyHS0|ttyMSM1|ttyS1' files/usr/bin/bluetooth_spp_manager.sh; then
    echo 'forbidden UART Bluetooth fallback found' >&2
    exit 1
fi

if grep -Fq '"$bluetoothd_bin" --compat --noplugin=avrcp,network &' files/usr/bin/bluetooth_spp_manager.sh \
    && ! grep -Fq 'OpenWrt BlueZ service is unavailable; using direct fallback.' files/usr/bin/bluetooth_spp_manager.sh; then
    echo 'uncontrolled direct bluetoothd startup found' >&2
    exit 1
fi

if grep -Fq 'ifdown wifi_sta' files/usr/bin/obdclaw_bt_coex_test.sh; then
    echo 'forbidden Wi-Fi STA teardown found' >&2
    exit 1
fi

/bin/sh "$control_root/scripts/verify_ble_provision.sh" --control-root "$control_root" --rootfs-root files

echo 'SVCI UFI003 source release gate passed.'
