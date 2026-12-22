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
from pyrogram.handlers import MessageHandler, CallbackQueryHandler
from pyrogram.types import Chat, Message
from bot import Bot, admin_message_guard, admin_callback_guard


class BotAdminGuardTests(unittest.IsolatedAsyncioTestCase):
    def message(self, text, uid=9, group=False):
        m = Message(id=1, chat=Chat(id=-1005 if group else 9,
                    type=enums.ChatType.GROUP if group else enums.ChatType.PRIVATE),
                    from_user=SimpleNamespace(id=uid, first_name='Test', is_bot=False),
                    text=text, outgoing=False)
        m.reply = AsyncMock()
        return m

    async def test_guard_is_registered_before_plugin_handlers(self):
        client = Bot()
        client.load_plugins()
        self.assertTrue(any(isinstance(h, MessageHandler) and h.callback is admin_message_guard
                            for h in client.dispatcher.groups[-2]))
        self.assertTrue(any(isinstance(h, CallbackQueryHandler) and h.callback is admin_callback_guard
                            for h in client.dispatcher.groups[-2]))
        self.assertEqual(min(client.dispatcher.groups), -2)

    async def test_admin_passes_nonadmin_messages_stop_before_plugins(self):
        client = SimpleNamespace(me=SimpleNamespace(username='testbot'))
        with patch('bot.ADMINS', [1]):
            await admin_message_guard(client, self.message('/link', uid=1))
            for text in ('hello', '/link', '/id', '/start', '/start file_5_a'):
                for group in (False, True):
                    message = self.message(text, group=group)
                    with self.assertRaises(StopPropagation):
                        await admin_message_guard(client, message)
                    if text.startswith('/start'):
                        message.reply.assert_awaited_once_with('❌ Access denied.')
                    else:
                        message.reply.assert_not_awaited()

    async def test_old_callbacks_are_denied_without_touching_payload(self):
        with patch('bot.ADMINS', [1]):
            for data in ('stream#file', 'grp#1', 'set_toggle_x', 'nav_1', 'help'):
                q = SimpleNamespace(from_user=SimpleNamespace(id=9), data=data, answer=AsyncMock())
                with self.assertRaises(StopPropagation):
                    await admin_callback_guard(None, q)
                q.answer.assert_awaited_once_with('❌ Access denied.', show_alert=True)
            q = SimpleNamespace(from_user=SimpleNamespace(id=1), answer=AsyncMock())
            await admin_callback_guard(None, q)
            q.answer.assert_not_awaited()

    async def test_failed_denial_reply_does_not_allow_plugin_processing(self):
        client = SimpleNamespace(me=SimpleNamespace(username='testbot'))
        message = self.message('/start')
        message.reply.side_effect = RuntimeError('blocked')
        with patch('bot.ADMINS', [1]), self.assertLogs('bot', level='WARNING'):
            with self.assertRaises(StopPropagation):
                await admin_message_guard(client, message)
