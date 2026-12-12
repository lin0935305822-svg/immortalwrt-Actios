# UFI003 Wi-Fi recovery source fix — physical acceptance pending

This working-tree change addresses the scan RX NULL dereference, invalid-channel
survey updates, and the reviewed STA recovery defects. It is not a firmware
release or a physical acceptance record. No device was modified during validation.

## Affected invariants

- WCN3620 remains a 2.4 GHz-only radio. Scan metadata must not select an
  unregistered band, and an unregistered frequency must be rejected before survey
  updates and normal RX delivery.
- Association, controlled-port authorization and IPv4 availability are separate
  observations. Stale IPv4 must not establish link health, and unknown query
  results must not authorize recovery actions.
- Normal WPA handshakes receive a 60-second observation window. Authorized links
  receive a 45-second DHCP window before renew, with three renew rounds before
  reassociation. Cooldowns use boot-relative time, with at least 600 seconds
  between reassociation attempts. A changed link receives fresh settling windows.
- Authorization and connection age belong to the associated AP's station record;
  missing fields must not be borrowed from another record. Recovery rechecks the
  peer, authorization, connection age and, when applicable, IPv4 before disconnect.
- procd owns the named watcher instance and its lifecycle. Recovery does not reset
  the shared WCNSS radio or call ifdown. An accepted renew request is not logged as
  a successful DHCP transaction.

## Integration and validation

The reviewed WCN36xx patch and its pinned backports fixture are present in this
working tree. The workflow stages the patch for UFI003 and checks the compiled
source against the reviewed patch. The DHCP source/image gate requires explicit
control and rootfs roots and verifies executable modes and byte identity. The
workflow invokes it on the final raw rootfs image.

The subsequent full review extended that gate to compare the VCI configuration,
RFCOMM init and first-boot defaults as well. It rejects automatic RFCOMM startup
entries directly in the ext4 image, including dangling symlinks, and executes the
isolated boot-policy checks on the extracted files. Runtime script attributes
preserve LF line endings; the source-stage gate checks shell syntax and rejects
CRLF/CR, with malformed-script and CRLF negative regressions.

Validation completed in WSL Ubuntu on 2026-12-05:

- `scripts/run_ufi003_preflight.sh .`: passed, including the staged-source gate.
- DHCP behavior: 24 timed scenarios plus procd registration passed. Coverage
  includes normal handshake, stale IPv4, missing/failed queries, foreign station
  records, AP changes, same-AP reconnection, cooldowns, failed actions and races
  immediately before recovery.
- WCN36xx: vulnerable source reproduced the NULL fault in a userspace child;
  135 patched-source cases passed, including all 2-bit band/5-bit channel
  combinations on the single-band radio and retained registered 5 GHz mappings.
- Staged/ext4 gate: matching files accepted; altered, missing and non-executable
  files, automatic RFCOMM startup links and dangling startup links rejected.
  These ext4 images were synthetic test fixtures, not build output.
- Full review: 65 shell files and 3 Python files parsed successfully. A targeted
  scan of changed/untracked paths found no NUL-containing binary files or private
  key PEM markers; this is not a claim of exhaustive secret detection.
- `git diff --check`: passed. Staged release hygiene: no staged paths.

The current branch still diverges from origin/main. Restoring these specific
integration files does not merge or reconcile all other branch differences.
No GitHub Actions build, final firmware artifact or image gate result was created
by this validation. All changes remain uncommitted.

## Required physical follow-up

Before publication, validate a matching built artifact and replace the affected
physical acceptance record: CDC diagnostics, STA/DHCP/TLS readiness, `hci0`,
bluetoothd, A30M pairing/SDP/RFCOMM, controlled recovery with the AP continuously
powered, and cold boots. Capture boot ID, uptime, authorization, DHCP exchange,
recovery actions and beacon-loss counts. Verify that ordinary handshakes are not
interrupted and that unknown query results do not trigger recovery. Exercise the
scan RX trigger with evidence of actual path coverage; time without a restart is
insufficient on its own. Firmware provenance, hashes and boot/rootfs-only flash
review remain prerequisites for any separately authorized device test.
