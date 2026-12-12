"""Authenticated X25519/HKDF/AES-GCM provisioning, independent of D-Bus."""
import base64
import hashlib
import hmac
import json
import os
import struct
import time
from Cryptodome.Cipher import AES
from nacl.bindings import crypto_scalarmult, crypto_scalarmult_base

SERVICE = '71d10000-6bcb-4b0a-9a26-37e0a10c4410'
IDENTITY = '71d10001-6bcb-4b0a-9a26-37e0a10c4410'
EXCHANGE = '71d10002-6bcb-4b0a-9a26-37e0a10c4410'
CONTROL = '71d10003-6bcb-4b0a-9a26-37e0a10c4410'
STATUS = '71d10004-6bcb-4b0a-9a26-37e0a10c4410'
CONTEXT = b'SVCI-BLE-PROVISION-v1'
MAX_FRAME = 2048


def b64(data):
    return base64.b64encode(data).decode('ascii')


def unb64(value, length):
    data = base64.b64decode(value, validate=True)
    if len(data) != length:
        raise ValueError('invalid-length')
    return data


def packed(value):
    return json.dumps(value, separators=(',', ':')).encode('utf-8')


def certificate_sha256(pem):
    start = b'-----BEGIN CERTIFICATE-----'
    end = b'-----END CERTIFICATE-----'
    if pem.count(start) != 1 or pem.count(end) != 1:
        raise ValueError('certificate-format')
    body = pem.split(start, 1)[1].split(end, 1)[0]
    der = base64.b64decode(b''.join(body.split()), validate=True)
    if not der:
        raise ValueError('certificate-empty')
    return hashlib.sha256(der).hexdigest()


def hkdf(secret, salt, info, length):
    key = hmac.digest(salt, secret, 'sha256')
    result = b''
    block = b''
    counter = 1
    while len(result) < length:
        block = hmac.digest(key, block + info + bytes([counter]), 'sha256')
        result += block
        counter += 1
    return result[:length]


def encrypt(key, nonce, clear, aad):
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=16)
    cipher.update(aad)
    ciphertext, tag = cipher.encrypt_and_digest(clear)
    return ciphertext + tag


def decrypt(key, nonce, frame, aad):
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=16)
    cipher.update(aad)
    return cipher.decrypt_and_verify(frame[:-16], frame[-16:])


class RateLimit:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.failures = 0
        self.until = 0

    def check(self):
        if self.clock() < self.until:
            raise ValueError('cooldown')

    def failed(self):
        self.failures += 1
        if self.failures >= 5:
            self.until = self.clock() + 60
            self.failures = 0


class Reassembly:
    """Each acknowledged ATT write carries !IHH(message,total,offset)."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.buffer = bytearray()
        self.message = None
        self.total = 0
        self.deadline = 0

    def feed(self, fragment):
        if len(fragment) <= 8:
            raise ValueError('short-fragment')
        message, total, offset = struct.unpack('!IHH', fragment[:8])
        data = fragment[8:]
        if not 1 <= total <= MAX_FRAME or offset + len(data) > total:
            raise ValueError('oversized-frame')
        if self.buffer and self.clock() > self.deadline:
            self.buffer.clear()
            self.message = None
        if offset == 0:
            if self.buffer:
                raise ValueError('overlapping-frame')
            self.message, self.total = message, total
            self.deadline = self.clock() + 20
        if message != self.message or total != self.total or offset != len(self.buffer):
            raise ValueError('fragment-order')
        self.buffer.extend(data)
        if len(self.buffer) == total:
            result = bytes(self.buffer)
            self.buffer.clear()
            self.message = None
            return result
        return None


class Session:
    def __init__(self, identity, setup_code, hello, clock=time.monotonic):
        self.clock = clock
        self.deadline = clock() + 180
        client = json.loads(hello)
        if client.get('v') != 1 or set(client) != {'v', 'pub', 'nonce'}:
            raise ValueError('protocol-version')
        public = unb64(client['pub'], 32)
        client_nonce = unb64(client['nonce'], 16)
        private = os.urandom(32)
        own_public = crypto_scalarmult_base(private)
        nonce = os.urandom(16)
        transcript = (CONTEXT + bytes.fromhex(identity['deviceId']) +
                      bytes.fromhex(identity['certificateSha256']) + public +
                      client_nonce + own_public + nonce)
        secret = bytes.fromhex(setup_code)
        salt = hmac.digest(secret, transcript, 'sha256')
        shared = crypto_scalarmult(private, public)
        keys = hkdf(shared, salt, CONTEXT, 64)
        self.receive_key = keys[:32]
        self.send_key = keys[32:]
        self.aad = hashlib.sha256(transcript).digest()
        self.received = 0
        self.sent = 0
        self.response = packed({'v': 1, 'pub': b64(own_public), 'nonce': b64(nonce),
                                'proof': b64(hmac.digest(secret, b'server' + transcript, 'sha256'))})

    def open(self, frame):
        if self.clock() > self.deadline or len(frame) < 24:
            raise ValueError('session-expired')
        sequence = struct.unpack('!Q', frame[:8])[0]
        if sequence != self.received:
            raise ValueError('replay-or-order')
        clear = decrypt(self.receive_key, b'CLNT' + frame[:8], frame[8:], self.aad + b'C')
        value = json.loads(clear)
        self.received += 1
        return value

    def seal(self, value):
        sequence = struct.pack('!Q', self.sent)
        self.sent += 1
        return sequence + encrypt(self.send_key, b'SRVR' + sequence, packed(value), self.aad + b'S')
