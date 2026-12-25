import asyncio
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

from pyrogram import enums
from pyrogram.errors import FloodWait
from plugins import commands
from utils import temp


def group(members, kind='quality', order=None):
    return {'_id': '7', 'name': 'Film', 'file_ids': members,
            'group_type': kind, 'episode_order': order or []}


def files(*ids):
    return [{'_id': fid, 'file_name': f'{fid}.mkv', 'file_size': 10,
             'file_ref': f'ref-{fid}'} for fid in ids]


class GroupSendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        commands._GROUP_SEND_ACTIVE.clear()
        temp.SEND_ALL_ENABLED = True

    def tearDown(self):
        commands._GROUP_SEND_ACTIVE.clear()
        temp.SEND_ALL_ENABLED = True

    async def test_quality_group_sends_every_member(self):
        client = SimpleNamespace(
            send_cached_media=AsyncMock(side_effect=[SimpleNamespace(id=i) for i in range(3)]),
            send_message=AsyncMock(),
        )
        query = SimpleNamespace(
            data='grp#7', from_user=SimpleNamespace(id=5),
            message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock(),
        )
        with \
                patch.object(commands, 'PM_FILE_DELETE_TIME', 0), \
                patch.object(commands, 'get_groups_by_ids', AsyncMock(return_value=[group(['a', 'b', 'c'])])), \
                patch.object(commands, 'get_files_by_ids', AsyncMock(return_value=files('a', 'b', 'c'))), \
                patch.object(commands, 'get_settings', AsyncMock(return_value={'caption': '{file_name}'})):
            await commands.send_group_files(client, query)

        self.assertEqual(client.send_cached_media.await_count, 3)
        query.answer.assert_awaited_once()
        self.assertEqual(client.send_cached_media.await_args_list[0].args[0], 5)

    async def test_series_group_follows_episode_order(self):
        client = SimpleNamespace(
            send_cached_media=AsyncMock(side_effect=[SimpleNamespace(id=1), SimpleNamespace(id=2)]),
            send_message=AsyncMock(),
        )
        query = SimpleNamespace(
            data='grp#7', from_user=SimpleNamespace(id=5),
            message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock(),
        )
        with \
                patch.object(commands, 'PM_FILE_DELETE_TIME', 0), \
                patch.object(commands, 'get_groups_by_ids',
                             AsyncMock(return_value=[group(['b', 'a'], 'series', ['a', 'b'])])), \
                patch.object(commands, 'get_files_by_ids', AsyncMock(return_value=files('a', 'b'))), \
                patch.object(commands, 'get_settings', AsyncMock(return_value={'caption': '{file_name}'})):
            await commands.send_group_files(client, query)

        self.assertEqual([call.args[1] for call in client.send_cached_media.await_args_list],
                         ['ref-a', 'ref-b'])

    async def test_group_sends_share_pacing_and_respect_repeated_flood_waits(self):
        now = [100.0]
        delays = []

        async def fake_sleep(delay):
            delays.append(delay)
            now[0] += delay

        client = SimpleNamespace(send_cached_media=AsyncMock(side_effect=[
            FloodWait(3), FloodWait(5), SimpleNamespace(id=1), SimpleNamespace(id=2),
        ]))
        with patch.object(commands, '_GROUP_SEND_LOCK', asyncio.Lock()), \
             patch.object(commands, '_group_send_not_before', 0.0), \
             patch.object(commands, 'monotonic', side_effect=lambda: now[0]), \
             patch.object(commands.asyncio, 'sleep', side_effect=fake_sleep):
            with self.assertRaises(FloodWait):
                await commands._send_group_media(client, 5, 'first')
            await commands._send_group_media(client, 6, 'second')
            await commands._send_group_media(client, 5, 'third')

        self.assertEqual(delays, [3, 5, commands._GROUP_SEND_INTERVAL])
        self.assertEqual([c.args[1] for c in client.send_cached_media.await_args_list],
                         ['first', 'first', 'second', 'third'])

    async def test_concurrent_groups_do_not_send_at_once_and_waiter_can_cancel(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def send(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return SimpleNamespace(id=1)

        client = SimpleNamespace(send_cached_media=AsyncMock(side_effect=send))
        with patch.object(commands, '_GROUP_SEND_LOCK', asyncio.Lock()), \
             patch.object(commands, '_group_send_not_before', 0.0), \
             patch.object(commands, '_GROUP_SEND_INTERVAL', 0):
            first = asyncio.create_task(commands._send_group_media(client, 5, 'a'))
            await entered.wait()
            second = asyncio.create_task(commands._send_group_media(client, 6, 'b'))
            await asyncio.sleep(0)
            self.assertEqual(client.send_cached_media.await_count, 1)
            second.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await second
            release.set()
            await first
        self.assertEqual(client.send_cached_media.await_count, 1)

    async def test_group_send_reports_partial_failure(self):
        client = SimpleNamespace(send_cached_media=AsyncMock(), send_message=AsyncMock())
        query = SimpleNamespace(data='grp#7', from_user=SimpleNamespace(id=5),
                                message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock())
        with patch.object(commands, 'PM_FILE_DELETE_TIME', 0), \
             patch.object(commands, 'get_groups_by_ids', AsyncMock(return_value=[group(['a', 'b'])])), \
             patch.object(commands, 'get_files_by_ids', AsyncMock(return_value=files('a', 'b'))), \
             patch.object(commands, 'get_settings', AsyncMock(return_value={})), \
             patch.object(commands, '_send_group_media', AsyncMock(side_effect=[SimpleNamespace(id=1), FloodWait(4)])):
            await commands.send_group_files(client, query)
        self.assertIn('Sent 1 of 2', client.send_message.await_args.args[1])
        self.assertNotIn((5, '7'), commands._GROUP_SEND_ACTIVE)

    async def test_group_deletions_are_scheduled_even_when_notice_fails(self):
        queue = AsyncMock()
        client = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('notice unavailable')))
        query = SimpleNamespace(data='grp#7', from_user=SimpleNamespace(id=5),
                                message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock())
        with patch.object(commands, 'PM_FILE_DELETE_TIME', 60), \
             patch.object(commands, 'db', SimpleNamespace(add_to_delete_queue=queue)), \
             patch.object(commands, 'get_groups_by_ids', AsyncMock(return_value=[group(['a', 'b'])])), \
             patch.object(commands, 'get_files_by_ids', AsyncMock(return_value=files('a', 'b'))), \
             patch.object(commands, 'get_settings', AsyncMock(return_value={})), \
             patch.object(commands, '_send_group_media', AsyncMock(side_effect=[SimpleNamespace(id=11), SimpleNamespace(id=12)])):
            await commands.send_group_files(client, query)
        self.assertEqual([c.args for c in queue.await_args_list], [(5, 11, 60), (5, 12, 60)])

    async def test_group_interruption_does_not_strand_earlier_sent_file(self):
        queue = AsyncMock()
        query = SimpleNamespace(data='grp#7', from_user=SimpleNamespace(id=5),
                                message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock())
        with patch.object(commands, 'PM_FILE_DELETE_TIME', 60), \
             patch.object(commands, 'db', SimpleNamespace(add_to_delete_queue=queue)), \
             patch.object(commands, 'get_groups_by_ids', AsyncMock(return_value=[group(['a', 'b'])])), \
             patch.object(commands, 'get_files_by_ids', AsyncMock(return_value=files('a', 'b'))), \
             patch.object(commands, 'get_settings', AsyncMock(return_value={})), \
             patch.object(commands, '_send_group_media', AsyncMock(side_effect=[SimpleNamespace(id=11), asyncio.CancelledError()])):
            with self.assertRaises(asyncio.CancelledError):
                await commands.send_group_files(SimpleNamespace(), query)
        queue.assert_awaited_once_with(5, 11, 60)
        self.assertNotIn((5, '7'), commands._GROUP_SEND_ACTIVE)

    async def test_group_partial_queue_failure_is_reported_and_other_files_queued(self):
        queue = AsyncMock(side_effect=[RuntimeError('database offline'), None, None])
        client = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(id=99)))
        query = SimpleNamespace(data='grp#7', from_user=SimpleNamespace(id=5),
                                message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock())
        with patch.object(commands, 'PM_FILE_DELETE_TIME', 60), \
             patch.object(commands, 'db', SimpleNamespace(add_to_delete_queue=queue)), \
             patch.object(commands, 'get_groups_by_ids', AsyncMock(return_value=[group(['a', 'b'])])), \
             patch.object(commands, 'get_files_by_ids', AsyncMock(return_value=files('a', 'b'))), \
             patch.object(commands, 'get_settings', AsyncMock(return_value={})), \
             patch.object(commands, '_send_group_media', AsyncMock(side_effect=[SimpleNamespace(id=11), SimpleNamespace(id=12)])):
            await commands.send_group_files(client, query)
        self.assertEqual([c.args for c in queue.await_args_list], [(5, 11, 60), (5, 12, 60), (5, 99, 60)])
        self.assertIn('could not be scheduled for 1 of 2', client.send_message.await_args.args[1])

    async def test_start_schedules_file_before_sending_expiry_notice(self):
        queue = AsyncMock()
        sent = SimpleNamespace(id=9, reply=AsyncMock(side_effect=RuntimeError('notice unavailable')))
        client = SimpleNamespace(send_cached_media=AsyncMock(return_value=sent))
        message = SimpleNamespace(command=['start', 'file_5_a'], chat=SimpleNamespace(id=5, type=enums.ChatType.PRIVATE),
                                  from_user=SimpleNamespace(id=5, mention='Admin'), delete=AsyncMock())
        with patch.object(commands, 'ADMINS', [5]), \
             patch.object(commands, 'PM_FILE_DELETE_TIME', 60), \
             patch.object(commands, 'db', SimpleNamespace(is_user_exist=AsyncMock(return_value=True), add_to_delete_queue=queue)), \
             patch.object(commands, 'get_file_details', AsyncMock(return_value=files('a')[0])), \
             patch.object(commands, 'get_group_for_file', AsyncMock(return_value=None)), \
             patch.object(commands, 'get_settings', AsyncMock(return_value={})):
            await commands.start(client, message)
        queue.assert_awaited_once_with(5, 9, 60)

    async def test_start_warns_when_file_auto_delete_cannot_be_queued(self):
        queue = AsyncMock(side_effect=RuntimeError('database offline'))
        sent = SimpleNamespace(id=9, reply=AsyncMock())
        client = SimpleNamespace(send_cached_media=AsyncMock(return_value=sent))
        message = SimpleNamespace(command=['start', 'file_5_a'], chat=SimpleNamespace(id=5, type=enums.ChatType.PRIVATE),
                                  from_user=SimpleNamespace(id=5, mention='Admin'), delete=AsyncMock())
        with patch.object(commands, 'ADMINS', [5]), \
             patch.object(commands, 'PM_FILE_DELETE_TIME', 60), \
             patch.object(commands, 'db', SimpleNamespace(is_user_exist=AsyncMock(return_value=True), add_to_delete_queue=queue)), \
             patch.object(commands, 'get_file_details', AsyncMock(return_value=files('a')[0])), \
             patch.object(commands, 'get_group_for_file', AsyncMock(return_value=None)), \
             patch.object(commands, 'get_settings', AsyncMock(return_value={})):
            await commands.start(client, message)
        queue.assert_awaited_once_with(5, 9, 60)
        self.assertIn('could not be scheduled', sent.reply.await_args.args[0])

    async def test_missing_group_files_are_reported(self):
        client = SimpleNamespace(send_message=AsyncMock())
        query = SimpleNamespace(data='grp#7', from_user=SimpleNamespace(id=5),
                                message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock())
        with patch.object(commands, 'get_groups_by_ids', AsyncMock(return_value=[group(['a', 'b'])])), \
             patch.object(commands, 'get_files_by_ids', AsyncMock(return_value=[])):
            await commands.send_group_files(client, query)
        self.assertIn('Could not load', client.send_message.await_args.args[1])
        self.assertNotIn((5, '7'), commands._GROUP_SEND_ACTIVE)

    def test_group_button_is_blue_and_skips_single_member(self):
        row = commands._group_button(group(['a', 'b'], 'series', ['a', 'b']))
        self.assertEqual(row[0].callback_data, 'grp#7')
        self.assertEqual(row[0].text, '⚡Send All 2 Files')
        self.assertEqual(row[0].style, enums.ButtonStyle.PRIMARY)
        self.assertIsNone(commands._group_button(group(['a'])))

    async def test_start_file_card_gets_the_group_button(self):
        client = SimpleNamespace(send_cached_media=AsyncMock(return_value=SimpleNamespace(id=9)))
        message = SimpleNamespace(
            command=['start', 'file_5_a'],
            chat=SimpleNamespace(id=5, type=enums.ChatType.PRIVATE),
            from_user=SimpleNamespace(id=5, mention='Admin'),
            delete=AsyncMock(),
        )
        file = {'_id': 'a', 'file_name': 'Film 720p.mkv', 'file_size': 10,
                'file_ref': 'ref-a', 'group_id': '7'}
        with patch.object(commands, 'ADMINS', [5]), \
                patch.object(commands, 'db', SimpleNamespace(is_user_exist=AsyncMock(return_value=True))), \
                patch.object(commands, 'PM_FILE_DELETE_TIME', 0), \
                patch.object(commands, 'get_file_details', AsyncMock(return_value=file)), \
                patch.object(commands, 'get_group_for_file',
                             AsyncMock(return_value=group(['a', 'b']))), \
                patch.object(commands, 'get_settings', AsyncMock(return_value={'caption': '{file_name}'})):
            await commands.start(client, message)

        markup = client.send_cached_media.await_args.kwargs['reply_markup']
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, 'grp#7')
        self.assertEqual(markup.inline_keyboard[0][0].text, '♻️Send All 2 Files')
        self.assertEqual(markup.inline_keyboard[0][0].style, enums.ButtonStyle.PRIMARY)
        self.assertEqual(markup.inline_keyboard[1][0].style, enums.ButtonStyle.SUCCESS)
        self.assertEqual(markup.inline_keyboard[2][0].style, enums.ButtonStyle.DANGER)

    async def test_admin_toggle_persists_and_updates_runtime(self):
        message = SimpleNamespace(
            command=['sendall', 'off'],
            reply=AsyncMock(),
        )
        with patch.object(commands, 'db', SimpleNamespace(set_send_all_enabled=AsyncMock())):
            await commands.send_all_toggle(None, message)
        self.assertFalse(temp.SEND_ALL_ENABLED)
        message.reply.assert_awaited_once()
        self.assertIn('OFF', message.reply.await_args.args[0])

        message.command = ['sendall', 'on']
        with patch.object(commands, 'db', SimpleNamespace(set_send_all_enabled=AsyncMock())):
            await commands.send_all_toggle(None, message)
        self.assertTrue(temp.SEND_ALL_ENABLED)

    async def test_disabled_feature_hides_button_and_rejects_old_callbacks(self):
        temp.SEND_ALL_ENABLED = False
        client = SimpleNamespace(
            send_cached_media=AsyncMock(return_value=SimpleNamespace(id=9)),
            send_message=AsyncMock(),
        )
        message = SimpleNamespace(
            command=['start', 'file_5_a'],
            chat=SimpleNamespace(id=5, type=enums.ChatType.PRIVATE),
            from_user=SimpleNamespace(id=5, mention='Admin'),
            delete=AsyncMock(),
        )
        file = {'_id': 'a', 'file_name': 'Film 720p.mkv', 'file_size': 10,
                'file_ref': 'ref-a', 'group_id': '7'}
        with patch.object(commands, 'ADMINS', [5]), \
                patch.object(commands, 'db', SimpleNamespace(is_user_exist=AsyncMock(return_value=True))), \
                patch.object(commands, 'PM_FILE_DELETE_TIME', 0), \
                patch.object(commands, 'get_file_details', AsyncMock(return_value=file)), \
                patch.object(commands, 'get_settings', AsyncMock(return_value={'caption': '{file_name}'})):
            await commands.start(client, message)

        markup = client.send_cached_media.await_args.kwargs['reply_markup']
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertNotIn('grp#7', callbacks)

        query = SimpleNamespace(
            data='grp#7', from_user=SimpleNamespace(id=5),
            message=SimpleNamespace(chat=SimpleNamespace(id=5)), answer=AsyncMock(),
        )
        await commands.send_group_files(client, query)
        query.answer.assert_awaited_once()
        self.assertIn('turned off', query.answer.await_args.args[0])
        self.assertEqual(client.send_cached_media.await_count, 1)

    async def test_watch_card_does_not_reintroduce_group_button(self):
        client = SimpleNamespace(
            send_cached_media=AsyncMock(return_value=SimpleNamespace(id=99)),
            edit_reply_markup=AsyncMock(),
        )
        message = SimpleNamespace(chat=SimpleNamespace(id=5), id=9,
                                  edit_reply_markup=AsyncMock())
        query = SimpleNamespace(
            data='stream#a', from_user=SimpleNamespace(id=5), message=message,
            answer=AsyncMock(),
        )
        file = {'_id': 'a', 'file_name': 'Film.mkv', 'file_ref': 'ref-a', 'group_id': '7'}
        with patch.object(commands, 'get_file_details', AsyncMock(return_value=file)), \
                patch.object(commands, 'db', SimpleNamespace(add_to_delete_queue=AsyncMock())), \
                patch.object(commands, 'STREAM_TTL', 10):
            await commands.stream_cb(client, query)
        markup = message.edit_reply_markup.await_args.args[0]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertFalse(any(str(cb).startswith('grp#') for cb in callbacks))


if __name__ == '__main__':
    unittest.main()
