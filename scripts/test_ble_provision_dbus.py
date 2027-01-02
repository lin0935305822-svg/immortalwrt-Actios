import asyncio, argparse, hashlib, importlib.machinery, importlib.util, json, sys, tempfile, unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path

sys.dont_write_bytecode = True
parser=argparse.ArgumentParser()
parser.add_argument('--root', default='.')
args,remaining=parser.parse_known_args()
root=Path(args.root).resolve()
sys.path.insert(0,str(root/'files/usr/lib'))
loader=importlib.machinery.SourceFileLoader('ble_daemon', str(root/'files/usr/bin/obdclaw_ble_provision'))
spec=importlib.util.spec_from_loader(loader.name,loader);module=importlib.util.module_from_spec(spec);loader.exec_module(module)
network_status = module.network

class StateTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_link_requires_unchanged_profile_and_confirmation(self):
        async def command(args, data=None):
            if '--begin' in args:
                return reply
            if args[0] == 'ubus':
                return json.dumps({'up': True, 'uptime': 1347, 'l3_device': 'wlan0',
                                   'ipv4-address': [{'address': '192.168.66.2'}]}).encode()
            if args[0] == 'iw':
                return b'\tSSID: phone\n'
            actions.append(args[1])
            return b''

        async def stop_waiting(delay):
            raise TimeoutError('no-new-association')

        for reply, target, expected in [(b'', 'phone', '--rollback'),
                                        (b'profile-unchanged\n', 'other', '--rollback'),
                                        (b'profile-unchanged\n', 'phone', '--commit')]:
            actions = []
            app = self.app()
            app.transaction = '44' * 16
            with self.subTest(reply=reply, target=target), patch.object(module, 'command', command), \
                    patch.object(module, 'network', network_status), patch.object(module.asyncio, 'sleep', stop_waiting):
                task = asyncio.create_task(app.provision(target, 'fixture-password'))
                if expected == '--commit':
                    await asyncio.wait({task}, timeout=0.05)
                    self.assertEqual(app.status['state'], 'VERIFYING')
                    self.assertFalse(actions)
                    app.confirmation.set()
                await asyncio.wait_for(task, 1)
                self.assertEqual(actions, [expected])

    async def test_network_matches_escaped_utf8_ssid_and_spaces(self):
        async def command(args, data=None):
            if args[0] == 'ubus':
                return json.dumps({'up': True, 'ipv4-address': [{'address': '192.168.66.2'}],
                                   'l3_device': 'wlan0'}).encode()
            return b'Connected to 00:11:22:33:44:55\n\tSSID: \\x20\\xe6\\x89\\x8b\\xe6\\x9c\\xba\\x20\n'
        with patch.object(module, 'command', command):
            self.assertEqual(await network_status(' 手机 '), '192.168.66.2')
            self.assertIsNone(await network_status('other'))

    def app(self):
        app = module.Application(None, '/org/bluez/hci0', {'deviceId': '11' * 16}, None)
        app.session = SimpleNamespace(authorized=lambda: None)
        return app

    async def test_confirmed_tls_commits_and_never_rolls_back(self):
        calls=[]
        async def command(args,data=None):calls.append(args);return b''
        async def network(target=None, since=None):return '192.168.66.2'
        module.command=command;module.network=network
        app=self.app()
        app.transaction='44'*16
        task=asyncio.create_task(app.provision('phone','fixture-password'))
        for _ in range(20):
            await asyncio.sleep(0)
            if app.status['state']=='VERIFYING':break
        self.assertEqual(app.status['state'],'VERIFYING')
        self.assertFalse(any('--commit' in c for c in calls))
        app.confirmation.set();await task
        self.assertEqual(app.status['state'],'CONNECTED')
        self.assertTrue(any('--commit' in c for c in calls))
        self.assertFalse(any('--rollback' in c for c in calls))

    async def test_failed_tls_confirmation_restores(self):
        calls=[]
        async def command(args,data=None):calls.append(args);return b''
        async def network(target=None, since=None):return '192.168.66.2'
        original=asyncio.wait_for
        async def wait_for(awaitable,timeout):
            if timeout==45:
                awaitable.close();raise TimeoutError()
            return await original(awaitable,timeout)
        module.command=command;module.network=network
        app=self.app()
        app.transaction='44'*16
        from unittest.mock import patch
        with patch.object(module.asyncio,'wait_for',wait_for):await app.provision('phone','fixture-password')
        self.assertEqual(app.status['state'],'FAILED');self.assertTrue(app.status['restored'])
        self.assertTrue(any('--rollback' in c for c in calls))
        self.assertFalse(any('--commit' in c for c in calls))

    async def test_apply_failure_runs_persistent_recovery(self):
        calls=[]
        async def command(args,data=None):
            calls.append(args)
            if '--begin' in args:raise RuntimeError('synthetic-failure')
            return b''
        module.command=command
        app=self.app();app.transaction='44'*16
        await app.provision('phone','fixture-password')
        self.assertEqual(app.status['state'],'FAILED');self.assertTrue(any('--recover' in c for c in calls))

    async def test_real_dbus_export_and_identity_read(self):
        from dbus_fast.aio import MessageBus
        from dbus_fast import Message, MessageType, Variant
        server=await MessageBus().connect();client=await MessageBus().connect()
        app=module.Application(server,'/org/bluez/hci0',{'v':1,'deviceId':'11'*16,'certificateSha256':'22'*32},'33'*16)
        try:
            for node in app.nodes:server.export(node.path,node)
            server.export(module.ROOT,module.Objects(app.nodes))
            response=await client.call(Message(destination=server.unique_name,path=module.ROOT,
                interface='org.freedesktop.DBus.ObjectManager',member='GetManagedObjects'))
            self.assertEqual(response.message_type,MessageType.METHOD_RETURN)
            self.assertEqual(len(response.body[0]),6)
            response=await client.call(Message(destination=server.unique_name,path=app.nodes[1].path,
                interface=module.GATT,member='ReadValue',signature='a{sv}',body=[{}]))
            self.assertEqual(json.loads(response.body[0])['deviceId'],'11'*16)
            response=await client.call(Message(destination=server.unique_name,path=app.nodes[3].path,
                interface=module.GATT,member='WriteValue',signature='aya{sv}',
                body=[b'not-authenticated',{'device':Variant('o','/org/bluez/hci0/dev_AA')}]))
            self.assertEqual(response.message_type,MessageType.ERROR)
        finally:client.disconnect();server.disconnect()

    async def test_revocation_before_commit_rolls_back(self):
        calls = []
        async def command(args, data=None):
            calls.append(args)
            return b''
        async def network(target=None, since=None):
            return '192.168.66.2'
        module.command = command
        module.network = network
        app = self.app()
        app.transaction = '44' * 16
        task = asyncio.create_task(app.provision('phone', 'fixture-password'))
        for _ in range(20):
            await asyncio.sleep(0)
            if app.status['state'] == 'VERIFYING':
                break
        def revoked():
            raise ValueError('phone-revoked')
        app.session.authorized = revoked
        app.confirmation.set()
        await task
        self.assertEqual(app.status['state'], 'FAILED')
        self.assertTrue(any('--rollback' in c for c in calls))
        self.assertFalse(any('--commit' in c for c in calls))

unittest.main(argv=[sys.argv[0]]+remaining)
