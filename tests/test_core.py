import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram import Router

from app.access import AdminAccess
from app.bot import SecretaryBot
from app.handlers.core import CoreHandlers
from app.keyboards import admin_menu_keyboard, queue_cancel_keyboard
from app.miniapp_menu import PersonalMenus
from app.runtime import RuntimeState


class CoreHandlersTests(unittest.TestCase):
    def _context(self, *admin_ids: int) -> SimpleNamespace:
        folder = self.enterContext(tempfile.TemporaryDirectory())
        return SimpleNamespace(
            settings=SimpleNamespace(media_dir=Path(folder) / "media", miniapp_url=None, local_miniapp_url=None),
            db=SimpleNamespace(pending_posts_limit_reached=AsyncMock(return_value=False),
                               administrator_ids=AsyncMock(return_value=frozenset(admin_ids))),
            state=RuntimeState(),
        )

    @staticmethod
    def _callback(user_id: int) -> SimpleNamespace:
        return SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            message=SimpleNamespace(
                chat=SimpleNamespace(id=user_id, type="private"),
                answer=AsyncMock(),
                edit_text=AsyncMock(),
            ),
            data="show_user_interface",
            answer=AsyncMock(),
        )

    def test_admin_can_open_user_interface(self) -> None:
        context = self._context(100)
        handlers = CoreHandlers(context, AdminAccess(context), SimpleNamespace())
        callback = self._callback(100)

        asyncio.run(handlers.show_user_interface(callback))

        callback.message.edit_text.assert_awaited_once()
        markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual(
            markup.inline_keyboard[0][0].callback_data,
            "my_events",
        )
        callback.answer.assert_awaited_once_with()

    def test_user_home_uses_club_welcome_message(self) -> None:
        context = self._context(100)
        handlers = CoreHandlers(context, AdminAccess(context), SimpleNamespace())
        send = AsyncMock()

        asyncio.run(handlers._send_user_home(send, False))

        self.assertEqual(
            send.await_args.args[0],
            "Привет, я хикари секретарь\n\n"
            "Тут ты можешь записаться на встречи клуба и получать напоминалки",
        )

    def test_admin_menu_exposes_primary_actions(self) -> None:
        home = admin_menu_keyboard(False)
        buttons = [button for row in home.inline_keyboard for button in row]
        self.assertEqual([button.callback_data for button in buttons], [
            "admin_new_post", "admin_registrations", "admin_queue", "show_user_interface",
        ])
        self.assertIn("Очередь публикаций", buttons[2].text)
        queue = queue_cancel_keyboard(12)
        self.assertEqual([button.callback_data for row in queue.inline_keyboard for button in row],
                         ["cancel:12"])

    def test_publication_limit_keeps_button_but_changes_its_label(self) -> None:
        markup = admin_menu_keyboard(publication_limit_reached=True)
        button = markup.inline_keyboard[0][0]
        self.assertEqual(button.text, "Превышен лимит")
        self.assertEqual(button.callback_data, "admin_new_post")

    def test_retired_controls_only_acknowledge_old_messages(self) -> None:
        context = self._context(100)
        handlers = CoreHandlers(context, AdminAccess(context), SimpleNamespace())
        router = Router()
        handlers.register(router)
        for action in ("ai_publish", "ai_queue_regenerate:7", "admin_ai_menu",
                       "admin_feedback_page:0", "admin_statistics", "admin_events_page:past:1"):
            with self.subTest(action=action):
                callback = self._callback(100)
                callback.data = action
                asyncio.run(router.propagate_event("callback_query", callback))
                callback.answer.assert_awaited_once_with("Эта кнопка устарела. Откройте /start.", show_alert=True)
                callback.message.edit_text.assert_not_awaited()
        context.db.pending_posts_limit_reached.assert_not_awaited()

    def test_user_cannot_open_admin_user_interface_button(self) -> None:
        context = self._context(100)
        handlers = CoreHandlers(context, AdminAccess(context), SimpleNamespace())
        callback = self._callback(200)

        asyncio.run(handlers.show_user_interface(callback))

        callback.message.answer.assert_not_awaited()
        callback.answer.assert_awaited_once_with("Доступ запрещён", show_alert=True)


class TelegramMenuTests(unittest.TestCase):
    def test_command_menu_contains_start_for_users_and_admins(self) -> None:
        bot = SimpleNamespace(
            set_my_commands=AsyncMock(),
            set_chat_menu_button=AsyncMock(),
        )
        secretary = object.__new__(SecretaryBot)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        secretary.context = SimpleNamespace(
            bot=bot,
            settings=SimpleNamespace(media_dir=Path(folder) / "media"),
            state=RuntimeState(), db=SimpleNamespace(administrator_ids=AsyncMock(return_value={100})),
        )
        secretary.menus = PersonalMenus(secretary.context, AdminAccess(secretary.context))

        asyncio.run(secretary._configure_telegram_menu())

        self.assertEqual(bot.set_my_commands.await_count, 2)
        commands = {
            command.command
            for call in bot.set_my_commands.await_args_list
            for command in call.args[0]
        }
        self.assertIn("queue", commands)
        self.assertIn("registrations", commands)
        self.assertNotIn("statistics", commands)
        self.assertNotIn("feedback", commands)
        for call in bot.set_my_commands.await_args_list:
            self.assertEqual(call.args[0][0].command, "start")
        self.assertEqual(bot.set_chat_menu_button.await_count, 2)
        self.assertEqual(bot.set_chat_menu_button.await_args.kwargs['menu_button'].type, 'commands')


if __name__ == "__main__":
    unittest.main()
