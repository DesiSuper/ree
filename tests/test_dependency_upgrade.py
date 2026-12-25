import importlib.util
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)

from mockupdb import MockupDB
from pymongo import AsyncMongoClient
from database import ia_filterdb as db

HAS_CHECK_DB_TEMP = importlib.util.find_spec('plugins.temp.check_db_TEMP') is not None
if HAS_CHECK_DB_TEMP:
    from plugins.temp import check_db_TEMP


class DriverUpgradeTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_async_driver_find_update_and_aggregate(self):
        server = MockupDB(auto_ismaster=True, max_wire_version=25)
        server.run()
        commands = []
        updates = []
        processed = False
        def respond(request):
            nonlocal processed
            commands.append(request.command_name)
            name = request.command_name
            if name.lower() in ('hello', 'ismaster'):
                request.ok(ismaster=True, isWritablePrimary=True, minWireVersion=0, maxWireVersion=25)
            elif name == 'aggregate':
                collection = request.doc['aggregate']
                batch = ([{'_id': 'series', 'count': 2}, {'_id': 'quality', 'count': 3}]
                         if collection == 'QualityGroups' else [{'_id': 'Movies', 'count': 4}])
                request.ok(cursor={'id': 0, 'ns': 'test.' + collection, 'firstBatch': batch})
            elif name == 'listIndexes':
                request.ok(cursor={'id': 0, 'ns': 'test.Files', 'firstBatch': [{
                    'name': '_id_', 'key': {'_id': 1}, 'v': 2
                }, {'name': 'title_1', 'key': {'title': 1}, 'v': 2}]})
            elif name == 'find':
                request.ok(cursor={'id': 0, 'ns': 'test.Files', 'firstBatch': [{'_id': 'a'}]})
            elif name == 'update':
                updates.append(request.doc)
                query = request.doc['updates'][0]['q']
                if 'payment_decisions.-1005_100' in query:
                    request.ok(n=0 if processed else 1, nModified=0 if processed else 1)
                    processed = True
                else:
                    request.ok(n=1, nModified=1)
            else:
                request.ok()
            return True
        server.autoresponds(respond)
        client = AsyncMongoClient(server.uri, serverSelectionTimeoutMS=5000)
        try:
            with patch.object(db, 'groups', client.test.QualityGroups), patch.object(db, 'posts', client.test.Posts):
                self.assertEqual(await db.get_saved_group_counts(), {'total': 5, 'quality': 3, 'series': 2})
                self.assertEqual(await db.get_post_category_counts(), (4, 4, 0, 0, 0))
            rows = await client.test.Files.find({}).to_list(length=10)
            self.assertEqual(rows, [{'_id': 'a'}])
            self.assertEqual((await client.test.Files.update_one({'_id': 'a'}, {'$set': {'group_id': '1'}})).modified_count, 1)
            indexes = [index async for index in await client.test.Files.list_indexes()]
            self.assertEqual([index['name'] for index in indexes], ['_id_', 'title_1'])
            self.assertIn('listIndexes', commands)
            self.assertIn('aggregate', commands)
            self.assertIn('find', commands)
            self.assertIn('update', commands)
        finally:
            await client.close()
            server.stop()

    async def test_restore_compare_and_replace_uses_real_driver_wire_query(self):
        server = MockupDB(auto_ismaster=True, max_wire_version=25)
        server.run()
        updates = []
        def respond(request):
            if request.command_name.lower() in ('hello', 'ismaster'):
                request.ok(ismaster=True, isWritablePrimary=True, minWireVersion=0, maxWireVersion=25)
            elif request.command_name == 'update':
                updates.append(request.doc['updates'][0])
                request.ok(n=1, nModified=1)
            else:
                request.ok()
            return True
        server.autoresponds(respond)
        client = AsyncMongoClient(server.uri, serverSelectionTimeoutMS=5000)
        try:
            current = {'_id': 'a', 'file_name': 'Current', 'meta': {'w': 1280}}
            replacement = {'_id': 'a', 'file_name': 'Saved'}
            self.assertTrue(await db._replace_if_unchanged(client.test.Files, current, replacement))
            self.assertEqual(updates[0]['q']['_id'], 'a')
            self.assertEqual(updates[0]['q']['$expr']['$eq'], ['$$ROOT', {'$literal': current}])
            self.assertEqual(updates[0]['u'], replacement)
        finally:
            await client.close()
            server.stop()

    async def test_temporary_migration_closes_clients_on_early_return(self):
        status = SimpleNamespace(edit=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=56), text='mongodb://new test',
                                  reply=AsyncMock(return_value=status))
        old_db = SimpleNamespace(list_collection_names=AsyncMock(return_value=[]))
        new_db = SimpleNamespace()
        class FakeClient:
            def __init__(self, database):
                self.database = database
                self.close = AsyncMock()
                self.admin = SimpleNamespace(command=AsyncMock())
            def __getitem__(self, name):
                return self.database
        old, new = FakeClient(old_db), FakeClient(new_db)
        check_db_TEMP.PENDING[56] = {'action': 'copy_db'}
        with patch.object(check_db_TEMP, 'AsyncMongoClient', side_effect=[old, new]):
            await check_db_TEMP.receive_new_url(None, message)
        old.close.assert_awaited_once()
        new.close.assert_awaited_once()
        self.assertIn('No collections', status.edit.await_args.args[0])
