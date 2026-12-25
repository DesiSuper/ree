import asyncio
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from mongomock_motor import AsyncMongoMockClient
from database.users_chats_db import OTP_MAX_TRIES, WebAuthDB, hash_password, verify_password
from plugins import index
from utils import temp
from web import login_routes, post_routes, profile_routes


class WebEscapingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.add_routes(login_routes.login_routes)
        app.add_routes(profile_routes.profile_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_login_messages_escape_html(self):
        payload = '<svg/onload=alert(42)>'
        for path, key in (('/login', 'err'), ('/register', 'err'), ('/forgot_password', 'msg')):
            response = await self.client.get(path, params={key: payload})
            body = await response.text()
            self.assertEqual(response.status, 200)
            self.assertNotIn(payload, body)
            self.assertIn('&lt;svg/onload=alert(42)&gt;', body)

    async def test_verify_registration_rejects_html_id_and_renders_numeric_id(self):
        response = await self.client.get('/verify_registration', params={'tg_id': '\" onfocus=alert(1) x=\"'}, allow_redirects=False)
        self.assertEqual(response.status, 302)
        self.assertEqual(response.headers['Location'], '/register')
        response = await self.client.get('/verify_registration', params={'tg_id': '123'})
        self.assertIn('name="tg_id" value="123"', await response.text())

    async def test_profile_escapes_messages_and_database_values(self):
        email = 'user\" onfocus=alert(12) x=\"@example.com'
        fake_web_db = SimpleNamespace(col=SimpleNamespace(find_one=AsyncMock(return_value={'email': email})))
        with patch.object(profile_routes, 'get_auth', AsyncMock(return_value=('user', 2))), \
                patch.object(profile_routes, 'web_db', fake_web_db):
            response = await self.client.get('/profile', params={'err': '<svg/onload=alert(14)>'})
            body = await response.text()
        self.assertEqual(response.status, 200)
        self.assertNotIn(email, body)
        self.assertNotIn('<svg/onload=alert(14)>', body)
        self.assertIn('user&quot; onfocus=alert(12) x=&quot;@example.com', body)


class OTPConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        self.db = WebAuthDB(self.mongo.test)
        await self.db.col.insert_one({'tg_id': 55, 'password': hash_password('old'), 'otp': '123456',
                                      'otp_exp': time.time() + 600, 'otp_tries': 0})

    async def asyncTearDown(self):
        self.mongo.close()

    async def test_correct_otp_can_only_change_password_once(self):
        original = self.db.col.find_one_and_update
        both, ready = 0, asyncio.Event()
        async def read_then_wait(*args, **kwargs):
            nonlocal both
            item = await original(*args, **kwargs)
            both += 1
            if both == 2: ready.set()
            await ready.wait()
            return item
        with patch.object(self.db.col, 'find_one_and_update', AsyncMock(side_effect=read_then_wait)):
            results = await asyncio.gather(self.db.verify_otp_and_reset(55, '123456', 'password1'),
                                           self.db.verify_otp_and_reset(55, '123456', 'password2'))
        self.assertEqual(sorted(results), [False, True])
        user = await self.db.col.find_one({'tg_id': 55})
        self.assertTrue(any(verify_password(password, user['password']) for password in ('password1', 'password2')))
        self.assertNotIn('otp', user)

    async def test_stale_bad_attempt_does_not_erase_new_otp(self):
        await self.db.col.update_one({'tg_id': 55}, {'$set': {'otp_tries': OTP_MAX_TRIES - 1}})
        original = self.db.col.find_one_and_update
        async def issue_new_otp(*args, **kwargs):
            old = await original(*args, **kwargs)
            await self.db.col.update_one({'tg_id': 55}, {'$set': {'otp': '654321', 'otp_exp': time.time() + 900, 'otp_tries': 0}})
            return old
        with patch.object(self.db.col, 'find_one_and_update', AsyncMock(side_effect=issue_new_otp)):
            self.assertFalse(await self.db.verify_otp_and_reset(55, '000000', 'newpass'))
        self.assertEqual((await self.db.col.find_one({'tg_id': 55}))['otp'], '654321')

    async def test_expired_and_wrong_otp_do_not_change_password(self):
        for _ in range(OTP_MAX_TRIES):
            self.assertFalse(await self.db.verify_otp_and_reset(55, '000000', 'newpass'))
        self.assertFalse(await self.db.verify_otp_and_reset(55, '123456', 'newpass'))
        self.assertTrue(verify_password('old', (await self.db.col.find_one({'tg_id': 55}))['password']))
        await self.db.col.update_one({'tg_id': 55}, {'$set': {'otp': '123456', 'otp_exp': time.time() - 1, 'otp_tries': 0}})
        self.assertFalse(await self.db.verify_otp_and_reset(55, '123456', 'newpass'))


class IndexCallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_admin_can_index_or_cancel_and_invalid_data_is_rejected(self):
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'index_files_to_db', AsyncMock()) as run:
            for data, user in [('index#cancel#channel#100#0', 2), ('index#start#channel#100#0#primary', 2),
                               ('index#start#channel#100#-1#primary', 1), ('index#start#channel#100#0#other', 1),
                               ('index#yes#broken', 1)]:
                q = SimpleNamespace(data=data, from_user=SimpleNamespace(id=user), answer=AsyncMock(),
                                    message=SimpleNamespace(edit=AsyncMock()))
                temp.CANCEL = False
                await index.index_files(None, q)
                self.assertTrue(q.answer.await_args.kwargs['show_alert'])
                self.assertFalse(temp.CANCEL)
                q.message.edit.assert_not_awaited()
            run.assert_not_awaited()
            q = SimpleNamespace(data='index#start#channel#100#10#primary', from_user=SimpleNamespace(id=1),
                                answer=AsyncMock(), message=SimpleNamespace(edit=AsyncMock()))
            await index.index_files('bot', q)
            run.assert_awaited_once_with(100, 'channel', q.message, 'bot', 10, 'primary')

    def test_index_stats_do_not_double_count_unsupported(self):
        text = index.index_status_text('primary', '1s', 10, 2, 1, 1, 3, 2, 1, 0)
        self.assertIn('No Media: <code>3</code>', text)
        self.assertIn('Unsupported: <code>2</code>', text)


class IbbUrlTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_exact_https_ibb_hosts_are_fetched_and_redirects_disabled(self):
        class Response:
            status = 200
            async def text(self): return '<meta property="og:image" content="https://i.ibb.co/x.jpg">'
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        session = SimpleNamespace(get=Mock(return_value=Response()))
        for url in ('http://127.0.0.1/?ibb.co', 'https://ibb.co@localhost/private',
                    'https://ibb.co.attacker.example/', 'https://i.ibb.co/x.jpg',
                    'https://ibb.co:8080/image', 'http://ibb.co/image'):
            self.assertEqual(await post_routes.fetch_direct_ibb_url(session, url), url)
        session.get.assert_not_called()
        self.assertEqual(await post_routes.fetch_direct_ibb_url(session, 'https://ibb.co/abc'), 'https://i.ibb.co/x.jpg')
        session.get.assert_called_once_with('https://ibb.co/abc', timeout=10, allow_redirects=False)


