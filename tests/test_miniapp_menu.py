import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SetChatMenuButton

from app.access import AdminAccess
from app.backend import BackendError
from app.handlers.core import CoreHandlers
from app.miniapp_menu import PersonalMenus, club_menu, set_personal_menu
from app.runtime import AppContext


class MiniappMenuTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = folder / "miniapp-menu-admins.json"
        self.settings = SimpleNamespace(miniapp_url="https://club.example:8443", media_dir=folder / "media")
        self.bot = AsyncMock()
        self.db = SimpleNamespace(administrator_ids=AsyncMock(return_value={1}),
                                  pending_posts_limit_reached=AsyncMock(return_value=False))
        self.context = AppContext(self.settings, self.bot, self.db)
        self.access = AdminAccess(self.context)

    async def test_start_refreshes_menu_without_breaking_registration_link(self):
        registrations = SimpleNamespace(begin_registration=AsyncMock())
        handler = CoreHandlers(self.context, self.access, registrations)
        message = SimpleNamespace(from_user=SimpleNamespace(id=2), chat=SimpleNamespace(type="private"),
                                  text="/start event_42", answer=AsyncMock())
        await handler.start(message)
        self.assertEqual(self.bot.set_chat_menu_button.await_args.kwargs["menu_button"].type, "default")
        self.assertEqual(self.bot.delete_my_commands.await_args.kwargs["scope"].chat_id, 2)
        registrations.begin_registration.assert_awaited_once_with(message.from_user, message.answer, 42)
        self.db.administrator_ids.assert_awaited_once()

    async def test_start_switches_roles_and_falls_back_to_participant_on_error(self):
        handler = CoreHandlers(self.context, self.access, SimpleNamespace())
        message = SimpleNamespace(from_user=SimpleNamespace(id=1), chat=SimpleNamespace(type="private"),
                                  text="/start", answer=AsyncMock())
        self.db.administrator_ids.side_effect = [{1}, BackendError(503, "unavailable"), {2}]
        await handler.start(message)
        self.assertIn("Панель администратора", message.answer.await_args.args[0])
        self.assertEqual(json.loads(self.registry.read_text()), [1])
        await handler.start(message)
        self.assertIn("Привет", message.answer.await_args.args[0])
        self.assertEqual(json.loads(self.registry.read_text()), [1])
        await handler.start(message)
        self.assertIn("Привет", message.answer.await_args.args[0])
        self.assertEqual(json.loads(self.registry.read_text()), [])
        self.db.pending_posts_limit_reached.assert_awaited_once()
        self.assertEqual(self.db.administrator_ids.await_count, 3)

    async def test_each_role_opens_its_own_events_page_and_port_is_preserved(self):
        await set_personal_menu(self.bot, self.settings, 1, admin=True)
        args = self.bot.set_chat_menu_button.await_args.kwargs
        self.assertEqual(args["chat_id"], 1)
        self.assertEqual(args["menu_button"].web_app.url, "https://club.example:8443/admin/events")
        await set_personal_menu(self.bot, self.settings, 2, admin=False)
        self.assertEqual(self.bot.set_chat_menu_button.await_args.kwargs["menu_button"].type, "default")
        self.assertEqual(club_menu(self.settings).web_app.url, self.settings.miniapp_url + "/events")
        self.settings.miniapp_url = None
        await set_personal_menu(self.bot, self.settings, 1, admin=True)
        self.assertEqual(self.bot.set_chat_menu_button.await_args.kwargs["menu_button"].type, "commands")

    async def test_reconciles_changes_without_restart_or_repeating_telegram_writes(self):
        menus = PersonalMenus(self.context, self.access)
        await menus.reconcile()
        self.db.administrator_ids.return_value = {2}
        await menus.reconcile()
        await menus.reconcile()
        calls = [(c.kwargs["chat_id"], c.kwargs["menu_button"].type)
                 for c in self.bot.set_chat_menu_button.await_args_list]
        self.assertEqual(calls, [(1, "web_app"), (1, "default"), (2, "web_app")])
        self.assertEqual([c.kwargs["scope"].chat_id for c in self.bot.set_my_commands.await_args_list], [1, 2])
        self.assertEqual(self.bot.delete_my_commands.await_args.kwargs["scope"].chat_id, 1)
        self.assertEqual(json.loads(self.registry.read_text()), [2])

    async def test_slow_chat_does_not_block_another_start(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def set_button(*, chat_id, menu_button):
            if chat_id == 1:
                started.set()
                await release.wait()

        self.bot.set_chat_menu_button.side_effect = set_button
        self.db.administrator_ids.return_value = {1, 2}
        menus = PersonalMenus(self.context, self.access)
        task = asyncio.create_task(menus.reconcile())
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            self.db.administrator_ids.return_value = {1}
            self.assertFalse(await asyncio.wait_for(menus.refresh(2), timeout=1))
            self.bot.delete_my_commands.assert_awaited_once()
        finally:
            release.set()
            await task
        self.assertEqual(json.loads(self.registry.read_text()), [1])
        self.assertEqual(self.bot.set_chat_menu_button.await_args.kwargs["menu_button"].type, "default")

    async def test_removed_admin_commands_are_reset_on_restart_without_miniapp(self):
        self.settings.miniapp_url = None
        await PersonalMenus(self.context, self.access).reconcile()
        self.db.administrator_ids.return_value = {2}
        await PersonalMenus(self.context, self.access).reconcile()
        self.assertEqual(self.bot.delete_my_commands.await_args.kwargs["scope"].chat_id, 1)
        self.assertEqual(json.loads(self.registry.read_text()), [2])

    async def test_retries_failed_menu_reset_without_blocking_other_chats(self):
        self.registry.write_text("[2]")
        self.bot.set_chat_menu_button.side_effect = [
            TelegramBadRequest(method=SetChatMenuButton(), message="chat not found"), True, True,
        ]
        menus = PersonalMenus(self.context, self.access)
        await menus.reconcile()
        self.assertEqual(json.loads(self.registry.read_text()), [1, 2])
        self.assertEqual(self.bot.set_my_commands.await_args.kwargs["scope"].chat_id, 1)
        await menus.reconcile()
        self.assertEqual(json.loads(self.registry.read_text()), [1])
