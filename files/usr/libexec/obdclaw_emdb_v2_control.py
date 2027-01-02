#!/usr/bin/python3
"""Authorize and supervise the OBD v2 development menu Runner on 410."""

import base64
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
import tempfile
import time

TARGET = Path("OBD/OBD/V10.12/libscan.so")
FULL_ACTION_SCOPE = "obdclaw.obd.full.v1"
MENU_ACTION_SCOPE = "obdclaw.obd.menu.v1"
REQUIRED_FILES = {TARGET}
ENCRYPTED_TARGET = TARGET.with_suffix('.so.emdb')
LIBRARY_METADATA = Path('so-resource.json')
RUNTIME_LOG_DIR = TARGET.parent / 'Logging'
RUNTIME_LOG_NAME = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}-[0-9]{2}-[0-9]{2}\.log')
MAX_RUNTIME_LOG_BYTES = 2 * 1024 * 1024
MAX_RUNTIME_LOG_FILES = 12
HEX64 = re.compile(r"[0-9a-f]{64}")
SESSION = re.compile(r"[0-9a-f]{32}")
PACKAGE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+")
VEHICLE_PROFILE = 'svci.vehicle-runtime.arm64.v1'
CLAW_SESSIONS = Path('/tmp/obdclaw-claw')
CLAW_POLICY = Path('/etc/obdclaw-claw')
CLAW_PROOF = Path('/usr/libexec/obdclaw_platform_proof')


