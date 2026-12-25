import ast
import asyncio
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

for key, value in {
    'API_ID': '1', 'API_HASH': 'test', 'BOT_TOKEN': '1:test', 'ADMINS': '1',
    'LOG_CHANNEL': '-1001', 'BIN_CHANNEL': '-1002',
    'DATABASE_URL': 'mongodb://localhost:27017', 'URL': 'https://example.com',
}.items():
    os.environ.setdefault(key, value)

from pyrogram import Client, raw
from pyrogram.errors import FloodWait
from bot_commands import BOT_COMMANDS, sync_command_menu
from bot import Bot


class BotCommandTests(unittest.IsolatedAsyncioTestCase):
    def test_menu_covers_all_plugin_command_decorators(self):
        plugin_root = Path(__file__).resolve().parents[1] / 'plugins'
        found = set()
        for path in plugin_root.rglob('*.py'):
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    for call in ast.walk(decorator):
                        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                                and isinstance(call.func.value, ast.Name)
                                and call.func.value.id == 'filters' and call.func.attr == 'command'):
                            continue
                        value = ast.literal_eval(call.args[0])
                        found.update([value] if isinstance(value, str) else value)
        names = [name for name, _ in BOT_COMMANDS]
        self.assertEqual(set(names), found)
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual(len(names), 100)
        for name, description in BOT_COMMANDS:
            self.assertRegex(name, r'^[a-z0-9_]{1,32}$')
            self.assertTrue(1 <= len(description) <= 256)

    def test_removed_wipe_command_and_plugin_are_not_present(self):
        plugin_root = Path(__file__).resolve().parents[1] / 'plugins'
        self.assertNotIn('wipe_library', {name for name, _ in BOT_COMMANDS})
        self.assertFalse((plugin_root / 'temp' / 'wipe_library_TEMP.py').exists())
        for path in plugin_root.rglob('*.py'):
            self.assertNotIn('wipe_lib#', path.read_text(encoding='utf-8'), str(path))

    async def test_sync_sends_commands_to_default_scope(self):
        client = SimpleNamespace(set_bot_commands=AsyncMock(return_value=True))
        await sync_command_menu(client)
        client.set_bot_commands.assert_awaited_once()
        args, kwargs = client.set_bot_commands.await_args
        self.assertEqual(kwargs, {})
        self.assertEqual([(c.command, c.description) for c in args[0]], list(BOT_COMMANDS))

    async def test_pyrogram_serializes_default_scope_and_all_commands(self):
        class FakeClient:
            def __init__(self):
                self.invoke = AsyncMock(return_value=True)

            async def set_bot_commands(self, commands):
                return await Client.set_bot_commands(self, commands)

        client = FakeClient()
        await sync_command_menu(client)
        request = client.invoke.await_args.args[0]
        self.assertIsInstance(request, raw.functions.bots.SetBotCommands)
        self.assertIsInstance(request.scope, raw.types.BotCommandScopeDefault)
        self.assertEqual(request.lang_code, '')
        self.assertEqual([(c.command, c.description) for c in request.commands], list(BOT_COMMANDS))

    async def test_transient_error_and_unconfirmed_result_are_retried(self):
        client = SimpleNamespace(set_bot_commands=AsyncMock(side_effect=[OSError('offline'), False, True]))
        with patch('bot_commands.asyncio.sleep', AsyncMock()) as sleep:
            await sync_command_menu(client)
        self.assertEqual(client.set_bot_commands.await_count, 3)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [30, 60])

    async def test_floodwait_uses_telegram_delay(self):
        client = SimpleNamespace(set_bot_commands=AsyncMock(side_effect=[FloodWait(91), True]))
        with patch('bot_commands.asyncio.sleep', AsyncMock()) as sleep:
            await sync_command_menu(client)
        sleep.assert_awaited_once_with(91)
        self.assertEqual(client.set_bot_commands.await_count, 2)

    async def test_shutdown_cancels_pending_sync(self):
        entered = asyncio.Event()
        async def never_returns(_commands):
            entered.set()
            await asyncio.Event().wait()
        instance = Bot.__new__(Bot)
        instance._runner = None
        instance._delete_task = None
        instance.is_connected = False
        instance._command_menu_task = asyncio.create_task(
            sync_command_menu(SimpleNamespace(set_bot_commands=never_returns)))
        await entered.wait()
        task = instance._command_menu_task
        with patch('bot.stop_group_scan', AsyncMock()), patch('bot.Client.stop', AsyncMock()):
            await instance.stop()
        self.assertTrue(task.cancelled())
        self.assertIsNone(instance._command_menu_task)


if __name__ == '__main__':
    unittest.main()
