"""Internal grant tests using the same system SO launcher as installed candidates."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "files/usr/libexec"))
import obdclaw_emdb_v2_control as controller

SID = "1" * 32
DEVICE = "2" * 32
PHONE = "3" * 64
SHA = "4" * 64
FIELDS = ["obdclaw.obd", "7", "3797458", SHA]
def startup_packet(vehicle):
    packet = bytearray(b"OBDMDB02" + bytes(1184))
    packet[72:104] = bytes.fromhex(SHA)
    encoded = vehicle.encode("ascii")
    packet[588:588 + len(encoded)] = encoded
    return bytes(packet)


@unittest.skipUnless(os.geteuid() == 0, "root peer credentials required")
class ControlTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.candidates = self.root / "vehicle-candidates"
        self.bundle = self.candidates / "test-stage"
        self.bundle.mkdir(parents=True)
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self.base = self.root / "runtime"
        self.state = self.root / "control"
        (self.state / "phones").mkdir(parents=True)
        (self.state / "device_id").write_text(DEVICE + "\n")
        (self.state / "phones" / f"{PHONE}.pem").write_text("test authorization\n")
        (self.sessions / SID).write_text("0\n" * 9 + PHONE + "\n")
        active = self.base / "tmp/mobile-resource/active-session"
        active.parent.mkdir(parents=True)
        active.write_text(SID + "\n")

        for required in controller.REQUIRED_FILES:
            path = self.bundle / required
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("candidate fixture\n")
        packet = bytearray(startup_packet(str(self.bundle / controller.TARGET)))
        packet[72:104] = bytes.fromhex(controller.file_digest(self.bundle / controller.TARGET))
        self.packet = bytes(packet)
        record = self.bundle / "obd-v2.record"
        record.write_text("obdclaw.obd\n7\n3797458\n" + SHA + "\n")
        record.chmod(0o400)
        manifest = "".join(hashlib.sha256((self.bundle / path).read_bytes()).hexdigest()
                           + "  " + str(path) + "\n"
                           for path in sorted(controller.REQUIRED_FILES | {Path("obd-v2.record")}))
        (self.bundle / "checksums.sha256").write_text(manifest)
        (self.bundle / "checksums.sha256").chmod(0o600)
        (self.bundle / "verified.sha256").write_text(hashlib.sha256(manifest.encode()).hexdigest() + "\n")
        (self.bundle / "verified.sha256").chmod(0o600)
        launcher = self.candidates / "launch_selected_vehicle_runner.sh"
        # Keep this firmware-repository controller fixture independent of the
        # control repository. The production launcher has its own control-side
        # regression; this fixture only needs to preserve the grant FD.
        launcher.write_text(
            "#!/bin/sh\n"
            "exec \"$CLOUD_DIAG_RUNNER_BASE_DIR/android-runtime/system/bin/linker64\" "
            "\"$CLOUD_DIAG_RUNNER_BASE_DIR/bin/obdclaw_scan_runner_daemon\" "
            "\"$CLOUD_DIAG_SELECTED_VEHICLE_DIR/libscan.so\"\n",
            encoding="utf-8",
        )
        launcher.chmod(0o700)

        runtime = self.base
        linker = runtime / "android-runtime/system/bin/linker64"
        linker.parent.mkdir(parents=True)
        linker.write_text("#!/bin/sh\nexec \"$@\"\n")
        linker.chmod(0o700)
        daemon = runtime / "bin/obdclaw_scan_runner_daemon"
        daemon.parent.mkdir()
        daemon.write_text(
            "#!/usr/bin/python3\nimport os,socket,time\n"
            "s=socket.socket(fileno=int(os.environ['CLOUD_DIAG_EMDB_CONTROL_FD']))\n"
            "assert len(s.recv(1192))==1192\n"
            "open(os.environ['CLOUD_DIAG_RUNNER_STATE_DIR']+'/seen','w').close()\n"
            "time.sleep(20)\n")
        daemon.chmod(0o700)
        for name in ("obdclaw_crypto_provider.so", "obdclaw_shim_io.so", "obdclaw_m600_comm_shim.so"):
            library = runtime / "lib/arm64-v8a" / name
            library.parent.mkdir(parents=True, exist_ok=True)
            library.write_bytes(b"ELF fixture\n")
            library.chmod(0o700)
        (runtime / "resources").mkdir()

        self.lock = self.root / "lock"
        self.socket_path = self.root / "authority.sock"
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.listener.bind(str(self.socket_path))
        self.socket_path.chmod(0o600)
        self.listener.listen()
        self.listener.settimeout(3)
        self.addCleanup(self.listener.close)
        self.env = {**os.environ,
                    "OBDCLAW_EMDB_V2_AUTHORITY_SOCKET": str(self.socket_path),
                    "OBDCLAW_EMDB_V2_BUNDLE": str(self.bundle),
                    "OBDCLAW_VEHICLE_CANDIDATES": str(self.candidates),
                    "OBDCLAW_SELECTED_VEHICLE_LAUNCHER": str(launcher),
                    "OBDCLAW_CONTROL_STATE_DIR": str(self.state),
                    "OBDCLAW_DIAGNOSTIC_BASE": str(self.base),
                    "OBDCLAW_RUNNER_SESSION_DIR": str(self.sessions)}

    def test_audi_start_requests_matching_dat_before_authority_and_releases_lock_on_rejection(self):
        contract = dict(packageId='obdclaw.europe.vw', resourceId='vehicle.europe.vw.mdb.en_data',
                        cipherPath='Europe/VW/V10.12/EN_DATA.emdb')
        expected = dict(contract, issueSerial=7, cipherSize=1000, cipherSha256=SHA)
        (self.root / 'issuer.pem').write_text('fixture')
        (self.root / 'product-sn').write_text('TEST-SN')
        self.env.update(OBDCLAW_V2_ENTRY='Europe/DG_AUDI', OBDCLAW_V2_SOURCE_VERSION='V15.60',
                        OBDCLAW_PLATFORM_SUPERVISOR='/fixture')
        with patch.dict(os.environ, self.env), patch.multiple(
                controller, CLAW_POLICY=self.root, CLAW_SESSIONS=self.sessions,
                CLAW_ISSUER_SOCKET=str(self.socket_path)), patch.object(
                controller, 'runtime_contract', return_value=contract), patch.object(
                controller, 'verify_bundle', return_value=('5' * 64, '6' * 64)):
            for menu, suffix in [(True, '.menu.v1'), (False, '.full.v1')]:
                thread = self.serve(b'invalid-dat')
                with self.assertRaisesRegex(controller.Denied, 'vw-claw-response-mismatch'):
                    controller.start_session(SID, expected, self.lock, self.socket_path, self.bundle, menu)
                thread.join(3)
                self.assertIsNone(self.authority_error)
                self.assertEqual(self.authority_request, dict(expected, deviceId=DEVICE,
                    phoneFingerprint=PHONE, bundleManifestSha256='5' * 64, vehicleSoSha256='6' * 64,
                    sessionId=SID, entry='Europe/DG_AUDI', sourceVersion='V15.60',
                    scope=contract['packageId'] + suffix))
                self.assertFalse(self.lock.exists())
                self.assertFalse((self.sessions / (SID + '.dat')).exists())
                self.assertFalse((self.sessions / (SID + '.entry')).exists())

    def call(self, *args):
        args = args or ("menu-verify-v2", SID, *FIELDS, str(self.lock))
        return subprocess.run([sys.executable, controller.__file__, *args], env=self.env,
                              capture_output=True, text=True, timeout=7)

    def serve(self, response, keep_open=False):
        self.authority_request = None
        self.disconnected = threading.Event()
        self.authority_error = None

        def handle():
            try:
                with self.listener.accept()[0] as channel:
                    channel.settimeout(5)
                    self.authority_request = json.loads(channel.recv(2048))
                    channel.send(response)
                    if keep_open and channel.recv(1) == b"":
                        self.disconnected.set()
            except Exception as error:
                self.authority_error = error

        thread = threading.Thread(target=handle, daemon=True)
        thread.start()
        return thread

    def wait_until(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.025)
        self.assertTrue(predicate())

    def test_menu_grant_and_revocation(self):
        server = self.serve(self.packet, keep_open=True)
        result = self.call()
        self.assertEqual(json.loads(result.stdout), {"ok": True, "pending": True,
                         "packageId": "OBD", "sessionId": SID}, result.stderr)
        try:
            try:
                self.wait_until((self.base / "seen").exists)
            except AssertionError:
                log = self.base / "logs/v2-launcher.log"
                self.fail("system launcher did not reach Runner. " + (log.read_text(errors="replace") if log.exists() else "no launcher log"))
            self.assertEqual(self.authority_request["phoneFingerprint"], PHONE)
            self.assertEqual(self.authority_request["deviceId"], DEVICE)
            self.assertEqual(self.authority_request["cipherSha256"], SHA)
            self.assertEqual(self.authority_request["vehicleSoSha256"],
                             controller.file_digest(self.bundle / controller.TARGET))
            self.assertEqual((self.sessions / (".menu-verify-" + SID)).read_text(), "OBD\n")
            self.assertEqual(json.loads(self.call().stdout)["error"], "diagnostic-start-busy")
        finally:
            (self.state / "phones" / f"{PHONE}.pem").unlink(missing_ok=True)
            self.wait_until(lambda: not self.lock.exists())
        server.join(5)
        self.assertTrue(self.disconnected.is_set(), self.authority_error)
        self.assertFalse((self.sessions / (".menu-verify-" + SID)).exists())

    def test_bad_grant_candidate_and_session_changes(self):
        server = self.serve(self.packet[:-1])
        self.assertEqual(json.loads(self.call().stdout)["error"], "v2-authorization-required")
        server.join(5)
        self.assertFalse(self.lock.exists())

        license_file = self.bundle / "OBD/OBD/V10.12/license.dat"
        license_file.parent.mkdir(parents=True, exist_ok=True)
        license_file.write_text("retired native license\n")
        self.assertEqual(json.loads(self.call().stdout)["error"], "v2-candidate-integrity-failed")
        license_file.unlink()
        (self.bundle / controller.TARGET).write_text("tampered\n")
        self.assertEqual(json.loads(self.call().stdout)["error"], "v2-candidate-integrity-failed")
        self.assertFalse(self.lock.exists())

    def test_runner_record_so_digest_mismatch_is_rejected(self):
        packet = bytearray(self.packet)
        packet[72] ^= 1
        server = self.serve(bytes(packet))
        self.assertEqual(json.loads(self.call().stdout)["error"], "v2-so-digest-mismatch")
        server.join(5)
        self.assertFalse(self.lock.exists())

    def test_readiness_and_normal_start_boundary(self):
        server = self.serve(b"OK")
        args = ("ready", str(self.bundle), *FIELDS)
        self.assertEqual(self.call(*args).returncode, 0)
        server.join(5)
        self.assertEqual(self.authority_request["issueSerial"], 7)
        (self.candidates / "launch_selected_vehicle_runner.sh").write_text(
            "#!/bin/sh\nexec \"$CLOUD_DIAG_RUNNER_BASE_DIR/bin/obdclaw_scan_runner_daemon\"\n",
            encoding="ascii")
        (self.candidates / "launch_selected_vehicle_runner.sh").chmod(0o700)
        server = self.serve(self.packet, keep_open=True)
        result = self.call("start-v2", SID, *FIELDS, str(self.lock))
        self.assertEqual(json.loads(result.stdout), {"ok": True, "pending": True,
                         "packageId": "OBD", "sessionId": SID}, result.stderr)
        self.wait_until((self.base / "seen").exists)
        self.assertEqual(self.authority_request["action"], "diagnostic-v2")
        self.assertEqual(self.authority_request["actionScope"], "obdclaw.obd.full.v1")
        self.assertFalse((self.sessions / (".menu-verify-" + SID)).exists())
        (self.state / "phones" / f"{PHONE}.pem").unlink(missing_ok=True)
        self.wait_until(lambda: not self.lock.exists())
        server.join(5)


if __name__ == "__main__":
    unittest.main()
