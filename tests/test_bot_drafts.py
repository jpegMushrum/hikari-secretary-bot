import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageReplyMarkup
from app.backend import BackendError
from app.runtime import RuntimeState

from app.handlers.publications import PublicationHandlers
from app.publishers import send_publication_content


class DraftDisplayTests(unittest.TestCase):
    def setUp(self):
        self.post = {
            "id": 42,
            "status": "draft",
            "deliveries": [],
            "text": "Лекция",
            "entities": [{"type": "bold", "offset": 0, "length": 6}],
            "media_paths": [],
            "rich_message": None,
            "event": None,
        }
        self.bot = AsyncMock()
        self.context = SimpleNamespace(
            db=SimpleNamespace(
                post=AsyncMock(return_value=self.post),
                active_events_limit_reached=AsyncMock(return_value=False),
            ),
            settings=SimpleNamespace(targets=(), timezone=ZoneInfo("Europe/Moscow")),
            bot=self.bot,
        )
        self.handlers = PublicationHandlers(
            self.context, SimpleNamespace(guard_callback=AsyncMock(return_value=True))
        )
        self.callback = SimpleNamespace(
            data="draft_chat:42", answer=AsyncMock(), message=SimpleNamespace(
                chat=SimpleNamespace(id=100), message_id=1, edit_text=AsyncMock(), delete=AsyncMock()
            ),
        )

    def stay(self):
        asyncio.run(self.handlers.continue_in_chat(self.callback))

    def test_stay_in_chat_shows_formatted_text_then_event_controls(self):
        self.stay()
        preview, controls = self.bot.send_message.await_args_list
        self.assertEqual(preview.args, (100, "Лекция"))
        self.assertEqual(preview.kwargs["entities"][0].type, "bold")
        self.assertIn("создать мероприятие", controls.args[1])
        actions = {
            button.callback_data for row in controls.kwargs["reply_markup"].inline_keyboard
            for button in row
        }
        self.assertEqual(actions, {"mode:42:admin_dm", "event:42", "now:42", "schedule:42", "cancel:42"})
        self.callback.message.delete.assert_awaited_once()

    def test_private_draft_offers_send_to_me_without_public_targets(self):
        self.context.settings.targets = (SimpleNamespace(index=0, key="club", name="Клуб"),)
        self.post.update(delivery_mode="admin_dm", deliveries=[{"target_key": "admin_dm", "destination": "100"}])
        text, keyboard = asyncio.run(self.handlers._draft_controls(42, self.post, 100))
        buttons = {b.text: b.callback_data for row in keyboard.inline_keyboard for b in row}
        self.assertIn("личный чат", text)
        self.assertEqual(buttons["Отправить мне сейчас"], "dm_now:42")
        self.assertEqual(buttons["🕒 Запланировать"], "dm_schedule:42")
        self.assertEqual(buttons["Выбрать площадки"], "mode:42:separate")
        self.assertNotIn("target:42:0", buttons.values())

    def test_stale_private_send_never_retries_with_a_public_destination(self):
        self.callback.from_user = SimpleNamespace(id=100)
        self.callback.data = "dm_now:42"
        self.context.db.schedule = AsyncMock(side_effect=BackendError(409, "invalid_state"))
        asyncio.run(self.handlers.publish_now(self.callback))
        self.context.db.schedule.assert_awaited_once()
        self.assertEqual(self.context.db.schedule.await_args.kwargs, {"private_recipient_id": 100})
        self.assertIn("Проверьте получателя", self.callback.answer.await_args.args[0])

    def test_timed_private_send_checks_original_intent_after_draft_change(self):
        self.context.state = RuntimeState()
        self.callback.from_user = SimpleNamespace(id=100)
        self.callback.data = "dm_schedule:42"
        self.callback.message.answer = AsyncMock()
        self.context.settings.timezone_name = "Europe/Moscow"
        self.post["deliveries"] = [{"target_key": "admin_dm"}]
        self.context.db.pending_posts_limit_reached = AsyncMock(return_value=False)
        self.context.db.schedule = AsyncMock(side_effect=BackendError(409, "invalid_state"))
        asyncio.run(self.handlers.ask_schedule(self.callback))
        self.post["deliveries"] = [{"target_key": "public"}]
        message = SimpleNamespace(from_user=self.callback.from_user, chat=self.callback.message.chat,
                                  text="01.01.2099 12:00", answer=AsyncMock())
        asyncio.run(self.handlers._handle_schedule_time(message))
        self.context.db.schedule.assert_awaited_once()
        self.assertEqual(self.context.db.schedule.await_args.kwargs, {"private_recipient_id": 100})
        self.assertNotIn(100, self.context.state.awaiting_schedule)

    def test_stale_channel_button_refreshes_personal_draft_without_retry(self):
        self.callback.data = "now:42"
        self.post.update(delivery_mode="admin_dm", deliveries=[{"target_key": "admin_dm"}])
        self.context.db.schedule = AsyncMock(side_effect=BackendError(409, "invalid_state"))
        asyncio.run(self.handlers.publish_now(self.callback))
        self.context.db.schedule.assert_awaited_once()
        self.assertIn("Проверьте получателя", self.callback.answer.await_args.args[0])
        self.assertIn("личный чат", self.callback.message.edit_text.await_args.args[0])
        markup = self.callback.message.edit_text.await_args.kwargs["reply_markup"]
        actions = {b.text: b.callback_data for row in markup.inline_keyboard for b in row}
        self.assertEqual(actions["Выбрать меня получателем"], "mode:42:admin_dm")
        self.assertNotIn("Отправить мне сейчас", actions)

    def test_stay_in_chat_echoes_rich_message_before_settings(self):
        self.post["rich_message"] = {"blocks": [{"type": "heading", "text": "Лекция", "size": 2}]}
        self.stay()
        self.assertEqual([call[0] for call in self.bot.method_calls], ["send_rich_message", "send_message"])
        self.assertEqual(self.bot.send_rich_message.await_args.args[1].blocks[0].type, "heading")

    def test_preview_preserves_photo_and_album(self):
        for paths in (["photo.jpg"], ["one.jpg", "two.jpg"]):
            with self.subTest(paths=paths):
                self.bot.reset_mock()
                self.post["media_paths"] = paths
                self.bot.send_media_group.return_value = [SimpleNamespace(message_id=10)]
                self.stay()
                if len(paths) == 1:
                    photo = self.bot.send_photo.await_args
                    self.assertEqual(photo.args[1].path, paths[0])
                    self.assertEqual(photo.kwargs["caption"], "Лекция")
                else:
                    media = self.bot.send_media_group.await_args.args[1]
                    self.assertEqual([item.media.path for item in media], paths)

    def test_split_announcement_links_to_text_or_first_album_item(self):
        self.bot.send_message.return_value = SimpleNamespace(message_id=41)
        self.bot.send_photo.return_value = SimpleNamespace(message_id=42)
        self.bot.send_media_group.return_value = [SimpleNamespace(message_id=i) for i in (42, 43)]
        for paths, text, expected in [
            (["one.jpg"], "あ" * 1025, "41"),
            (["one.jpg", "two.jpg"], "Анонс", "41"),
            (["one.jpg", "two.jpg"], "", "42"),
        ]:
            with self.subTest(paths=paths, expected=expected):
                result = asyncio.run(send_publication_content(
                    self.bot, 100, text=text, entities=[], rich_message=None, media_paths=paths,
                ))
                self.assertEqual(result, expected)

    def test_closed_or_deleted_choice_does_not_post_preview(self):
        self.post["status"] = "scheduled"
        self.stay()
        self.callback.answer.assert_awaited_with("Черновик уже закрыт", show_alert=True)
        self.post["status"] = "draft"
        self.callback.message.edit_text.side_effect = TelegramBadRequest(
            method=EditMessageReplyMarkup(chat_id=100, message_id=1), message="message to edit not found"
        )
        self.stay()
        self.bot.send_message.assert_not_awaited()

    def test_preview_failure_leaves_choice_available_for_retry(self):
        self.bot.send_message.side_effect = RuntimeError("temporary failure")
        with self.assertRaisesRegex(RuntimeError, "temporary failure"):
            self.stay()
        self.callback.message.edit_text.assert_awaited_once()
        markup = self.callback.message.edit_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[-1][0].callback_data, "draft_chat:42")
        self.callback.message.delete.assert_not_awaited()
        self.callback.message.edit_text.side_effect = TelegramBadRequest(
            method=EditMessageReplyMarkup(chat_id=100, message_id=1), message="message is not modified"
        )
        self.bot.send_message.side_effect = None
        self.stay()
        self.callback.message.delete.assert_awaited_once()

    def test_missing_photo_still_opens_settings(self):
        self.post["media_paths"] = ["missing.jpg"]
        self.bot.send_photo.side_effect = FileNotFoundError("missing.jpg")
        self.stay()
        controls = self.callback.message.edit_text.await_args
        self.assertIn("Предпросмотр недоступен", controls.args[0])
        self.assertIn("schedule:42", [row[0].callback_data for row in controls.kwargs["reply_markup"].inline_keyboard])

    def test_concurrent_clicks_send_one_preview(self):
        async def double_click():
            started, release = asyncio.Event(), asyncio.Event()

            async def send_preview(*args, **kwargs):
                started.set()
                await release.wait()
                return SimpleNamespace(message_id=2)

            self.post["rich_message"] = {"blocks": [{"type": "paragraph", "text": "Лекция"}]}
            self.bot.send_rich_message.side_effect = send_preview
            first_click = asyncio.create_task(self.handlers.continue_in_chat(self.callback))
            await started.wait()
            await self.handlers.continue_in_chat(self.callback)
            release.set()
            await first_click

        asyncio.run(double_click())
        self.bot.send_rich_message.assert_awaited_once()
        self.bot.send_message.assert_awaited_once()

    def test_control_message_failure_falls_back_to_edit_without_another_preview(self):
        self.post["rich_message"] = {"blocks": [{"type": "paragraph", "text": "Лекция"}]}
        self.bot.send_message.side_effect = RuntimeError("temporary failure")
        self.callback.message.edit_text = AsyncMock()
        self.stay()
        self.bot.send_rich_message.assert_awaited_once()
        controls = self.callback.message.edit_text.await_args
        self.assertIn("Настройки поста #42", controls.args[0])
        self.assertIn("now:42", [row[0].callback_data for row in controls.kwargs["reply_markup"].inline_keyboard])
        self.callback.message.delete.assert_not_awaited()

    def test_settings_after_event_setup_do_not_repeat_rich_preview(self):
        self.post["rich_message"] = {"blocks": [{"type": "paragraph", "text": "Лекция"}]}
        asyncio.run(self.handlers.show_draft(100, 42))
        self.bot.send_rich_message.assert_not_awaited()
        self.bot.send_message.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
