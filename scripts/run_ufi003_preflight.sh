#!/bin/sh
# Single source of truth for every UFI003 release or rootfs hot-patch preflight.
set -eu

root="${1:-.}"
cd "$root"

/bin/sh ./scripts/verify_ufi003_workflow_policy.sh .
for diy_script in diy-part1.sh diy-part2.sh; do
    if LC_ALL=C grep -q "$(printf '\r')" "$diy_script"; then
        echo "CRLF/CR in workflow DIY script: $diy_script" >&2
        exit 1
    fi
    /bin/bash -n "$diy_script"
done
python3 ./scripts/test_ufi003_candidate_workflow.py --root .
/bin/sh ./scripts/test_wcn36xx_scan_band_guard.sh .
python3 ./scripts/test_ufi003_taskset_image.py
/bin/sh ./scripts/verify_ufi003_config_consistency.sh config/ufi003.config
/bin/sh ./scripts/test_ufi003_sta_profile.sh .
/bin/sh ./scripts/test_sta_dhcp_recover.sh .
python3 ./scripts/test_ufi003_sta_recovery_gate.py --root .
/bin/sh ./scripts/test_rfcomm_a30m_bluez_readiness.sh .
/bin/sh ./scripts/test_ufi003_vci_boot_policy.sh .
/bin/sh ./scripts/test_ufi003_dropbear_startup.sh .
/bin/sh ./scripts/test_obdclaw_local_control.sh .
/bin/sh ./scripts/test_obdclaw_local_control_setup.sh .
/bin/sh ./scripts/test_obdclaw_runner_auth.sh .
/bin/sh ./scripts/test_obdclaw_runner_authority_install.sh .
python3 ./tests/test_emdb_v2_control.py
/bin/sh ./scripts/test_svci_ufi003_source_stage.sh .
/bin/sh ./scripts/verify_svci_ufi003_release.sh .

python3 ./scripts/test_ble_provision.py --root .
python3 ./scripts/test_ble_provision_image.py --root .
dbus-run-session -- python3 ./scripts/test_ble_provision_dbus.py --root .

echo 'SVCI UFI003 unified preflight passed.'
