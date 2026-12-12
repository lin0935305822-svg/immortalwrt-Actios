#!/bin/sh
# Restore program links after reboot. Never launches Runner or installs grants.
set -eu
runtime_root="${OBDCLAW_RUNTIME_ROOT:-/overlay/obdclaw/runtime}"
handoff="${OBDCLAW_RUNTIME_HANDOFF:-/tmp/obdclaw-runner}"
[ -L "$runtime_root/current" ] || { echo 'runtime-not-installed' >&2; exit 1; }
root="$(readlink -f "$runtime_root")"
bundle="$(readlink -f "$runtime_root/current")"
case "$bundle" in "$root"/*) ;; *) echo 'runtime-path-rejected' >&2; exit 1;; esac
id="${bundle##*/}"
case "$id" in ''|*[!0-9a-f]*) exit 1;; esac
[ "${#id}" -eq 24 ] || exit 1
[ -f "$bundle/checksums.sha256" ] && [ -f "$bundle/bundle_manifest.json" ] || exit 1
(cd "$bundle" && sha256sum -c checksums.sha256) >/dev/null
mkdir -p "$handoff/tmp/mobile-resource" "$handoff/logs"
chmod 0700 "$handoff" "$handoff/tmp" "$handoff/tmp/mobile-resource" "$handoff/logs"
for name in bin lib resources vehicles android-runtime bundle_manifest.json; do
    [ -e "$bundle/$name" ] || exit 1
    if [ -e "$handoff/$name" ] && [ ! -L "$handoff/$name" ]; then
        echo "runtime-layout-conflict:$name" >&2; exit 1
    fi
done
for name in bin lib resources vehicles android-runtime bundle_manifest.json; do
    ln -snf "$bundle/$name" "$handoff/$name"
done
printf '%s\n' "$id" >"$handoff/tmp/runtime-prepared.tmp.$$"
mv "$handoff/tmp/runtime-prepared.tmp.$$" "$handoff/tmp/runtime-prepared"
echo "Runtime programs prepared: $id; Runner remains stopped until authorized."
