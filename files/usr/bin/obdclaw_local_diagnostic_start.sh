#!/bin/sh
# Phone-selected startup of the manifest's package under a local UI session.
# Vehicle libraries retain their own license checks.
set -eu
base="${OBDCLAW_DIAGNOSTIC_BASE:-/tmp/obdclaw-runner}"
runtime_root="${OBDCLAW_RUNTIME_ROOT:-/overlay/obdclaw/runtime}"
sessions="${OBDCLAW_RUNNER_SESSION_DIR:-/tmp/obdclaw-runner-sessions}"
lock="${OBDCLAW_DIAGNOSTIC_START_LOCK:-/tmp/obdclaw-diagnostic-start.lock}"
candidates="${OBDCLAW_VEHICLE_CANDIDATES:-/overlay/obdclaw/vehicle-candidates}"
v2_controller="${OBDCLAW_EMDB_V2_CONTROLLER:-/usr/libexec/obdclaw-emdb-v2-control}"
fail(){ printf '{"ok":false,"error":"%s"}\n' "$1";exit 0; }
safe_id(){ case "$1" in ''|*[!A-Za-z0-9_-]*)return 1;;esac;[ "${#1}" -le 128 ]; }
safe_relative(){ case "$1" in ''|/*|*..*|*[!A-Za-z0-9_./-]*)return 1;;esac;[ "${#1}" -le 256 ]; }
v2_positive(){ case "$1" in ''|0*|*[!0-9]*)return 1;;esac;[ "${#1}" -le 16 ]; }
canonical_id(){ printf '%s\n' "$1" | LC_ALL=C grep -Eq '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$'; }
generic_registry_valid(){
    [ "$candidate_runtime_profile" = svci.vehicle-runtime.arm64.v1 ] || return 1
    canonical_id "$candidate_asset_package" && canonical_id "$candidate_resource_id" &&
        canonical_id "$candidate_library_resource_id" || return 1
    [ "$candidate_resource_id" != "$candidate_library_resource_id" ] || return 1
    safe_relative "$candidate_cipher_path" && safe_relative "$candidate_library_cipher_path" || return 1
    case "$candidate_cipher_path" in *.emdb) ;;*) return 1;; esac
    case "$candidate_library_cipher_path" in */libscan.so.emdb) ;;*) return 1;; esac
    case "$candidate_cipher_path" in "$candidate_target"/*) ;;*) return 1;; esac
    [ "$candidate_target/libscan.so.emdb" = "$candidate_library_cipher_path" ] || return 1
    v2_positive "$candidate_issue_serial" && v2_positive "$candidate_cipher_size" || return 1
    [ "${#candidate_cipher_sha}" -eq 64 ] &&
        case "$candidate_cipher_sha" in *[!0-9a-f]*) return 1;; esac
    v2_positive "$candidate_library_issue_serial" && v2_positive "$candidate_library_plain_size" || return 1
    [ "$candidate_library_plain_size" -ge 64 ] && [ "$candidate_library_plain_size" -le 281474976645120 ] || return 1
    [ "$candidate_library_cipher_size" -eq $((56 + candidate_library_plain_size + 16 * ((candidate_library_plain_size + 65535) / 65536))) ] || return 1
    [ "${#candidate_library_cipher_sha}" -eq 64 ] && [ "${#candidate_library_plain_sha}" -eq 64 ] || return 1
    case "$candidate_library_cipher_sha$candidate_library_plain_sha" in *[!0-9a-f]*) return 1;; esac
    return 0
}
load_v2_candidate(){
    local selected_id="${1:-OBD}"
    candidate_package "$selected_id" || return 1
    if [ "$selected_id" = OBD ]; then
        v2_registry="$candidate_dir/obd-v2.record"
    else
        v2_registry="$candidate_dir/vehicle-v2.record"
    fi
    [ -x "$v2_controller" ] && [ -f "$v2_registry" ] && [ ! -L "$v2_registry" ] || return 1
    # The controller verifies root ownership and mode 0400/0600. Minimal 410
    # images do not provide the stat utility.
    [ "$(wc -c <"$v2_registry")" -le 256 ] || return 1
    {
        IFS= read -r v2_asset && IFS= read -r v2_serial &&
            IFS= read -r v2_size && IFS= read -r v2_sha || return 1
        extra=""
        if IFS= read -r extra || [ -n "$extra" ]; then return 1; fi
    } <"$v2_registry"
    printf '%s\n' "$v2_asset" | LC_ALL=C grep -Eq '^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$' || return 1
    case "$v2_asset" in *xtool*|*autool*|*xt10*) return 1;; esac
    [ "${#v2_asset}" -le 128 ] && v2_positive "$v2_serial" && v2_positive "$v2_size" || return 1
    [ "$v2_serial" -le 9007199254740991 ] && [ "$v2_size" -ge 73 ] && [ "$v2_size" -le 281543696121896 ] || return 1
    case "$v2_sha" in *[!a-f0-9]*) return 1;; esac
    [ "${#v2_sha}" -eq 64 ] || return 1
    if [ "$selected_id" = OBD ]; then
        [ "$candidate_target" = OBD/OBD/V10.12 ] &&
            [ "$candidate_resource" = OBD/OBD/V10.12/EN_DATA.emdb ] || return 1
    else
        generic_registry_valid || return 1
    fi
    if [ "$selected_id" = OBD ]; then
        candidate_asset_package="$v2_asset"; candidate_issue_serial="$v2_serial"
        candidate_cipher_size="$v2_size"; candidate_cipher_sha="$v2_sha"
    fi
    v2_asset="$candidate_asset_package"; v2_serial="$candidate_issue_serial"
    v2_size="$candidate_cipher_size"; v2_sha="$candidate_cipher_sha"
    v2_launchable=false; v2_authorization=unavailable; v2_scope=""
    if "$v2_controller" ready "$candidate_dir" "$v2_asset" "$v2_serial" "$v2_size" "$v2_sha" >/dev/null 2>&1; then
        v2_launchable=true; v2_authorization=authorized
        v2_scope="${candidate_asset_package}.menu.v1"
        if "$v2_controller" ready-full "$candidate_dir" "$v2_asset" "$v2_serial" "$v2_size" "$v2_sha" >/dev/null 2>&1; then
            v2_scope="${candidate_asset_package}.full.v1"
        fi
    fi
    return 0
}
load_package(){
    [ -s "$base/bundle_manifest.json" ] || fail runtime-missing
    [ -x "$base/bin/launch_real_package_runner.sh" ] || [ -x "$base/bin/launch_selected_vehicle_runner.sh" ] || fail runtime-missing
    version_dir="$(sed -n 's/.*"vehicleVersionDir"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9_./-]*\)".*/\1/p' "$base/bundle_manifest.json")"
    runtime_profile="$(sed -n 's/.*"runtimeProfile"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9_.-]*\)".*/\1/p' "$base/bundle_manifest.json")"
    case "$version_dir" in ''|/*|*..*)fail invalid-runtime-manifest;;esac
    [ -s "$base/vehicles/$version_dir/libscan.so" ] || [ -s "$base/vehicles/$version_dir/libscan.so.emdb" ] || fail package-missing
    package_parent="${version_dir%/*}";package_id="${package_parent##*/}";package_version="${version_dir##*/}"
    safe_id "$package_id" || fail invalid-runtime-manifest
}
candidate_library_valid(){
    if [ -s "$candidate_dir/$candidate_target/libscan.so" ]; then
        [ "$(sha256sum "$candidate_dir/$candidate_target/libscan.so" | cut -d ' ' -f 1)" = "$candidate_so_digest" ]
        return
    fi
    [ -s "$candidate_dir/$candidate_target/libscan.so.emdb" ] && [ -x "$v2_controller" ] &&
        "$v2_controller" check-candidate "$candidate_dir" "$candidate_so_digest" >/dev/null 2>&1
}
candidate_package(){
    candidate_error=package-not-installed
    candidate_id="$1"
    safe_id "$candidate_id" || return 1
    registry="$candidates/registry/$candidate_id"
    [ -f "$registry" ] && [ ! -L "$registry" ] || return 1
    candidate_stage="$(sed -n '1p' "$registry")"
    candidate_version="$(sed -n '2p' "$registry")"
    candidate_target="$(sed -n '3p' "$registry")"
    candidate_resource="$(sed -n '4p' "$registry")"
    candidate_digest="$(sed -n '5p' "$registry")"
    candidate_so_digest="$(sed -n '6p' "$registry")"
    candidate_runtime_profile="$(sed -n '7p' "$registry")"
    candidate_asset_package="$(sed -n '8p' "$registry")"
    candidate_resource_id="$(sed -n '9p' "$registry")"
    candidate_issue_serial="$(sed -n '10p' "$registry")"
    candidate_cipher_size="$(sed -n '11p' "$registry")"
    candidate_cipher_sha="$(sed -n '12p' "$registry")"
    candidate_cipher_path="$(sed -n '13p' "$registry")"
    candidate_library_resource_id="$(sed -n '14p' "$registry")"
    candidate_library_cipher_path="$(sed -n '15p' "$registry")"
    candidate_library_issue_serial="$(sed -n '16p' "$registry")"
    candidate_library_cipher_size="$(sed -n '17p' "$registry")"
    candidate_library_cipher_sha="$(sed -n '18p' "$registry")"
    candidate_library_plain_size="$(sed -n '19p' "$registry")"
    candidate_library_plain_sha="$(sed -n '20p' "$registry")"
    safe_id "$candidate_stage" && safe_relative "$candidate_version" &&
        safe_relative "$candidate_target" && safe_relative "$candidate_resource" || return 1
    [ "${candidate_target##*/}" = "$candidate_version" ] || return 1
    [ "${#candidate_digest}" -eq 64 ] && [ "${#candidate_so_digest}" -eq 64 ] || return 1
    case "$candidate_digest$candidate_so_digest" in *[!0-9a-f]*)return 1;;esac
    case "$candidate_target" in */"$candidate_id"/*|*/DG_*/*) ;;*)return 1;;esac
    if [ "$candidate_runtime_profile" = svci.vehicle-runtime.arm64.v1 ]; then
        generic_registry_valid || return 1
    else
        [ -z "$candidate_runtime_profile" ] || return 1
        [ "$candidate_resource" = "$candidate_target/EN_DATA.emdb" ] || return 1
    fi
    candidate_dir="$candidates/$candidate_stage"
    candidate_error=package-integrity-failed
    [ -f "$candidate_dir/checksums.sha256" ] && [ -f "$candidate_dir/verified.sha256" ] &&
        [ "$(cat "$candidate_dir/verified.sha256")" = "$candidate_digest" ] &&
        [ "$(sha256sum "$candidate_dir/checksums.sha256" | cut -d ' ' -f 1)" = "$candidate_digest" ] &&
        candidate_library_valid &&
        [ -x "$candidates/launch_selected_vehicle_runner.sh" ] || return 1
}
kill_tree() (
    parent="$1"
    for file in /proc/[0-9]*/stat;do
        [ -r "$file" ] || continue
        record="$(cat "$file" 2>/dev/null)" || continue
        fields="${record##*) }";set -- $fields
        [ "${2:-}" = "$parent" ] || continue
        child="${file#/proc/}";child="${child%/stat}";kill_tree "$child"
    done
    kill -TERM "$parent" 2>/dev/null || true
)
action="${1:-}";sid="${2:-}"
if [ "$action" = start-v2 ] || [ "$action" = menu-verify-v2 ]; then
    [ "$#" -eq 6 ] && safe_id "$sid" || fail invalid-v2-selection
    [ -r "$sessions/$sid" ] || fail unknown-session
    [ "$(cat "$base/tmp/mobile-resource/active-session" 2>/dev/null || true)" = "$sid" ] || fail stale-session
    requested_v2_id="${OBDCLAW_V2_APP_ID:-OBD}"
    load_v2_candidate "$requested_v2_id" && [ "$v2_launchable" = true ] || fail v2-start-unavailable
    [ "$requested_v2_id" = OBD ] || {
        [ "${OBDCLAW_V2_TARGET:-}" = "${candidate_target%/*}" ] &&
        [ "${OBDCLAW_V2_VERSION:-}" = "$candidate_version" ] &&
        [ "${OBDCLAW_V2_RESOURCE_PATH:-}" = "$candidate_resource" ] &&
        [ "${OBDCLAW_V2_RESOURCE_ID:-}" = "$candidate_resource_id" ] &&
        [ "${OBDCLAW_V2_CIPHER_PATH:-}" = "$candidate_cipher_path" ] || fail package-selection-changed
    }
    requested_sha="$(printf '%s' "$6" | tr 'A-F' 'a-f')"
    [ "$3" = "$v2_asset" ] && [ "$4" = "$v2_serial" ] &&
        [ "$5" = "$v2_size" ] && [ "$requested_sha" = "$v2_sha" ] || fail package-selection-changed
    if [ "$action" = start-v2 ]; then
        rfcomm -a 2>/dev/null | grep -Eq 'rfcomm0:.*(connected|clean)' || fail vci-disconnected
    fi
    # Controller rechecks authorization and owns the existing diagnostic lock
    # before returning pending. It must service the lease outside the CGI.
    OBDCLAW_EMDB_V2_BUNDLE="$candidate_dir" \
        exec "$v2_controller" "$action" "$sid" "$v2_asset" "$v2_serial" "$v2_size" "$v2_sha" "$lock"
