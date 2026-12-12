#!/bin/sh
# Prove the gate rejects each old boot path, including a stale init link.
set -eu
root="${1:-.}"
root="$(CDPATH= cd -- "$root" && pwd)"
gate="$root/scripts/verify_ufi003_vci_boot_policy.sh"
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT HUP INT TERM
mkdir -p "$temp/etc/config" "$temp/etc/init.d" "$temp/etc/uci-defaults" "$temp/etc/rc.d"
reset_fixture() {
    cp "$root/files/etc/config/bluetooth_a30m" "$temp/etc/config/"
    cp "$root/files/etc/init.d/rfcomm_a30m" "$temp/etc/init.d/"
    cp "$root/files/etc/uci-defaults/99-modem-led-status" "$temp/etc/uci-defaults/"
    chmod +x "$temp/etc/init.d/rfcomm_a30m" "$temp/etc/uci-defaults/99-modem-led-status"
}
reject_fixture() {
    if /bin/sh "$gate" --rootfs-root "$temp" >"$temp/result" 2>&1; then
        echo "VCI boot policy gate accepted regression: $1" >&2; exit 1
    fi
}
reset_fixture
/bin/sh "$gate" --rootfs-root "$temp"
sed -i "s/option enabled '0'/option enabled '1'/" "$temp/etc/config/bluetooth_a30m"
reject_fixture enabled-by-default
reset_fixture
sed -i '/uci -q get bluetooth_a30m.settings.enabled/d' "$temp/etc/init.d/rfcomm_a30m"
reject_fixture unguarded-procd-respawn
reset_fixture
sed -i 's|/etc/init.d/rfcomm_a30m disable|/etc/init.d/rfcomm_a30m enable|' "$temp/etc/uci-defaults/99-modem-led-status"
reject_fixture first-boot-enable
reset_fixture
ln -s ../init.d/rfcomm_a30m "$temp/etc/rc.d/S95rfcomm_a30m"
reject_fixture automatic-start-link
rm -f "$temp/etc/rc.d/S95rfcomm_a30m"
reset_fixture
sed -i '/IPKG_INSTROOT/d' "$temp/etc/init.d/rfcomm_a30m"
reject_fixture image-build-auto-enable
echo 'UFI003 VCI boot policy negative regression tests passed (5/5).'
