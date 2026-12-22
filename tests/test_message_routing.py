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

from pyrogram import ContinuePropagation, StopPropagation, enums
from pyrogram.handlers import MessageHandler
from pyrogram.types import Chat, Message, MessageOriginChannel, MessageOriginHiddenUser

from bot import Bot, ban_check_middleware
from plugins import commands, index
from plugins import filter as filter_plugin
from utils import temp

HAS_CHECK_DB_TEMP = importlib.util.find_spec('plugins.temp.check_db_TEMP') is not None
if HAS_CHECK_DB_TEMP:
    from plugins.temp import check_db_TEMP


def _message(text, command=None):
    user = SimpleNamespace(id=1, first_name='Admin', mention='Admin', is_bot=False)
    return Message(
        id=1,
        chat=Chat(id=1, type=enums.ChatType.PRIVATE),
        from_user=user,
        text=text,
        command=command or [],
        outgoing=False,
    )


class CatchAllHelperTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(HAS_CHECK_DB_TEMP, 'plugins/temp/check_db_TEMP.py was removed')
    async def test_db_migration_helper_releases_unrelated_admin_text(self):
        check_db_TEMP.PENDING.clear()
        with self.assertRaises(ContinuePropagation):
            await check_db_TEMP.receive_new_url(None, _message('Hello'))

    @unittest.skipUnless(HAS_CHECK_DB_TEMP, 'plugins/temp/check_db_TEMP.py was removed')
    async def test_db_migration_helper_releases_new_commands(self):
        check_db_TEMP.PENDING[1] = {'action': 'copy_db', 'collection': None}
        try:
            with self.assertRaises(ContinuePropagation):
                await check_db_TEMP.receive_new_url(None, _message('/start', ['start']))
        finally:
            check_db_TEMP.PENDING.clear()

    async def test_index_helper_releases_ordinary_admin_text(self):
        with self.assertRaises(ContinuePropagation):
            await index.auto_index(None, _message('Hello'))

    async def test_channel_forward_uses_new_origin_fields_without_deprecation_warnings(self):
        channel = Chat(id=-100123, type=enums.ChatType.CHANNEL, username='films', title='Films')
        msg = _message('Original caption')
        msg.forward_origin = MessageOriginChannel(chat=channel, message_id=123)
        msg.reply = AsyncMock()
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=channel), send_message=AsyncMock())
        with self.assertNoLogs(level='WARNING'):
            await index.auto_index(bot, msg)
        bot.get_chat.assert_awaited_once_with('films')
        msg.reply.assert_not_awaited()
        self.assertEqual(bot.send_message.await_args.args[0], msg.chat.id)
        self.assertIn('Total Messages: <code>123</code>', bot.send_message.await_args.args[1])
        self.assertNotIn('reply_to_message_id', bot.send_message.await_args.kwargs)
        buttons = bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard
        self.assertEqual(buttons[0][0].callback_data, 'index#yes#films#123#0')

    async def test_private_channel_forward_uses_chat_id_and_missing_id_is_reported(self):
        channel = Chat(id=-100123, type=enums.ChatType.CHANNEL, title='Private')
        msg = _message(None)
        msg.forward_origin = MessageOriginChannel(chat=channel, message_id=44)
        msg.reply = AsyncMock()
        bot = SimpleNamespace(get_chat=AsyncMock(return_value=channel), send_message=AsyncMock())
        await index.auto_index(bot, msg)
        bot.get_chat.assert_awaited_once_with(-100123)
        self.assertEqual(bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data,
                         'index#yes#-100123#44#0')
        msg.forward_origin = MessageOriginChannel(chat=channel, message_id=None)
        await index.auto_index(bot, msg)
        self.assertIn('message ID is unavailable', msg.reply.await_args.args[0])
        self.assertEqual(bot.get_chat.await_count, 1)

    async def test_hidden_sender_forward_is_not_mistaken_for_a_channel(self):
        msg = _message('Text from hidden sender')
        msg.forward_origin = MessageOriginHiddenUser(sender_user_name='Someone')
        with self.assertRaises(ContinuePropagation):
            await index.auto_index(None, msg)

    async def test_search_helper_releases_invalid_search_text(self):
        with self.assertRaises(ContinuePropagation):
            await filter_plugin.pm_search(None, _message('/start', ['start']))


class AdminStartRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_survives_earlier_admin_text_handlers(self):
        client = Bot()
        client.load_plugins()
        client.me = SimpleNamespace(id=1, username='testbot', first_name='Bot', mention='@testbot')
        temp.U_NAME = 'testbot'

        message = _message('/start', ['start'])
        message.reply = AsyncMock()

        fake_db = SimpleNamespace(
            is_user_exist=AsyncMock(return_value=True),
            add_user=AsyncMock(),
            get_chat=AsyncMock(return_value=True),
        )
        with patch.object(commands, 'db', fake_db):
            for handler in client.dispatcher.groups[0]:
                if not isinstance(handler, MessageHandler):
                    continue
                if not await handler.check(client, message):
                    continue
                try:
                    await handler.callback(client, message)
                except ContinuePropagation:
                    continue
                break

        self.assertEqual(message.reply.await_count, 1)


class NonAdminStartTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_denies_before_registration_or_file_delivery(self):
        client = SimpleNamespace(send_cached_media=AsyncMock(), send_message=AsyncMock())
        fake_db = SimpleNamespace(is_user_exist=AsyncMock(), get_chat=AsyncMock(), add_user=AsyncMock())
        with patch.object(commands, 'ADMINS', [1]), patch.object(commands, 'db', fake_db), \
                patch.object(commands, 'get_file_details', AsyncMock()) as lookup:
            for kind, argument in ((enums.ChatType.PRIVATE, None),
                                   (enums.ChatType.PRIVATE, 'file_5_a'),
                                   (enums.ChatType.GROUP, None),
                                   (enums.ChatType.SUPERGROUP, None)):
                message = SimpleNamespace(chat=SimpleNamespace(id=9, type=kind),
                                          from_user=SimpleNamespace(id=9),
                                          command=['start'] + ([argument] if argument else []),
                                          reply=AsyncMock())
                await commands.start(client, message)
                message.reply.assert_awaited_once_with('❌ Access denied.')
            fake_db.is_user_exist.assert_not_awaited()
            fake_db.get_chat.assert_not_awaited()
            fake_db.add_user.assert_not_awaited()
            lookup.assert_not_awaited()
            client.send_cached_media.assert_not_awaited()
            client.send_message.assert_not_awaited()

    async def test_nonadmin_start_reaches_handler_in_plugin_dispatch_order(self):
        client = Bot()
        client.load_plugins()
        client.me = SimpleNamespace(id=1, username='testbot', first_name='Bot', mention='@testbot')
        message = _message('/start', ['start'])
        message.from_user.id = 9
        message.reply = AsyncMock()
        with patch.object(commands, 'ADMINS', [1]):
            for handler in client.dispatcher.groups[0]:
                if not isinstance(handler, MessageHandler) or not await handler.check(client, message):
                    continue
                try:
                    await handler.callback(client, message)
                except ContinuePropagation:
                    continue
                break
        message.reply.assert_awaited_once_with('❌ Access denied.')

    async def test_banned_nonadmin_start_is_denied_and_other_messages_remain_blocked(self):
        client = SimpleNamespace(me=SimpleNamespace(username='testbot'))
        message = _message('/start file_5_a', ['start', 'file_5_a'])
        message.from_user.id = 9
        message.reply = AsyncMock()
        with patch('bot.ADMINS', [1]), patch.object(temp, 'BANNED_USERS', {9}), \
                patch.object(temp, 'BANNED_CHATS', set()):
            with self.assertRaises(StopPropagation):
                await ban_check_middleware(client, message)
            message.reply.assert_awaited_once_with('❌ Access denied.')
            message.text = 'hello'
            message.reply.reset_mock()
            with self.assertRaises(StopPropagation):
                await ban_check_middleware(client, message)
            message.reply.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