fi
if [ "$action" = supervise ];then
    safe_id "$sid" || exit 2
    launcher=""
    cleanup(){ trap - EXIT HUP INT TERM;[ -z "$launcher" ] || { kill_tree "$launcher";wait "$launcher" 2>/dev/null || true; };rm -f "$sessions/.menu-verify-$sid" "$lock/owner";rmdir "$lock" 2>/dev/null || true; }
    trap cleanup EXIT;trap 'exit 143' HUP INT TERM
    CLOUD_DIAG_SESSION_ID="$sid" CLOUD_DIAG_MENU_VERIFY="${CLOUD_DIAG_MENU_VERIFY:-0}" sh "${CLOUD_DIAG_SELECTED_LAUNCHER:-$base/bin/launch_real_package_runner.sh}" </dev/null >"$base/logs/launcher.log" 2>&1 &
    launcher=$!
    while kill -0 "$launcher" 2>/dev/null;do
        [ "$(cat "$base/tmp/mobile-resource/active-session" 2>/dev/null || true)" = "$sid" ] || exit 0
        sleep 1
    done
    wait "$launcher";exit "$?"
fi
load_package
case "$action" in
    list)
        printf '{"ok":true,"packages":['
        separator=""
        if [ "$package_id" != OBD ] && [ -z "$runtime_profile" ]; then
            printf '{"id":"%s","version":"%s","launchable":true}' "$package_id" "$package_version"
            separator=,
        fi
        for registry in "$candidates"/registry/*;do
            [ -f "$registry" ] || continue
            alias_id="${registry##*/}"
            [ "$alias_id" != "$package_id" ] || [ -n "$runtime_profile" ] || continue
            [ "$alias_id" != OBD ] || continue
            candidate_package "$alias_id" || continue
            if [ "$candidate_runtime_profile" = svci.vehicle-runtime.arm64.v1 ] && load_v2_candidate "$alias_id"; then
                printf '%s{"id":"%s","target":"%s","version":"%s","runtimeProfile":"%s","launchable":%s,"authorizationStatus":"%s","authorizationScope":"%s","resourcePath":"%s","resourceIdentity":{"formatVersion":2,"packageId":"%s","resourceId":"%s","issueSerial":%s,"size":%s,"sha256":"%s"},"libraryIdentity":{"schema":"obdclaw.encrypted-vehicle.v1","packageId":"%s","resourceId":"%s","abi":"arm64-v8a","issueSerial":%s,"plainSize":%s,"cipherSize":%s,"plainSha256":"%s","cipherSha256":"%s","formatVersion":2,"blockSize":65536}}' \
                    "$separator" "$alias_id" "${candidate_target%/*}" "$candidate_version" "$candidate_runtime_profile" "$v2_launchable" "$v2_authorization" "$v2_scope" "$candidate_resource" "$v2_asset" "$candidate_resource_id" "$v2_serial" "$v2_size" "$v2_sha" "$v2_asset" "$candidate_library_resource_id" "${candidate_library_issue_serial:-1}" "${candidate_library_plain_size:-64}" "${candidate_library_cipher_size:-1}" "${candidate_library_plain_sha:-$candidate_so_digest}" "${candidate_library_cipher_sha:-$candidate_so_digest}"
            else
                printf '%s{"id":"%s","target":"%s","version":"%s","launchable":true,"resourcePath":"%s"}' "$separator" "$alias_id" "${candidate_target%/*}" "$candidate_version" "$candidate_resource"
            fi
            separator=,
        done
        if load_v2_candidate OBD; then
            printf '%s{"id":"OBD","target":"OBD/OBD","version":"V10.12","launchable":%s,"authorizationStatus":"%s","authorizationScope":"%s","resourcePath":"OBD/OBD/V10.12/EN_DATA.emdb","resourceIdentity":{"formatVersion":2,"packageId":"%s","resourceId":"obd.mdb.en_data","issueSerial":%s,"size":%s,"sha256":"%s"}}' \
                "$separator" "$v2_launchable" "$v2_authorization" "$v2_scope" "$v2_asset" "$v2_serial" "$v2_size" "$v2_sha"
        fi
        printf ']}\n';exit 0;;
    start|menu-verify) ;;
    *) fail unsupported-action;;
