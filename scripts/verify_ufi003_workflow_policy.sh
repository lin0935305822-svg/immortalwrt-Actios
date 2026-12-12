#!/bin/sh
# Fail before an expensive cloud build when workflow safety invariants regress.
set -eu

root="${1:-.}"
cd "$root"

workflow='.github/workflows/Build_高通410 imm.yml'
[ -f "$workflow" ] || { echo "missing 410 workflow: $workflow" >&2; exit 1; }

require_text() {
    grep -Fq -- "$1" "$workflow" || {
        echo "410 workflow policy missing: $1" >&2
        exit 1
    }
}

# TZ is a process environment setting.  System-wide mutation is optional,
# runner-dependent, and previously aborted an otherwise valid release build.
if grep -R -n -E '(^|[[:space:]])(sudo[[:space:]]+)?timedatectl[[:space:]]+set-timezone' .github/workflows; then
    echo 'workflow policy violation: do not mutate a runner system time zone; use TZ only' >&2
    exit 1
fi

if [ -e '.github/workflows/Build_??410 imm.yml' ]; then
    echo 'Remove the malformed duplicate 410 workflow; it bypasses the reviewed fix' >&2
    exit 1
fi

require_text 'Apply UFI003 WCN36xx scan band fix'
require_text 'CONFIG_PACKAGE_libffi=y'
require_text 'test -f package/libs/libffi/Makefile'
require_text 'Verify compiled UFI003 WCN36xx source'
require_text 'scripts/apply_ufi003_wcn36xx_fix.sh'
require_text '--prepared-source'
require_text '/bin/sh "$GITHUB_WORKSPACE/scripts/verify_ufi003_taskset_image.sh" "$image_raw"'
require_text 'verify_ufi003_sta_recovery.sh'
require_text '--rootfs-image "$image_raw"'
require_text 'publish_release:'
require_text "UPLOAD_RELEASE: \${{ inputs.publish_release && 'true' || 'false' }}"
require_text 'if: always() && inputs.publish_release && !inputs.ramoops_diag'
publish_default=$(awk '
    /^      publish_release:/ { selected = 1; next }
    selected && /^      [a-z_]+:/ { exit }
    selected && $1 == "default:" { print $2 }
' "$workflow")
[ "$publish_default" = false ] || {
    echo 'Test builds must default to artifact-only, without release publication' >&2
    exit 1
}
require_text 'TZ: Asia/Shanghai'
require_text '/bin/sh ./scripts/run_ufi003_preflight.sh .'
require_text '--control-root "$GITHUB_WORKSPACE"'
require_text '--rootfs-root "$GITHUB_WORKSPACE/openwrt"'
require_text 'Build time zone: $TZ'
require_text 'svci-release-provenance.v1'
require_text 'sourceCommit'
require_text 'workflowRunUrl'
require_text 'FLASH_PACKAGE_SHA256'

require_text 'Restore libffi for locked UFI003 builds'
require_text "if: inputs.profile == 'ufi003'"
require_text 'diagnostics/libffi-3.4.7/Makefile'
require_text 'openwrt/package/libs/libffi/Makefile'

for script in \
    './scripts/verify_ufi003_workflow_policy.sh .' \
    './scripts/test_ufi003_taskset_image.py' \
    './scripts/test_wcn36xx_scan_band_guard.sh .' \
    './scripts/test_sta_dhcp_recover.sh .' \
    './scripts/test_ufi003_sta_recovery_gate.py --root .' \
    './scripts/test_ufi003_candidate_workflow.py --root .' \
    './scripts/test_ufi003_vci_boot_policy.sh .' \
    './scripts/verify_ufi003_config_consistency.sh config/ufi003.config' \
    './scripts/test_rfcomm_a30m_bluez_readiness.sh .' \
    './scripts/test_ufi003_dropbear_startup.sh .' \
    './scripts/test_obdclaw_local_control.sh .' \
    './scripts/test_obdclaw_runner_auth.sh .' \
    './scripts/test_obdclaw_runner_authority_install.sh .' \
    './scripts/test_svci_ufi003_source_stage.sh .' \
    './scripts/verify_svci_ufi003_release.sh .'; do
    grep -Fq "$script" scripts/run_ufi003_preflight.sh || {
        echo "unified preflight is missing: $script" >&2
        exit 1
    }
done

echo 'SVCI UFI003 workflow policy gate passed.'
