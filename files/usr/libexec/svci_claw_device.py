"""Private, single-use Runner decoder. fd 0 is the live issuer channel, fd 1 the parent."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import tempfile

LIMIT = 4 * 1024 * 1024
ID = r'[A-Za-z0-9_-]{1,64}'
ENTRY = r'[A-Za-z0-9_]+/DG_[A-Za-z0-9_]+'
VERSION = r'V[0-9]+\.[0-9]+'
RESOURCE = r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+'
HEX = r'[0-9a-f]{64}'
IDENTITY = {'issuer', 'keyId', 'licenseId', 'deviceId', 'trustDomain'}
COMMON = IDENTITY | {'generation', 'schemaVersion', 'notBefore', 'expiresAt'}
ACTIONS = {'MENU', 'DIAGNOSTIC_READ', 'DIAGNOSTIC_WRITE', 'CODING', 'PROGRAMMING'}


class Rejected(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Rejected(reason)


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def positive(number):
    return type(number) is int and 0 < number < 2**53


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def strict_json(data):
    value = json.loads(data.decode('ascii'))
    require(canonical(value) == data, 'noncanonical')
    return value


def trusted(info):
    return info.st_uid == 0 and not info.st_mode & 0o022


def directory(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and trusted(info), 'directory')


def read(path, limit=4096):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        info = os.fstat(f.fileno())
        require(trusted(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and 0 < info.st_size <= limit, 'file')
        data = f.read(limit + 1)
        require(len(data) == info.st_size, 'truncated')
        return data


def check_key(key, expected_digest):
    require(digest(key) == expected_digest, 'key')
    lines = key.splitlines()
    require(len(lines) >= 3 and lines[0] == b'-----BEGIN PUBLIC KEY-----'
            and lines[-1] == b'-----END PUBLIC KEY-----', 'key-format')
    der = base64.b64decode(b''.join(lines[1:-1]), validate=True)
    # SubjectPublicKeyInfo with id-ecPublicKey and named curve prime256v1.
    # EVP validates the encoded point and verifies the signature.
    algorithm = bytes.fromhex('301306072a8648ce3d020106082a8648ce3d030107')
    uncompressed = b'\x30\x59' + algorithm + b'\x03\x42\x00\x04'
    compressed = b'\x30\x39' + algorithm + b'\x03\x22\x00'
    require((len(der) == 91 and der.startswith(uncompressed)) or
            (len(der) == 59 and der.startswith(compressed) and der[len(compressed)] in (2, 3)), 'key-curve')


def verify(proof, key, message, signature):
    require(64 <= len(signature) <= 80, 'signature-length')
    frame = struct.pack('<8sIII', b'SVCPRF01', len(key), len(signature), len(message))
    fd = os.open(proof, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(trusted(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'proof')
        result = subprocess.run([f'/proc/self/fd/{fd}', 'verify'], pass_fds=(fd,),
                                input=frame + key + signature + message,
                                capture_output=True, timeout=5, env={'LANG': 'C'})
    finally:
        os.close(fd)
    require(result.returncode == 0 and result.stdout == b'OK\n' and not result.stderr, 'signature')


def document(path, schema, registration, proof, key, now):
    raw, separator, signature = read(path, LIMIT + 81).partition(b'\n')
    require(separator and len(raw) <= LIMIT, 'frame')
    sha = digest(raw)
    verify(proof, key, (schema + '|' + sha).encode('ascii'), signature)
    body = strict_json(raw)
    extra = ({'claims', 'startPolicy', 'minRevocationGeneration'} if schema == 'CLAWDAT2'
             else {'licenseRevoked', 'revokedClaimIds'})
    require(isinstance(body, dict) and set(body) == COMMON | extra and body['schemaVersion'] == schema
            and all(body[name] == registration[name] for name in IDENTITY), 'identity')
    require(positive(body['generation']) and positive(body['notBefore']) and positive(body['expiresAt'])
            and body['notBefore'] <= now < body['expiresAt'], 'window')
    return body, {'generation': body['generation'], 'sha256': sha}


def check_binding(binding):
    require(set(binding) == {'entry', 'sourceVersion', 'runtimeVersion', 'abi', 'productSN', 'packageId',
                             'database', 'library', 'feature', 'attachmentsSha256'}, 'binding')
    require(matches(binding['entry'], ENTRY) and matches(binding['sourceVersion'], VERSION)
            and matches(binding['runtimeVersion'], VERSION) and matches(binding['productSN'], ID)
            and binding['abi'] in ('arm64-v8a', 'armeabi-v7a'), 'binding')
    package = binding['packageId']
    require(matches(package, RESOURCE) and len(package) <= 128 and 'offline' not in package.split('.'),
            'package')
    for name in ('database', 'library'):
        resource = binding[name]
        fields = {'resourceId', 'issueSerial', 'cipherSha256'}
        if name == 'library':
            fields.add('plainSha256')
            require(matches(resource['plainSha256'], HEX), 'library')
        require(set(resource) == fields and matches(resource['resourceId'], RESOURCE)
                and len(resource['resourceId']) <= 128 and positive(resource['issueSerial'])
                and matches(resource['cipherSha256'], HEX), 'resource')
    require(binding['database']['resourceId'] != binding['library']['resourceId'], 'resource')
    attachments = binding['attachmentsSha256']
    require(attachments is None or matches(attachments, HEX), 'manifest')
    feature = binding['feature']
    if feature is not None:
        require(set(feature) == {'entry', 'sourceVersion', 'ordinal', 'linkSha256', 'menu', 'path'}
                and matches(feature['entry'], ENTRY) and matches(feature['sourceVersion'], VERSION)
                and positive(feature['ordinal']) and matches(feature['linkSha256'], HEX)
                and matches(feature['menu'], r'[A-Za-z0-9_.-]{1,128}')
                and feature['path'] == binding['entry'] and attachments is not None, 'feature')


def claim_index(license):
    require(license['startPolicy'] == 'online-only' and positive(license['minRevocationGeneration'])
            and isinstance(license['claims'], list) and license['claims'], 'policy')
    index = {}
    ids = set()
    for item in license['claims']:
        require(set(item) == {'claimId', 'actions', 'binding', 'notBefore', 'expiresAt'}
                and matches(item['claimId'], ID) and item['claimId'] not in ids, 'claim-id')
        ids.add(item['claimId'])
        require(positive(item['notBefore']) and positive(item['expiresAt'])
                and license['notBefore'] <= item['notBefore'] < item['expiresAt'] <= license['expiresAt'],
                'claim-window')
        actions = item['actions']
        require(isinstance(actions, list) and actions and actions[0] == 'MENU'
                and len(actions) == len(set(actions))
                and (set(actions) <= ACTIONS or actions == ['MENU', 'FULL']), 'actions')
        binding = item['binding']
        check_binding(binding)
        feature = binding['feature'] or {}
        route = (binding['entry'], binding['sourceVersion'], binding['runtimeVersion'], binding['abi'],
                 binding['productSN'], feature.get('entry'), feature.get('sourceVersion'), feature.get('ordinal'))
        require(route not in index, 'ambiguous-route')
        index[route] = item
    return index


def advance(state, identity, heads):
    # The enrollment owner provisions a keyed file containing null exactly once.
    # A missing/damaged file after enrollment is never treated as an empty history.
    name = digest(canonical({k: identity[k] for k in ('issuer', 'trustDomain', 'deviceId', 'licenseId')}))
    path = state / name
    lock = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = strict_json(read(path))
        if previous is not None:
            require(isinstance(previous, dict) and set(previous) == set(heads), 'history')
            for kind, head in heads.items():
                saved = previous[kind]
                require(set(saved) == {'generation', 'sha256'} and positive(saved['generation'])
                        and matches(saved['sha256'], HEX), 'history')
                require(head['generation'] > saved['generation'] or head == saved, 'rollback')
            if previous == heads:
                return
        pending = tempfile.NamedTemporaryFile(dir=state, delete=False)
        try:
            with pending:
                pending.write(canonical(heads))
                pending.flush()
                os.fsync(pending.fileno())
            os.replace(pending.name, path)
            os.fsync(lock)
        finally:
            Path(pending.name).unlink(missing_ok=True)
    finally:
        os.close(lock)


def online_confirmation(channel, proof, key, session, registration, heads):
    # Only send a challenge, never the expected document heads or ProductSN.
    nonce = os.urandom(32).hex()
    request = {'nonce': nonce, 'sessionId': session, 'deviceId': registration['deviceId'],
               'licenseId': registration['licenseId']}
    channel.settimeout(10)
    channel.sendall(canonical(request))
    raw, separator, signature = channel.recv(2049).partition(b'\n')
    require(separator and len(raw) <= 1024, 'offline')
    verify(proof, key, b'CLAWONL1|' + digest(raw).encode('ascii'), signature)
    expected = dict(request, heads=heads, catalog=registration['catalog'],
                    vciProductSN=registration['productSN'])
    require(raw == canonical(expected), 'online-mismatch')


def resolve(policy, sessions, session, registration, package, db_path, so_path):
    catalog = registration['catalog']
    data = read(policy / 'routes.json', LIMIT)
    require(set(catalog) == {'generation', 'sha256'} and positive(catalog['generation'])
            and digest(data) == catalog['sha256'], 'catalog')
    routes = strict_json(data)
    require(isinstance(routes, list), 'catalog')
    selection = read(sessions / (session + '.route'), 256).decode('ascii').split('|')
    require(len(selection) == 2 and matches(selection[0], ENTRY) and matches(selection[1], VERSION), 'route')
    rows = [row for row in routes if row['entry'] == selection[0] and row['sourceVersion'] == selection[1]]
    require(len(rows) == 1, 'route')
    row = rows[0]
    require(row == dict(entry=selection[0], sourceVersion=selection[1], packageId=package,
                        runtimeVersion='V10.12', databasePath=db_path, libraryPath=so_path), 'route')
    return selection


def bind(request, channel, policy, state, sessions, proof, domain):
    (device, session, timestamp, package, scope, db_path, db_id, db_issue, db_sha,
     so_path, so_id, so_issue, so_sha, plain_sha, assets_sha) = request.split('|')
    require(matches(session, r'[0-9a-f]{32}') and matches(device, r'[0-9a-f]{32}'), 'session')
    for folder in (policy.parent, policy, state, sessions):
        directory(folder)
    registration = strict_json(read(policy / 'registration.json'))
    require(set(registration) == IDENTITY | {'catalog', 'publicKeySha256', 'productSN'}
            and registration['deviceId'] == device and registration['trustDomain'] == domain
            and all(matches(registration[k], ID) for k in ('issuer', 'keyId', 'licenseId', 'productSN')),
            'registration')
    key = read(policy / 'issuer.pem')
    check_key(key, registration['publicKeySha256'])
    serial = registration['productSN']
    entry, version = resolve(policy, sessions, session, registration, package, db_path, so_path)
    now = int(timestamp)
    license, license_head = document(policy / 'claw.dat', 'CLAWDAT2', registration, proof, key, now)
    snapshot, snapshot_head = document(policy / 'revocations.dat', 'CLAWREV1', registration, proof, key, now)
    index = claim_index(license)
    revoked = snapshot['revokedClaimIds']
    require(type(snapshot['licenseRevoked']) is bool and isinstance(revoked, list)
            and all(matches(item, ID) for item in revoked) and len(set(revoked)) == len(revoked)
            and snapshot['generation'] >= license['minRevocationGeneration'], 'snapshot')
    heads = {'license': license_head, 'snapshot': snapshot_head}
    online_confirmation(channel, proof, key, session, registration, heads)
    advance(state, registration, heads)
    item = index.get((entry, version, 'V10.12', 'arm64-v8a', serial, None, None, None))
    require(item and not snapshot['licenseRevoked'] and item['claimId'] not in revoked, 'unavailable')
    require(item['notBefore'] <= now < item['expiresAt'], 'claim-expired')
    expected = dict(entry=entry, sourceVersion=version, runtimeVersion='V10.12', packageId=package,
                    abi='arm64-v8a', productSN=serial, feature=None, attachmentsSha256=assets_sha or None,
                    database=dict(resourceId=db_id, issueSerial=int(db_issue), cipherSha256=db_sha),
                    library=dict(resourceId=so_id, issueSerial=int(so_issue), cipherSha256=so_sha,
                                 plainSha256=plain_sha))
    require(item['binding'] == expected, 'selection')
    scopes = {package + '.menu.v1': ['MENU'], package + '.full.v1': ['MENU', 'FULL']}
    require(scopes.get(scope) == item['actions'], 'scope')
    expiry = min(snapshot['expiresAt'], item['expiresAt'])
    return '|'.join((entry.split('/')[1], version, serial, str(expiry), item['claimId'],
                     str(license['generation']), str(snapshot['generation'])))


def main():
    require(len(sys.argv) in (1, 2), 'arguments')
    if len(sys.argv) == 2:
        root = Path(sys.argv[1])
        require(root.is_absolute() and (root / 'svci_claw_device.py').samefile(sys.argv[0]), 'test-root')
        paths = (root / 'policy/device-v2', root / 'history', root / 'sessions', root / 'proof', 'test')
    else:
        paths = (Path('/etc/obdclaw-claw/device-v2'), Path('/overlay/obdclaw/claw-history'),
                 Path('/tmp/obdclaw-claw'), Path('/usr/libexec/obdclaw_platform_proof'), 'production')
    os.umask(0o077)
    with socket.socket(fileno=0) as channel, socket.socket(fileno=1) as parent:
        request = parent.recv(2049)
        require(0 < len(request) <= 2048, 'request')
        result = bind(request.decode('ascii'), channel, *paths)
        parent.sendall(result.encode('ascii'))


if __name__ == '__main__':
    try:
        main()
    except Rejected as error:
        sys.exit('Claw device rejected: ' + str(error))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        sys.exit('Claw device inputs unavailable')
