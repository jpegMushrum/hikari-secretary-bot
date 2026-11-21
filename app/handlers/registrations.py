from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message, User

from ..access import AdminAccess
from ..backend import BackendError
from ..contracts import EVENT_REGISTRATION_SORTS, PERSON_STATISTICS_SORTS
from ..formatting import format_local
from ..keyboards import (
    admin_feedback_detail_keyboard,
    admin_feedbacks_keyboard,
    admin_events_page_keyboard,
    admin_statistics_keyboard,
    binary_registration_keyboard,
    confirm_event_cancellation_keyboard,
    feedback_offer_keyboard,
    feedback_skip_keyboard,
    participants_keyboard,
    profile_answer_keyboard,
    profile_keyboard,
    manage_registration_keyboard,
    registration_actions_keyboard,
    reminder_choice_keyboard,
    user_events_keyboard,
    user_menu_keyboard,
)
from ..presentation import (
    admin_events_rich_message,
    event_title,
    feedback_detail_text,
    feedbacks_rich_message,
    people_statistics_rich_message,
    participants_rich_message,
    reminder_offset_label,
    telegram_identity_values,
)
from ..runtime import AppContext

log = logging.getLogger(__name__)


class RegistrationHandlers:
    def __init__(self, context: AppContext, access: AdminAccess):
        self.context = context
        self.access = access

    def register(self, router: Router) -> None:
        router.message.register(self.my_events, Command("events"))
        router.message.register(self.profile, Command("profile"))
        router.message.register(self.admin_registrations, Command("registrations"))
        router.message.register(self.admin_feedback, Command("feedback"))
        router.message.register(self.admin_statistics, Command("statistics"))
        router.callback_query.register(
            self.admin_registrations_button, F.data == "admin_registrations"
        )
        router.callback_query.register(self.choose_reminder, F.data.startswith("reminder:"))
        router.callback_query.register(
            self.answer_registration_question,
            F.data.startswith("registration_answer:"),
        )
        router.callback_query.register(self.show_my_events, F.data.in_({"my_events", "available_events"}))
        router.callback_query.register(
            self.paginate_my_events, F.data.startswith("available_events_page:")
        )
        router.callback_query.register(self.register_from_menu, F.data.startswith("register_event:"))
        router.callback_query.register(self.manage_registration, F.data.startswith("manage:"))
        router.callback_query.register(self.edit_reminder, F.data.startswith("edit_reminder:"))
        router.callback_query.register(self.update_reminder, F.data.startswith("update_reminder:"))
        # Refresh the card if an older message still has the retired profile shortcut.
        router.callback_query.register(self.manage_registration, F.data.startswith("edit_event_profile:"))
        router.callback_query.register(
            self.paginate_my_events, F.data.startswith("my_events_page:")
        )
        router.callback_query.register(self.show_profile, F.data == "profile_settings")
        router.callback_query.register(self.edit_profile, F.data == "edit_profile")
        router.callback_query.register(
            self.answer_profile_question, F.data.startswith("profile_answer:")
        )
        router.callback_query.register(self.manual_feedback, F.data == "feedback_manual")
        router.callback_query.register(self.toggle_feedback, F.data == "feedback_toggle")
        router.callback_query.register(self.answer_feedback_offer, F.data.startswith("feedback_offer:"))
        router.callback_query.register(self.skip_feedback, F.data == "feedback_skip")
        router.callback_query.register(self.unregister, F.data.startswith("unregister:"))
        router.callback_query.register(self.record_attendance, F.data.startswith("attendance:"))
        router.callback_query.register(self.show_participants, F.data.startswith("participants:"))
        router.callback_query.register(self.show_past_events, F.data == "past_events")
        router.callback_query.register(
            self.paginate_admin_events, F.data.startswith("admin_events_page:")
        )
        router.callback_query.register(self.ask_cancel_event, F.data.startswith("cancel_event:"))
        router.callback_query.register(
            self.confirm_cancel_event, F.data.startswith("confirm_cancel_event:")
        )
        router.callback_query.register(
            self.show_admin_feedback, F.data == "admin_feedback"
        )
        router.callback_query.register(
            self.show_admin_statistics, F.data == "admin_statistics"
        )
        router.callback_query.register(
            self.paginate_admin_feedback, F.data.startswith("admin_feedback_page:")
        )
        router.callback_query.register(
            self.show_feedback_detail, F.data.startswith("admin_feedback_item:")
        )
        router.callback_query.register(
            self.paginate_admin_statistics,
            F.data.startswith("admin_statistics:"),
        )
        router.callback_query.register(self.dismiss_cancel_event, F.data == "dismiss_cancel_event")
        router.callback_query.register(self.noop, F.data == "noop")

    async def my_events(self, message: Message) -> None:
        if not message.from_user or message.chat.type != "private":
            return
        await self._send_user_events(message.from_user.id, message.answer)

    async def show_my_events(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        await self._send_user_events(callback.from_user.id, callback.message.edit_text)
        await callback.answer()

    async def paginate_my_events(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        value = callback.data.rsplit(":", 1)[1]
        page = int(value) if value.isdigit() else 0
        await self._send_user_events(callback.from_user.id, callback.message.edit_text, page)
        await callback.answer()

    async def register_from_menu(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        post_id = int(callback.data.split(":")[1])
        await self.begin_registration(callback.from_user, callback.message.answer, post_id)
        await callback.answer()

    async def profile(self, message: Message) -> None:
        if not message.from_user or message.chat.type != "private":
            return
        await self.context.db.update_telegram_identity(
            message.from_user.id, *telegram_identity_values(message.from_user)
        )
        await self._send_profile(message.from_user.id, message.answer)

    async def show_profile(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        await self.context.db.update_telegram_identity(
            callback.from_user.id, *telegram_identity_values(callback.from_user)
        )
        await self._send_profile(callback.from_user.id, callback.message.edit_text)
        await callback.answer()

    async def _send_profile(self, user_id: int, send) -> None:
        profile = await self.context.db.profile(user_id)
        if not profile:
            text = "👤 Профиль пока не настроен."
            feedback_enabled = True
        else:
            citizen = self._yes_no(profile["is_russian_citizen"])
            student = self._yes_no(profile["is_itmo_student"])
            feedback_enabled = bool(profile["feedback_enabled"])
            text = (
                f"👤 Ваш профиль\n\n"
                f"Имя и фамилия: {profile['full_name']}\n"
                f"Гражданин РФ: {citizen}\n"
                f"Студент ИТМО: {student}\n"
                f"Предлагать оставить обратную связь: {self._yes_no(feedback_enabled)}"
            )
        await send(
            text,
            reply_markup=profile_keyboard(
                self._is_admin(user_id), feedback_enabled
            ),
        )

    def _is_admin(self, user_id: int) -> bool:
        return bool(self.access and self.access.is_admin(user_id))

    @staticmethod
    def _yes_no(value: int | None) -> str:
        if value is None:
            return "не указано"
        return "да" if value else "нет"

    async def edit_profile(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        if await self._has_open_registration(callback.from_user.id):
            await callback.answer("Сначала завершите текущую регистрацию", show_alert=True)
            return
        if await self.context.db.feedback_flow(callback.from_user.id):
            await callback.answer("Сначала завершите ввод отзыва", show_alert=True)
            return
        await self.context.db.begin_profile_edit(callback.from_user.id)
        profile = await self.context.db.profile(callback.from_user.id)
        prefix = f"Сейчас указано: {profile['full_name']}.\n" if profile else ""
        await callback.message.edit_text(
            f"{prefix}Введите имя и фамилию одним сообщением."
        )
        await callback.answer()

    async def _send_user_events(self, user_id: int, send, page: int = 0) -> None:
        events = await self.context.db.upcoming_events(user_id)
        if not events:
            await send(
                "Ближайших мероприятий пока нет.",
                reply_markup=user_events_keyboard([], self._is_admin(user_id)),
            )
            return
        page_size = 10
        pages = (len(events) + page_size - 1) // page_size
        page = min(page, pages - 1)
        first = page_size * page
        events = events[first:first + page_size]
        lines = ["📅 Ближайшие мероприятия"]
        for index, event in enumerate(events, first + 1):
            starts = format_local(event["starts_at"], self.context.settings.timezone)
            status = "✅ Вы записаны" if event["registered"] else "Запись открыта"
            lines.append(
                f"\n{index}. {event_title(event)[:160]}\n"
                f"   🗓 {starts} ({self.context.settings.timezone_name})\n   {status}"
            )
            if event["registered"]:
                lines.append(f"   🔔 Напоминание: {self._reminder_label(event)}")
        await send(
            "\n".join(lines),
            reply_markup=user_events_keyboard(events, self._is_admin(user_id), page, pages),
        )

    @staticmethod
    def _reminder_label(event: dict) -> str:
        return reminder_offset_label(event["reminder_offset_minutes"]) if event["reminders_enabled"] else "выключено"

    async def _registered_event(self, callback: CallbackQuery) -> dict | None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return None
        post_id = int(callback.data.split(":")[1])
        event = await self._upcoming_event(callback.from_user.id, post_id)
        if event and event["registered"]:
            return event
        await callback.answer("Запись уже недоступна.", show_alert=True)
        return None

    async def _upcoming_event(self, user_id: int, post_id: int) -> dict | None:
        events = await self.context.db.upcoming_events(user_id)
        return next((event for event in events if event["post_id"] == post_id), None)

    async def _has_open_registration(self, user_id: int) -> bool:
        flow = await self.context.db.registration_flow(user_id)
        if not flow:
            return False
        event = await self._upcoming_event(user_id, flow["post_id"])
        if event and not event["registered"]:
            return True
        deleted = await self.context.db.delete_registration_flow(user_id, flow["post_id"], flow["stage"])
        return not deleted and bool(await self.context.db.registration_flow(user_id))

    async def manage_registration(self, callback: CallbackQuery) -> None:
        event = await self._registered_event(callback)
        if event is None:
            return
        starts = format_local(event["starts_at"], self.context.settings.timezone)
        await callback.message.edit_text(
            f"{event_title(event)}\n🗓 {starts} ({self.context.settings.timezone_name})\n"
            f"✅ Вы записаны\n🔔 Напоминание: {self._reminder_label(event)}",
            reply_markup=registration_actions_keyboard(event["post_id"]),
        )
        await callback.answer()

    async def edit_reminder(self, callback: CallbackQuery) -> None:
        event = await self._registered_event(callback)
        if event is None:
            return
        await callback.message.edit_text(
            f"{event_title(event)}\nКогда вам напомнить о мероприятии?",
            reply_markup=reminder_choice_keyboard(
                event["post_id"], self._reminder_options(event), editing=True
            ),
        )
        await callback.answer()

    async def update_reminder(self, callback: CallbackQuery) -> None:
        event = await self._registered_event(callback)
        if event is None:
            return
        minutes = int(callback.data.split(":")[2])
        post_id = event["post_id"]
        options = self._reminder_options(event)
        if minutes and minutes not in options:
            await callback.answer("Интервал недоступен. Вернитесь назад и выберите другое время.", show_alert=True)
            return
        if not await self.context.db.update_reminder(callback.from_user.id, post_id, minutes or None):
            await callback.answer("Запись или время напоминания уже недоступны.", show_alert=True)
            return
        label = reminder_offset_label(minutes) if minutes else "выключено"
        await callback.message.edit_text(
            f"{event_title(event)}\nНапоминание: {label}.",
            reply_markup=manage_registration_keyboard(post_id),
        )
        await callback.answer("Напоминание сохранено")

    async def admin_registrations(self, message: Message) -> None:
        if not await self.access.guard_message(message):
            return
        await self._send_admin_events(message.chat.id)

    async def admin_registrations_button(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        await self._send_admin_events(callback.message.chat.id)
        await callback.answer()

    async def admin_feedback(self, message: Message) -> None:
        if not await self.access.guard_message(message):
            return
        await self._send_admin_feedbacks(message.chat.id, 0)

    async def show_admin_feedback(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        await self._send_admin_feedbacks(callback.message.chat.id, 0)
        await callback.answer()

    async def paginate_admin_feedback(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        _, page_raw = callback.data.split(":", 1)
        if not page_raw.isdigit():
            await callback.answer("Некорректная страница", show_alert=True)
            return
        await self._send_admin_feedbacks(callback.message.chat.id, int(page_raw))
        await callback.answer()

    async def show_feedback_detail(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        _, feedback_raw, page_raw = callback.data.split(":")
        feedback = await self.context.db.feedback_entry(int(feedback_raw))
        if not feedback:
            await callback.answer("Отзыв не найден", show_alert=True)
            return
        await callback.message.answer(
            feedback_detail_text(feedback, self.context.settings.timezone),
            parse_mode=ParseMode.HTML,
            reply_markup=admin_feedback_detail_keyboard(
                int(feedback_raw), int(page_raw)
            ),
        )
        await callback.answer()

    async def _send_admin_feedbacks(self, chat_id: int, page: int) -> None:
        result = await self.context.db.feedback_entries_page(page)
        await self.context.bot.send_rich_message(
            chat_id,
            feedbacks_rich_message(
                result.items, result.page, result.pages,
                self.context.settings.timezone,
            ),
            reply_markup=admin_feedbacks_keyboard(
                result.items, result.page, result.pages
            ),
        )

    async def admin_statistics(self, message: Message) -> None:
        if not await self.access.guard_message(message):
            return
        await self._send_admin_statistics(message.chat.id, "name", 0)

    async def show_admin_statistics(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        await self._send_admin_statistics(callback.message.chat.id, "name", 0)
        await callback.answer()

    async def paginate_admin_statistics(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        parts = callback.data.split(":")
        if len(parts) != 3:
            await callback.answer("Некорректная сортировка", show_alert=True)
            return
        _, sort_by, page_raw = parts
        if sort_by not in PERSON_STATISTICS_SORTS or not page_raw.isdigit():
            await callback.answer("Некорректная сортировка", show_alert=True)
            return
        await self._send_admin_statistics(
            callback.message.chat.id, sort_by, int(page_raw)
        )
        await self._delete_replaced_rich_message(callback.message)
        await callback.answer()

    async def _send_admin_statistics(
        self, chat_id: int, sort_by: str, page: int
    ) -> None:
        result = await self.context.db.people_statistics_page(sort_by, page)
        await self.context.bot.send_rich_message(
            chat_id,
            people_statistics_rich_message(
                result.items,
                result.page,
                result.pages,
                sort_by,
                self.context.settings.timezone,
            ),
            reply_markup=admin_statistics_keyboard(
                sort_by, result.page, result.pages
            ),
        )

    async def paginate_admin_events(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        parts = callback.data.split(":")
        if len(parts) != 3 or parts[1] not in {"active", "past"} or not parts[2].isdigit():
            await callback.answer("Некорректная страница", show_alert=True)
            return
        _, kind, page_raw = parts
        if kind == "past":
            await self._send_admin_events_page(callback.message.chat.id, True, int(page_raw))
        else:
            await self._send_admin_events(callback.message.chat.id)
        await self._delete_replaced_rich_message(callback.message)
        await callback.answer()

    async def show_past_events(self, callback: CallbackQuery) -> None:
        """Compatibility handler for buttons sent before paginated lists existed."""
        if not await self.access.guard_callback(callback):
            return
        await self._send_admin_events_page(callback.message.chat.id, True, 0)
        await self._delete_replaced_rich_message(callback.message)
        await callback.answer()

    async def _send_admin_events_page(self, chat_id: int, past: bool, page: int) -> None:
        result = await self.context.db.admin_events_page(past, page)
        await self.context.bot.send_rich_message(
            chat_id,
            admin_events_rich_message(
                result.items,
                past,
                result.page,
                result.pages,
                self.context.settings.timezone,
            ),
            reply_markup=admin_events_page_keyboard(
                result.items, result.page, result.pages, past
            ),
        )

    async def _send_admin_events(self, chat_id: int) -> None:
        events = await self.context.db.admin_events()
        await self.context.bot.send_rich_message(
            chat_id,
            admin_events_rich_message(
                events,
                False,
                0,
                1,
                self.context.settings.timezone,
            ),
            reply_markup=admin_events_page_keyboard(events, 0, 1, False),
        )

    async def show_participants(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        parts = callback.data.split(":")
        if len(parts) not in {2, 3, 4} or not parts[1].isdigit():
            await callback.answer("Некорректный список участников", show_alert=True)
            return
        post_id = int(parts[1])
        sort_by = "name"
        page = 0
        refreshes_table = len(parts) > 2
        if len(parts) == 3:
            if not parts[2].isdigit():
                await callback.answer("Некорректная страница", show_alert=True)
                return
            page = int(parts[2])
        elif len(parts) == 4:
            _, _, sort_by, page_raw = parts
            if sort_by not in EVENT_REGISTRATION_SORTS or not page_raw.isdigit():
                await callback.answer("Некорректная сортировка", show_alert=True)
                return
            page = int(page_raw)
        result = await self.context.db.event_registrations_page(
            post_id, page, sort_by=sort_by
        )
        if not result.items:
            await callback.message.answer("На это мероприятие пока никто не зарегистрирован.")
        else:
            await self.context.bot.send_rich_message(
                callback.message.chat.id,
                participants_rich_message(
                    post_id,
                    event_title(result.items[0]),
                    result.items,
                    result.page,
                    result.pages,
                    self.context.settings.timezone,
                    sort_by,
                ),
                reply_markup=participants_keyboard(
                    post_id, result.page, result.pages, sort_by
                ),
            )
            if refreshes_table:
                await self._delete_replaced_rich_message(callback.message)
        await callback.answer()

    async def _delete_replaced_rich_message(self, message: Message) -> None:
        try:
            await self.context.bot.delete_message(message.chat.id, message.message_id)
        except Exception:
            log.warning(
                "Could not remove superseded Rich Message: chat_id=%s message_id=%s",
                message.chat.id,
                message.message_id,
                exc_info=True,
            )

    async def ask_cancel_event(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        post_id = int(callback.data.split(":")[1])
        await callback.message.answer(
            f"Отменить мероприятие #{post_id}? Зарегистрированные участники получат уведомление.",
            reply_markup=confirm_event_cancellation_keyboard(post_id),
        )
        await callback.answer()

    async def dismiss_cancel_event(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        await callback.message.edit_text("Отмена мероприятия не выполнена.")
        await callback.answer()

    async def confirm_cancel_event(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        post_id = int(callback.data.split(":")[1])
        participants = await self.context.db.cancel_event(post_id)
        if participants is None:
            await callback.answer("Мероприятие уже отменено или завершилось", show_alert=True)
            return
        title = event_title(participants[0]) if participants else f"#{post_id}"
        notified = 0
        for participant in participants:
            try:
                await self.context.bot.send_message(
                    participant["user_id"],
                    f"Мероприятие «{title}» отменено организаторами.",
                )
                notified += 1
            except Exception:
                log.exception(
                    "Could not notify user %s about cancelled event %s",
                    participant["user_id"], post_id,
                )
        await callback.message.edit_text(
            f"Мероприятие #{post_id} отменено. Уведомления участникам "
            "будут отправлены автоматически."
        )
        await callback.answer()

    async def handle_text_flow(self, message: Message) -> bool:
        if not message.from_user or message.chat.type != "private" or not message.text:
            return False
        flow = await self.context.db.registration_flow(message.from_user.id)
        if flow:
            log.info(
                "Registration form input: user_id=%s post_id=%s stage=%s",
                message.from_user.id, flow["post_id"], flow["stage"],
            )
            await self._continue_profile(message, flow)
            return True
        profile_flow = await self.context.db.profile_edit_flow(message.from_user.id)
        if profile_flow:
            log.info(
                "Profile edit input: user_id=%s stage=%s",
                message.from_user.id, profile_flow["stage"],
            )
            await self._continue_profile_edit(message, profile_flow)
            return True
        feedback_flow = await self.context.db.feedback_flow(message.from_user.id)
        if feedback_flow:
            await self._continue_feedback(message, feedback_flow)
            return True
        return False

    async def begin_registration(self, user: User, send, post_id: int) -> None:
        user_id = user.id
        if await self.context.db.profile_edit_flow(user_id):
            await send(
                "Сначала завершите настройку профиля, затем снова нажмите «Зарегистрироваться»."
            )
            return
        if await self.context.db.feedback_flow(user_id):
            await send(
                "Сначала завершите ввод отзыва, затем снова нажмите «Зарегистрироваться»."
            )
            return
        event = await self._upcoming_event(user_id, post_id)
        if not event:
            await send("Регистрация на это мероприятие недоступна.")
            return
        # A registration flow is keyed by telegram_identities in the backend.
        # Create or refresh that technical identity before storing the first
        # step, including for a user who has not filled in a profile yet.
        await self.context.db.update_telegram_identity(
            user_id, *telegram_identity_values(user)
        )
        if event["registered"]:
            await send(
                f"Вы уже зарегистрированы: {event_title(event)}.",
                reply_markup=manage_registration_keyboard(post_id),
            )
            return
        profile = await self.context.db.profile(user_id)
        profile_complete = profile and all(
            profile[field] is not None
            for field in ("is_russian_citizen", "is_itmo_student")
        )
        if profile_complete:
            await self.context.db.begin_registration_flow(user_id, post_id, "reminder")
            await send(
                f"Вы регистрируетесь на мероприятие: {event_title(event)}.\n\n"
                "Когда вам напомнить о мероприятии?",
                reply_markup=reminder_choice_keyboard(post_id, self._reminder_options(event)),
            )
            return
        if profile:
            await self.context.db.begin_registration_flow(user_id, post_id, "citizenship")
            await send(
                "Чтобы завершить настройку профиля, ответьте на два вопроса.\n\n"
                "Вы являетесь гражданином РФ?",
                reply_markup=binary_registration_keyboard(post_id, "citizenship"),
            )
            return
        await self.context.db.begin_registration_flow(user_id, post_id, "full_name")
        await send(
            "Вы регистрируетесь впервые. Эти данные увидят только администраторы.\n\n"
            "Укажите имя и фамилию одним сообщением."
        )

    async def _continue_profile(self, message: Message, flow: dict) -> None:
        if not await self._event_for_signup_answer(message.from_user.id, flow):
            await message.answer("Этот запрос на регистрацию уже неактуален.")
            return
        value = " ".join((message.text or "").strip().split())
        if not 1 < len(value) <= 160:
            await message.answer("Введите имя и фамилию длиной от 2 до 160 символов.")
            return
        if flow["stage"] == "full_name":
            await self.context.db.save_profile(
                message.from_user.id, value, *telegram_identity_values(message.from_user)
            )
            await self.context.db.update_registration_flow(
                message.from_user.id, "citizenship"
            )
            await message.answer(
                "Вы являетесь гражданином РФ?",
                reply_markup=binary_registration_keyboard(
                    flow["post_id"], "citizenship"
                ),
            )

    async def _event_for_signup_answer(self, user_id: int, flow: dict) -> dict | None:
        event = await self._upcoming_event(user_id, flow["post_id"])
        if event and not event["registered"]:
            return event
        await self.context.db.delete_registration_flow(user_id, flow["post_id"], flow["stage"])
        return None

    async def answer_registration_question(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        _, post_raw, field, value_raw = callback.data.split(":")
        post_id = int(post_raw)
        flow = await self.context.db.registration_flow(callback.from_user.id)
        expected_stage = "citizenship" if field == "citizenship" else "itmo_student"
        if (
            field not in {"citizenship", "itmo_student"}
            or not flow
            or flow["post_id"] != post_id
            or flow["stage"] != expected_stage
        ):
            await callback.answer("Этот вопрос уже неактуален", show_alert=True)
            return
        event = await self._event_for_signup_answer(callback.from_user.id, flow)
        if event is None:
            await callback.answer("Этот вопрос уже неактуален", show_alert=True)
            return
        value = value_raw == "1"
        if field == "citizenship":
            await self.context.db.update_profile_answers(
                callback.from_user.id, is_russian_citizen=value
            )
            await self.context.db.update_registration_flow(
                callback.from_user.id, "itmo_student"
            )
            await callback.message.edit_text(
                "Вы являетесь студентом ИТМО?",
                reply_markup=binary_registration_keyboard(post_id, "itmo_student"),
            )
        else:
            await self.context.db.update_profile_answers(
                callback.from_user.id, is_itmo_student=value
            )
            await self.context.db.update_registration_flow(
                callback.from_user.id, "reminder"
            )
            await callback.message.edit_text(
                "Когда вам напомнить о мероприятии?",
                reply_markup=reminder_choice_keyboard(post_id, self._reminder_options(event)),
            )
        await callback.answer()

    def _reminder_options(self, event: dict) -> tuple[int, ...]:
        starts_at = datetime.fromisoformat(event["starts_at"])
        now = datetime.now(timezone.utc)
        return tuple(
            minutes
            for minutes in self.context.settings.reminder_options_minutes
            if starts_at - timedelta(minutes=minutes) > now
        )

    async def _continue_profile_edit(self, message: Message, flow: dict) -> None:
        value = " ".join((message.text or "").strip().split())
        if not 1 < len(value) <= 160:
            await message.answer("Введите имя и фамилию длиной от 2 до 160 символов.")
            return
        if flow["stage"] == "full_name":
            await self.context.db.save_profile(
                message.from_user.id, value, *telegram_identity_values(message.from_user)
            )
            await self.context.db.update_profile_edit(
                message.from_user.id, "citizenship"
            )
            await message.answer(
                "Вы являетесь гражданином РФ?",
                reply_markup=profile_answer_keyboard("citizenship"),
            )

    async def answer_profile_question(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        _, field, value_raw = callback.data.split(":")
        flow = await self.context.db.profile_edit_flow(callback.from_user.id)
        if (
            field not in {"citizenship", "itmo_student"}
            or not flow
            or flow["stage"] != field
        ):
            await callback.answer("Этот вопрос уже неактуален", show_alert=True)
            return
        value = value_raw == "1"
        if field == "citizenship":
            await self.context.db.update_profile_answers(
                callback.from_user.id, is_russian_citizen=value
            )
            await self.context.db.update_profile_edit(
                callback.from_user.id, "itmo_student"
            )
            await callback.message.edit_text(
                "Вы являетесь студентом ИТМО?",
                reply_markup=profile_answer_keyboard("itmo_student"),
            )
        else:
            await self.context.db.update_profile_answers(
                callback.from_user.id, is_itmo_student=value
            )
            await self.context.db.delete_profile_edit(callback.from_user.id)
            await callback.message.edit_text(
                "Профиль сохранён.",
                reply_markup=user_menu_keyboard(
                    show_admin_return=self._is_admin(callback.from_user.id)
                ),
            )
        await callback.answer()

    async def choose_reminder(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        _, post_raw, offset_raw = callback.data.split(":")
        post_id = int(post_raw)
        flow = await self.context.db.registration_flow(callback.from_user.id)
        if not flow or flow["post_id"] != post_id or flow["stage"] != "reminder":
            await callback.answer("Регистрация уже завершена или устарела", show_alert=True)
            return
        offset = int(offset_raw)
        if offset < 0 or (
            offset != 0
            and offset not in self.context.settings.reminder_options_minutes
        ):
            await callback.answer("Некорректный интервал", show_alert=True)
            return
        user_id = callback.from_user.id
        event = await self._upcoming_event(user_id, post_id)
        if not event or event["registered"]:
            await self.context.db.delete_registration_flow(user_id, post_id, "reminder")
            if event:
                await callback.message.edit_text(
                    f"Вы уже зарегистрированы: {event_title(event)}.",
                    reply_markup=manage_registration_keyboard(post_id),
                )
            else:
                await callback.message.edit_text("Регистрация на это мероприятие уже закрыта.")
            await callback.answer()
            return
        options = self._reminder_options(event)
        if offset and offset not in options:
            await callback.message.edit_text(
                "Когда вам напомнить о мероприятии?",
                reply_markup=reminder_choice_keyboard(post_id, options),
            )
            await callback.answer(
                "Это время напоминания уже прошло. Выберите другой вариант.",
                show_alert=True,
            )
            return
        profile = await self.context.db.profile(callback.from_user.id)
        if not profile or any(
            profile[field] is None
            for field in ("is_russian_citizen", "is_itmo_student")
        ):
            await callback.answer("Сначала заполните профиль", show_alert=True)
            return
        try:
            registered = await self.context.db.register(user_id, post_id, offset or None)
        except BackendError as error:
            if error.code == "invalid_reminder":
                await callback.message.edit_text(
                    "Выберите другое время напоминания.",
                    reply_markup=reminder_choice_keyboard(
                        post_id, tuple(value for value in self._reminder_options(event) if value != offset)
                    ),
                )
                await callback.answer("Этот интервал уже недоступен.")
                return
            if error.code == "profile_incomplete":
                await self.context.db.delete_registration_flow(user_id, post_id, "reminder")
                await callback.message.edit_text("Сначала заполните профиль.", reply_markup=user_menu_keyboard(self._is_admin(user_id)))
                await callback.answer()
                return
            raise
        await self.context.db.delete_registration_flow(user_id, post_id, "reminder")
        if not registered:
            await callback.message.edit_text("Регистрация на это мероприятие уже закрыта.")
        else:
            starts = format_local(event["starts_at"], self.context.settings.timezone)
            await callback.message.edit_text(
                f"Вы зарегистрированы на мероприятие «{event_title(event)}».\n"
                f"🗓 {starts} ({self.context.settings.timezone_name})",
                reply_markup=manage_registration_keyboard(post_id),
            )
        await callback.answer()

    async def unregister(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        parts = callback.data.split(":")
        post_id = int(parts[1])
        if await self.context.db.cancel_registration(callback.from_user.id, post_id):
            if len(parts) > 2:
                await self._send_user_events(
                    callback.from_user.id, callback.message.edit_text
                )
                await callback.answer("Регистрация отменена")
            else:
                await callback.message.edit_text("Регистрация отменена.")
                await callback.answer()
        else:
            await callback.answer(
                "Регистрация уже отменена или мероприятие началось", show_alert=True
            )

    async def record_attendance(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        _, post_raw, attended_raw = callback.data.split(":")
        post_id = int(post_raw)
        attended = attended_raw == "1"
        if await self.context.db.record_attendance(
            callback.from_user.id, post_id, attended
        ):
            text = "Спасибо! Посещение отмечено."
            markup = None
            try:
                offer_feedback = attended and await self.context.db.feedback_enabled(callback.from_user.id)
            except Exception:
                log.exception("Could not read feedback preference after attendance confirmation")
                offer_feedback = False
            if offer_feedback:
                text += "\n\nХотите оставить обратную связь?"
                markup = feedback_offer_keyboard(post_id)
            await callback.message.edit_text(text, reply_markup=markup)
            await callback.answer()
        else:
            await callback.answer("Ответ уже неактуален", show_alert=True)

    async def manual_feedback(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        if await self._has_open_registration(callback.from_user.id):
            await callback.answer("Сначала завершите текущую регистрацию", show_alert=True)
            return
        if await self.context.db.profile_edit_flow(callback.from_user.id):
            await callback.answer("Сначала завершите настройку профиля", show_alert=True)
            return
        await self.context.db.update_telegram_identity(
            callback.from_user.id, *telegram_identity_values(callback.from_user)
        )
        await self.context.db.begin_feedback_flow(callback.from_user.id, None)
        await callback.message.answer(
            "Напишите отзыв одним сообщением.\n\n"
            "Мы не знаем, к какому мероприятию относится этот отзыв, "
            "поэтому назовите его в тексте, если это важно.",
            reply_markup=feedback_skip_keyboard(),
        )
        await callback.answer()

    async def toggle_feedback(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        enabled = await self.context.db.toggle_feedback_enabled(callback.from_user.id)
        if enabled is None:
            await callback.answer("Сначала настройте профиль", show_alert=True)
            return
        await self._send_profile(callback.from_user.id, callback.message.edit_text)
        await callback.answer(
            "Автоматические предложения включены"
            if enabled else "Автоматические предложения отключены"
        )

    async def answer_feedback_offer(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        _, post_raw, answer = callback.data.split(":")
        post_id = int(post_raw)
        if answer == "yes":
            if not await self.context.db.begin_feedback_flow(callback.from_user.id, post_id):
                await callback.answer("Этот вопрос уже неактуален", show_alert=True)
                return
            await callback.message.edit_text(
                "Напишите отзыв одним сообщением.",
                reply_markup=feedback_skip_keyboard(),
            )
        elif answer == "no":
            await callback.message.edit_text(
                "Хорошо, спросим после следующего посещённого мероприятия."
            )
        elif answer == "never":
            await self.context.db.set_feedback_enabled(callback.from_user.id, False)
            await callback.message.edit_text(
                "Автоматические предложения отключены. Их можно включить в настройках профиля."
            )
        else:
            await callback.answer("Некорректный ответ", show_alert=True)
            return
        await callback.answer()

    async def skip_feedback(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        await self.context.db.delete_feedback_flow(callback.from_user.id)
        await callback.message.edit_text("Отзыв не сохранён.")
        await callback.answer()

    async def _continue_feedback(self, message: Message, flow: dict) -> None:
        text = (message.text or "").strip()
        if not text or len(text) > 3000:
            await message.answer(
                "Отзыв должен содержать от 1 до 3000 символов. "
                "Отправьте текст ещё раз или нажмите «Пропустить»."
            )
            return
        saved = await self.context.db.save_feedback_from_flow(message.from_user.id, text)
        if not saved:
            await message.answer(
                "Сценарий отзыва уже завершён. Откройте его снова в главном меню."
            )
            return
        await message.answer("Спасибо за отзыв!")

    async def noop(self, callback: CallbackQuery) -> None:
        await callback.answer()
