#!/usr/bin/env python3
"""Synthetic ext4 fixtures exercise missing files, dependencies, mode and init links."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

parser=argparse.ArgumentParser()
parser.add_argument('--root',default='.')
root=Path(parser.parse_args().root).resolve()
paths=['usr/bin/obdclaw_ble_provision','usr/bin/obdclaw-ble-label','usr/bin/obdclaw-ble-capability',
       'usr/bin/svci-set-sta-hotspot','usr/lib/svci_ble_protocol.py','usr/lib/svci_sta_profile.py',
       'etc/init.d/obdclaw_ble_provision']
packages=['python3-light','python3-asyncio','python3-cryptodomex','python3-pynacl','python3-dbus-fast']
with tempfile.TemporaryDirectory() as temporary:
    temp=Path(temporary)
    tree=temp/'rootfs'
    for path in paths:
        target=tree/path;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(root/'files'/path,target)
        target.chmod(0o644 if '/lib/' in path else 0o755)
    interpreter=tree/'usr/bin/python3';interpreter.write_text('synthetic-interpreter-fixture\n');interpreter.chmod(0o755)
    link=tree/'etc/rc.d/S96obdclaw_ble_provision';link.parent.mkdir(parents=True)
    link.symlink_to('../init.d/obdclaw_ble_provision')
    status=tree/'usr/lib/opkg/status';status.parent.mkdir(parents=True)
    full='\n\n'.join('Package: '+p+'\nStatus: install ok installed' for p in packages)+'\n'
    status.write_text(full)
    image=temp/'fixture.ext4'
    def verify(expected):
        with image.open('wb') as output:output.truncate(16*1024*1024)
        subprocess.run(['mke2fs','-q','-t','ext4','-F','-d',str(tree),str(image)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        result=subprocess.run(['/bin/sh',str(root/'scripts/verify_ble_provision.sh'),
            '--control-root',str(root),'--rootfs-image',str(image)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        if (result.returncode==0)!=expected:
            raise AssertionError(result.stdout.decode()+result.stderr.decode())
    verify(True)
    script=tree/'usr/bin/obdclaw_ble_provision';script.chmod(0o644);verify(False);script.chmod(0o755)
    old=script.read_bytes();script.write_bytes(old+b'\n# stale\n');verify(False);script.write_bytes(old)
    module=tree/'usr/lib/svci_ble_protocol.py';old=module.read_bytes();module.unlink();verify(False);module.write_bytes(old)
    status.write_text(full.replace('Package: python3-dbus-fast','Package: unrelated'));verify(False);status.write_text(full)
    link.unlink();link.symlink_to('../init.d/other');verify(False)
    link.unlink();verify(False)
print('BLE ext4 gate passed 7 positive/negative cases.')
