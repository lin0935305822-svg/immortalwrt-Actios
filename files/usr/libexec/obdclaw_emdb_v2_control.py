#!/usr/bin/python3
"""Authorize and supervise the OBD v2 development menu Runner on 410."""

import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

TARGET = Path("OBD/OBD/V10.12/libscan.so")
REQUIRED_FILES = {TARGET}
FORBIDDEN_FILES = {Path("OBD/OBD/V10.12/license.dat")}
HEX64 = re.compile(r"[0-9a-f]{64}")
SESSION = re.compile(r"[0-9a-f]{32}")
PACKAGE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+")


class Denied(Exception):
    pass


def configuration(name, default):
    return Path(os.environ.get(name, default))


def protected_metadata(path):
    info = path.lstat()
    if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
        raise Denied("v2-unsafe-local-path")
    return info


def protected_file(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (info.st_uid != 0 or not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o022 or info.st_size > limit):
            raise Denied("v2-unsafe-local-file")
        data = stream.read(limit + 1)
        if not data or len(data) != info.st_size:
            raise Denied("v2-invalid-local-file")
        return data


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_bundle(bundle, selected):
    candidate_root = configuration("OBDCLAW_VEHICLE_CANDIDATES", "/overlay/obdclaw/vehicle-candidates")
    candidate_root = candidate_root.resolve(strict=True)
    if bundle != bundle.resolve(strict=True) or not bundle.is_relative_to(candidate_root):
        raise Denied("v2-invalid-candidate-path")
    for parent in (bundle, *bundle.parents):
        if parent == candidate_root:
            break
        if not stat.S_ISDIR(protected_metadata(parent).st_mode):
            raise Denied("v2-invalid-candidate-path")
    manifest = protected_file(bundle / "checksums.sha256", 128 * 1024)
    expected = {}
    for row in manifest.decode("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9_./+-]+)", row)
        if not match:
            raise Denied("v2-invalid-candidate-manifest")
        digest, relative = match.groups()
        path = Path(relative)
        if (path.is_absolute() or ".." in path.parts or path in expected
                or path == Path("checksums.sha256")):
            raise Denied("v2-invalid-candidate-manifest")
        if path in FORBIDDEN_FILES:
            raise Denied("v2-native-license-present")
        expected[path] = digest
    required = REQUIRED_FILES | {Path("obd-v2.record")}
    if not required.issubset(expected):
        raise Denied("v2-incomplete-candidate")
    found = set()
    for item in bundle.rglob("*"):
        path = item.relative_to(bundle)
        mode = protected_metadata(item).st_mode
        if stat.S_ISDIR(mode) or path in {Path("checksums.sha256"), Path("verified.sha256")}:
            continue
        if not stat.S_ISREG(mode) or path not in expected or file_digest(item) != expected[path]:
            raise Denied("v2-candidate-integrity-failed")
        found.add(path)
    if found != expected.keys():
        raise Denied("v2-candidate-integrity-failed")
    verified = protected_file(bundle / "verified.sha256", 128).strip()
    manifest_hash = hashlib.sha256(manifest).hexdigest().encode()
    if verified != manifest_hash:
        raise Denied("v2-candidate-integrity-failed")
    record = protected_file(bundle / "obd-v2.record", 256).decode("ascii").splitlines()
    if (len(record) != 4 or record != [selected["packageId"], str(selected["issueSerial"]),
                                      str(selected["cipherSize"]), selected["cipherSha256"]]):
        raise Denied("v2-candidate-identity-mismatch")
    return manifest_hash.decode(), expected[TARGET]


def selection(args):
    package, issue, size, sha256 = args
    if (not PACKAGE.fullmatch(package) or len(package) > 128 or not HEX64.fullmatch(sha256)
            or not all(re.fullmatch(r"[1-9][0-9]{0,15}", value) for value in (issue, size))
            or int(issue) > 9007199254740991 or not 73 <= int(size) <= 281543696121896):
        raise Denied("invalid-v2-selection")
    return dict(packageId=package, resourceId="obd.mdb.en_data", issueSerial=int(issue),
                cipherSize=int(size), cipherSha256=sha256, cipherPath="OBD-v7.emdb")


def phone_authorization(state, sessions, resource_dir, sid):
    if not SESSION.fullmatch(sid):
        raise Denied("invalid-session")
    if protected_file(resource_dir / "active-session", 64) != sid.encode() + b"\n":
        raise Denied("stale-session")
    session = protected_file(sessions / sid, 4096).decode("ascii").splitlines()
    if len(session) != 10 or not HEX64.fullmatch(session[9]):
        raise Denied("invalid-session")
    protected_file(state / "phones" / (session[9] + ".pem"), 1024)
    device = protected_file(state / "device_id", 64).decode("ascii").strip()
    if not SESSION.fullmatch(device):
        raise Denied("identity-not-ready")
    return device, session[9]


def authority_socket(path):
    if not stat.S_ISSOCK(protected_metadata(path).st_mode):
        raise Denied("v2-authority-unavailable")
    channel = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        channel.settimeout(3)
        channel.connect(str(path))
        credentials = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", credentials)[1] != 0:
            raise Denied("v2-authority-unavailable")
        return channel
    except BaseException:
        channel.close()
        raise


def reply(**fields):
    print(json.dumps(fields, separators=(",", ":")), flush=True)


def peek_start_record(channel, expected_so_sha, expected_vehicle_so):
    packet = bytearray(1192)
    size, _, _, _ = channel.recvmsg_into([packet], 0, socket.MSG_PEEK | socket.MSG_TRUNC)
    if size != len(packet) or packet[:8] != b"OBDMDB02":
        raise Denied("v2-authorization-required")
    if bytes(packet[72:104]).hex() != expected_so_sha:
        raise Denied("v2-so-digest-mismatch")
    vehicle_field = bytes(packet[588:1100]).split(b"\0", 1)[0].decode("ascii", "strict")
    if vehicle_field != expected_vehicle_so:
        raise Denied("v2-vehicle-path-mismatch")


def release_lock(lock):
    (lock / "owner").unlink(missing_ok=True)
    lock.rmdir()


def supervise(channel, lock, bundle, base, launcher, sessions, sid, authorized):
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    process = None
    marker = sessions / (".menu-verify-" + sid)
    try:
        os.setsid()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        (base / "logs").mkdir(mode=0o700, exist_ok=True)
        with (base / "logs" / "v2-launcher.log").open("ab") as log, open(os.devnull, "rb") as null:
            for fd, stream in enumerate((null, log, log)):
                os.dup2(stream.fileno(), fd)
            if not authorized():
                return
            with marker.open("x", encoding="ascii") as file:
                file.write("OBD\n")
            try:
                process = subprocess.Popen(
                    ["/bin/sh", str(launcher)],
                    env={
                        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                        "CLOUD_DIAG_RUNNER_BASE_DIR": str(base),
                        "CLOUD_DIAG_RUNNER_STATE_DIR": str(base),
                        "CLOUD_DIAG_SELECTED_VEHICLE_DIR": str((bundle / TARGET).parent),
                        "CLOUD_DIAG_SELECTED_LAUNCHER": str(launcher),
                        "CLOUD_DIAG_SESSION_ID": sid,
                        "CLOUD_DIAG_EMDB_FORMAT": "v2",
                        "CLOUD_DIAG_EMDB_CONTROL_FD": str(channel.fileno()),
                        "CLOUD_DIAG_MENU_VERIFY": "1",
                        "OBDCLAW_RUNNER_SESSION_DIR": str(sessions),
                    },
                    pass_fds=(channel.fileno(),), start_new_session=True,
                )
                poll = select.poll()
                poll.register(channel, select.POLLHUP | select.POLLERR | select.POLLRDHUP)
                while not stopping and process.poll() is None and authorized() and not poll.poll(250):
                    pass
            finally:
                marker.unlink(missing_ok=True)
    finally:
        try:
            try:
                channel.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            channel.close()
            if process and process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
        finally:
            release_lock(lock)


def start_menu(sid, expected, lock, channel_path, bundle):
    base = configuration("OBDCLAW_DIAGNOSTIC_BASE", "/tmp/obdclaw-runner")
    sessions = configuration("OBDCLAW_RUNNER_SESSION_DIR", "/tmp/obdclaw-runner-sessions")
    state = configuration("OBDCLAW_CONTROL_STATE_DIR", "/overlay/obdclaw/local-control")
    resources = base / "tmp/mobile-resource"
    device, fingerprint = phone_authorization(state, sessions, resources, sid)
    manifest_sha, so_sha = verify_bundle(bundle, expected)
    candidates = configuration("OBDCLAW_VEHICLE_CANDIDATES", "/overlay/obdclaw/vehicle-candidates")
    launcher = candidates / "launch_selected_vehicle_runner.sh"
    if not os.access(launcher, os.X_OK) or not stat.S_ISREG(protected_metadata(launcher).st_mode):
        raise Denied("v2-candidate-launcher-unavailable")

    def authorized():
        try:
            return phone_authorization(state, sessions, resources, sid) == (device, fingerprint)
        except (OSError, Denied, ValueError):
            return False

    try:
        lock.mkdir(mode=0o700)
    except FileExistsError as error:
        raise Denied("diagnostic-start-busy") from error
    supervisor_started = False
    try:
        (lock / "owner").write_text(sid + "\n", encoding="ascii")
        if not authorized():
            raise Denied("stale-session")
        request = dict(expected, action="menu-verify-v2", sessionId=sid, deviceId=device,
                       phoneFingerprint=fingerprint, vehicleSo=str(bundle / TARGET),
                       vehicleSoSha256=so_sha, bundleManifestSha256=manifest_sha)
        with authority_socket(channel_path) as channel:
            data = json.dumps(request, separators=(",", ":")).encode("ascii")
            if channel.send(data) != len(data):
                raise Denied("v2-authority-unavailable")
            # The Runner consumes the complete packet and sees the authority
            # as its peer. This process only inspects its non-secret type tag.
            peek_start_record(channel, so_sha, str(bundle / TARGET))
            if not authorized():
                raise Denied("stale-session")
            channel.setblocking(True)
            pid = os.fork()
            if pid == 0:
                try:
                    supervise(channel, lock, bundle, base, launcher, sessions, sid, authorized)
                finally:
                    os._exit(0)
            supervisor_started = True
        reply(ok=True, pending=True, packageId="OBD", sessionId=sid)
    finally:
        if not supervisor_started:
            release_lock(lock)


def main(args):
    if os.geteuid() != 0 or not args:
        raise Denied("v2-control-unavailable")
    os.umask(0o077)
    action = args[0]
    channel = configuration("OBDCLAW_EMDB_V2_AUTHORITY_SOCKET", "/tmp/obdclaw-emdb-v2-authority/control.sock")
    bundle = Path(args[1]) if action == "ready" and len(args) > 1 else configuration(
        "OBDCLAW_EMDB_V2_BUNDLE", "/tmp/obdclaw-emdb-v2-candidate")
    if action == "ready" and len(args) == 6:
        expected = selection(args[2:])
        manifest_sha, so_sha = verify_bundle(bundle, expected)
        with authority_socket(channel) as authority:
            data = json.dumps(dict(expected, action="ready", bundleManifestSha256=manifest_sha,
                                   vehicleSoSha256=so_sha), separators=(",", ":")).encode("ascii")
            if authority.send(data) != len(data) or authority.recv(3) != b"OK":
                return 1
    elif action == "start-v2":
        raise Denied("v2-menu-verification-required")
    elif action == "menu-verify-v2" and len(args) == 7:
        start_menu(args[1], selection(args[2:6]), Path(args[6]), channel, bundle)
    else:
        raise Denied("invalid-v2-selection")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Denied as error:
        reply(ok=False, error=str(error))
    except (OSError, ValueError):
        reply(ok=False, error="v2-control-unavailable")
    sys.exit(1 if sys.argv[1:2] == ["ready"] else 0)
