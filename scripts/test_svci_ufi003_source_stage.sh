#!/bin/sh
# Reproduces the workflow's staged-rootfs release gate invocation.
set -eu

root="${1:-.}"
control_root="$(CDPATH= cd -- "$root" && pwd)"
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
gate="$script_dir/verify_svci_ufi003_release.sh"
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT HUP INT TERM

mkdir -p "$temp/openwrt"
cp -R "$root/." "$temp/openwrt/"
rm -rf "$temp/openwrt/scripts"

(
    cd "$temp/openwrt"
    /bin/sh "$gate" --control-root "$control_root" --rootfs-root .
)

syntax_fixture="$temp/openwrt/files/usr/bin/svci-syntax-regression"
for failure in malformed crlf; do
    case "$failure" in
        malformed) printf '#!/bin/sh\nif true; then\n' > "$syntax_fixture" ;;
        crlf) printf '#!/bin/sh\r\nexit 0\r\n' > "$syntax_fixture" ;;
    esac
    chmod 0755 "$syntax_fixture"
    if /bin/sh "$gate" --control-root "$control_root" --rootfs-root "$temp/openwrt" > "$temp/syntax-result" 2>&1; then
        echo "Source gate accepted a $failure custom runtime script" >&2
        exit 1
    fi
    grep -Fq 'custom shell script failed syntax validation' "$temp/syntax-result"
done
rm -f "$syntax_fixture"

for module in obdclaw_emdb_v2_control.py svci_claw_device.py; do
    path="files/usr/libexec/$module"
    printf '\n# stale module\n' >> "$temp/openwrt/$path"
    if /bin/sh "$gate" --control-root "$control_root" --rootfs-root "$temp/openwrt" > "$temp/module-result" 2>&1; then
        echo "Source gate accepted a stale $module" >&2
        exit 1
    fi
    grep -Fq "staged controller module mismatch: $module" "$temp/module-result"
    cp "$control_root/$path" "$temp/openwrt/$path"
done

echo 'SVCI UFI003 staged source release gate passed.'
