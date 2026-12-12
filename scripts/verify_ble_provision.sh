#!/bin/sh
# Verify the exact tested BLE implementation in staged source or final ext4.
set -eu
control_root=''; rootfs_root=''; rootfs_image=''
while [ "$#" -gt 0 ]; do
    [ "$#" -ge 2 ] || exit 2
    case "$1" in
        --control-root) control_root="$2" ;;
        --rootfs-root) rootfs_root="$2" ;;
        --rootfs-image) rootfs_image="$2" ;;
        *) exit 2 ;;
    esac
    shift 2
done
[ -n "$control_root" ] || exit 2
paths='usr/bin/obdclaw_ble_provision
usr/bin/obdclaw-ble-label
usr/bin/obdclaw-ble-capability
usr/bin/svci-set-sta-hotspot
usr/lib/svci_ble_protocol.py
usr/lib/svci_sta_profile.py
etc/init.d/obdclaw_ble_provision'
if [ -n "$rootfs_image" ]; then
    [ -z "$rootfs_root" ] || exit 2
    rootfs_root=$(mktemp -d)
    trap 'rm -rf "$rootfs_root"' EXIT HUP INT TERM
    for path in $paths; do
        mkdir -p "$rootfs_root/$(dirname "$path")"
        debugfs -R "dump -p /$path $rootfs_root/$path" "$rootfs_image" >/dev/null 2>&1
    done
    # Confirm target dependencies and enabled init, including the interpreter.
    debugfs -R 'stat /usr/bin/python3' "$rootfs_image" 2>/dev/null | grep -q 'Inode:' || exit 1
    startup=$(debugfs -R 'stat /etc/rc.d/S96obdclaw_ble_provision' "$rootfs_image" 2>/dev/null)
    printf '%s\n' "$startup" | grep -q 'Type: symlink' || exit 1
    printf '%s\n' "$startup" | grep -Fq 'Fast link dest: "../init.d/obdclaw_ble_provision"' || exit 1
    debugfs -R 'cat /usr/lib/opkg/status' "$rootfs_image" 2>/dev/null > "$rootfs_root/packages"
    for package in python3-light python3-asyncio python3-cryptodomex python3-pynacl python3-dbus-fast; do
        awk -v package="$package" 'BEGIN { RS="" } $0 ~ "(^|\n)Package: " package "(\n|$)" && $0 ~ /Status: install ok installed/ { found=1 } END { exit !found }' "$rootfs_root/packages" || {
            echo "BLE dependency absent: $package" >&2; exit 1
        }
    done
fi
[ -n "$rootfs_root" ] || exit 2
for path in $paths; do
    [ -f "$rootfs_root/$path" ] || { echo "Missing BLE file: $path" >&2; exit 1; }
    cmp "$control_root/files/$path" "$rootfs_root/$path" || exit 1
    case "$path" in
        usr/lib/*) ;;
        *) [ -x "$rootfs_root/$path" ] || { echo "Non-executable BLE entry point: $path" >&2; exit 1; } ;;
    esac
done
echo 'BLE provisioning staged/image identity gate passed.'
