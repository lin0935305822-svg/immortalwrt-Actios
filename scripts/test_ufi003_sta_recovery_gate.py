#!/usr/bin/env python3
"""Verify real staged files and ext4 extraction, including rejected regressions."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

PATHS = ['usr/bin/sta_dhcp_recover.sh', 'etc/init.d/sta_dhcp_recover',
         'etc/config/bluetooth_a30m', 'etc/init.d/rfcomm_a30m',
         'etc/uci-defaults/99-modem-led-status']


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    root = parser.parse_args().root.resolve()
    gate = root / 'scripts/verify_ufi003_sta_recovery.sh'
    with tempfile.TemporaryDirectory(prefix='ufi003-sta-image-') as name:
        temp = Path(name)
        staged = temp / 'rootfs'
        (staged / 'etc/rc.d').mkdir(parents=True)
        for path in PATHS:
            target = staged / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / 'files' / path, target)
            target.chmod(0o644 if path.startswith('etc/config/') else 0o755)

        def check(kind, path, expected):
            result = subprocess.run(['/bin/sh', str(gate), '--control-root', str(root), kind, str(path)],
                                    capture_output=True, text=True)
            assert (result.returncode == 0) == expected, result.stdout + result.stderr

        def image(number):
            target = temp / f'rootfs-{number}.ext4'
            with target.open('wb') as stream:
                stream.truncate(16 * 1024 * 1024)
            subprocess.run(['mke2fs', '-q', '-t', 'ext4', '-d', str(staged), str(target)],
                           capture_output=True, check=True)
            return target

        check('--rootfs-root', staged, True)
        check('--rootfs-image', image(0), True)
        for index, path in enumerate(PATHS, 1):
            target = staged / path
            original = target.read_bytes()
            target.write_text('#!/bin/sh\n# stale or altered runtime\nexit 0\n')
            check('--rootfs-root', staged, False)
            check('--rootfs-image', image(index), False)
            target.write_bytes(original)
        link = staged / 'etc/rc.d/S95rfcomm_a30m'
        link.symlink_to('../init.d/rfcomm_a30m')
        check('--rootfs-root', staged, False)
        check('--rootfs-image', image('startup-link'), False)
        link.unlink()
        link.symlink_to('../init.d/missing-rfcomm-manager')
        check('--rootfs-root', staged, False)
        check('--rootfs-image', image('dangling-startup-link'), False)
        link.unlink()
        target = staged / PATHS[0]
        target.chmod(0o644)
        check('--rootfs-root', staged, False)
        check('--rootfs-image', image(3), False)
        target.unlink()
        check('--rootfs-root', staged, False)
        check('--rootfs-image', image(4), False)
        result = subprocess.run(['/bin/sh', str(gate), '--rootfs-root', str(staged)], capture_output=True)
        assert result.returncode == 2
    print('UFI003 STA/VCI recovery gate passed staged/ext4 positive and stale/mode/missing/startup-link negative cases.')


if __name__ == '__main__':
    main()
