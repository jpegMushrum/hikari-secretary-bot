from __future__ import annotations

import asyncio
import logging
import re

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from ..formatting import format_local
from ..keyboards import attendance_keyboard, manage_registration_keyboard
from ..presentation import event_title, first_visit_notice, friendly_delivery_error
from ..publishers import TelegramPublisher
from ..runtime import AppContext
from .reposts import deliver_repost

log = logging.getLogger(__name__)


class SchedulerWorker:
    name = "scheduler"

    def __init__(self, context: AppContext):
        self.context = context
        self.publisher = TelegramPublisher(context.bot, lambda media_id: context.db.read_photo(media_id))

    async def run(self) -> None:
        while True:
            try:
                delivery = await self.context.db.claim_due()
                if delivery:
                    await self._deliver(delivery)
                    continue
                repost = await self.context.db.claim_repost()
                if repost:
                    await deliver_repost(self.context, repost)
                    continue
                notification = await self.context.db.claim_notification()
                if notification:
                    await self._deliver_notification(notification)
                    continue
                reconcile_published_events = getattr(
                    self.context.db, "reconcile_published_events", None
                )
                if reconcile_published_events is not None:
                    await reconcile_published_events()
                await self._send_due_reminders()
                await self._send_due_attendance_prompts()
                await self._send_terminal_notifications()
                await self._send_ai_failure_notifications()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Scheduler loop failed")
            await asyncio.sleep(self.context.settings.scheduler_interval_seconds)

    async def _deliver(self, delivery) -> None:
        log.info(
            "Delivery claimed: delivery_id=%s post_id=%s target=%s attempt=%s",
            delivery.id, delivery.post_id, delivery.target_key, delivery.attempts + 1,
        )
        try:
            if delivery.delivery_mode == "admin_dm":
                admins = await self.context.db.administrator_ids()
                if int(delivery.destination) not in admins:
                    await self.context.db.delivery_failed(
                        delivery.id, "Получатель больше не является администратором.", 1
                    )
                    return
            registration_url = None
            if delivery.event_enabled and self.context.bot_username:
                registration_url = (
                    f"https://t.me/{self.context.bot_username}?start=event_{delivery.post_id}"
                )
            message_ids: list[int] = []
            external_id = await self.publisher.publish(delivery, registration_url, message_ids=message_ids)
            await self.context.db.delivery_succeeded(delivery.id, external_id, message_ids)
            mark_event_published = getattr(self.context.db, "mark_event_published", None)
            if delivery.event_enabled and mark_event_published is not None:
                await mark_event_published(delivery.post_id)
            log.info(
                "Delivery succeeded: delivery_id=%s post_id=%s external_id=%s",
                delivery.id, delivery.post_id, external_id,
            )
            if delivery.delivery_mode != "admin_dm":
                await self._notify_admin(
                    delivery.creator_id,
                    f"✅ Публикация #{delivery.post_id}: «{delivery.target_name}» — опубликовано.",
                )
        except Exception as exc:
            log.exception("Delivery %s failed", delivery.id)
            permanent = isinstance(exc, (TelegramBadRequest, TelegramForbiddenError))
            max_attempts = 1 if permanent else self.context.settings.max_delivery_attempts
            await self.context.db.delivery_failed(delivery.id, str(exc), max_attempts)
            attempt = delivery.attempts + 1
            reason = friendly_delivery_error(exc)
            if permanent or attempt >= self.context.settings.max_delivery_attempts:
                text = (
                    f"❌ Публикация #{delivery.post_id}: «{delivery.target_name}» — не опубликовано.\n"
                    f"Причина: {reason}"
                )
            else:
                text = (
                    f"⚠️ Публикация #{delivery.post_id}: «{delivery.target_name}» — попытка "
                    f"{attempt}/{self.context.settings.max_delivery_attempts} не удалась. "
                    f"Бот повторит отправку.\nПричина: {reason}"
                )
            await self._notify_admin(delivery.creator_id, text)

    async def _deliver_notification(self, notification: dict) -> None:
        try:
            if notification["topic"] == "santa.notice":
                path = notification["path"]
                if path not in ("/santa", "/admin/santa"):
                    raise ValueError("Invalid Santa notification route")
                recipient = int(notification["telegram_user_id"])
                if path == "/admin/santa" and recipient not in await self.context.db.administrator_ids():
                    await self.context.db.notification_failed(
                        int(notification["id"]), "Получатель больше не является администратором.", 1
                    )
                    return
                url = self.context.settings.miniapp_url
                rows = []
                profile_url = notification.get("profile_url")
                if path == "/admin/santa" and isinstance(profile_url, str) and re.fullmatch(
                    r"https://t\.me/[A-Za-z0-9_]{1,32}|tg://user\?id=[1-9][0-9]{0,18}", profile_url
                ):
                    rows.append([InlineKeyboardButton(text="Открыть профиль", url=profile_url)])
                if url:
                    rows.append([InlineKeyboardButton(text="Тайный Санта", web_app=WebAppInfo(url=url + path))])
                markup = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
                try:
                    await self.context.bot.send_message(recipient, notification["text"], parse_mode=None, reply_markup=markup)
                except TelegramBadRequest as error:
                    profile_errors = ("BUTTON_USER_INVALID", "BUTTON_USER_PRIVACY_RESTRICTED", "USER_ID_INVALID")
                    if (not rows or not (rows[0][0].url or "").startswith("tg://user?id=")
                            or not any(code in error.message.upper() for code in profile_errors)):
                        raise
                    # Telegram can reject an ID-based profile button. Keep the admin alert deliverable.
                    fallback = InlineKeyboardMarkup(inline_keyboard=rows[1:]) if rows[1:] else None
                    await self.context.bot.send_message(recipient, notification["text"], parse_mode=None, reply_markup=fallback)
            elif notification["topic"] == "registration.first_visit":
                await self.context.bot.send_message(
                    int(notification["telegram_user_id"]),
                    first_visit_notice(notification["first_visit_admin_username"]),
                    parse_mode=None,
                )
            elif notification["topic"] == "event.cancelled":
                await self.context.bot.send_message(
                    int(notification["telegram_user_id"]),
                    f"Мероприятие «{notification['title']}» отменено организаторами.",
                )
            else:
                raise RuntimeError(f"Unsupported notification topic: {notification['topic']}")
            await self.context.db.notification_succeeded(int(notification["id"]))
        except Exception as exc:
            log.exception("Outbox notification %s failed", notification.get("id"))
            permanent = isinstance(exc, (TelegramBadRequest, TelegramForbiddenError))
            await self.context.db.notification_failed(
                int(notification["id"]),
                str(exc),
                1 if permanent else self.context.settings.max_delivery_attempts,
            )

    async def _send_due_reminders(self) -> None:
        reminders = await self.context.db.due_reminders()
        if reminders:
            log.info("Due event reminders found: count=%s", len(reminders))
        for reminder in reminders:
            try:
                events = await self.context.db.upcoming_events(reminder["user_id"])
                if not any(
                    event["post_id"] == reminder["post_id"] and event["registered"]
                    and event["reminders_enabled"]
                    and event["reminder_offset_minutes"] == reminder["reminder_offset_minutes"]
                    and event["starts_at"] == reminder["starts_at"]
                    for event in events
                ):
                    continue
                await self.context.bot.send_message(
                    reminder["user_id"],
                    f"Напоминание: скоро начнётся мероприятие «{event_title(reminder)}».\n"
                    f"Начало: {format_local(reminder['starts_at'], self.context.settings.timezone)} "
                    f"({self.context.settings.timezone_name}).",
                    reply_markup=manage_registration_keyboard(reminder["post_id"]),
                )
                await self.context.db.mark_reminder_sent(
                    reminder["user_id"], reminder["post_id"], reminder["reminder_offset_minutes"]
                )
                log.info(
                    "Event reminder sent: post_id=%s user_id=%s",
                    reminder["post_id"], reminder["user_id"],
                )
            except TelegramForbiddenError:
                log.warning(
                    "Event reminder skipped: reason=bot_blocked post_id=%s user_id=%s",
                    reminder["post_id"], reminder["user_id"],
                )
                await self.context.db.mark_reminder_sent(
                    reminder["user_id"], reminder["post_id"], reminder["reminder_offset_minutes"]
                )
            except Exception:
                log.exception("Could not send event reminder")

    async def _send_due_attendance_prompts(self) -> None:
        prompts = await self.context.db.due_attendance_prompts()
        if prompts:
            log.info("Due attendance prompts found: count=%s", len(prompts))
        for attendance in prompts:
            try:
                await self.context.bot.send_message(
                    attendance["user_id"],
                    f"Вы посетили мероприятие «{event_title(attendance)}»?",
                    reply_markup=attendance_keyboard(attendance["post_id"]),
                )
                await self.context.db.mark_attendance_prompt_sent(
                    attendance["user_id"], attendance["post_id"]
                )
                log.info(
                    "Attendance prompt sent: post_id=%s user_id=%s",
                    attendance["post_id"], attendance["user_id"],
                )
            except TelegramForbiddenError:
                log.warning(
                    "Attendance prompt skipped: reason=bot_blocked post_id=%s user_id=%s",
                    attendance["post_id"], attendance["user_id"],
                )
                await self.context.db.mark_attendance_prompt_sent(
                    attendance["user_id"], attendance["post_id"]
                )
            except Exception:
                log.exception("Could not send attendance prompt")

    async def _send_terminal_notifications(self) -> None:
        for notice in await self.context.db.terminal_notifications():
            lines = [
                f"Публикация #{notice['id']}: "
                f"{'завершена' if notice['status'] == 'sent' else 'завершена с ошибками'}."
            ]
            for item in notice["deliveries"]:
                icon = "✅" if item["status"] == "sent" else "❌"
                lines.append(
                    f"{icon} {item['target_name']}"
                    + (f": {item['last_error']}" if item["last_error"] else "")
                )
            try:
                if notice["creator_id"] not in await self.context.db.administrator_ids():
                    await self.context.db.mark_notified(notice["id"])
                    continue
                await self.context.bot.send_message(notice["creator_id"], "\n".join(lines))
                await self.context.db.mark_notified(notice["id"])
                # Shared publication previews retain media after delivery.
            except (TelegramBadRequest, TelegramForbiddenError) as error:
                # This notification cannot be delivered: the recipient may no
                # longer have a private chat with this bot. It is terminal,
                # so acknowledge it rather than retrying and flooding stdout.
                log.warning(
                    "Terminal publication notification discarded: post_id=%s creator_id=%s error=%s",
                    notice["id"],
                    notice["creator_id"],
                    error,
                )
                await self.context.db.mark_notified(notice["id"])
            except Exception:
                log.exception("Could not notify admin")

    async def _notify_admin(self, admin_id: int, text: str) -> None:
        try:
            if admin_id in await self.context.db.administrator_ids():
                await self.context.bot.send_message(admin_id, text)
        except Exception:
            log.exception("Could not send delivery status to admin %s", admin_id)

    async def _send_ai_failure_notifications(self) -> None:
        for notice in await self.context.db.ai_failure_notifications():
            text = (
                "❌ Не удалось подготовить автоматическую ИИ-публикацию "
                f"после {notice['attempts']} попыток.\n"
                f"Причина: {notice['error'][:500]}"
            )
            delivered = False
            for admin_id in await self.context.db.administrator_ids():
                try:
                    await self.context.bot.send_message(admin_id, text)
                    delivered = True
                except Exception:
                    log.exception(
                        "Could not notify admin %s about failed AI job %s",
                        admin_id,
                        notice["id"],
                    )
            if delivered:
                await self.context.db.mark_ai_failure_notified(notice["id"])