def runtime_contract(bundle):
    """Read public routing inputs. The C bundle/authority binds them to the
    trusted manifest; this file never grants permission by itself."""
    path = bundle / 'runtime-contract.json'
    if not path.exists() and not path.is_symlink():
        return None
    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise Denied('invalid-vehicle-runtime-contract')
            result[name] = value
        return result
    value = json.loads(protected_file(path, 4096), object_pairs_hook=unique)
    if not isinstance(value, dict) or set(value) != {
            'runtimeProfile', 'packageId', 'resourceId', 'cipherPath', 'libraryResourceId'}:
        raise Denied('invalid-vehicle-runtime-contract')
    if value['runtimeProfile'] != VEHICLE_PROFILE:
        raise Denied('invalid-vehicle-runtime-contract')
    for key in ('packageId', 'resourceId', 'libraryResourceId'):
        item = value[key]
        if not isinstance(item, str) or len(item) > 128 or not re.fullmatch(
                r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+', item):
            raise Denied('invalid-vehicle-runtime-contract')
    cipher = value['cipherPath']
    if (not isinstance(cipher, str) or len(cipher) > 128 or not cipher.endswith('.emdb')
            or not re.fullmatch(r'[A-Za-z0-9_.+/-]+', cipher)
            or any(part in ('', '.', '..') for part in cipher.split('/'))):
        raise Denied('invalid-vehicle-runtime-contract')
    parts = cipher.split('/')
    if len(parts) < 4 or not re.fullmatch(r'V[0-9][A-Za-z0-9_.+-]*', parts[2]):
        raise Denied('invalid-vehicle-runtime-contract')
    entry = '/'.join(parts[:3]) + '/libscan.so'
    if (len(entry + '.emdb') > 128 or cipher == entry + '.emdb'
            or value['resourceId'] == value['libraryResourceId']):
        raise Denied('invalid-vehicle-runtime-contract')
    return value


def vehicle_target(contract):
    return Path('/'.join(contract['cipherPath'].split('/')[:3])) / 'libscan.so' if contract else TARGET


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


def native_guard(arguments, data=None):
    """Opt-in native input validator. It neither issues nor verifies a grant.

    Execute the already opened root-owned file, avoiding a path replacement
    between inspection and exec. A configured helper never falls back.
    """
    configured = os.environ.get('OBDCLAW_PLATFORM_GUARD')
    if configured is None:
        return None
    try:
        path = Path(configured)
        if not configured or not path.is_absolute() or path != path.resolve(strict=True):
            raise Denied('v2-native-guard-unavailable')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                    or not info.st_mode & 0o111):
                raise Denied('v2-native-guard-unavailable')
            result = subprocess.run(['/proc/self/fd/' + str(stream.fileno()), *arguments],
                                    input=data, stdin=subprocess.DEVNULL if data is None else None,
                                    capture_output=True, pass_fds=(stream.fileno(),),
                                    timeout=30 if arguments[:1] in (['bundle'], ['vehicle-bundle']) else 3,
                                    env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'})
        if arguments[:1] in (['bundle'], ['vehicle-bundle']):
            if result.returncode == 0 and not result.stderr:
                match = re.fullmatch(rb'OK ([0-9a-f]{64}) ([0-9a-f]{64})\n', result.stdout)
                if match:
                    return tuple(value.decode('ascii') for value in match.groups())
            errors = {
                'invalid-v2-selection', 'v2-invalid-candidate-path', 'v2-unsafe-local-path',
                'v2-candidate-integrity-failed', 'v2-invalid-local-file',
                'v2-invalid-candidate-manifest', 'v2-native-license-present',
                'v2-ambiguous-library', 'v2-incomplete-candidate', 'v2-unsafe-resource-record',
                'v2-candidate-identity-mismatch', 'v2-invalid-library-metadata',
                'v2-library-identity-mismatch', 'v2-native-hash-unavailable',
                'v2-native-guard-unavailable',
            }
            if result.returncode == 1 and not result.stderr:
                for message in errors:
                    if result.stdout == ('DENIED ' + message + '\n').encode('ascii'):
                        raise Denied(message)
            raise Denied('v2-native-guard-unavailable')
        if result.returncode == 0 and result.stdout == b'OK\n' and result.stderr == b'':
            return True
        if result.returncode == 1 and result.stdout == b'INVALID\n' and result.stderr == b'':
            return False
        raise Denied('v2-native-guard-unavailable')
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise Denied('v2-native-guard-unavailable') from error


def validate_library_metadata(metadata, contract=None):
    required = {'schema', 'packageId', 'resourceId', 'issueSerial', 'abi',
                'plainSha256', 'plainSize', 'cipherSha256', 'cipherSize', 'formatVersion', 'blockSize'}
    if not isinstance(metadata, dict) or set(metadata) != required:
        raise Denied('v2-invalid-library-metadata')
    # JSON schema integers must remain integers on both implementations.
    if any(type(metadata[name]) is not int for name in
           ('issueSerial', 'plainSize', 'cipherSize', 'formatVersion', 'blockSize')):
        raise Denied('v2-invalid-library-metadata')
    try:
        encoded = json.dumps(metadata, ensure_ascii=True, allow_nan=False).encode('ascii')
    except (TypeError, ValueError, RecursionError) as error:
        raise Denied('v2-invalid-library-metadata') from error
    if len(encoded) > 4096:
        raise Denied('v2-invalid-library-metadata')
    package = contract['packageId'] if contract else 'obdclaw.obd'
    resource = contract['libraryResourceId'] if contract else 'obd.so.arm64'
    native = native_guard(['library-metadata', package, resource, 'arm64-v8a'], encoded)
    if native is not None:
        if not native:
            raise Denied('v2-invalid-library-metadata')
        return metadata
    if (metadata['schema'] != 'obdclaw.encrypted-vehicle.v1'
            or metadata['packageId'] != package or metadata['resourceId'] != resource
            or metadata['abi'] != 'arm64-v8a' or metadata['formatVersion'] != 2
            or metadata['blockSize'] != 65536
            or not all(type(metadata[name]) is int and 1 <= metadata[name] <= 9007199254740991
                       for name in ('issueSerial', 'plainSize', 'cipherSize'))
            or metadata['plainSize'] < 64 or metadata['plainSize'] > 281474976645120
            or metadata['cipherSize'] != 56 + metadata['plainSize']
               + 16 * ((metadata['plainSize'] + 65535) // 65536)
            or not all(isinstance(metadata[name], str) and HEX64.fullmatch(metadata[name])
                       for name in ('plainSha256', 'cipherSha256'))):
        raise Denied('v2-invalid-library-metadata')
    return metadata


def library_metadata(bundle):
    def unique(pairs):
        value = {}
        for name, item in pairs:
            if name in value:
                raise Denied('v2-invalid-library-metadata')
            value[name] = item
        return value
    return validate_library_metadata(json.loads(protected_file(bundle / LIBRARY_METADATA, 4096),
                                                object_pairs_hook=unique), runtime_contract(bundle))


def verify_bundle(bundle, selected):
    contract = runtime_contract(bundle)
    if contract and any(selected.get(name) != contract[name] for name in ('packageId', 'resourceId', 'cipherPath')):
        raise Denied('v2-candidate-identity-mismatch')
    arguments = ['vehicle-bundle' if contract else 'bundle',
                          str(configuration('OBDCLAW_VEHICLE_CANDIDATES',
                                            '/overlay/obdclaw/vehicle-candidates')),
                          str(bundle), selected['packageId'], str(selected['issueSerial']),
                          str(selected['cipherSize']), selected['cipherSha256']]
    if contract:
        arguments += [contract['resourceId'], contract['cipherPath'], contract['libraryResourceId']]
    native = native_guard(arguments)
    if native is not None:
        return native
    if contract:
        raise Denied('vehicle-native-service-required')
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
        if path.name.lower() == "license.dat":
            raise Denied("v2-native-license-present")
        expected[path] = digest
    encrypted = ENCRYPTED_TARGET in expected or LIBRARY_METADATA in expected
    if encrypted and TARGET in expected:
        raise Denied('v2-ambiguous-library')
    required = ({ENCRYPTED_TARGET, LIBRARY_METADATA} if encrypted else REQUIRED_FILES) | {Path("obd-v2.record")}
    if not required.issubset(expected):
        raise Denied("v2-incomplete-candidate")
    found = set()
    runtime_log_files = 0
    for item in bundle.rglob("*"):
        path = item.relative_to(bundle)
        mode = protected_metadata(item).st_mode
        if path == RUNTIME_LOG_DIR:
            if not stat.S_ISDIR(mode):
                raise Denied('v2-candidate-integrity-failed')
            continue
        if RUNTIME_LOG_DIR in path.parents:
            if (len(path.parts) != len(RUNTIME_LOG_DIR.parts) + 1
                    or not stat.S_ISREG(mode) or not RUNTIME_LOG_NAME.fullmatch(path.name)
                    or protected_metadata(item).st_size > MAX_RUNTIME_LOG_BYTES):
                raise Denied('v2-candidate-integrity-failed')
            runtime_log_files += 1
            if runtime_log_files > MAX_RUNTIME_LOG_FILES:
                raise Denied('v2-candidate-integrity-failed')
            continue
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
    record_path = bundle / "obd-v2.record"
    if stat.S_IMODE(protected_metadata(record_path).st_mode) not in (0o400, 0o600):
        raise Denied("v2-unsafe-resource-record")
    record = protected_file(record_path, 256).decode("ascii").splitlines()
    if (len(record) != 4 or record != [selected["packageId"], str(selected["issueSerial"]),
                                      str(selected["cipherSize"]), selected["cipherSha256"]]):
        raise Denied("v2-candidate-identity-mismatch")
    if encrypted:
        metadata = library_metadata(bundle)
        if (metadata['packageId'] != selected['packageId']
                or expected[ENCRYPTED_TARGET] != metadata['cipherSha256']
                or protected_metadata(bundle / ENCRYPTED_TARGET).st_size != metadata['cipherSize']):
            raise Denied('v2-library-identity-mismatch')
        return manifest_hash.decode(), metadata['plainSha256']
    return manifest_hash.decode(), expected[TARGET]


def selection(args, contract=None):
    package, issue, size, sha256 = args
    native = native_guard(['selection', package, issue, size, sha256])
    if native is not None:
        if not native:
            raise Denied('invalid-v2-selection')
        return dict(packageId=package, resourceId=contract['resourceId'] if contract else "obd.mdb.en_data", issueSerial=int(issue),
                    cipherSize=int(size), cipherSha256=sha256, cipherPath=contract['cipherPath'] if contract else "OBD-v7.emdb")
    if (not PACKAGE.fullmatch(package) or len(package) > 128 or not HEX64.fullmatch(sha256)
            or not all(re.fullmatch(r"[1-9][0-9]{0,15}", value) for value in (issue, size))
            or int(issue) > 9007199254740991 or not 73 <= int(size) <= 281543696121896):
        raise Denied("invalid-v2-selection")
    return dict(packageId=package, resourceId=contract['resourceId'] if contract else "obd.mdb.en_data", issueSerial=int(issue),
                cipherSize=int(size), cipherSha256=sha256, cipherPath=contract['cipherPath'] if contract else "OBD-v7.emdb")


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
    try:
        metadata = protected_metadata(path)
    except FileNotFoundError as error:
        raise Denied('v2-authority-unavailable') from error
    if not stat.S_ISSOCK(metadata.st_mode):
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


def peek_start_record(channel, expected_so_sha, expected_vehicle_so, encrypted=False):
    packet = bytearray(1100)
    size, _, _, _ = channel.recvmsg_into([packet], 0, socket.MSG_PEEK | socket.MSG_TRUNC)
    if size != (2384 if encrypted else 1192) or packet[:8] != (b'OBDMDB03' if encrypted else b'OBDMDB02'):
        raise Denied("v2-authorization-required")
    if bytes(packet[72:104]).hex() != expected_so_sha:
        raise Denied("v2-so-digest-mismatch")
    vehicle_field = bytes(packet[588:1100]).split(b"\0", 1)[0].decode("ascii", "strict")
    if vehicle_field != expected_vehicle_so:
        raise Denied("v2-vehicle-path-mismatch")


def release_lock(lock, expected_identity=None):
    if expected_identity is not None:
        try:
            info = lock.lstat()
        except FileNotFoundError:
            return
        if (info.st_dev, info.st_ino) != expected_identity:
            return
    (lock / "owner").unlink(missing_ok=True)
    lock.rmdir()


def native_supervisor(channel, lock, bundle, base, launcher, sessions, state,
                      sid, device, fingerprint, menu_only, so_sha, contract=None):
    """Delegate supervision over an already verified authority connection.

    This does not issue a grant. The native process never consumes the Runner's
    startup/renewal records, and readiness is required before replying pending.
    """
    configured = os.environ.get('OBDCLAW_PLATFORM_SUPERVISOR', '')
    try:
        path = Path(configured)
        if not configured or not path.is_absolute() or path != path.resolve(strict=True):
            raise Denied('v2-native-supervisor-unavailable')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as executable:
            info = os.fstat(executable.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                    or not info.st_mode & 0o111):
                raise Denied('v2-native-supervisor-unavailable')
            reader, writer = os.pipe()
            pid = None
            try:
                pid = os.fork()
                if pid == 0:
                    try:
                        os.close(reader)
                        channel.set_inheritable(True)
                        os.set_inheritable(writer, True)
                        arguments = [str(path), 'supervise-vehicle' if contract else 'supervise', str(channel.fileno()), str(lock),
                                     str(bundle), str(base), str(launcher), str(sessions), str(state),
                                     sid, device, fingerprint, 'menu' if menu_only else 'full', so_sha,
                                     '1' if (bundle / LIBRARY_METADATA).exists() else '0', str(writer)]
                        if contract:
                            arguments += [contract[name] for name in ('packageId', 'resourceId', 'cipherPath', 'libraryResourceId')]
                        os.execve('/proc/self/fd/' + str(executable.fileno()), arguments,
                                  {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'})
                    finally:
                        os._exit(126)
                os.close(writer)
                writer = None
                readable, _, _ = select.select([reader], [], [], 5)
                if readable and os.read(reader, 32) == b'READY\n':
                    return pid
                raise Denied('v2-native-supervisor-unavailable')
            except BaseException:
                if pid is not None and pid > 0:
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    deadline = time.monotonic() + 4
                    while time.monotonic() < deadline:
                        exited, _ = os.waitpid(pid, os.WNOHANG)
                        if exited:
                            break
                        time.sleep(.02)
                    else:
                        os.kill(pid, signal.SIGKILL)
                        os.waitpid(pid, 0)
                raise
            finally:
                os.close(reader)
                if writer is not None:
                    os.close(writer)
    except (OSError, ValueError) as error:
        raise Denied('v2-native-supervisor-unavailable') from error


def supervise(channel, lock, bundle, base, launcher, sessions, sid, authorized, menu_only):
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    process = None
    marker = sessions / ((".menu-verify-" if menu_only else ".diagnostic-v2-") + sid)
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
                        "CLOUD_DIAG_MENU_VERIFY": "1" if menu_only else "0",
                        "CLOUD_DIAG_AUTH_MODE": "menu" if menu_only else "full",
                        "CLOUD_DIAG_AUTH_SCOPE": MENU_ACTION_SCOPE if menu_only else FULL_ACTION_SCOPE,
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


def publish_claw_file(path, data):
    # Keep the first value for this session. Exact retries are idempotent.
    with tempfile.NamedTemporaryFile(dir=CLAW_SESSIONS) as pending:
        pending.write(data)
        pending.flush()
        try:
            os.link(pending.name, path)
        except FileExistsError:
            if protected_file(path, 1105) != data:
                raise Denied('vw-entry-mismatch')


def discard_vw_dat(sid):
    if not SESSION.fullmatch(sid):
        raise Denied('invalid-session')
    try:
        if not stat.S_ISDIR(protected_metadata(CLAW_SESSIONS).st_mode):
            raise Denied('v2-unsafe-local-path')
    except FileNotFoundError:
        return
    for suffix in ('.entry', '.dat', '.route'):
        (CLAW_SESSIONS / (sid + suffix)).unlink(missing_ok=True)


def stage_vw_dat(dat):
    """Root issuer transport only. The phone supplies neither DAT nor ProductSN."""
    message, separator, signature = dat.partition(b'\n')
    fields = message.split(b'|')
    if (not separator or not 1 <= len(message) <= 1024 or not 64 <= len(signature) <= 80
            or len(fields) != 19 or fields[0] != b'CLAWDAT1' or fields[1] not in (b'DG_AUDI', b'DG_VW')
            or fields[2:6] != [b'obdclaw.europe.vw', b'V15.60', b'V10.12', b'arm64-v8a']
            or not re.fullmatch(rb'[A-Za-z0-9_-]{1,64}', fields[6])):
        raise Denied('invalid-vw-claw-dat')
    sid = fields[8].decode('ascii')
    state = configuration("OBDCLAW_CONTROL_STATE_DIR", "/overlay/obdclaw/local-control")
    sessions = configuration("OBDCLAW_RUNNER_SESSION_DIR", "/tmp/obdclaw-runner-sessions")
    base = configuration("OBDCLAW_DIAGNOSTIC_BASE", "/tmp/obdclaw-runner")
    device, phone = phone_authorization(state, sessions, base / 'tmp/mobile-resource', sid)
    if (not stat.S_ISDIR(protected_metadata(CLAW_POLICY).st_mode)
            or fields[6] != protected_file(CLAW_POLICY / 'product-sn', 64)
            or fields[7] != device.encode('ascii')):
        raise Denied('vw-claw-identity-mismatch')
    key = protected_file(CLAW_POLICY / 'issuer.pem', 4096)
    frame = struct.pack('<8sIII', b'SVCPRF01', len(key), len(signature), len(message))
    try:
        proof = subprocess.run([CLAW_PROOF, 'verify'], input=frame + key + signature + message,
                               capture_output=True, timeout=5, env={'LANG': 'C'})
    except subprocess.SubprocessError as error:
        raise Denied('vw-claw-proof-unavailable') from error
    if proof.returncode or proof.stdout != b'OK\n' or proof.stderr:
        raise Denied('invalid-vw-claw-signature')
    CLAW_SESSIONS.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(protected_metadata(CLAW_SESSIONS).st_mode):
        raise Denied('v2-unsafe-local-path')
    publish_claw_file(CLAW_SESSIONS / (sid + '.dat'), dat)
    # Cancellation can race the proof subprocess. Avoid leaving a late DAT.
    try:
        if phone_authorization(state, sessions, base / 'tmp/mobile-resource', sid) != (device, phone):
            raise Denied('stale-session')
    except (Denied, OSError, ValueError):
        discard_vw_dat(sid)
        raise


CLAW_ISSUER_SOCKET = b'\0obdclaw-vw-issuer-v1'


def require_root_issuer_peer(channel):
    credentials = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    if struct.unpack('3i', credentials)[1] != 0:
        raise Denied('vw-claw-untrusted-peer')


def accept_claw_runner(source, output):
    import fcntl

    CLAW_SESSIONS.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(protected_metadata(CLAW_SESSIONS).st_mode):
        raise Denied('v2-unsafe-local-path')
    path = CLAW_SESSIONS / 'online.sock'
    # A killed listener can leave a pathname behind. Only its successor may
    # reclaim it, while holding the same directory lock through accept().
    lock = os.open(CLAW_SESSIONS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(path):
            if not stat.S_ISSOCK(protected_metadata(path).st_mode):
                raise Denied('v2-unsafe-local-path')
            path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(str(path))
            try:
                listener.listen(1)
                output.write(b'{"ready":true}\n')
                output.flush()
                ready = select.select([source, listener], [], [], 60)[0]
                if source in ready or listener not in ready:
                    raise Denied('claw-runner-unavailable')
                return listener.accept()[0]
            finally:
                path.unlink(missing_ok=True)
    finally:
        os.close(lock)


def serve_claw_heads(source, output):
    """One authenticated issuer stream, held open until revocation or Runner exit."""
    with accept_claw_runner(source, output) as channel:
        require_root_issuer_peer(channel)
        channel.settimeout(10)
        request = channel.recv(1025)
        if not request or len(request) > 1024 or b'\n' in request:
            raise Denied('invalid-claw-request')
        output.write(request + b'\n')
        output.flush()
        # Frame on the raw descriptor. A pipe may merge the first heartbeat
        # with the response or split either across multiple reads.
        pending = b''
        confirmed = False
        deadline = time.monotonic() + 10
        while True:
            ready = select.select([source, channel], [], [], max(0, deadline - time.monotonic()))[0]
            if channel in ready:
                return
            if source not in ready:
                raise Denied('claw-issuer-timeout')
            data = os.read(source.fileno(), 2048)
            if not data:
                return
            pending += data
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                if confirmed:
                    if line != b'live':
                        return
                else:
                    frame = base64.b64decode(line, validate=True)
                    if not frame or len(frame) > 1105 or channel.send(frame) != len(frame):
                        raise Denied('invalid-claw-heads')
                    confirmed = True
                deadline = time.monotonic() + 10
            if len(pending) > 1536:
                raise Denied('invalid-claw-frame')


def bind_device_route(sid, package):
    # Only direct, unambiguous routes can omit an explicit logical selection.
    if package == 'obdclaw.europe.vw':
        entry = os.environ.get('OBDCLAW_V2_ENTRY')
        version = os.environ.get('OBDCLAW_V2_SOURCE_VERSION')
        if entry not in ('Europe/DG_AUDI', 'Europe/DG_VW') or version != 'V15.60':
            raise Denied('invalid-vw-entry')
    else:
        direct = {'obdclaw.obd': ('OBD/DG_OBD', 'V21.94'),
                  'obdclaw.america.usaford': ('America/DG_USAFORD', 'V16.65')}
        if package not in direct:
            raise Denied('unsupported-claw-route')
        entry, version = direct[package]
        if (os.getenv('OBDCLAW_V2_ENTRY', entry) != entry or
                os.getenv('OBDCLAW_V2_SOURCE_VERSION', version) != version):
            raise Denied('claw-route-mismatch')
    if not SESSION.fullmatch(sid) or not stat.S_ISDIR(protected_metadata(CLAW_SESSIONS).st_mode):
        raise Denied('invalid-claw-session')
    publish_claw_file(CLAW_SESSIONS / (sid + '.route'), (entry + '|' + version).encode('ascii'))


def serve_vw_issuer(source, output):
    """Bridge one authenticated START to the issuer over root SSH stdio."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(CLAW_ISSUER_SOCKET)
        listener.listen(1)
        listener.settimeout(60)
        output.write(b'{"ready":true}\n')
        output.flush()
        channel, _ = listener.accept()
    with channel:
        require_root_issuer_peer(channel)
        channel.settimeout(20)
        request = channel.recv(4097)
        if not request or len(request) > 4096 or b'\n' in request:
            raise Denied('invalid-vw-claw-request')
        output.write(request + b'\n')
        output.flush()
        deadline = time.monotonic() + 15
        dat = bytearray()
        while len(dat) <= 1105:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or source not in select.select([source, channel], [], [], remaining)[0]:
                raise Denied('vw-claw-issuer-timeout')
            chunk = os.read(source.fileno(), 1106 - len(dat))
            if not chunk:
                break
            dat.extend(chunk)
        if not dat or len(dat) > 1105 or channel.send(dat) != len(dat) or channel.recv(3) != b'OK':
            raise Denied('vw-claw-delivery-rejected')
        output.write(b'{"ok":true,"staged":true}\n')
        output.flush()


def request_vw_dat(sid, entry, version, request):
    if not stat.S_ISDIR(protected_metadata(CLAW_POLICY).st_mode):
        raise Denied('vw-claw-identity-mismatch')
    protected_file(CLAW_POLICY / 'product-sn', 64)
    protected_file(CLAW_POLICY / 'issuer.pem', 4096)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as channel:
        channel.settimeout(15)
        try:
            channel.connect(CLAW_ISSUER_SOCKET)
        except ConnectionRefusedError as error:
            raise Denied('vw-claw-dat-unavailable') from error
        require_root_issuer_peer(channel)
        body = json.dumps(dict(request, entry=entry, sourceVersion=version, sessionId=sid),
                          separators=(',', ':')).encode('ascii')
        if channel.send(body) != len(body):
            raise Denied('vw-claw-request-failed')
        dat = channel.recv(1106)
        fields = dat.partition(b'\n')[0].split(b'|')
        if (len(fields) != 19 or fields[1] != entry.split('/')[1].encode('ascii')
                or fields[8] != sid.encode('ascii') or fields[16] != request['scope'].encode('ascii')
                or fields[9:12] != [request['resourceId'].encode('ascii'), str(request['issueSerial']).encode(),
                                    request['cipherSha256'].encode('ascii')]
                or fields[15] != request['vehicleSoSha256'].encode('ascii')):
            raise Denied('vw-claw-response-mismatch')
        stage_vw_dat(dat)
        # Once staged, the same phone may retry even if SSH lost the receipt.
        try:
            channel.send(b'OK')
        except BrokenPipeError:
            pass


def bind_vw_entry(sid, contract, request=None):
    """Pin the authenticated phone selection under the diagnostic start lock.
    The Runner rechecks the signature against the actual encrypted resources."""
    if not contract or contract['packageId'] != 'obdclaw.europe.vw':
        return
    entry = os.environ.get('OBDCLAW_V2_ENTRY')
    version = os.environ.get('OBDCLAW_V2_SOURCE_VERSION')
    if (entry not in ('Europe/DG_AUDI', 'Europe/DG_VW') or version != 'V15.60'
            or contract['cipherPath'] != 'Europe/VW/V10.12/EN_DATA.emdb'
            or not SESSION.fullmatch(sid)):
        raise Denied('invalid-vw-entry')
    directory = CLAW_SESSIONS
    name = entry.split('/')[1]
    try:
        if request is not None and not (directory / (sid + '.dat')).exists():
            request_vw_dat(sid, entry, version, request)
        if not stat.S_ISDIR(protected_metadata(directory).st_mode):
            raise Denied('v2-unsafe-local-path')
        dat = protected_file(directory / (sid + '.dat'), 1105)
        prefix = f'CLAWDAT1|{name}|obdclaw.europe.vw|{version}|V10.12|arm64-v8a|'
        if not dat.startswith(prefix.encode('ascii')):
            raise Denied('vw-entry-mismatch')
        publish_claw_file(directory / (sid + '.entry'), name.encode('ascii'))
    except FileNotFoundError as error:
        raise Denied('vw-claw-dat-unavailable') from error


def start_session(sid, expected, lock, channel_path, bundle, menu_only):
    contract = runtime_contract(bundle)
    target = vehicle_target(contract)
    if contract and not os.environ.get('OBDCLAW_PLATFORM_SUPERVISOR'):
        raise Denied('vehicle-native-service-required')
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
    lock_stat = lock.lstat()
    lock_identity = (lock_stat.st_dev, lock_stat.st_ino)
    supervisor_started = False
    try:
        (lock / "owner").write_text(sid + "\n", encoding="ascii")
        if not authorized():
            raise Denied("stale-session")
        if os.path.lexists(CLAW_POLICY / 'device-v2') or os.path.lexists('/overlay/obdclaw/claw-history'):
            bind_device_route(sid, expected['packageId'])
            if not authorized():
                raise Denied('stale-session')
        elif contract and contract['packageId'] == 'obdclaw.europe.vw':
            scope = contract['packageId'] + ('.menu.v1' if menu_only else '.full.v1')
            bind_vw_entry(sid, contract, dict(expected, deviceId=device, phoneFingerprint=fingerprint,
                          bundleManifestSha256=manifest_sha, vehicleSoSha256=so_sha, scope=scope))
            if not authorized():
                raise Denied('stale-session')
        request = dict(expected, action="menu-verify-v2" if menu_only else "diagnostic-v2",
                       sessionId=sid, deviceId=device,
                       phoneFingerprint=fingerprint, vehicleSo=str(bundle / target),
                       vehicleSoSha256=so_sha, bundleManifestSha256=manifest_sha)
        if not menu_only:
            request['actionScope'] = expected['packageId'] + '.full.v1' if contract else FULL_ACTION_SCOPE
        with authority_socket(channel_path) as channel:
            data = json.dumps(request, separators=(",", ":")).encode("ascii")
            if channel.send(data) != len(data):
                raise Denied("v2-authority-unavailable")
            # The Runner consumes the complete packet and sees the authority
            # as its peer. This process only inspects its non-secret type tag.
            peek_start_record(channel, so_sha, str(bundle / target), (bundle / LIBRARY_METADATA).exists())
            if not authorized():
                raise Denied("stale-session")
            channel.setblocking(True)
            if 'OBDCLAW_PLATFORM_SUPERVISOR' in os.environ:
                native_supervisor(channel, lock, bundle, base, launcher, sessions, state,
                                  sid, device, fingerprint, menu_only, so_sha, contract)
            else:
                pid = os.fork()
                if pid == 0:
                    try:
                        supervise(channel, lock, bundle, base, launcher, sessions, sid, authorized, menu_only)
                    finally:
                        os._exit(0)
            supervisor_started = True
        reply(ok=True, pending=True, packageId=target.parts[1] if contract else "OBD", sessionId=sid)
    finally:
        if not supervisor_started:
            release_lock(lock, lock_identity)


def main(args):
    if os.geteuid() != 0 or not args:
        raise Denied("v2-control-unavailable")
    os.umask(0o077)
    action = args[0]
    if args == ['serve-claw-heads']:
        serve_claw_heads(sys.stdin.buffer, sys.stdout.buffer)
        return 0
    if args == ['serve-vw-issuer']:
        serve_vw_issuer(sys.stdin.buffer, sys.stdout.buffer)
        return 0
    if action == 'discard-vw-dat' and len(args) == 2:
        discard_vw_dat(args[1])
        return 0
    if args == ['stage-vw-dat']:
        stage_vw_dat(sys.stdin.buffer.read(1106))
        reply(ok=True, staged=True)
        return 0
    channel = configuration("OBDCLAW_EMDB_V2_AUTHORITY_SOCKET", "/tmp/obdclaw-emdb-v2-authority/control.sock")
    bundle = Path(args[1]) if action in ("ready", "ready-full") and len(args) > 1 else configuration(
        "OBDCLAW_EMDB_V2_BUNDLE", "/tmp/obdclaw-emdb-v2-candidate")
    if action == 'check-candidate' and len(args) == 3:
        bundle = Path(args[1])
    contract = runtime_contract(bundle)
    if action in ("ready", "ready-full") and len(args) == 6:
        expected = selection(args[2:], contract)
        manifest_sha, so_sha = verify_bundle(bundle, expected)
        with authority_socket(channel) as authority:
            data = json.dumps(dict(expected, action=action, bundleManifestSha256=manifest_sha,
                                   vehicleSoSha256=so_sha), separators=(",", ":")).encode("ascii")
            if authority.send(data) != len(data) or authority.recv(3) != b"OK":
                return 1
    elif action == 'check-candidate' and len(args) == 3:
        bundle = Path(args[1])
        fields = protected_file(bundle / ('vehicle-v2.record' if contract else 'obd-v2.record'), 256).decode('ascii').splitlines()
        if len(fields) != 4 or verify_bundle(bundle, selection(fields, contract))[1] != args[2]:
            raise Denied('v2-candidate-identity-mismatch')
    elif action == "start-v2" and len(args) == 7:
        start_session(args[1], selection(args[2:6], contract), Path(args[6]), channel, bundle, False)
    elif action == "menu-verify-v2" and len(args) == 7:
        start_session(args[1], selection(args[2:6], contract), Path(args[6]), channel, bundle, True)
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
    sys.exit(1 if sys.argv[1:2] in (["ready"], ["ready-full"], ['check-candidate'],
                                    ['stage-vw-dat'], ['discard-vw-dat'], ['serve-vw-issuer'],
                                    ['serve-claw-heads']) else 0)