esac
safe_id "$sid" || fail invalid-session
requested_package="${3:-}"
[ "$requested_package" != OBD ] || fail v2-selection-required
expected_target="${4:-}";expected_version="${5:-}"
if [ -n "$expected_target$expected_version" ];then
    safe_relative "$expected_target" && safe_relative "$expected_version" || fail invalid-package-selection
    [ -n "$expected_target" ] && [ -n "$expected_version" ] || fail invalid-package-selection
    selected_target="$package_parent";selected_version="$package_version"
    if [ "$requested_package" != "$package_id" ];then
        candidate_package "$requested_package" || fail "$candidate_error"
        selected_target="${candidate_target%/*}";selected_version="$candidate_version"
    fi
    [ "$selected_target" = "$expected_target" ] && [ "$selected_version" = "$expected_version" ] || fail package-selection-changed
fi
if [ "$action" = menu-verify ] && [ "$requested_package" = "$package_id" ];then
    fail menu-verify-requires-vehicle-candidate
fi
if [ "$requested_package" != "$package_id" ];then
    candidate_package "$requested_package" || fail "$candidate_error"
    export CLOUD_DIAG_SELECTED_VEHICLE_DIR="$candidate_dir/$candidate_target"
    export CLOUD_DIAG_SELECTED_LAUNCHER="$candidates/launch_selected_vehicle_runner.sh"
    package_id="$requested_package"
