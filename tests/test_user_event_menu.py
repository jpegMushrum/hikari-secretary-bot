import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText

from app.handlers.registrations import RegistrationHandlers
from app.keyboards import user_menu_keyboard
from app.backend import BackendError
from app.workers.scheduler import SchedulerWorker


class UserEventMenuTests(unittest.TestCase):
    @staticmethod
    def _callback(user_id: int = 200):
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private"),
            answer=AsyncMock(),
            edit_text=AsyncMock(),
        )
        return SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            message=message,
            data="available_events",
            answer=AsyncMock(),
        )

    def test_user_menu_contains_event_registration_button(self):
        markup = user_menu_keyboard()
        button = markup.inline_keyboard[0][0]
        self.assertEqual(button.text, "📅 Ближайшие мероприятия")
        self.assertEqual(button.callback_data, "my_events")
        self.assertEqual(len(markup.inline_keyboard), 3)
        feedback_button = markup.inline_keyboard[1][0]
        self.assertEqual(feedback_button.text, "💬 Оставить обратную связь")
        self.assertEqual(feedback_button.callback_data, "feedback_manual")
        profile_button = markup.inline_keyboard[2][0]
        self.assertEqual(profile_button.text, "👤 Мой профиль")
        self.assertEqual(profile_button.callback_data, "profile_settings")

    def test_upcoming_events_show_registration_status_and_matching_action(self):
        context = SimpleNamespace(
            settings=SimpleNamespace(
                timezone=ZoneInfo("Europe/Moscow"),
                timezone_name="Europe/Moscow",
            ),
            db=SimpleNamespace(
                upcoming_events=AsyncMock(return_value=[{
                    "registered": False,
                    "post_id": 7,
                    "title": "Японский разговорный клуб",
                    "announcement_url": "https://t.me/club/42",
                    "text": "Японский разговорный клуб",
                    "starts_at": "2026-09-26T13:30:00+00:00",
                    "ends_at": "2026-09-26T15:30:00+00:00",
                }, {
                    "post_id": 8,
                    "title": "Встреча",
                    "starts_at": "2026-10-26T13:30:00+00:00",
                    "registered": True,
                    "reminders_enabled": False,
                }]),
            ),
        )
        handlers = RegistrationHandlers(context, None)
        callback = self._callback()

        asyncio.run(handlers.show_my_events(callback))

        callback.message.answer.assert_not_awaited()
        event_call = callback.message.edit_text.await_args
        self.assertIn("Японский разговорный клуб", event_call.args[0])
        self.assertIn("Запись открыта", event_call.args[0])
        self.assertIn("Вы зарегистрированы", event_call.args[0])
        self.assertNotIn("Страница", event_call.args[0])
        rows = event_call.kwargs["reply_markup"].inline_keyboard
        button, announcement = rows[0]
        self.assertEqual((announcement.text, announcement.url), ("Анонс", "https://t.me/club/42"))
        self.assertEqual(len(rows[1]), 1)
        self.assertEqual(button.callback_data, "register_event:7")
        callbacks = [
            button.callback_data
            for row in event_call.kwargs["reply_markup"].inline_keyboard
            for button in row
            if button.callback_data
        ]
        self.assertNotIn("noop", callbacks)
        self.assertIn("manage:8", callbacks)
        self.assertFalse(any(item.startswith("unregister:") for item in callbacks))
        self.assertFalse(any(item.startswith("available_events_page:") for item in callbacks))
        callback.answer.assert_awaited_once()

    def test_registration_management_actions_and_reminder_updates(self):
        event = {
            "post_id": 8,
            "title": "Встреча",
            "starts_at": (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
            "registered": True,
            "reminders_enabled": False,
        }
        db = SimpleNamespace(upcoming_events=AsyncMock(return_value=[event]), update_reminder=AsyncMock(return_value=True))
        context = SimpleNamespace(
            settings=SimpleNamespace(timezone=timezone.utc, timezone_name="UTC", reminder_options_minutes=(60, 1440)),
            db=db,
        )
        handlers = RegistrationHandlers(context, None)
        callback = self._callback()
        callback.data = "manage:8"
        asyncio.run(handlers.manage_registration(callback))
        buttons = callback.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([row[0].callback_data for row in buttons],
                         ["edit_reminder:8", "unregister:8:list", "my_events"])
        callback.data = "my_events"
        asyncio.run(handlers.show_my_events(callback))
        self.assertIn("Ближайшие мероприятия", callback.message.edit_text.await_args.args[0])
        callback.message.answer.assert_not_awaited()
        callback.data = "edit_reminder:8"
        asyncio.run(handlers.edit_reminder(callback))
        buttons = callback.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([row[0].callback_data for row in buttons],
                         ["update_reminder:8:60", "update_reminder:8:0", "manage:8"])
        callback.data = "update_reminder:8:1440"
        asyncio.run(handlers.update_reminder(callback))
        db.update_reminder.assert_not_awaited()
        for minutes in (60, 0):
            callback.data = f"update_reminder:8:{minutes}"
            asyncio.run(handlers.update_reminder(callback))
            db.update_reminder.assert_awaited_with(200, 8, minutes or None)
        db.update_reminder.reset_mock()
        event["registered"] = False
        asyncio.run(handlers.update_reminder(callback))
        db.update_reminder.assert_not_awaited()
        callback.answer.assert_awaited_with("Запись уже недоступна.", show_alert=True)

    def test_registration_from_menu_uses_existing_flow(self):
        handlers = object.__new__(RegistrationHandlers)
        handlers.begin_registration = AsyncMock()
        callback = self._callback(user_id=201)
        callback.data = "register_event:9"

        asyncio.run(handlers.register_from_menu(callback))

        handlers.begin_registration.assert_awaited_once_with(
            callback.from_user, callback.message.answer, 9
        )
        callback.answer.assert_awaited_once()

    def test_complete_profile_goes_directly_to_reminder_choice(self):
        starts_at = datetime.now(timezone.utc) + timedelta(hours=4)
        db = SimpleNamespace(
            profile_edit_flow=AsyncMock(return_value=None),
            upcoming_events=AsyncMock(return_value=[{
                "post_id": 9,
                "registered": False,
                "title": "Клуб",
                "text": "Пост",
                "starts_at": starts_at.isoformat(),
            }]),
            feedback_flow=AsyncMock(return_value=None),
            profile=AsyncMock(return_value={
                "full_name": "Иван Иванов",
                "is_russian_citizen": 1,
                "is_itmo_student": 1,
            }),
            update_telegram_identity=AsyncMock(),
            begin_registration_flow=AsyncMock(),
        )
        context = SimpleNamespace(
            db=db,
            settings=SimpleNamespace(reminder_options_minutes=(60, 120), timezone=timezone.utc, timezone_name="UTC"),
        )
        handlers = RegistrationHandlers(context, None)
        user = SimpleNamespace(
            id=201, username="ivan", first_name="Иван", last_name="Иванов"
        )
        send = AsyncMock()

        asyncio.run(handlers.begin_registration(user, send, 9))

        db.begin_registration_flow.assert_awaited_once_with(201, 9, "reminder")
        text = send.await_args.args[0]
        self.assertIn("Когда вам напомнить", text)
        callbacks = [
            row[0].callback_data
            for row in send.await_args.kwargs["reply_markup"].inline_keyboard
        ]
        self.assertEqual(callbacks, ["reminder:9:60", "reminder:9:120", "reminder:9:0"])

    def test_citizenship_answer_is_saved_to_profile(self):
        db = SimpleNamespace(
            upcoming_events=AsyncMock(return_value=[{"post_id": 7, "registered": False}]),
            registration_flow=AsyncMock(return_value={
                "post_id": 7,
                "stage": "citizenship",
            }),
            update_registration_flow=AsyncMock(),
            update_profile_answers=AsyncMock(),
        )
        handlers = RegistrationHandlers(SimpleNamespace(db=db), None)
        callback = self._callback(user_id=201)
        callback.data = "registration_answer:7:citizenship:1"
        callback.message.edit_text = AsyncMock()

        asyncio.run(handlers.answer_registration_question(callback))

        db.update_profile_answers.assert_awaited_once_with(
            201, is_russian_citizen=True
        )
        db.update_registration_flow.assert_awaited_once_with(201, "itmo_student")
        self.assertIn(
            "студент/сотрудник ИТМО", callback.message.edit_text.await_args.args[0]
        )

    def test_closed_event_signup_does_not_change_profile(self):
        flow = {"post_id": 7, "stage": "full_name"}
        db = SimpleNamespace(
            registration_flow=AsyncMock(return_value=flow),
            upcoming_events=AsyncMock(return_value=[]),
            delete_registration_flow=AsyncMock(),
            update_profile_answers=AsyncMock(),
            save_profile=AsyncMock(),
        )
        handlers = RegistrationHandlers(SimpleNamespace(db=db), None)
        callback = self._callback(user_id=201)
        message = SimpleNamespace(from_user=callback.from_user, text="Новое имя", answer=AsyncMock())
        asyncio.run(handlers._continue_profile(message, flow))
        db.save_profile.assert_not_awaited()
        db.delete_registration_flow.assert_awaited_with(201, 7, "full_name")
        for field in ("citizenship", "itmo_student"):
            flow["stage"] = field
            callback.data = f"registration_answer:7:{field}:1"
            asyncio.run(handlers.answer_registration_question(callback))
            db.delete_registration_flow.assert_awaited_with(201, 7, field)
        db.update_profile_answers.assert_not_awaited()

    def test_profile_answers_are_saved_without_an_event(self):
        db = SimpleNamespace(
            profile_edit_flow=AsyncMock(return_value={"stage": "citizenship"}),
            update_profile_answers=AsyncMock(),
            update_profile_edit=AsyncMock(),
        )
        handlers = RegistrationHandlers(SimpleNamespace(db=db), None)
        callback = self._callback(user_id=201)
        callback.data = "profile_answer:citizenship:0"
        callback.message.edit_text = AsyncMock()

        asyncio.run(handlers.answer_profile_question(callback))

        db.update_profile_answers.assert_awaited_once_with(
            201, is_russian_citizen=False
        )
        db.update_profile_edit.assert_awaited_once_with(201, "itmo_student")
        self.assertIn(
            "студент/сотрудник ИТМО", callback.message.edit_text.await_args.args[0]
        )

    def test_reminder_choice_completes_registration_with_questionnaire(self):
        starts_at = datetime.now(timezone.utc) + timedelta(hours=4)
        flow = {
            "post_id": 7,
            "stage": "reminder",
        }
        db = SimpleNamespace(
            registration_flow=AsyncMock(return_value=flow),
            upcoming_events=AsyncMock(return_value=[{
                "post_id": 7,
                "registered": False,
                "title": "Клуб",
                "text": "Пост",
                "starts_at": starts_at.isoformat(),
            }]),
            profile=AsyncMock(return_value={
                "is_russian_citizen": 1,
                "is_itmo_student": 0,
            }),
            register=AsyncMock(return_value={"registered": True}),
            delete_registration_flow=AsyncMock(),
        )
        context = SimpleNamespace(
            db=db,
            settings=SimpleNamespace(reminder_options_minutes=(60, 120), timezone=timezone.utc, timezone_name="UTC"),
        )
        handlers = RegistrationHandlers(context, None)
        callback = self._callback(user_id=201)
        callback.data = "reminder:7:120"
        callback.message.edit_text = AsyncMock()

        asyncio.run(handlers.choose_reminder(callback))

        db.register.assert_awaited_once_with(201, 7, 120)
        db.delete_registration_flow.assert_awaited_once_with(201, 7, "reminder")
        self.assertIn("Вы зарегистрированы", callback.message.edit_text.await_args.args[0])
        buttons = callback.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([row[0].callback_data for row in buttons], ["manage:7"])
        callback.message.answer.assert_not_awaited()

        db.register.return_value = {
            "registered": True, "first_visit_admin_username": "club_admin",
        }
        callback.message.edit_text.side_effect = TelegramBadRequest(
            method=EditMessageText(text="confirmation"), message="Bad Request: message is not modified",
        )
        asyncio.run(handlers.choose_reminder(callback))
        callback.message.answer.assert_awaited_once_with(
            "Перед первой встречей обязательно напишите администратору @club_admin в личные сообщения. "
            "Для оформления пропуска понадобятся ваши персональные данные.\n\n"
            "В дальнейшем при записи на встречу регистрация пройдёт автоматически. Повторно писать администратору не нужно.", parse_mode=None,
        )

    def test_backend_rejects_elapsed_interval_but_registration_can_continue(self):
        event = {"post_id": 7, "registered": False, "starts_at": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()}
        db = SimpleNamespace(
            registration_flow=AsyncMock(return_value={"post_id": 7, "stage": "reminder"}),
            upcoming_events=AsyncMock(return_value=[event]),
            profile=AsyncMock(return_value={"is_russian_citizen": True, "is_itmo_student": True}),
            register=AsyncMock(side_effect=BackendError(400, "invalid_reminder")),
            delete_registration_flow=AsyncMock(),
        )
        handlers = RegistrationHandlers(SimpleNamespace(db=db, settings=SimpleNamespace(reminder_options_minutes=(60, 120))), None)
        callback = self._callback()
        callback.data = "reminder:7:120"
        asyncio.run(handlers.choose_reminder(callback))
        buttons = callback.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([row[0].callback_data for row in buttons], ["reminder:7:60", "reminder:7:0"])
        db.delete_registration_flow.assert_not_awaited()

    def test_closed_event_does_not_start_registration_and_releases_existing_prompt(self):
        db = SimpleNamespace(
            registration_flow=AsyncMock(return_value={"post_id": 7, "stage": "reminder"}),
            upcoming_events=AsyncMock(return_value=[]),
            delete_registration_flow=AsyncMock(return_value=True),
            begin_registration_flow=AsyncMock(), profile_edit_flow=AsyncMock(return_value=None),
            feedback_flow=AsyncMock(return_value=None),
        )
        handlers = RegistrationHandlers(SimpleNamespace(db=db, settings=SimpleNamespace(reminder_options_minutes=(60,))), None)
        callback = self._callback()
        asyncio.run(handlers.begin_registration(callback.from_user, callback.message.answer, 7))
        db.begin_registration_flow.assert_not_awaited()
        callback.data = "reminder:7:0"
        asyncio.run(handlers.choose_reminder(callback))
        db.delete_registration_flow.assert_awaited_once_with(200, 7, "reminder")
        self.assertIn("закрыта", callback.message.edit_text.await_args.args[0])
        db.registration_flow.return_value = {"post_id": 8, "stage": "reminder"}
        db.delete_registration_flow.reset_mock()
        asyncio.run(handlers.choose_reminder(callback))
        db.delete_registration_flow.assert_not_awaited()

    def test_large_imported_list_has_action_for_each_event_across_pages(self):
        events = [
            {"post_id": index, "registered": index % 2 == 0, "title": "会" * 160,
             "starts_at": "2026-12-01T12:00:00Z", "reminders_enabled": False}
            for index in range(1, 14)
        ]
        context = SimpleNamespace(db=SimpleNamespace(upcoming_events=AsyncMock(return_value=events)),
                                  settings=SimpleNamespace(timezone=timezone.utc, timezone_name="UTC"))
        handlers = RegistrationHandlers(context, None)
        callback = self._callback()
        callback.data = "my_events_page:1"
        asyncio.run(handlers.paginate_my_events(callback))
        call = callback.message.edit_text.await_args
        self.assertIn("11.", call.args[0])
        self.assertNotIn("10.", call.args[0])
        self.assertIn("Вы зарегистрированы", call.args[0])
        actions = [button.callback_data for row in call.kwargs["reply_markup"].inline_keyboard for button in row]
        self.assertEqual(actions[:3], ["register_event:11", "manage:12", "register_event:13"])
        self.assertIn("my_events_page:0", actions)

    def test_reminder_changed_after_fetch_is_skipped_before_sending(self):
        db = SimpleNamespace(
            due_reminders=AsyncMock(return_value=[{"post_id": 7, "user_id": 200, "reminder_offset_minutes": 60}]),
            upcoming_events=AsyncMock(return_value=[{"post_id": 7, "registered": True, "reminders_enabled": True, "reminder_offset_minutes": 30}]),
            mark_reminder_sent=AsyncMock(),
        )
        context = SimpleNamespace(db=db, bot=SimpleNamespace(send_message=AsyncMock()))
        asyncio.run(SchedulerWorker(context)._send_due_reminders())
        context.bot.send_message.assert_not_awaited()
        db.mark_reminder_sent.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
