#!/bin/sh
# Require final/staged STA recovery and VCI boot policy to match tested source.
set -eu
control_root=''; rootfs_root=''; rootfs_image=''
while [ "$#" -gt 0 ]; do
    [ "$#" -ge 2 ] || exit 2
    case "$1" in
        --control-root) control_root="$2" ;;
        --rootfs-root) rootfs_root="$2" ;;
        --rootfs-image) rootfs_image="$2" ;;
        *) echo "unexpected argument: $1" >&2; exit 2 ;;
    esac
    shift 2
done
[ -n "$control_root" ] || { echo 'missing explicit control root' >&2; exit 2; }
recovery_paths='usr/bin/sta_dhcp_recover.sh
etc/init.d/sta_dhcp_recover
etc/config/bluetooth_a30m
etc/init.d/rfcomm_a30m
etc/uci-defaults/99-modem-led-status'
if [ -n "$rootfs_image" ]; then
    [ -z "$rootfs_root" ] || exit 2
    rootfs_root=$(mktemp -d)
    trap 'rm -rf "$rootfs_root"' EXIT HUP INT TERM
    for path in $recovery_paths; do
        mkdir -p "$rootfs_root/$(dirname "$path")"
        debugfs -R "dump -p /$path $rootfs_root/$path" "$rootfs_image" >/dev/null 2>&1
    done
    # Inspect directory entries in the image itself. Dumping ordinary files
    # alone would miss startup links, including links with missing targets.
    rc_stat=$(debugfs -R 'stat /etc/rc.d' "$rootfs_image" 2>/dev/null)
    printf '%s\n' "$rc_stat" | grep -Eq 'Type:[[:space:]]*directory' || {
        echo 'Missing or unreadable rootfs startup directory' >&2; exit 1
    }
    rc_entries=$(debugfs -R 'ls -p /etc/rc.d' "$rootfs_image" 2>/dev/null)
    printf '%s\n' "$rc_entries" | awk -F/ '
        /^[[:space:]]*$/ { next }
        $1 != "" || NF < 7 { invalid = 1 }
        $6 == "." { dot = 1 }
        $6 == ".." { parent = 1 }
        $6 ~ /^S.*rfcomm_a30m$/ { forbidden = 1 }
        END { exit (invalid || !dot || !parent || forbidden) ? 1 : 0 }
    ' || { echo 'Invalid rootfs startup listing or automatic RFCOMM startup link' >&2; exit 1; }
fi
[ -n "$rootfs_root" ] || { echo 'missing explicit rootfs root/image' >&2; exit 2; }
for path in $recovery_paths; do
    [ -f "$rootfs_root/$path" ] || { echo "Recovery file is missing: $path" >&2; exit 1; }
    case "$path" in
        etc/config/*) ;;
        *) [ -x "$rootfs_root/$path" ] || { echo "Recovery script is not executable: $path" >&2; exit 1; } ;;
    esac
    cmp "$control_root/files/$path" "$rootfs_root/$path" || {
        echo "Recovery file differs from tested source: $path" >&2; exit 1
    }
done
/bin/sh "$control_root/scripts/verify_ufi003_vci_boot_policy.sh" --rootfs-root "$rootfs_root"
echo 'UFI003 STA/VCI recovery source/image identity gate passed.'
