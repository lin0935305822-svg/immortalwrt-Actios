#!/usr/bin/env python3
"""Focused regressions for replay, bounded ATT frames, and persistent rollback."""
import argparse
import base64
import hashlib
import hmac
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

parser = argparse.ArgumentParser()
parser.add_argument('--root', default='.')
args, remaining = parser.parse_known_args()
root = Path(args.root).resolve()
sys.path.insert(0, str(root / 'files/usr/lib'))
import svci_sta_profile as sta

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    import svci_ble_protocol as protocol
    HAS_CRYPTO = True
except ImportError as error:
    raise RuntimeError('Install cryptography for BLE preflight') from error


class ProfileTests(unittest.TestCase):
    def test_transaction_and_unrelated_settings(self):
        calls = []
        def command(args, data=None):
            calls.append((args, data))
            if args[:3] == ['uci', '-q', 'get']:
                return b'old\n'
            return b''
        with tempfile.TemporaryDirectory() as directory:
            with sta.Profiles(directory, command) as profiles:
                profiles.begin('a' * 32, "phone'quote", 'p@ssword')
                self.assertEqual(os.stat(profiles.pending).st_mode & 0o777, 0o600)
                payload = next(data for args, data in calls if args == ['uci', 'batch'])
                self.assertIn(b"'phone'\\''quote'", payload)
                self.assertNotIn('p@ssword', str([args for args, data in calls]))
                with self.assertRaises(RuntimeError):
                    profiles.begin('b' * 32, 'another', 'password')
                with self.assertRaises(ValueError):
                    profiles.commit('b' * 32)
                profiles.commit('a' * 32)
                self.assertFalse(profiles.pending.exists())

    def test_reboot_recovers_pending(self):
        restored = []
        def command(args, data=None):
            if args[:3] == ['uci', '-q', 'get']:
                return b'original\n'
            restored.append((args, data))
            return b''
        with tempfile.TemporaryDirectory() as directory:
            with sta.Profiles(directory, command) as profiles:
                profiles.begin('a' * 32, 'phone', 'password')
            with sta.Profiles(directory, command) as profiles:
                profiles.recover()
                self.assertFalse(profiles.pending.exists())
            self.assertTrue(any(args == ['uci', 'batch'] and b'original' in data
                                for args, data in restored))

    def test_failed_restore_keeps_journal(self):
        fail = False
        def command(args, data=None):
            if args[:3] == ['uci', '-q', 'get']:
                return b'old\n'
            if fail and args == ['wifi', 'reload']:
                raise RuntimeError('test failure')
            return b''
        with tempfile.TemporaryDirectory() as directory:
            with sta.Profiles(directory, command) as profiles:
                profiles.begin('a' * 32, 'phone', 'password')
                fail = True
                with self.assertRaises(RuntimeError):
                    profiles.rollback('a' * 32)
                self.assertTrue(profiles.pending.exists())

    def test_reject_before_writing(self):
        for name, key in [('', 'password'), ('p' * 33, 'password'),
                          ('\u4e2d\u6587', 'password'), ('phone', 'short'), ('phone', 'pass\nword')]:
            with self.assertRaises(ValueError):
                sta.validate(name, key)


