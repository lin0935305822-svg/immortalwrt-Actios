import asyncio, argparse, hashlib, importlib.machinery, importlib.util, json, sys, tempfile, unittest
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

class StateTests(unittest.IsolatedAsyncioTestCase):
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
