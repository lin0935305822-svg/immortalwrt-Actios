import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / 'files/usr/bin/obdclaw_local_diagnostic_start.sh'


class GenericVehicleRouteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='svci-generic-route-', dir='/tmp')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.base = root / 'base'
        (self.base / 'bin').mkdir(parents=True)
        (self.base / 'vehicles/OBD/V10.12').mkdir(parents=True)
        (self.base / 'vehicles/OBD/V10.12/libscan.so.emdb').write_bytes(b'obd')
        (self.base / 'bundle_manifest.json').write_text('{"vehicleVersionDir":"OBD/V10.12"}\n')
        (self.base / 'bin/launch_real_package_runner.sh').write_text('#!/bin/sh\nexit 0\n')
        (self.base / 'bin/launch_real_package_runner.sh').chmod(0o700)
        self.candidates = root / 'candidates'
        (self.candidates / 'registry').mkdir(parents=True)
        self.stage = self.candidates / 'ford-stage'
        target = self.stage / 'America/USAFORD/V10.12'
        target.mkdir(parents=True)
        (target / 'libscan.so.emdb').write_bytes(b'ford encrypted so')
        (target / 'EN_DATA.emdb').write_bytes(b'ford encrypted db')
        self.controller = root / 'controller'
        self.controller.write_text('''#!/bin/sh
case "${1:-}" in
  ready|ready-full|check-candidate) exit 0;;
  *) exit 1;;
esac
''')
        self.controller.chmod(0o700)
        launcher = self.candidates / 'launch_selected_vehicle_runner.sh'
        launcher.write_text('#!/bin/sh\nexit 0\n')
        launcher.chmod(0o700)
        so_hash = '4' * 64
        db_hash = '5' * 64
        cipher_hash = '6' * 64
        plain_hash = so_hash
        registry = [
            'ford-stage', 'V10.12', 'America/USAFORD/V10.12',
            'America/USAFORD/V10.12/EN_DATA.emdb', 'a' * 64, so_hash,
            'svci.vehicle-runtime.arm64.v1', 'svci.america.usaford',
            'svci.america.usaford.data.english', '7', '1000', db_hash,
            'America/USAFORD/V10.12/text/english.emdb',
            'svci.america.usaford.library.arm64',
            'America/USAFORD/V10.12/libscan.so.emdb', '19', '136', cipher_hash,
            '64', plain_hash,
        ]
        registry_path = self.candidates / 'registry/USAFORD'
        registry_path.write_text('\n'.join(registry) + '\n')
        (self.stage / 'vehicle-v2.record').write_text('svci.america.usaford\n7\n1000\n' + db_hash + '\n')
        manifest = ''.join(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' +
                           str(path.relative_to(self.stage)).replace('\\', '/') + '\n'
                           for path in sorted(self.stage.rglob('*')) if path.is_file() and path.name != 'checksums.sha256')
        (self.stage / 'checksums.sha256').write_text(manifest)
        manifest_hash = hashlib.sha256(manifest.encode()).hexdigest()
        (self.stage / 'verified.sha256').write_text(manifest_hash + '\n')
        registry[4] = manifest_hash
        registry_path.write_text('\n'.join(registry) + '\n')
        (self.candidates / 'registry/OBD').unlink(missing_ok=True)
        self.env = dict(os.environ,
            OBDCLAW_DIAGNOSTIC_BASE=str(self.base), OBDCLAW_VEHICLE_CANDIDATES=str(self.candidates),
            OBDCLAW_EMDB_V2_CONTROLLER=str(self.controller), OBDCLAW_RUNTIME_ROOT=str(root / 'runtime'))

    def call(self, *args):
        return subprocess.run(['/bin/sh', str(STARTER), *args], env=self.env,
                              capture_output=True, text=True, timeout=5)

    def test_generic_package_is_listed_with_bound_identity(self):
        result = self.call('list', '1' * 32)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        row = next(item for item in value['packages'] if item['id'] == 'USAFORD')
        self.assertEqual(row['target'], 'America/USAFORD')
        self.assertEqual(row['version'], 'V10.12')
        self.assertEqual(row['runtimeProfile'], 'svci.vehicle-runtime.arm64.v1')
        self.assertEqual(row['resourceIdentity']['packageId'], 'svci.america.usaford')
        self.assertEqual(row['resourceIdentity']['resourceId'], 'svci.america.usaford.data.english')
        self.assertEqual(row['libraryIdentity']['resourceId'], 'svci.america.usaford.library.arm64')
        self.assertTrue(row['launchable'])

    def test_invalid_generic_registry_is_not_exposed(self):
        registry = self.candidates / 'registry/USAFORD'
        lines = registry.read_text().splitlines()
        lines[12] = '../escape.emdb'
        registry.write_text('\n'.join(lines) + '\n')
        result = self.call('list', '1' * 32)
        self.assertEqual(result.returncode, 0)
        self.assertFalse(any(item['id'] == 'USAFORD' for item in json.loads(result.stdout)['packages']))

    def use_generic_primary(self):
        target = self.base / 'vehicles/America/USAFORD/V10.12'
        target.mkdir(parents=True)
        (target / 'libscan.so.emdb').write_bytes(b'ford encrypted so')
        (self.base / 'bundle_manifest.json').write_text(json.dumps(dict(
            vehicleVersionDir='America/USAFORD/V10.12', runtimeProfile='svci.vehicle-runtime.arm64.v1')))

    def test_generic_primary_keeps_its_complete_qualified_registry_row(self):
        self.use_generic_primary()
        result = self.call('list', '1' * 32)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [row for row in json.loads(result.stdout)['packages'] if row['id'] == 'USAFORD']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['runtimeProfile'], 'svci.vehicle-runtime.arm64.v1')
        self.assertEqual(rows[0]['target'], 'America/USAFORD')
        self.assertEqual(rows[0]['resourceIdentity']['issueSerial'], 7)
        self.assertEqual(rows[0]['libraryIdentity']['issueSerial'], 19)

    def test_invalid_generic_primary_does_not_become_a_legacy_launchable_row(self):
        self.use_generic_primary()
        registry = self.candidates / 'registry/USAFORD'
        for mode in ('unknown-profile', 'missing-registry'):
            with self.subTest(mode=mode):
                if mode == 'unknown-profile':
                    lines = registry.read_text().splitlines()
                    lines[6] = 'unknown.profile'
                    registry.write_text('\n'.join(lines) + '\n')
                else:
                    registry.unlink()
                result = self.call('list', '1' * 32)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any(row['id'] == 'USAFORD' for row in json.loads(result.stdout)['packages']))

    def test_generic_start_requires_a_valid_session_before_controller(self):
        self.env['OBDCLAW_V2_APP_ID'] = 'USAFORD'
        self.env['OBDCLAW_V2_TARGET'] = 'America/USAFORD'
        self.env['OBDCLAW_V2_VERSION'] = 'V10.12'
        self.env['OBDCLAW_V2_RESOURCE_PATH'] = 'America/USAFORD/V10.12/EN_DATA.emdb'
        self.env['OBDCLAW_V2_RESOURCE_ID'] = 'svci.america.usaford.data.english'
        self.env['OBDCLAW_V2_CIPHER_PATH'] = 'America/USAFORD/V10.12/text/english.emdb'
        result = self.call('menu-verify-v2', '1' * 32, 'svci.america.usaford', '7', '1000', '5' * 64)
        self.assertEqual(json.loads(result.stdout)['error'], 'unknown-session')


if __name__ == '__main__':
    unittest.main()
