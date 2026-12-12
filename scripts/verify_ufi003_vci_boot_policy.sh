#!/bin/sh
# Enforce the phone-owned VCI boot policy in source staging and final rootfs.
set -eu

[ "${1:-}" = --rootfs-root ] && [ "$#" -eq 2 ] || {
    echo 'usage: verify_ufi003_vci_boot_policy.sh --rootfs-root <rootfs>' >&2
    exit 2
}
rootfs="$2"
config="$rootfs/etc/config/bluetooth_a30m"
init="$rootfs/etc/init.d/rfcomm_a30m"
defaults="$rootfs/etc/uci-defaults/99-modem-led-status"

[ -x "$init" ] && [ -x "$defaults" ]
[ "$(awk '$1 == "option" && $2 == "enabled" {print $3}' "$config")" = "'0'" ] || {
    echo 'VCI background retries must default to disabled' >&2; exit 1
}
grep -Fq '/etc/init.d/rfcomm_a30m disable' "$defaults"
if grep -Eq '/etc/init.d/rfcomm_a30m[[:space:]]+(enable|start|restart)' "$defaults"; then
    echo 'First boot must not enable automatic RFCOMM retries' >&2; exit 1
fi
for link in "$rootfs"/etc/rc.d/S*rfcomm_a30m; do
    if [ -e "$link" ] || [ -L "$link" ]; then
        echo "Unexpected automatic RFCOMM startup link: $link" >&2; exit 1
    fi
done

# OpenWrt calls rc.common enable with IPKG_INSTROOT while constructing images.
# START must be empty there, otherwise it recreates S95 before first boot.
(
    IPKG_INSTROOT="$rootfs"
    . "$init"
    [ -z "${START:-}" ] || {
        echo 'Image preparation would enable automatic RFCOMM startup' >&2; exit 1
    }
)

# Execute the real init function with isolated UCI/procd implementations.
# A stale startup link must also remain harmless when UCI is off or absent.
(
    . "$init"
    uci() {
        [ "$*" = '-q get bluetooth_a30m.settings.enabled' ] || exit 1
        [ "$test_enabled" != missing ] || return 1
        printf '%s\n' "$test_enabled"
    }
    procd_open_instance() { opened=$((opened + 1)); }
    procd_set_param() { params=$((params + 1)); }
    procd_close_instance() { closed=$((closed + 1)); }
    for test_enabled in 0 missing '' invalid 2; do
        opened=0; params=0; closed=0
        start_service
        [ "$opened:$params:$closed" = 0:0:0 ] || {
            echo "Disabled/missing UCI registered a respawning manager: $test_enabled" >&2; exit 1
        }
    done
    test_enabled=1; opened=0; params=0; closed=0
    start_service
    [ "$opened:$params:$closed" = 1:4:1 ] || {
        echo 'Explicit background-service opt-in no longer works' >&2; exit 1
    }
)
echo 'UFI003 phone-owned VCI boot policy tests passed.'
