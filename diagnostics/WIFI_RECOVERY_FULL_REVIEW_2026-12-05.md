# Wi-Fi recovery full source review — 2026-12-05

Scope: the current UFI003 recovery changes, pinned driver patch, build integration,
source/image gates, boot policy and regression coverage. Existing unrelated Runner
and mobile changes remain outside this review's acceptance claim.

## Findings repaired during review

1. The final image checker originally covered only the DHCP watcher and init.
   A negative staged-file test reproduced acceptance of altered VCI policy files.
   It now compares all five recovery/boot-policy files to the reviewed source and
   runs the isolated VCI policy checker on the extracted files. The ext4 startup
   directory is inspected directly, so both live and dangling automatic RFCOMM
   startup links are rejected. Missing or unreadable startup-directory metadata
   fails closed. The existing final-rootfs workflow invocation uses this gate.
2. The Windows checkout contained CRLF in runtime first-boot/firewall scripts,
   causing Linux shell syntax failures. The affected local files were normalized
   without changing commands. Attributes now force LF for extensionless runtime
   scripts as well as existing `.sh`/`.cgi` rules. The source release checker now
   parses staged shell bytes and rejects CRLF/CR. Negative regressions confirm
   rejection of malformed and CRLF scripts before source-stage acceptance.

No further blocker was found within the source checks performed after these fixes.
This does not establish physical recovery reliability or complete branch parity.

## Final checks

| Check | Result |
| --- | --- |
| Ubuntu unified preflight, including staged-source execution | Passed after final code changes |
| DHCP timed behavior and procd registration | 24 scenarios passed |
| WCN36xx pinned-source regression | Old NULL fault reproduced; 135 fixed cases passed |
| STA/VCI staged and synthetic ext4 gate | Positive and altered/missing/mode/startup-link negative cases passed |
| Malformed/CRLF staged shell scripts | Rejected by source gate |
| Direct shell syntax scan under `files/` and `scripts/` | 65 files passed |
| Python AST scan under the same roots | 3 files passed |
| Changed/untracked binary and private-key-marker scan | No NUL-containing files or private-key PEM markers found |
| `git diff --check` | Passed |
| Staged release hygiene | No staged paths |

The syntax audit uses each file's declared shell, including `env bash`. Its
temporary script is `D:\svci\tmp\wifi_code_audit_20261205\full_review.py`.
Tests used mocked OpenWrt commands and synthetic filesystem images. They neither
contacted the 410 nor invoked real Wi-Fi/Bluetooth recovery commands.

## Remaining acceptance boundaries

- The current branch remains 48 commits behind and 8 ahead of the locally saved
  origin/main relationship. A read-only remote main check matched the saved SHA
  `ba8323eef82242c3b89166f13b3031835f241b90`. These fixes do not reconcile all
  branch differences.
- Changes remain uncommitted. No workflow was dispatched and no actual release
  image or compiled kernel module was produced during this review.
- Actual Actions image checks and replacement physical acceptance remain pending,
  as detailed in `STA_RECOVERY_FIX_2026-12-05.md`. DHCP failure origin and WCNSS
  internal coexistence mechanisms still require device/AP-side evidence.