@unittest.skipUnless(HAS_CRYPTO, 'cryptography unavailable on source-only runner')
class ProtocolTests(unittest.TestCase):
    def session(self):
        client = X25519PrivateKey.generate()
        public = client.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        nonce = bytes(range(16))
        identity = {'deviceId': '11' * 16, 'certificateSha256': '22' * 32}
        code = '33' * 16
        hello = protocol.packed({'v': 1, 'pub': protocol.b64(public), 'nonce': protocol.b64(nonce)})
        session = protocol.Session(identity, code, hello)
        response = json.loads(session.response)
        server = protocol.unb64(response['pub'], 32)
        transcript = protocol.CONTEXT + bytes.fromhex(identity['deviceId']) + bytes.fromhex(
            identity['certificateSha256']) + public + nonce + server + protocol.unb64(response['nonce'], 16)
        self.assertTrue(hmac.compare_digest(protocol.unb64(response['proof'], 32),
            hmac.digest(bytes.fromhex(code), b'server' + transcript, 'sha256')))
        shared = client.exchange(X25519PublicKey.from_public_bytes(server))
        salt = hmac.digest(bytes.fromhex(code), transcript, 'sha256')
        keys = HKDF(hashes.SHA256(), 64, salt, protocol.CONTEXT).derive(shared)
        return session, keys, hashlib.sha256(transcript).digest()

    def test_encrypted_command_replay_and_status(self):
        session, keys, aad = self.session()
        sequence = struct.pack('!Q', 0)
        clear = protocol.packed({'v': 1, 'action': 'apply', 'ssid': 'phone', 'psk': 'password'})
        frame = sequence + AESGCM(keys[:32]).encrypt(b'CLNT' + sequence, clear, aad + b'C')
        self.assertNotIn(b'password', frame)
        self.assertEqual(session.open(frame)['ssid'], 'phone')
        with self.assertRaises(ValueError):
            session.open(frame)
        status = session.seal({'state': 'VERIFYING', 'ip': '192.168.66.2'})
        result = AESGCM(keys[32:]).decrypt(b'SRVR' + status[:8], status[8:], aad + b'S')
        self.assertEqual(json.loads(result)['state'], 'VERIFYING')

    def test_tamper_does_not_consume_sequence(self):
        session, keys, aad = self.session()
        sequence = bytes(8)
        frame = sequence + AESGCM(keys[:32]).encrypt(b'CLNT' + sequence, b'{"v":1}', aad + b'C')
        bad = frame[:-1] + bytes([frame[-1] ^ 1])
        with self.assertRaises(Exception):
            session.open(bad)
        self.assertEqual(session.received, 0)
        self.assertEqual(session.open(frame), {'v': 1})

    def test_frame_bounds_and_order(self):
        fragments = protocol.Reassembly()
        self.assertIsNone(fragments.feed(struct.pack('!IHH', 1, 6, 0) + b'abc'))
        with self.assertRaises(ValueError):
            fragments.feed(struct.pack('!IHH', 1, 6, 1) + b'def')
        self.assertEqual(fragments.feed(struct.pack('!IHH', 1, 6, 3) + b'def'), b'abcdef')
        with self.assertRaises(ValueError):
            fragments.feed(struct.pack('!IHH', 2, 2049, 0) + b'a')

    def test_rate_limit_and_expiry(self):
        clock = [0]
        limiter = protocol.RateLimit(lambda: clock[0])
        for _ in range(5):
            limiter.failed()
        with self.assertRaises(ValueError):
            limiter.check()
        clock[0] = 61
        limiter.check()

    def test_aes_gcm_known_answer(self):
        key = bytes(32)
        result = AESGCM(key).encrypt(bytes(12), bytes(16), None)
        self.assertEqual(result.hex(),
            'cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919')


class SourceTests(unittest.TestCase):
    def test_single_writer_and_no_service_stops(self):
        source = (root / 'files/usr/bin/obdclaw_ble_provision').read_text()
        self.assertNotIn('ifdown', source)
        self.assertNotIn('rfcomm_a30m', source)
        self.assertNotIn("['uci',", source)
        self.assertIn("[SETTER, '--begin'", source)
        self.assertIn("[SETTER, '--recover']", source)
        self.assertIn("[SETTER, '--commit'", source)
        self.assertIn("'VERIFYING'", source)
        compile(source, 'obdclaw_ble_provision', 'exec')
        for path in (root / 'files/usr/lib').glob('svci_*.py'):
            compile(path.read_text(), str(path), 'exec')


if __name__ == '__main__':
    unittest.main(argv=[sys.argv[0]] + remaining)
