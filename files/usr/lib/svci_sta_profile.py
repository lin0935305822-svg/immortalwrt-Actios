"""The single serialized STA configuration writer, including crash recovery."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys

STATE = Path('/overlay/obdclaw/sta-provision')


def run(args, data=None):
    # UCI diagnostics may contain its input. Never forward them to logs or BLE.
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=20)
    if result.returncode:
        raise RuntimeError('sta-command-failed')
    return result.stdout


def validate(ssid, key):
    if not isinstance(ssid, str) or not 1 <= len(ssid.encode('utf-8')) <= 32:
        raise ValueError('invalid-ssid')
    if (not isinstance(key, str) or not (8 <= len(key.encode('utf-8')) <= 63
            or re.fullmatch('[0-9a-fA-F]{64}', key))):
        raise ValueError('invalid-key')
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in ssid + key):
        raise ValueError('unsupported-characters')


def quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


class Profiles:
    def __init__(self, state=STATE, command=run):
        self.state = Path(state)
        self.command = command
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.state, 0o700)
        self.pending = self.state / 'pending.json'
        self.lock = None

    def __enter__(self):
        self.lock = open(self.state / 'lock', 'a+b')
        os.chmod(self.state / 'lock', 0o600)
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        return self

    def __exit__(self, *ignored):
        self.lock.close()

    def sync_dir(self):
        fd = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def save(self, journal):
        temporary = self.state / 'pending.new'
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as output:
            json.dump(journal, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.pending)
        self.sync_dir()

    def journal(self, transaction=None):
        data = json.loads(self.pending.read_text())
        if transaction is not None and data['id'] != transaction:
            raise ValueError('transaction-mismatch')
        return data

    def begin(self, transaction, ssid, key):
        validate(ssid, key)
        if not re.fullmatch('[0-9a-f]{32}', transaction):
            raise ValueError('invalid-transaction')
        if self.pending.exists():
            raise RuntimeError('provision-busy')
        self.command(['uci', '-q', 'get', 'wireless.sta'])
        previous = {}
        for name in ['ssid', 'key', 'encryption']:
            try:
                previous[name] = self.command(['uci', '-q', 'get', 'wireless.sta.' + name]).decode('utf-8').removesuffix('\n')
            except RuntimeError:
                previous[name] = None
        self.save({'id': transaction, 'previous': previous})
        batch = ('set wireless.sta.ssid=' + quote(ssid) + '\n'
                 'set wireless.sta.key=' + quote(key) + '\n'
                 "set wireless.sta.encryption='psk2'\ncommit wireless\n")
        try:
            self.command(['uci', 'batch'], batch.encode('utf-8'))
            self.command(['wifi', 'reload'])
        except Exception:
            self.rollback(transaction)
            raise
        return previous == {'ssid': ssid, 'key': key, 'encryption': 'psk2'}

    def commit(self, transaction):
        self.journal(transaction)
        self.pending.unlink()
        self.sync_dir()

    def rollback(self, transaction):
        data = self.journal(transaction)
        lines = []
        for name in ['ssid', 'key', 'encryption']:
            value = data['previous'][name]
            option = 'wireless.sta.' + name
            if value is None:
                # Missing options are already absent on a partly applied transaction.
                try:
                    self.command(['uci', '-q', 'delete', option])
                except RuntimeError:
                    pass
            else:
                lines.append('set ' + option + '=' + quote(value))
        lines.append('commit wireless')
        self.command(['uci', 'batch'], ('\n'.join(lines) + '\n').encode('utf-8'))
        # Verify restored values before declaring recovery complete.
        for name, expected in data['previous'].items():
            try:
                actual = self.command(['uci', '-q', 'get', 'wireless.sta.' + name]).decode('utf-8').removesuffix('\n')
            except RuntimeError:
                actual = None
            if actual != expected:
                raise RuntimeError('restore-verification-failed')
        self.command(['wifi', 'reload'])
        # Keep the journal until restore AND reload succeed, including after reboot.
        self.pending.unlink()
        self.sync_dir()

    def recover(self):
        if self.pending.exists():
            self.rollback(self.journal()['id'])


def main(args):
    os.umask(0o077)
    with Profiles() as profiles:
        if args == ['--recover']:
            profiles.recover()
        elif len(args) == 2 and args[0] == '--commit':
            profiles.commit(args[1])
        elif len(args) == 2 and args[0] == '--rollback':
            profiles.rollback(args[1])
        elif len(args) == 3 and args[0] == '--begin':
            key = sys.stdin.buffer.read(66).decode('utf-8').removesuffix('\n')
            if profiles.begin(args[1], args[2], key):
                print('profile-unchanged')
        elif len(args) == 1:
            # Preserve the local tool's original immediate-apply entry point.
            key = sys.stdin.buffer.read(66).decode('utf-8').removesuffix('\n')
            transaction = os.urandom(16).hex()
            profiles.begin(transaction, args[0], key)
            profiles.commit(transaction)
        else:
            raise ValueError('invalid-arguments')


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception:
        print('STA configuration failed; credentials were not logged.', file=sys.stderr)
        sys.exit(1)