class IndexIteratorTests(unittest.IsolatedAsyncioTestCase):
    async def test_includes_last_message_and_deleted_placeholders(self):
        from bot import Bot
        async def get_messages(_chat, ids, *, replies):
            self.assertEqual(replies, 0)
            return [SimpleNamespace(id=i, empty=(i == 50)) for i in ids]
        fake = SimpleNamespace(get_messages=AsyncMock(side_effect=get_messages))
        with patch('bot.INDEX_REQUEST_INTERVAL', 0), patch.object(temp, 'CANCEL', False):
            messages = [m async for m in Bot.iter_messages(fake, 'channel', 201, 0)]
            self.assertEqual([m.id for m in messages], list(range(1, 202)))
            self.assertTrue(messages[49].empty)
            self.assertEqual([call.args[1] for call in fake.get_messages.await_args_list],
                             [list(range(1, 101)), list(range(101, 201)), [201]])
            fake.get_messages.reset_mock()
            messages = [m async for m in Bot.iter_messages(fake, 'channel', 10, 8)]
            self.assertEqual([m.id for m in messages], [9, 10])

    async def test_paces_batches_and_consecutive_jobs_without_fetching_replies(self):
        import bot as bot_module
        times = []
        async def get_messages(_chat, ids, *, replies):
            self.assertEqual(replies, 0)
            times.append(asyncio.get_running_loop().time())
            return [SimpleNamespace(id=i) for i in ids]
        fake = SimpleNamespace(get_messages=AsyncMock(side_effect=get_messages))
        with patch.object(bot_module, 'INDEX_REQUEST_INTERVAL', 0.03), patch.object(temp, 'CANCEL', False):
            self.assertEqual(len([m async for m in bot_module.Bot.iter_messages(fake, 'a', 201)]), 201)
            self.assertEqual(len([m async for m in bot_module.Bot.iter_messages(fake, 'b', 1)]), 1)
        self.assertEqual(len(times), 4)
        for i in range(1, len(times)):
            self.assertGreaterEqual(times[i] - times[i - 1], 0.025)

    async def test_interval_configuration_and_invalid_values(self):
        import bot as bot_module
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bot_module._index_request_interval(), 4.0)
        with patch.dict(os.environ, {'INDEX_REQUEST_INTERVAL': '3.5'}):
            self.assertEqual(bot_module._index_request_interval(), 3.5)
        for value in ('nan', 'inf', '-1', '0', '61', 'invalid'):
            with self.subTest(value=value), patch.dict(os.environ, {'INDEX_REQUEST_INTERVAL': value}), \
                 self.assertLogs('bot', level='WARNING'):
                self.assertEqual(bot_module._index_request_interval(), 4.0)

    async def test_cancel_during_actual_pacing_stops_before_fetch(self):
        import bot as bot_module
        client = SimpleNamespace(get_messages=AsyncMock(), _index_last_request_at=asyncio.get_running_loop().time())
        async def sleep(_delay):
            temp.CANCEL = True
        with patch.object(temp, 'CANCEL', False), patch.object(bot_module, 'INDEX_REQUEST_INTERVAL', 4), \
             patch.object(bot_module.asyncio, 'sleep', side_effect=sleep):
            self.assertEqual([m async for m in bot_module.Bot.iter_messages(client, 'channel', 100)], [])
        client.get_messages.assert_not_awaited()

    async def test_cancel_during_pacing_does_not_fetch_another_batch(self):
        import bot as bot_module
        fake = SimpleNamespace(get_messages=AsyncMock())
        async def cancel(_client):
            temp.CANCEL = True
        with patch.object(temp, 'CANCEL', False), patch.object(bot_module, '_pace_index_requests', side_effect=cancel):
            self.assertEqual([m async for m in bot_module.Bot.iter_messages(fake, 'a', 200)], [])
        fake.get_messages.assert_not_awaited()

    async def test_fetch_error_propagates_instead_of_reporting_success(self):
        from bot import Bot
        fake = SimpleNamespace(get_messages=AsyncMock(side_effect=RuntimeError('offline')))
        with self.assertLogs('bot', level='ERROR'), self.assertRaisesRegex(RuntimeError, 'offline'):
            _ = [m async for m in Bot.iter_messages(fake, 'channel', 5)]


class BatchIndexingTests(unittest.IsolatedAsyncioTestCase):
    async def test_save_files_batch_handles_new_inbatch_dup_existing_dup_and_bad_id(self):
        from database import ia_filterdb
        client = AsyncMongoMockClient()
        col = client.test.Primary
        master = client.test.Master
        cloud = client.test.Cloud

        def _fake_unpack(fid):
            return None if fid == 'bad' else f'u_{fid}'

        m_existing = SimpleNamespace(file_id='f1', file_name='Movie.One.mp4', file_size=5000000, mime_type='video/mp4', width=1280, height=720, duration=60, caption='')
        m_new1 = SimpleNamespace(file_id='f2', file_name='Movie.Two.mkv', file_size=6000000, mime_type='video/x-matroska', width=1920, height=1080, duration=90, caption='')
        m_inbatch_dup = SimpleNamespace(file_id='f2', file_name='Movie.Two.mkv', file_size=6000000, mime_type='video/x-matroska', width=1920, height=1080, duration=90, caption='')
        m_bad = SimpleNamespace(file_id='bad', file_name='Broken.mp4', file_size=6000000, mime_type='video/mp4', caption='')

        await col.insert_one({'_id': 'u_f1', 'file_name': 'Movie One mp4'})

        with patch.dict(ia_filterdb.COLLECTIONS, {'primary': col, 'master': master}, clear=False), \
             patch.object(ia_filterdb, 'FILE_COLLECTIONS', {'primary': col, 'master': master}), \
             patch.object(ia_filterdb, 'unpack_new_file_id', side_effect=_fake_unpack), \
             patch.object(ia_filterdb, 'media_true_type', return_value='video'), \
             patch.object(ia_filterdb, 'should_probe_media', return_value=True):
            saved, dup, errs = await ia_filterdb.save_files_batch(
                [m_existing, m_new1, m_inbatch_dup, m_bad], collection_type='primary'
            )

        self.assertEqual((saved, dup, errs), (1, 2, 1))
        doc = await col.find_one({'_id': 'u_f2'})
        self.assertIsNotNone(doc)
        self.assertEqual(doc['file_name'], 'Movie Two mkv')
        self.assertEqual(doc['meta']['v'], 1)
        self.assertEqual(doc['meta']['w'], 1920)
        self.assertEqual(doc['meta']['h'], 1080)
        self.assertEqual(await master.count_documents({}), 2)
        self.assertIsNotNone(await master.find_one({'_id': 'u_f1'}))
        self.assertEqual((await master.find_one({'_id': 'u_f2'}))['file_name'], 'Movie Two mkv')
        with patch.dict(ia_filterdb.COLLECTIONS, {'primary': col, 'cloud': cloud, 'master': master}, clear=False), \
             patch.object(ia_filterdb, 'FILE_COLLECTIONS', {'primary': col, 'cloud': cloud, 'master': master}), \
             patch.object(ia_filterdb, 'unpack_new_file_id', side_effect=_fake_unpack), \
             patch.object(ia_filterdb, 'media_true_type', return_value='video'), \
             patch.object(ia_filterdb, 'should_probe_media', return_value=True):
            await ia_filterdb.save_files_batch([m_new1], collection_type='cloud')
        self.assertEqual(await cloud.count_documents({}), 1)
        self.assertEqual(await master.count_documents({}), 2)

    async def test_index_media_writes_batches_of_100_without_losing_tail(self):
        from pyrogram import enums
        async def iterate(_chat, _limit, _skip):
            for i in range(205):
                media = SimpleNamespace(file_id=str(i), file_name=f'Clip.{i}.mp4', file_size=5000000)
                yield SimpleNamespace(empty=False, media=enums.MessageMediaType.VIDEO,
                                      video=media, caption=None)
        async def save(batch, collection_type):
            self.assertEqual(collection_type, 'primary')
            return len(batch), 0, 0
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1001)),
                              iter_messages=iterate, send_message=AsyncMock())
        msg = SimpleNamespace(edit=AsyncMock(), edit_text=AsyncMock())
        with patch.object(index, 'save_files_batch', AsyncMock(side_effect=save)) as batch_save, \
             patch.object(index, 'LOG_CHANNEL', 0), patch.object(temp, 'CANCEL', False):
            await index.index_files_to_db(205, -1001, msg, bot, 0, 'primary')
        batches = [call.args[0] for call in batch_save.await_args_list]
        self.assertEqual([len(batch) for batch in batches], [100, 100, 5])
        self.assertEqual([media.file_id for batch in batches for media in batch],
                         [str(i) for i in range(205)])
        self.assertIn('Saved Files: <code>205</code>', msg.edit.await_args.args[0])

    async def test_index_files_to_db_batches_and_counts_accurately(self):
        from pyrogram import enums

        class VideoMsg:
            def __init__(self, idx, fid, size=5000000):
                self.empty = False
                self.media = enums.MessageMediaType.VIDEO
                self.caption = None
                self.video = SimpleNamespace(file_id=fid, file_name=f'Clip.{idx}.mp4', file_size=size)

        msgs = [
            SimpleNamespace(empty=True, media=None),
            SimpleNamespace(empty=False, media=None),
            VideoMsg(1, 'small', size=1000),
            VideoMsg(2, 'ok1'),
            VideoMsg(3, 'ok2'),
        ]

        async def _iter(_chat, _limit, _skip):
            for m in msgs:
                yield m

        bot = SimpleNamespace(
            get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1001)),
            iter_messages=_iter,
            send_message=AsyncMock(),
        )
        msg = SimpleNamespace(edit=AsyncMock(), edit_text=AsyncMock(), reply=AsyncMock())

        with patch.object(index, 'save_files_batch', AsyncMock(return_value=(1, 1, 0))) as batch_save, \
             patch.object(index, 'LOG_CHANNEL', 0):
            temp.CANCEL = False
            await index.index_files_to_db(5, -1001, msg, bot, 0, 'primary')

        batch_save.assert_awaited_once()
        sent_media = batch_save.await_args.args[0]
        self.assertEqual([m.file_id for m in sent_media], ['ok1', 'ok2'])
        final_text = msg.edit.await_args.args[0]
        self.assertIn('Saved Files: <code>1</code>', final_text)
        self.assertIn('Duplicates: <code>1</code>', final_text)
        self.assertIn('Deleted: <code>1</code>', final_text)
        self.assertIn('No Media: <code>1</code>', final_text)
        self.assertIn('Bad Files: <code>1</code>', final_text)


class IndexQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        index.INDEX_QUEUE.clear()
        index._QUEUE_ACTIVE = False
        index._ACTIVE_MSG_KEY = None
        index._ACTIVE_JOB_KEY = None
        temp.CANCEL = False

    async def asyncTearDown(self):
        index.INDEX_QUEUE.clear()
        index._QUEUE_ACTIVE = False
        index._ACTIVE_MSG_KEY = None
        index._ACTIVE_JOB_KEY = None
        temp.CANCEL = False

    async def test_queued_jobs_auto_start_in_fifo_order_and_support_removal(self):
        from pyrogram import enums

        started = asyncio.Event()
        release_first = asyncio.Event()
        order = []

        async def _fake_run(lst_msg_id, chat, msg, bot, skip, collection):
            order.append((chat, lst_msg_id, skip, collection))
            if chat == 'chan1':
                started.set()
                await release_first.wait()

        msg1 = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock())
        msg2 = SimpleNamespace(id=2, chat=SimpleNamespace(id=99), edit=AsyncMock())
        msg3 = SimpleNamespace(id=3, chat=SimpleNamespace(id=99), edit=AsyncMock())
        q1 = SimpleNamespace(data='index#start#chan1#100#0#primary', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=msg1)
        q2 = SimpleNamespace(data='index#start#chan2#200#5#cloud', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=msg2)
        q3 = SimpleNamespace(data='index#start#chan3#300#0#archive', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=msg3)

        bot = SimpleNamespace(
            get_chat=AsyncMock(return_value=SimpleNamespace(type=enums.ChatType.CHANNEL, title='Next Chan')),
            send_message=AsyncMock(),
        )

        with patch.object(index, 'ADMINS', [1]), \
             patch.object(index, 'index_files_to_db', side_effect=_fake_run):
            t1 = asyncio.create_task(index.index_files(bot, q1))
            await started.wait()

            pm = SimpleNamespace(
                text='https://t.me/chan2/200',
                forward_from_chat=None,
                chat=SimpleNamespace(id=99),
                reply=AsyncMock(),
            )
            await index.auto_index(bot, pm)
            self.assertIn('Queue (#1)', bot.send_message.await_args.args[1])

            await index.index_files(bot, q2)
            await index.index_files(bot, q3)
            self.assertIn('Added to Indexing Queue (#1)', msg2.edit.await_args.args[0])
            self.assertIn('Added to Indexing Queue (#2)', msg3.edit.await_args.args[0])
            self.assertEqual(len(index.INDEX_QUEUE), 2)

            job2_id = index.INDEX_QUEUE[0]['id']
            bad_qdel = SimpleNamespace(data=f'index#qdel#{job2_id}', from_user=SimpleNamespace(id=2), answer=AsyncMock(), message=msg2)
            await index.index_files(bot, bad_qdel)
            self.assertTrue(bad_qdel.answer.await_args.kwargs['show_alert'])
            self.assertEqual(len(index.INDEX_QUEUE), 2)

            ok_qdel = SimpleNamespace(data=f'index#qdel#{job2_id}', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=msg2)
            await index.index_files(bot, ok_qdel)
            self.assertIn('Removed from Indexing Queue', msg2.edit.await_args.args[0])
            self.assertEqual(len(index.INDEX_QUEUE), 1)

            release_first.set()
            await t1

        self.assertEqual(order, [('chan1', 100, 0, 'primary'), ('chan3', 300, 0, 'archive')])
        self.assertFalse(index.is_indexing_active())
        self.assertEqual(len(index.INDEX_QUEUE), 0)

    async def test_start_order_is_reserved_before_telegram_acknowledgement(self):
        ack_started, release_ack = asyncio.Event(), asyncio.Event()
        started = []
        async def delayed_answer(*_args, **_kwargs):
            ack_started.set()
            await release_ack.wait()
        async def run(_last, chat, *_args):
            started.append(chat)
        m1 = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock())
        m2 = SimpleNamespace(id=2, chat=SimpleNamespace(id=99), edit=AsyncMock())
        user = SimpleNamespace(id=1)
        q1 = SimpleNamespace(data='index#start#one#1#0#primary', from_user=user, answer=AsyncMock(side_effect=delayed_answer), message=m1)
        q2 = SimpleNamespace(data='index#start#two#1#0#cloud', from_user=user, answer=AsyncMock(), message=m2)
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'index_files_to_db', side_effect=run):
            first = asyncio.create_task(index.index_files(None, q1))
            await asyncio.wait_for(ack_started.wait(), 2)
            await index.index_files(None, q2)
            self.assertEqual(started, [])
            self.assertEqual(len(index.INDEX_QUEUE), 1)
            self.assertIn('Added to Indexing Queue (#1)', m2.edit.await_args.args[0])
            release_ack.set()
            await asyncio.wait_for(first, 2)
        self.assertEqual(started, ['one', 'two'])

    async def test_collection_buttons_ack_and_show_cancel_before_telegram_wait(self):
        for collection in ('primary', 'cloud', 'archive'):
            entered, release = asyncio.Event(), asyncio.Event()
            async def iterate(*_args):
                entered.set()
                await release.wait()  # Simulate a Telegram GetMessages FloodWait.
                yield SimpleNamespace(empty=True, media=None)
            bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Channel', id=-1001)),
                                  iter_messages=iterate, send_message=AsyncMock())
            msg = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock(), edit_text=AsyncMock())
            query = SimpleNamespace(data=f'index#start#chan#1#0#{collection}',
                                    from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=msg)
            with patch.object(index, 'ADMINS', [1]), patch.object(index, 'LOG_CHANNEL', 0):
                task = asyncio.create_task(index.index_files(bot, query))
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    query.answer.assert_awaited_once()
                    self.assertIn(collection.upper(), msg.edit.await_args.args[0])
                    self.assertIn('Telegram may temporarily pause', msg.edit.await_args.args[0])
                    cancel = msg.edit.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
                    self.assertEqual(cancel.callback_data, 'index#cancel#chan#1#0')
                finally:
                    release.set()
                    await asyncio.wait_for(task, 2)
            self.assertFalse(index.is_indexing_active())

    async def test_real_indexing_runs_only_one_channel_at_a_time(self):
        started, release = asyncio.Event(), asyncio.Event()
        active, max_active, order = 0, 0, []

        async def iterate(chat, _limit, _skip):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            order.append(('start', chat))
            try:
                if chat == 'one':
                    started.set()
                    await release.wait()
                yield SimpleNamespace(empty=True, media=None)
            finally:
                order.append(('end', chat))
                active -= 1

        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Channel', id=-1001)),
                              iter_messages=iterate, send_message=AsyncMock())
        m1 = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock(), edit_text=AsyncMock())
        m2 = SimpleNamespace(id=2, chat=SimpleNamespace(id=99), edit=AsyncMock(), edit_text=AsyncMock())
        q1 = SimpleNamespace(data='index#start#one#1#0#primary', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=m1)
        q2 = SimpleNamespace(data='index#start#two#1#0#archive', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=m2)
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'LOG_CHANNEL', 0):
            first = asyncio.create_task(index.index_files(bot, q1))
            await asyncio.wait_for(started.wait(), 2)
            await index.index_files(bot, q2)
            self.assertEqual(order, [('start', 'one')])
            self.assertIn('Added to Indexing Queue (#1)', m2.edit.await_args.args[0])
            release.set()
            await asyncio.wait_for(first, 2)
        self.assertEqual(max_active, 1)
        self.assertEqual(order, [('start', 'one'), ('end', 'one'), ('start', 'two'), ('end', 'two')])
        self.assertIn('Successfully Indexed', m1.edit.await_args.args[0])
        self.assertIn('Successfully Indexed', m2.edit.await_args.args[0])
        self.assertFalse(index.is_indexing_active())

    async def test_cancel_before_indexer_starts_is_not_lost(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def edit(text, **_kwargs):
            if text.startswith('Starting Indexing'):
                entered.set()
                await release.wait()
        async def iterate(*_args):
            raise AssertionError('cancelled before start: should not fetch channel messages')
            yield
        msg = SimpleNamespace(id=11, chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=edit))
        user = SimpleNamespace(id=1)
        start = SimpleNamespace(data='index#start#chan#5#0#primary', from_user=user, answer=AsyncMock(), message=msg)
        cancel = SimpleNamespace(data='index#cancel#chan#5#0', from_user=user, answer=AsyncMock(), message=msg)
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1)),
                              iter_messages=iterate, send_message=AsyncMock())
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'LOG_CHANNEL', 0):
            task = asyncio.create_task(index.index_files(bot, start))
            await asyncio.wait_for(entered.wait(), 2)
            await index.index_files(bot, cancel)
            self.assertTrue(temp.CANCEL)
            release.set()
            await asyncio.wait_for(task, 2)
        self.assertIn('Successfully Cancelled', msg.edit.await_args.args[0])
        self.assertFalse(index.is_indexing_active())

    async def test_cancel_during_final_batch_flush_is_not_reported_as_success(self):
        from pyrogram import enums
        flushing, release = asyncio.Event(), asyncio.Event()
        async def save(batch, collection_type):
            flushing.set()
            await release.wait()
            return (len(batch), 0, 0)
        async def iterate(*_args):
            media = SimpleNamespace(file_name='Clip.mp4', file_size=5000000)
            yield SimpleNamespace(empty=False, media=enums.MessageMediaType.VIDEO, video=media, caption=None)
        msg = SimpleNamespace(id=30, chat=SimpleNamespace(id=99), edit=AsyncMock(), edit_text=AsyncMock())
        user = SimpleNamespace(id=1)
        start = SimpleNamespace(data='index#start#chan#1#0#primary', from_user=user, answer=AsyncMock(), message=msg)
        cancel = SimpleNamespace(data='index#cancel#chan#1#0', from_user=user, answer=AsyncMock(), message=msg)
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1)),
                              iter_messages=iterate, send_message=AsyncMock())
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'LOG_CHANNEL', 0), \
             patch.object(index, 'save_files_batch', AsyncMock(side_effect=save)) as batch:
            task = asyncio.create_task(index.index_files(bot, start))
            await asyncio.wait_for(flushing.wait(), 2)
            await index.index_files(bot, cancel)
            release.set()
            await asyncio.wait_for(task, 2)
        batch.assert_awaited_once()
        self.assertIn('Successfully Cancelled', msg.edit.await_args.args[0])
        self.assertIn('Saved Files: <code>1</code>', msg.edit.await_args.args[0])
        self.assertFalse(index.is_indexing_active())

    async def test_failure_replaces_old_progress_and_next_queued_job_runs(self):
        from pyrogram import enums
        started, release = asyncio.Event(), asyncio.Event()
        async def iterate(chat, *_args):
            if chat == 'one':
                started.set()
                await release.wait()
                media = SimpleNamespace(file_name='Clip.mp4', file_size=5000000)
                yield SimpleNamespace(empty=False, media=enums.MessageMediaType.VIDEO, video=media, caption=None)
                raise RuntimeError('channel <unavailable>')
            yield SimpleNamespace(empty=True, media=None)
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1)),
                              iter_messages=iterate, send_message=AsyncMock())
        m1 = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock(), edit_text=AsyncMock(), reply=AsyncMock())
        m2 = SimpleNamespace(id=2, chat=SimpleNamespace(id=99), edit=AsyncMock(), edit_text=AsyncMock(), reply=AsyncMock())
        user = SimpleNamespace(id=1)
        q1 = SimpleNamespace(data='index#start#one#1#0#primary', from_user=user, answer=AsyncMock(), message=m1)
        q2 = SimpleNamespace(data='index#start#two#1#0#archive', from_user=user, answer=AsyncMock(), message=m2)
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'LOG_CHANNEL', 0), \
             patch.object(index, 'save_files_batch', AsyncMock(return_value=(1, 0, 0))) as save, \
             self.assertLogs('plugins.index', level='ERROR'):
            first = asyncio.create_task(index.index_files(bot, q1))
            await asyncio.wait_for(started.wait(), 2)
            await index.index_files(bot, q2)
            release.set()
            await asyncio.wait_for(first, 2)
        save.assert_awaited_once()
        self.assertIn('Index stopped due to an error', m1.edit.await_args.args[0])
        self.assertIn('&lt;unavailable&gt;', m1.edit.await_args.args[0])
        self.assertIsNone(m1.edit.await_args.kwargs['reply_markup'])
        m1.reply.assert_not_awaited()
        self.assertIn('Successfully Indexed', m2.edit.await_args.args[0])
        self.assertFalse(index.is_indexing_active())

    async def test_failed_final_batch_is_retried_and_error_is_visible(self):
        from pyrogram import enums
        async def iterate(*_args):
            media = SimpleNamespace(file_name='Clip.mp4', file_size=5000000)
            yield SimpleNamespace(empty=False, media=enums.MessageMediaType.VIDEO, video=media, caption=None)
        msg = SimpleNamespace(id=30, chat=SimpleNamespace(id=99), edit=AsyncMock(), edit_text=AsyncMock())
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1)),
                              iter_messages=iterate, send_message=AsyncMock())
        temp.CANCEL = False
        with patch.object(index, 'LOG_CHANNEL', 0), \
             patch.object(index, 'save_files_batch', AsyncMock(side_effect=[RuntimeError('DB down'), (1, 0, 0)])) as save, \
             self.assertLogs('plugins.index', level='ERROR'):
            await index.index_files_to_db(1, 'chan', msg, bot, 0, 'primary')
        self.assertEqual(save.await_count, 2)
        self.assertEqual(len(save.await_args_list[0].args[0]), 1)
        self.assertEqual(len(save.await_args_list[1].args[0]), 1)
        self.assertIn('Index stopped due to an error', msg.edit.await_args.args[0])
        self.assertIsNone(msg.edit.await_args.kwargs['reply_markup'])

    async def test_finished_status_does_not_send_empty_inline_keyboard(self):
        # Some Telegram clients reject empty inline markups. A completed status
        # must not depend on sending one, either for edit or fallback.
        async def edit(text, *, reply_markup):
            self.assertIsNone(reply_markup)
            self.assertIn('Successfully Indexed', text)
        async def iterate(*_args):
            yield SimpleNamespace(empty=True, media=None)
        msg = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=edit),
                              edit_text=AsyncMock(), edit_reply_markup=AsyncMock())
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1)),
                              iter_messages=iterate, send_message=AsyncMock())
        with patch.object(index, 'LOG_CHANNEL', 0), patch.object(temp, 'CANCEL', False):
            await index.index_files_to_db(1, 'chan', msg, bot, 0, 'cloud')
        msg.edit.assert_awaited_once()
        bot.send_message.assert_not_awaited()

    async def test_failed_terminal_edit_sends_admin_fallback_before_channel_report(self):
        async def iterate(*_args):
            yield SimpleNamespace(empty=True, media=None)
        msg = SimpleNamespace(id=1, chat=SimpleNamespace(id=99),
                              edit=AsyncMock(side_effect=RuntimeError('edit rejected')),
                              edit_text=AsyncMock(), edit_reply_markup=AsyncMock())
        replacement = SimpleNamespace(id=2, chat=SimpleNamespace(id=99))
        async def send(chat_id, _text, **kwargs):
            if chat_id == 99:
                self.assertIsNone(kwargs['reply_markup'])
            return replacement
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(title='Chan', id=-1)),
                              iter_messages=iterate, send_message=AsyncMock(side_effect=send))
        with patch.object(index, 'LOG_CHANNEL', -1002), patch.object(temp, 'CANCEL', False), \
             patch.object(index.asyncio, 'sleep', AsyncMock()), self.assertLogs('plugins.index', level='WARNING'):
            await index.index_files_to_db(1, 'chan', msg, bot, 0, 'cloud')
        self.assertEqual(msg.edit.await_count, 2)
        msg.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
        calls = bot.send_message.await_args_list
        self.assertEqual([call.args[0] for call in calls], [99, -1002])
        self.assertIn('Successfully Indexed', calls[0].args[1])

    async def test_hung_status_edits_timeout_and_send_fallback(self):
        never = asyncio.Event()
        async def hung_edit(*_args, **_kwargs):
            await never.wait()
        msg = SimpleNamespace(chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=hung_edit),
                              edit_reply_markup=AsyncMock())
        replacement = SimpleNamespace(id=2, chat=SimpleNamespace(id=99))
        bot = SimpleNamespace(send_message=AsyncMock(return_value=replacement))
        with patch.object(index, 'STATUS_IO_TIMEOUT', 0.01), patch.object(index.asyncio, 'sleep', AsyncMock()), \
             self.assertLogs('plugins.index', level='WARNING'):
            result = await index._safe_edit(msg, bot, 'Finished')
        self.assertIs(result, replacement)
        self.assertEqual(msg.edit.await_count, 2)
        bot.send_message.assert_awaited_once_with(99, 'Finished', reply_markup=None)

    async def test_failures_on_both_status_paths_are_visible_in_logs(self):
        msg = SimpleNamespace(chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=RuntimeError('edit down')),
                              edit_reply_markup=AsyncMock(side_effect=RuntimeError('clear down')))
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('send down')))
        with patch.object(index.asyncio, 'sleep', AsyncMock()), self.assertLogs('plugins.index', level='WARNING') as logs:
            result = await index._safe_edit(msg, bot, 'Finished')
        self.assertIs(result, msg)
        self.assertTrue(any('Could not deliver index status to the admin' in line for line in logs.output))
        self.assertTrue(any('Could not clear stale index controls' in line for line in logs.output))

    async def test_status_fallback_tries_to_remove_stale_cancel_button(self):
        old = SimpleNamespace(chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=RuntimeError('edit failed')),
                              edit_reply_markup=AsyncMock())
        replacement = SimpleNamespace(id=7, chat=SimpleNamespace(id=99), edit=AsyncMock())
        bot = SimpleNamespace(send_message=AsyncMock(return_value=replacement))
        result = await index._safe_edit(old, bot, 'Finished')
        self.assertIs(result, replacement)
        old.edit_reply_markup.assert_awaited_once()
        self.assertIsNone(old.edit_reply_markup.await_args.kwargs['reply_markup'])
        bot.send_message.assert_awaited_once()

    async def test_delayed_cancel_ack_does_not_cancel_next_queued_job(self):
        first_started, release_first = asyncio.Event(), asyncio.Event()
        second_started, release_second = asyncio.Event(), asyncio.Event()
        ack_started, release_ack = asyncio.Event(), asyncio.Event()
        async def run(_last, chat, *_args):
            if chat == 'one':
                first_started.set()
                await release_first.wait()
            else:
                second_started.set()
                await release_second.wait()
        async def delayed_answer(*_args, **_kwargs):
            ack_started.set()
            await release_ack.wait()
        m1 = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock())
        m2 = SimpleNamespace(id=2, chat=SimpleNamespace(id=99), edit=AsyncMock())
        user = SimpleNamespace(id=1)
        q1 = SimpleNamespace(data='index#start#one#1#0#primary', from_user=user, answer=AsyncMock(), message=m1)
        q2 = SimpleNamespace(data='index#start#two#1#0#cloud', from_user=user, answer=AsyncMock(), message=m2)
        cancel = SimpleNamespace(data='index#cancel#one#1#0', from_user=user, answer=AsyncMock(side_effect=delayed_answer), message=m1)
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'index_files_to_db', side_effect=run):
            first = asyncio.create_task(index.index_files(None, q1))
            await asyncio.wait_for(first_started.wait(), 2)
            await index.index_files(None, q2)
            cancel_task = asyncio.create_task(index.index_files(None, cancel))
            await asyncio.wait_for(ack_started.wait(), 2)
            self.assertTrue(temp.CANCEL)
            release_first.set()
            await asyncio.wait_for(second_started.wait(), 2)
            self.assertFalse(temp.CANCEL)
            release_ack.set()
            await asyncio.wait_for(cancel_task, 2)
            self.assertFalse(temp.CANCEL)
            release_second.set()
            await asyncio.wait_for(first, 2)

    async def test_stale_cancel_cannot_stop_a_different_active_job(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def run(*_args):
            started.set()
            await release.wait()
        current = SimpleNamespace(id=22, chat=SimpleNamespace(id=99), edit=AsyncMock())
        stale = SimpleNamespace(id=21, chat=SimpleNamespace(id=99), edit=AsyncMock())
        user = SimpleNamespace(id=1)
        start = SimpleNamespace(data='index#start#chan#5#0#archive', from_user=user, answer=AsyncMock(), message=current)
        cancel = SimpleNamespace(data='index#cancel#chan#5#0', from_user=user, answer=AsyncMock(), message=stale)
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'index_files_to_db', side_effect=run):
            task = asyncio.create_task(index.index_files(None, start))
            await asyncio.wait_for(started.wait(), 2)
            await index.index_files(None, cancel)
            self.assertFalse(temp.CANCEL)
            self.assertIn('no longer active', stale.edit.await_args.args[0])
            release.set()
            await asyncio.wait_for(task, 2)

    async def test_queued_status_finishes_before_next_job_starts(self):
        first_started, release_first = asyncio.Event(), asyncio.Event()
        queue_edit_started, release_queue_edit = asyncio.Event(), asyncio.Event()
        order = []
        async def run(_last, chat, *_args):
            order.append(chat)
            if chat == 'one':
                first_started.set()
                await release_first.wait()
        async def queue_edit(text, **_kwargs):
            if 'Added to Indexing Queue' in text:
                queue_edit_started.set()
                await release_queue_edit.wait()
        m1 = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock())
        m2 = SimpleNamespace(id=2, chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=queue_edit))
        user = SimpleNamespace(id=1)
        q1 = SimpleNamespace(data='index#start#one#1#0#primary', from_user=user, answer=AsyncMock(), message=m1)
        q2 = SimpleNamespace(data='index#start#two#1#0#cloud', from_user=user, answer=AsyncMock(), message=m2)
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'index_files_to_db', side_effect=run):
            first = asyncio.create_task(index.index_files(None, q1))
            await asyncio.wait_for(first_started.wait(), 2)
            second = asyncio.create_task(index.index_files(None, q2))
            await asyncio.wait_for(queue_edit_started.wait(), 2)
            release_first.set()
            await asyncio.sleep(0)
            self.assertEqual(order, ['one'])
            release_queue_edit.set()
            await asyncio.wait_for(asyncio.gather(first, second), 2)
        self.assertEqual(order, ['one', 'two'])
        texts = [call.args[0] for call in m2.edit.await_args_list]
        self.assertIn('Added to Indexing Queue', texts[0])
        self.assertIn('Queue turn reached', texts[-1])

    async def test_removing_queue_entry_waits_for_inflight_announcement(self):
        started, release_first = asyncio.Event(), asyncio.Event()
        editing, release_edit = asyncio.Event(), asyncio.Event()
        ran = []
        async def run(_last, chat, *_args):
            ran.append(chat)
            started.set()
            await release_first.wait()
        async def edit(text, **_kwargs):
            if 'Added to Indexing Queue' in text:
                editing.set()
                await release_edit.wait()
        m1 = SimpleNamespace(id=1, chat=SimpleNamespace(id=99), edit=AsyncMock())
        m2 = SimpleNamespace(id=2, chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=edit))
        user = SimpleNamespace(id=1)
        q1 = SimpleNamespace(data='index#start#one#1#0#primary', from_user=user, answer=AsyncMock(), message=m1)
        q2 = SimpleNamespace(data='index#start#two#1#0#cloud', from_user=user, answer=AsyncMock(), message=m2)
        with patch.object(index, 'ADMINS', [1]), patch.object(index, 'index_files_to_db', side_effect=run):
            first = asyncio.create_task(index.index_files(None, q1))
            await asyncio.wait_for(started.wait(), 2)
            second = asyncio.create_task(index.index_files(None, q2))
            await asyncio.wait_for(editing.wait(), 2)
            job_id = index.INDEX_QUEUE[0]['id']
            remove = SimpleNamespace(data=f'index#qdel#{job_id}', from_user=user, answer=AsyncMock(), message=m2)
            cancel = asyncio.create_task(index.index_files(None, remove))
            await asyncio.sleep(0)
            self.assertEqual(len(index.INDEX_QUEUE), 0)
            release_first.set()
            release_edit.set()
            await asyncio.wait_for(asyncio.gather(first, second, cancel), 2)
        self.assertEqual(ran, ['one'])
        self.assertIn('Removed from Indexing Queue', m2.edit.await_args.args[0])

    async def test_failed_first_job_still_runs_queued_next_job_and_parses_query_link(self):
        from pyrogram import enums

        started = asyncio.Event()
        release_first = asyncio.Event()
        ran = []

        async def _fake_run(lst_msg_id, chat, msg, bot, skip, collection):
            ran.append(chat)
            if chat == 'chan1':
                started.set()
                await release_first.wait()
                raise RuntimeError('boom')

        msg1 = SimpleNamespace(id=10, chat=SimpleNamespace(id=99), edit=AsyncMock())
        msg2 = SimpleNamespace(id=11, chat=SimpleNamespace(id=99), edit=AsyncMock(side_effect=RuntimeError('deleted')))
        q1 = SimpleNamespace(data='index#start#chan1#50#0#primary', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=msg1)
        q2 = SimpleNamespace(data='index#start#chan2#60#0#cloud', from_user=SimpleNamespace(id=1), answer=AsyncMock(), message=msg2)
        bot = SimpleNamespace(
            get_chat=AsyncMock(return_value=SimpleNamespace(type=enums.ChatType.CHANNEL, title='C2')),
            send_message=AsyncMock(return_value=SimpleNamespace(id=12, chat=SimpleNamespace(id=99), edit=AsyncMock())),
        )

        with patch.object(index, 'ADMINS', [1]), \
             patch.object(index, 'index_files_to_db', side_effect=_fake_run), \
             self.assertLogs('plugins.index', level='ERROR'):
            t1 = asyncio.create_task(index.index_files(bot, q1))
            await started.wait()

            pm = SimpleNamespace(text='https://t.me/chan2/60?single', forward_from_chat=None,
                                 chat=SimpleNamespace(id=99), reply=AsyncMock())
            await index.auto_index(bot, pm)
            self.assertIn('Queue (#1)', bot.send_message.await_args.args[1])

            await index.index_files(bot, q2)
            release_first.set()
            await t1

        self.assertEqual(ran, ['chan1', 'chan2'])
        self.assertFalse(index.is_indexing_active())


class AutoDeleteTimerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        from plugins.filter import ACTIVE_DELETE_TASKS
        tasks = list(ACTIVE_DELETE_TASKS.values())
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        ACTIVE_DELETE_TASKS.clear()

    async def test_failed_deletion_does_not_leak_task(self):
        from plugins.filter import ACTIVE_DELETE_TASKS, start_auto_delete_timer
        client = SimpleNamespace(delete_messages=AsyncMock(side_effect=RuntimeError('offline')))
        with self.assertLogs('plugins.filter', level='ERROR'):
            await start_auto_delete_timer(client, 1, 2, delay=0)
            await ACTIVE_DELETE_TASKS['1_2']
        self.assertNotIn('1_2', ACTIVE_DELETE_TASKS)

    async def test_old_cancelled_timer_does_not_remove_new_timer(self):
        from plugins.filter import ACTIVE_DELETE_TASKS, start_auto_delete_timer
        client = SimpleNamespace(delete_messages=AsyncMock())
        await start_auto_delete_timer(client, 1, 2, delay=100)
        old = ACTIVE_DELETE_TASKS['1_2']
        await asyncio.sleep(0)
        await start_auto_delete_timer(client, 1, 2, delay=100)
        replacement = ACTIVE_DELETE_TASKS['1_2']
        await old
        self.assertIs(ACTIVE_DELETE_TASKS['1_2'], replacement)


class PasswordStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncMongoMockClient()
        self.db = WebAuthDB(self.mongo.test)

    async def asyncTearDown(self):
        self.mongo.close()

    async def test_new_passwords_are_salted_and_authenticate(self):
        self.assertEqual(await self.db.create_user(7, 'a@example.com', 'password1'), (True, 'Account Created Successfully!'))
        self.assertEqual(await self.db.create_user(8, 'b@example.com', 'password1'), (True, 'Account Created Successfully!'))
        one = await self.db.col.find_one({'tg_id': 7})
        two = await self.db.col.find_one({'tg_id': 8})
        self.assertTrue(one['password'].startswith('pbkdf2_sha256$600000$'))
        self.assertNotEqual(one['password'], two['password'])
        self.assertIsNotNone(await self.db.verify_login('a@example.com', 'password1'))
        self.assertIsNone(await self.db.verify_login('a@example.com', 'wrong-password'))
        self.assertIsNone(await self.db.verify_login('no@example.com', 'password1'))

    async def test_legacy_sha256_is_upgraded_after_login(self):
        import hashlib
        old = hashlib.sha256(b'legacy-password').hexdigest()
        await self.db.col.insert_one({'tg_id': 7, 'email': 'legacy@example.com', 'password': old})
        self.assertIsNone(await self.db.verify_login('legacy@example.com', 'bad'))
        self.assertEqual((await self.db.col.find_one({'tg_id': 7}))['password'], old)
        self.assertIsNotNone(await self.db.verify_login('legacy@example.com', 'legacy-password'))
        new = (await self.db.col.find_one({'tg_id': 7}))['password']
        self.assertTrue(new.startswith('pbkdf2_sha256$'))
        self.assertTrue(verify_password('legacy-password', new))

    async def test_legacy_login_does_not_overwrite_concurrent_reset(self):
        import hashlib
        await self.db.col.insert_one({'tg_id': 7, 'email': 'legacy@example.com',
                                      'password': hashlib.sha256(b'oldpassword').hexdigest()})
        original = self.db.col.update_one
        replacement = hash_password('newpassword')
        async def reset_before_upgrade(*args, **kwargs):
            await original({'tg_id': 7}, {'$set': {'password': replacement}})
            return await original(*args, **kwargs)
        with patch.object(self.db.col, 'update_one', AsyncMock(side_effect=reset_before_upgrade)):
            self.assertIsNone(await self.db.verify_login('legacy@example.com', 'oldpassword'))
        self.assertEqual((await self.db.col.find_one({'tg_id': 7}))['password'], replacement)
        self.assertIsNotNone(await self.db.verify_login('legacy@example.com', 'newpassword'))

    def test_invalid_password_hashes_fail_safely(self):
        for stored in ('broken', '🤷', 'pbkdf2_sha256$999999999$00$00', 'pbkdf2_sha256$600000$zz$aaa', None):
            self.assertFalse(verify_password('password', stored))


class RegistrationSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.add_routes(login_routes.login_routes)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.saved_pending = temp.REG_PENDING
        temp.REG_PENDING = {}

    async def asyncTearDown(self):
        temp.REG_PENDING = self.saved_pending
        await self.client.close()

    async def test_failed_delivery_removes_pending_password(self):
        fake_db = SimpleNamespace(col=SimpleNamespace(find_one=AsyncMock(return_value=None)))
        with patch.object(login_routes, 'ADMINS', [123]), patch.object(login_routes, 'web_db', fake_db), patch.object(temp, 'BOT', SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('offline')))):
            response = await self.client.post('/api/register_step1', data={'tg_id': '123', 'email': 'a@example.com', 'password': 'password'}, allow_redirects=False)
        self.assertIn('Failed+to+send+OTP', response.headers['Location'])
        self.assertNotIn(123, temp.REG_PENDING)

    async def test_expired_entries_are_cleaned_and_parallel_verification_is_consumed_once(self):
        temp.REG_PENDING[99] = {'expiry': time.time() - 1, 'password': 'expired'}
        started, proceed = asyncio.Event(), asyncio.Event()
        async def create(*args):
            started.set()
            await proceed.wait()
            return True, 'success'
        fake_db = SimpleNamespace(col=SimpleNamespace(find_one=AsyncMock(return_value=None)), create_user=AsyncMock(side_effect=create))
        with patch.object(login_routes, 'ADMINS', [123]), patch.object(login_routes, 'web_db', fake_db), patch.object(temp, 'BOT', SimpleNamespace(send_message=AsyncMock())):
            await self.client.post('/api/register_step1', data={'tg_id': '123', 'email': 'a@example.com', 'password': 'password'}, allow_redirects=False)
            self.assertNotIn(99, temp.REG_PENDING)
            otp = temp.REG_PENDING[123]['otp']
            task = asyncio.create_task(self.client.post('/api/register_step2', data={'tg_id': '123', 'otp': otp}, allow_redirects=False))
            await started.wait()
            second = await self.client.post('/api/register_step2', data={'tg_id': '123', 'otp': otp}, allow_redirects=False)
            proceed.set()
            first = await task
        self.assertIn('Session+expired', second.headers['Location'])
        self.assertIn('Account+created', first.headers['Location'])
        fake_db.create_user.assert_awaited_once()


class OTPSendLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_sends_enforce_rate_limit(self):
        from database.users_chats_db import OTP_MAX_SENDS, OTPRateLimited
        mongo = AsyncMongoMockClient()
        db = WebAuthDB(mongo.test)
        await db.col.insert_one({'tg_id': 99})
        original = db.col.find_one
        gate = asyncio.Event()
        reads = 0
        async def collide(*args, **kwargs):
            nonlocal reads
            result = await original(*args, **kwargs)
            reads += 1
            if reads <= 8:
                if reads == 8: gate.set()
                await gate.wait()
            return result
        with patch.object(db.col, 'find_one', AsyncMock(side_effect=collide)):
            results = await asyncio.gather(*(db.generate_otp(99) for _ in range(8)), return_exceptions=True)
        self.assertEqual(sum(isinstance(item, str) for item in results), OTP_MAX_SENDS)
        self.assertTrue(all(isinstance(item, (str, OTPRateLimited)) for item in results))
        self.assertEqual((await original({'tg_id': 99}))['otp_sends'], OTP_MAX_SENDS)
        mongo.close()


class ScanBugFixTests(unittest.IsolatedAsyncioTestCase):
    async def test_bot_html_escaping_and_stream_missing_alert(self):
        from plugins import filter as bot_filter, commands

        cap, _ = bot_filter.get_filter_ui(
            'test',
            [{'_id': '1', 'file_size': 1024, 'file_name': 'Tom & Jerry <1080p>.mkv'}],
            1, 'primary', 0, -1001, 5, '-1001-1', '',
        )
        self.assertIn('Tom &amp; Jerry &lt;1080p&gt;.mkv', cap)

        file_cap = commands._file_caption('<b>{file_name}</b> {file_size}', {'file_name': 'A & B <4K>', 'file_size': 2048})
        self.assertIn('<b>A &amp; B &lt;4K&gt;</b>', file_cap)

        q = SimpleNamespace(data='stream#missing', answer=AsyncMock())
        with patch.object(commands, 'get_file_details', AsyncMock(return_value=None)):
            await commands.stream_cb(SimpleNamespace(), q)
        q.answer.assert_awaited_once()
        self.assertTrue(q.answer.await_args.kwargs.get('show_alert'))

    async def test_profile_password_length(self):
        from web import profile_routes
        app = web.Application()
        app.add_routes(profile_routes.profile_routes)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            with patch.object(profile_routes, 'get_auth', AsyncMock(return_value=('user', 42))), \
                    patch.object(profile_routes, 'web_db', SimpleNamespace(col=SimpleNamespace(find_one=AsyncMock(return_value=None)))):
                resp = await client.post('/api/update_profile', data={'new_email': 'u@example.com', 'new_pass': '123'}, allow_redirects=False)
            self.assertIn('at+least+6+characters', resp.headers['Location'])
        finally:
            await client.close()


class SecurityHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_banned_user_blocked_on_web_and_init_data_auth_date_enforced(self):
        import hashlib, hmac, json, time, urllib.parse
        from web import search_api, web_assets
        from info import BOT_TOKEN
        import stream_security

        self.assertIsInstance(temp.BANNED_USERS, set)
        self.assertIsInstance(temp.BANNED_CHATS, set)
        self.assertFalse(stream_security.verify(1, 0, "wrong-secret"))

        def _make_init_data(auth_date: int) -> str:
            payload = {
                "auth_date": str(auth_date),
                "user": json.dumps({"id": 777777}),
            }
            dcs = "\n".join(f"{k}={v}" for k, v in sorted(payload.items()))
            sk = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
            payload["hash"] = hmac.new(sk, dcs.encode(), hashlib.sha256).hexdigest()
            return urllib.parse.urlencode(payload)

        now = int(time.time())
        self.assertIsNotNone(search_api.verify_telegram_init_data(_make_init_data(now)))
        self.assertIsNone(search_api.verify_telegram_init_data(_make_init_data(now - 90000)))
        self.assertIsNone(search_api.verify_telegram_init_data(_make_init_data(now + 600)))

        temp.BANNED_USERS.add(777777)
        try:
            self.assertIsNone(await search_api._resolve_role_for_tg(777777))
            temp.USER_SESSIONS["ban-tok"] = {"tg_id": 777777, "expiry": time.time() + 300}
            fake_req = SimpleNamespace(cookies={"user_session": "ban-tok"})
            self.assertEqual(await web_assets.get_auth(fake_req), (None, None))
        finally:
            temp.BANNED_USERS.discard(777777)
            temp.USER_SESSIONS.pop("ban-tok", None)

    async def test_thumb_missing_db_and_setup_stream_error_sanitization(self):
        from web import search_api, login_routes
        search_api._THUMB_RATE_HITS.clear()
        search_api.thumb_cache.clear()
        login_routes._AUTH_BUCKETS.clear()

        fake_bot = SimpleNamespace(send_cached_media=AsyncMock())
        fake_col = SimpleNamespace(find_one=AsyncMock(return_value=None))
        with patch.object(search_api.temp, "BOT", fake_bot), \
                patch.dict(search_api.FILE_COLLECTIONS, {"primary": fake_col}):
            res = await search_api._get_or_fetch_thumb("does-not-exist", "primary")
        self.assertIsNone(res)
        fake_bot.send_cached_media.assert_not_awaited()

        app = web.Application()
        app.add_routes(search_api.search_routes)
        app.add_routes(login_routes.login_routes)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            from web import web_assets
            from database.users_chats_db import OTPRateLimited

            self.assertEqual(
                web_assets.get_client_ip(SimpleNamespace(remote="10.0.0.2", headers={"X-Forwarded-For": "9.9.9.9, 203.0.113.55"})),
                "203.0.113.55",
            )
            self.assertEqual(
                web_assets.get_client_ip(SimpleNamespace(remote="10.0.0.2", headers={"X-Forwarded-For": "9.9.9.9, 203.0.113.55, 127.0.0.1"})),
                "203.0.113.55",
            )
            self.assertEqual(
                web_assets.get_client_ip(SimpleNamespace(remote="198.51.100.8", headers={"X-Forwarded-For": "9.9.9.9"})),
                "198.51.100.8",
            )

            with patch.object(search_api, "get_user_role", AsyncMock(return_value=("user", 42))), \
                    patch.object(search_api, "_tunnel_stream", AsyncMock(side_effect=RuntimeError("secret stack info"))):
                r = await client.post("/setup_stream", json={"file_id": "abc"})
                body = await r.json()
            self.assertEqual(r.status, 500)
            self.assertNotIn("secret stack info", body["error"])

            with patch.object(login_routes, "ADMINS", [12345, 12346, 12347]), patch.object(login_routes, "web_db", SimpleNamespace(generate_otp=AsyncMock(return_value=None))):
                fp_unreg = await client.post("/api/forgot_password", data={"tg_id": "12345"}, allow_redirects=False)
            with patch.object(login_routes, "ADMINS", [12345, 12346, 12347]), patch.object(login_routes, "web_db", SimpleNamespace(generate_otp=AsyncMock(return_value="123456"))), \
                    patch.object(login_routes.temp, "BOT", SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("blocked")))):
                fp_dm_fail = await client.post("/api/forgot_password", data={"tg_id": "12346"}, allow_redirects=False)
            with patch.object(login_routes, "ADMINS", [12345, 12346, 12347]), patch.object(login_routes, "web_db", SimpleNamespace(generate_otp=AsyncMock(side_effect=OTPRateLimited("limit")))):
                fp_rate = await client.post("/api/forgot_password", data={"tg_id": "12347"}, allow_redirects=False)
            self.assertEqual(fp_unreg.headers["Location"], fp_dm_fail.headers["Location"])
            self.assertEqual(fp_unreg.headers["Location"], fp_rate.headers["Location"])
            self.assertIn("If+that+Telegram+ID+is+registered", fp_unreg.headers["Location"])
        finally:
            await client.close()
            search_api._THUMB_RATE_HITS.clear()
            login_routes._AUTH_BUCKETS.clear()

    async def test_stream_incomplete_body_aborts_before_eof(self):
        from web import stream_routes
        import stream_security

        stream_routes._ACTIVE_STREAMS = 0
        stream_routes._ACTIVE_BY_IP.clear()
        fake_info = SimpleNamespace(
            file_size=100, mime_type="video/mp4", file_name="v.mp4",
            file_id_obj=SimpleNamespace(dc_id=1),
        )

        class _TruncatedYield:
            async def yield_file(self, *args, **kwargs):
                yield b"12345"

        app = web.Application()
        app.add_routes(stream_routes.routes)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            q = stream_security.sign_params(55, 60)
            with patch.object(stream_routes, "get_media_info", AsyncMock(return_value=fake_info)), \
                    patch.object(stream_routes, "TGCustomYield", _TruncatedYield):
                with self.assertRaises(Exception):
                    resp = await client.get(f"/download/55?{q}")
                    await resp.read()
            self.assertEqual(stream_routes._ACTIVE_STREAMS, 0)
            self.assertEqual(stream_routes._ACTIVE_BY_IP, {})
        finally:
            await client.close()


class AutoDeleteStreamProtectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_failed_deletions_expire_for_naive_and_aware_utc(self):
        from datetime import datetime, timedelta, timezone
        import bot as bot_mod

        now = datetime.now(timezone.utc)
        tasks = [
            {'chat_id': 7, 'message_id': 1, 'delete_at': (now - timedelta(days=2)).replace(tzinfo=None)},
            {'chat_id': 7, 'message_id': 2, 'delete_at': now - timedelta(days=2)},
            {'chat_id': 7, 'message_id': 3, 'delete_at': now - timedelta(hours=1)},
        ]

        class Cursor:
            def __aiter__(self):
                self.items = iter(tasks)
                return self

            async def __anext__(self):
                try:
                    return next(self.items)
                except StopIteration:
                    raise StopAsyncIteration from None

        fake_db = SimpleNamespace(get_expired_delete_tasks=AsyncMock(return_value=Cursor()),
                                  remove_from_delete_queue=AsyncMock())
        fake_bot = SimpleNamespace(delete_messages=AsyncMock(side_effect=RuntimeError('offline')))
        with patch.object(bot_mod, 'db', fake_db):
            await bot_mod.process_expired_delete_tasks(fake_bot)
        self.assertEqual([c.args for c in fake_db.remove_from_delete_queue.await_args_list], [(7, 1), (7, 2)])

    async def test_active_or_recent_stream_postpones_bin_channel_deletion(self):
        import bot as bot_mod
        from web import stream_routes

        stream_routes._ACTIVE_STREAM_MIDS.clear()
        stream_routes._RECENT_STREAM_MIDS.clear()
        stream_routes._ACTIVE_STREAM_MIDS[501] = 1

        tasks = [
            {"chat_id": bot_mod.BIN_CHANNEL, "message_id": 501},
            {"chat_id": bot_mod.BIN_CHANNEL, "message_id": 502},
        ]

        class _Cursor:
            def __aiter__(self):
                self._it = iter(tasks)
                return self

            async def __anext__(self):
                try:
                    return next(self._it)
                except StopIteration:
                    raise StopAsyncIteration

        fake_db = SimpleNamespace(
            get_expired_delete_tasks=AsyncMock(return_value=_Cursor()),
            add_to_delete_queue=AsyncMock(),
            remove_from_delete_queue=AsyncMock(),
        )
        fake_bot = SimpleNamespace(delete_messages=AsyncMock())

        try:
            with patch.object(bot_mod, "db", fake_db):
                await bot_mod.process_expired_delete_tasks(fake_bot)

            fake_bot.delete_messages.assert_awaited_once_with(bot_mod.BIN_CHANNEL, 502)
            fake_db.add_to_delete_queue.assert_awaited_once_with(
                bot_mod.BIN_CHANNEL, 501, stream_routes.STREAM_IDLE_GRACE
            )
            fake_db.remove_from_delete_queue.assert_awaited_once_with(bot_mod.BIN_CHANNEL, 502)
        finally:
            stream_routes._ACTIVE_STREAM_MIDS.clear()
            stream_routes._RECENT_STREAM_MIDS.clear()

    async def test_stream_cb_extends_pm_message_delete_timer(self):
        from pyrogram import enums
        from plugins import commands

        pm_client = SimpleNamespace(send_cached_media=AsyncMock(return_value=SimpleNamespace(id=777)))
        pm_msg = SimpleNamespace(
            id=88,
            chat=SimpleNamespace(id=5, type=enums.ChatType.PRIVATE),
            edit_reply_markup=AsyncMock(),
        )
        pm_query = SimpleNamespace(data="stream#f1", from_user=SimpleNamespace(id=5), message=pm_msg, answer=AsyncMock())
        fake_db = SimpleNamespace(add_to_delete_queue=AsyncMock())

        with patch.object(commands, "get_file_details", AsyncMock(return_value={"_id": "f1", "file_name": "Film.mkv", "file_ref": "ref-1"})), \
             patch.object(commands, "db", fake_db), \
             patch.object(commands, "PM_FILE_DELETE_TIME", 1800), \
             patch.object(commands, "STREAM_TTL", 21600), \
             patch.dict(commands.temp.PM_FILES, {88: {"file_msg": 88, "note_msg": 89}}, clear=False):
            await commands.stream_cb(pm_client, pm_query)

        calls = [c.args for c in fake_db.add_to_delete_queue.await_args_list]
        self.assertIn((commands.BIN_CHANNEL, 777, 21600), calls)
        self.assertIn((5, 88, 3600), calls)
        self.assertIn((5, 89, 3600), calls)


class AuthBucketCapacityTests(unittest.TestCase):
    def setUp(self):
        login_routes._AUTH_BUCKETS.clear()
        login_routes._AUTH_BUCKET_WINDOWS.clear()

    def tearDown(self):
        login_routes._AUTH_BUCKETS.clear()
        login_routes._AUTH_BUCKET_WINDOWS.clear()

    def test_capacity_preserves_limits_and_each_window(self):
        with patch.object(login_routes, '_AUTH_BUCKET_LIMIT', 2), \
                patch.object(login_routes.time, 'time', return_value=1000):
            login_routes._record_hit('reg_tg:1', 600)
            login_routes._record_hit('login_ip:1', 300)
        with patch.object(login_routes, '_AUTH_BUCKET_LIMIT', 2), \
                patch.object(login_routes.time, 'time', return_value=1400):
            # A login cleanup must not expire a ten-minute registration limit.
            self.assertFalse(login_routes._is_throttled('new', 1, 300))
            self.assertTrue(login_routes._is_throttled('reg_tg:1', 1, 600))
            login_routes._record_hit('new', 300)
            self.assertTrue(login_routes._is_throttled('another', 1, 300))
            login_routes._record_hit('another', 300)
            self.assertEqual(set(login_routes._AUTH_BUCKETS), {'reg_tg:1', 'new'})
        with patch.object(login_routes, '_AUTH_BUCKET_LIMIT', 2), \
                patch.object(login_routes.time, 'time', return_value=1600):
            self.assertFalse(login_routes._is_throttled('another', 1, 300))
            self.assertNotIn('reg_tg:1', login_routes._AUTH_BUCKETS)