fi
[ -r "$sessions/$sid" ] || fail unknown-session
[ "$(cat "$base/tmp/mobile-resource/active-session" 2>/dev/null || true)" = "$sid" ] || fail stale-session
if [ "$action" = menu-verify ];then
    export CLOUD_DIAG_MENU_VERIFY=1
else
    rfcomm -a 2>/dev/null | grep -Eq 'rfcomm0:.*(connected|clean)' || fail vci-disconnected
fi
bundle="$(readlink -f "$runtime_root/current")";root="$(readlink -f "$runtime_root")"
case "$bundle" in "$root"/*) ;;*)fail runtime-path-rejected;;esac
(cd "$bundle" && sha256sum -c checksums.sha256) >/dev/null 2>&1 || fail runtime-integrity-failed
mkdir "$lock" 2>/dev/null || fail diagnostic-start-busy
printf '%s\n' "$sid" >"$lock/owner"
if [ "$action" = menu-verify ];then
    printf '%s\n' "$package_id" >"$sessions/.menu-verify-$sid"
else
    rm -f "$sessions/.menu-verify-$sid"
fi
mkdir -p "$base/logs"
(trap '' HUP;exec "$0" supervise "$sid") </dev/null >"$base/logs/app-start-supervisor.log" 2>&1 &
printf '{"ok":true,"pending":true,"packageId":"%s","sessionId":"%s"}\n' "$package_id" "$sid"
