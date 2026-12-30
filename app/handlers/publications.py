from __future__ import annotations

import asyncio
import logging
from io import BytesIO
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from ..access import AdminAccess
from ..contracts import CapacityLimitReached
from ..formatting import (
    entities_to_json,
    format_local,
    parse_schedule,
    rich_message_preview,
    rich_message_to_json,
    rich_photos,
)
from ..keyboards import draft_keyboard, queue_cancel_keyboard
from ..backend import BackendError
from ..publishers import send_publication_content
from ..runtime import AlbumBuffer, AppContext, EventSetup
from ..services.publications import PublicationService

log = logging.getLogger(__name__)


class PublicationHandlers:
    def __init__(
        self,
        context: AppContext,
        access: AdminAccess,
        service: PublicationService | None = None,
    ):
        self.context = context
        self.access = access
        self.service = service or PublicationService(
            context.db, context.settings.targets
        )
        self._opening_drafts: set[tuple[int, int]] = set()

    def register(self, router: Router) -> None:
        router.message.register(self.queue, Command("queue"))
        router.callback_query.register(self.queue_button, F.data == "admin_queue")
        router.callback_query.register(self.continue_in_chat, F.data.startswith("draft_chat:"))
        router.callback_query.register(self.toggle_target, F.data.startswith("target:"))
        router.callback_query.register(self.set_delivery_mode, F.data.startswith("mode:"))
        router.callback_query.register(self.toggle_event, F.data.startswith("event:"))
        router.callback_query.register(self.publish_now, F.data.startswith("now:") | F.data.startswith("dm_now:"))
        router.callback_query.register(self.ask_schedule, F.data.startswith("schedule:") | F.data.startswith("dm_schedule:"))
        router.callback_query.register(self.cancel, F.data.startswith("cancel:"))

    async def queue(self, message: Message) -> None:
        if not await self.access.guard_message(message):
            return
        await self._send_queue(message.answer)

    async def queue_button(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        await self._send_queue(callback.message.answer)
        await callback.answer()

    async def _send_queue(self, send) -> None:
        rows = await self.context.db.queue()
        repost_button = None
        path = "/admin/events/drafts?view=reposts"
        if url := getattr(self.context.settings, "miniapp_url", None):
            repost_button = InlineKeyboardButton(text="Очередь репостов", web_app=WebAppInfo(url=url + path))
        elif url := getattr(self.context.settings, "local_miniapp_url", None):
            repost_button = InlineKeyboardButton(text="Скопировать ссылку на очередь репостов", copy_text=CopyTextButton(text=url + path))
        if not rows:
            markup = InlineKeyboardMarkup(inline_keyboard=[[repost_button]]) if repost_button else None
            await send("В очереди нет оригиналов публикаций.", reply_markup=markup)
            return
        for row in rows:
            markup = queue_cancel_keyboard(row["id"])
            if repost_button and row is rows[-1]:
                markup.inline_keyboard.append([repost_button])
            await send(
                f"Публикация #{row['id']}\n"
                f"Время: {format_local(row['scheduled_at'], self.context.settings.timezone)} "
                f"({self.context.settings.timezone_name})\n"
                f"Цели: {row['targets']}",
                reply_markup=markup,
            )

    async def content(self, message: Message) -> None:
        if not message.from_user or message.chat.type != "private":
            log.info(
                "Content ignored: reason=not_private_or_no_user chat_id=%s content_type=%s",
                message.chat.id,
                message.content_type,
            )
            return
        if not await self.access.guard_message(message):
            return

        user_id = message.from_user.id
        event_setup = self.context.state.awaiting_event.get(user_id)
        if event_setup and message.text:
            await self._handle_event_setup(message, event_setup)
            return
        if user_id in self.context.state.awaiting_schedule and message.text:
            await self._handle_schedule_time(message)
            return
        if message.media_group_id:
            key = (message.chat.id, message.media_group_id)
            album = self.context.state.albums.setdefault(key, AlbumBuffer())
            album.messages.append(message)
            log.info(
                "Album item buffered: admin_id=%s media_group_id=%s items=%s",
                user_id, message.media_group_id, len(album.messages),
            )
            if album.task:
                album.task.cancel()
            album.task = asyncio.create_task(self._finish_album(key))
            return
        await self._create_draft([message])

    async def _handle_event_setup(self, message: Message, setup: EventSetup) -> None:
        stage = "title" if setup.title is None else (
            "start" if setup.starts_at is None else "end"
        )
        log.info(
            "Event time input: admin_id=%s post_id=%s stage=%s",
            message.from_user.id,
            setup.post_id,
            stage,
        )
        if setup.title is None:
            title = " ".join(message.text.strip().split())
            if not 1 < len(title) <= 160:
                await message.answer(
                    "Введите название мероприятия длиной от 2 до 160 символов."
                )
                return
            setup.title = title
            await message.answer(
                "Введите дату и время начала мероприятия в формате "
                f"ДД.ММ.ГГГГ ЧЧ:ММ ({self.context.settings.timezone_name})."
            )
            return
        try:
            value = parse_schedule(message.text, self.context.settings.timezone)
        except ValueError as exc:
            await message.answer(str(exc))
            return
        if setup.starts_at is None:
            setup.starts_at = value
            await message.answer(
                "Теперь введите дату и время окончания мероприятия в формате "
                f"ДД.ММ.ГГГГ ЧЧ:ММ ({self.context.settings.timezone_name})."
            )
            return
        if value <= setup.starts_at:
            await message.answer("Окончание должно быть позже начала мероприятия.")
            return
        try:
            event_added = await self.context.db.set_event(
                setup.post_id, setup.title, setup.starts_at, value
            )
        except CapacityLimitReached:
            self.context.state.awaiting_event.pop(message.from_user.id, None)
            await message.answer(
                "Превышен лимит: одновременно можно настроить не более пяти "
                "активных мероприятий."
            )
            await self.show_draft(message.chat.id, setup.post_id)
            return
        if event_added:
            post_id = setup.post_id
            self.context.state.awaiting_event.pop(message.from_user.id, None)
            await message.answer("Регистрация добавлена к публикации.")
            await self.show_draft(message.chat.id, post_id)
        else:
            self.context.state.awaiting_event.pop(message.from_user.id, None)
            await message.answer("Черновик уже закрыт.")

    async def _handle_schedule_time(self, message: Message) -> None:
        post_id, private_delivery = self.context.state.awaiting_schedule[message.from_user.id]
        log.info("Post schedule input: admin_id=%s post_id=%s", message.from_user.id, post_id)
        try:
            when = parse_schedule(message.text, self.context.settings.timezone)
        except ValueError as exc:
            await message.answer(str(exc))
            return
        post = await self.context.db.post(post_id)
        if post and post["event"]:
            starts_at = datetime.fromisoformat(post["event"]["starts_at"])
            if when >= starts_at:
                await message.answer("Публикация должна выйти раньше начала мероприятия.")
                return
        try:
            scheduled = await self.service.schedule(
                post_id, when, private_recipient_id=message.from_user.id if private_delivery else None,
            )
        except CapacityLimitReached:
            await message.answer(
                "Превышен лимит: в очереди уже пять публикаций. "
                "Отмените или дождитесь отправки одной из них."
            )
            return
        except BackendError as error:
            if error.status != 409:
                raise
            self.context.state.awaiting_schedule.pop(message.from_user.id, None)
            await message.answer("Настройки черновика изменились. Проверьте получателя.")
            await self.show_draft(message.chat.id, post_id)
            return
        if scheduled:
            self.context.state.awaiting_schedule.pop(message.from_user.id, None)
            await message.answer(
                f"Публикация #{post_id} запланирована на "
                f"{when.astimezone(self.context.settings.timezone):%d.%m.%Y %H:%M} "
                f"({self.context.settings.timezone_name})."
            )
        else:
            await message.answer("Не выбрана ни одна цель или черновик уже закрыт.")

    async def _finish_album(self, key: tuple[int, str]) -> None:
        try:
            await asyncio.sleep(1)
            album = self.context.state.albums.pop(key, None)
            if album and await self.access.guard_message(album.messages[0]):
                album.messages.sort(key=lambda item: item.message_id)
                await self._create_draft(album.messages)
        except asyncio.CancelledError:
            return

    async def _download_photo(self, photo) -> bytes:
        with BytesIO() as buffer:
            await self.context.bot.download(photo, destination=buffer)
            return buffer.getvalue()

    async def _create_draft(self, messages: list[Message]) -> None:
        lead = next(
            (item for item in messages if item.caption or item.text or item.rich_message),
            messages[0],
        )
        rich_message = rich_message_to_json(lead.rich_message)
        text = rich_message_preview(rich_message) if rich_message else (lead.text or lead.caption or "")
        entities = [] if rich_message else entities_to_json(lead.entities or lead.caption_entities)
        media_paths = []
        if rich_message:
            for photo in rich_photos(rich_message):
                try:
                    data = await self._download_photo(photo["file_id"])
                except Exception:
                    # Telegram still has the original rich message when its preview is unavailable.
                    log.warning("Rich photo preview unavailable; original content retained")
                    media_paths = []
                    break
                media_paths.append(await self.context.db.upload_photo(data))
        else:
            for item in messages:
                if item.photo:
                    data = await self._download_photo(item.photo[-1])
                    media_paths.append(await self.context.db.upload_photo(data))
        post_id = await self.service.create_draft(
            lead.from_user.id, text, entities, media_paths, rich_message
        )
        log.info(
            "Draft created: post_id=%s admin_id=%s text_len=%s media_count=%s "
            "entities=%s rich_message=%s",
            post_id, lead.from_user.id, len(text), len(media_paths),
            [item.get("type") for item in entities], rich_message is not None,
        )
        text, markup = self.draft_choice(post_id)
        await self.context.bot.send_message(lead.chat.id, text, reply_markup=markup)

    def draft_choice(self, post_id: int) -> tuple[str, InlineKeyboardMarkup]:
        path = f"/admin/publications/{post_id}"
        rows = []
        text = f"Черновик #{post_id} сохранён."
        if url := getattr(self.context.settings, "miniapp_url", None):
            text += " Где продолжить?"
            rows.append([InlineKeyboardButton(
                text="Открыть черновик в miniapp", web_app=WebAppInfo(url=url + path),
            )])
        elif local_url := getattr(self.context.settings, "local_miniapp_url", None):
            text += " Ссылку на локальную панель можно открыть на компьютере со стендом."
            rows.append([InlineKeyboardButton(
                text="Скопировать ссылку на черновик", copy_text=CopyTextButton(text=local_url + path),
            )])
        rows.append([InlineKeyboardButton(text="Остаться в чате", callback_data=f"draft_chat:{post_id}")])
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    async def continue_in_chat(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        message = callback.message
        key = (message.chat.id, message.message_id)
        if key in self._opening_drafts:
            await callback.answer()
            return
        self._opening_drafts.add(key)
        try:
            await self._open_draft(callback, int(callback.data.split(":")[1]))
        finally:
            self._opening_drafts.discard(key)

    async def _open_draft(self, callback: CallbackQuery, post_id: int) -> None:
        post = await self.context.db.post(post_id)
        if not post or post["status"] != "draft":
            await callback.answer("Черновик уже закрыт", show_alert=True)
            return
        message = callback.message
        await callback.answer()
        settings_text, settings_markup = await self._draft_controls(post_id, post, message.chat.id)
        _, choice_markup = self.draft_choice(post_id)
        try:
            await message.edit_text(
                f"Черновик #{post_id}. Если предпросмотр не появился, нажмите «Остаться в чате» ещё раз.",
                reply_markup=choice_markup,
            )
        except TelegramBadRequest as error:
            if "message to edit not found" in error.message:
                return
            if "message is not modified" not in error.message:
                raise
        try:
            await send_publication_content(
                self.context.bot, message.chat.id, text=post["text"], entities=post["entities"] or [],
                rich_message=post["rich_message"], media_paths=post["media_paths"] or [],
                read_photo=lambda media_id: self.context.db.read_photo(media_id),
            )
        except (TelegramBadRequest, TelegramNetworkError, BackendError, OSError):
            log.warning("Could not deliver preview for draft %s", post_id)
            await message.edit_text(
                "Предпросмотр недоступен.\n\n" + settings_text, reply_markup=settings_markup,
            )
            return
        try:
            await self.context.bot.send_message(message.chat.id, settings_text, reply_markup=settings_markup)
        except Exception:
            # The preview arrived; recover its controls on the existing message.
            await message.edit_text(settings_text, reply_markup=settings_markup)
            return
        try:
            await message.delete()
        except TelegramBadRequest:
            log.info("Could not remove handoff message for draft %s", post_id)

    async def _draft_controls(self, post_id: int, post: dict, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        selected = {item["target_key"] for item in post["deliveries"]}
        if post["event"]:
            event_status = (
                "включена\n"
                f"Название: {post['event']['title']}\n"
                f"Начало: {format_local(post['event']['starts_at'], self.context.settings.timezone)}\n"
                f"Окончание: {format_local(post['event']['ends_at'], self.context.settings.timezone)}"
            )
        else:
            event_status = "выключена"
        private_delivery = post.get("delivery_mode") == "admin_dm"
        other_recipient = private_delivery and chat_id > 0 and not any(
            str(item.get("destination")) == str(chat_id) for item in post["deliveries"]
        )
        destination = "Готовый пост придёт в личный чат." if private_delivery else "Выберите площадки для публикации."
        body = f"Настройки поста #{post_id}\n\nРегистрация: {event_status}\n{destination}"
        if not post["event"]:
            body += " Чтобы создать мероприятие, включите регистрацию."
        event_limit_reached = (
            not post["event"] and await self.context.db.active_events_limit_reached()
        )
        markup = draft_keyboard(
            post_id,
            selected,
            self.context.settings,
            bool(post["event"]),
            event_limit_reached,
            private_delivery,
            other_recipient,
        )
        return body, markup

    async def show_draft(self, chat_id: int, post_id: int, edit: Message | None = None) -> None:
        post = await self.context.db.post(post_id)
        if not post or post["status"] != "draft":
            return
        body, markup = await self._draft_controls(post_id, post, chat_id)
        if edit:
            try:
                await edit.edit_text(body, reply_markup=markup)
            except TelegramBadRequest as error:
                if "message is not modified" not in error.message:
                    raise
        else:
            await self.context.bot.send_message(chat_id, body, reply_markup=markup)

    async def set_delivery_mode(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        _, post_raw, mode = callback.data.split(":")
        post_id = int(post_raw)
        if mode not in {"separate", "admin_dm"}:
            await callback.answer("Неизвестный режим", show_alert=True)
            return
        try:
            await self.context.db.set_delivery_mode(post_id, mode, callback.from_user.id)
        except BackendError as error:
            if error.status not in {404, 409}:
                raise
            await callback.answer("Черновик уже закрыт", show_alert=True)
            return
        await self.show_draft(callback.message.chat.id, post_id, callback.message)
        await callback.answer()

    async def toggle_target(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        _, post_raw, index_raw = callback.data.split(":")
        post_id, index = int(post_raw), int(index_raw)
        post = await self.context.db.post(post_id)
        if not post or post["status"] != "draft":
            await callback.answer("Черновик уже закрыт", show_alert=True)
            return
        if post.get("delivery_mode") == "admin_dm":
            await callback.answer("Сначала нажмите «Выбрать площадки»", show_alert=True)
            return
        target = self.context.settings.targets[index]
        try:
            await self.service.toggle_target(post_id, target)
        except BackendError as error:
            if error.status != 409:
                raise
            await callback.answer("Настройки черновика изменились. Проверьте получателя.", show_alert=True)
            await self.show_draft(callback.message.chat.id, post_id, callback.message)
            return
        await self.show_draft(callback.message.chat.id, post_id, callback.message)
        await callback.answer()

    async def toggle_event(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        post_id = int(callback.data.split(":")[1])
        post = await self.context.db.post(post_id)
        if not post or post["status"] != "draft":
            await callback.answer("Черновик уже закрыт", show_alert=True)
            return
        if post["event"]:
            await self.context.db.remove_event(post_id)
            self.context.state.awaiting_event.pop(callback.from_user.id, None)
            await self.show_draft(callback.message.chat.id, post_id, callback.message)
            await callback.answer("Регистрация отключена")
            return
        if await self.context.db.active_events_limit_reached():
            await self.show_draft(callback.message.chat.id, post_id, callback.message)
            await callback.answer(
                "Превышен лимит: одновременно можно настроить не более пяти "
                "активных мероприятий.",
                show_alert=True,
            )
            return
        self.context.state.awaiting_schedule.pop(callback.from_user.id, None)
        self.context.state.awaiting_event[callback.from_user.id] = EventSetup(post_id)
        await callback.message.answer(
            "Введите название мероприятия длиной от 2 до 160 символов."
        )
        await callback.answer()

    async def publish_now(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        post_id = int(callback.data.split(":")[1])
        post = await self.context.db.post(post_id)
        if post and post["event"]:
            starts_at = datetime.fromisoformat(post["event"]["starts_at"])
            if starts_at <= datetime.now(timezone.utc):
                await callback.answer("Мероприятие уже началось", show_alert=True)
                return
        private_delivery = callback.data.startswith("dm_now:")
        try:
            scheduled = await self.service.schedule(
                post_id, datetime.now(timezone.utc),
                private_recipient_id=callback.from_user.id if private_delivery else None,
            )
        except CapacityLimitReached:
            await callback.answer(
                "Превышен лимит: в очереди уже пять публикаций.",
                show_alert=True,
            )
            return
        except BackendError as error:
            if error.status != 409:
                raise
            await callback.answer("Настройки черновика изменились. Проверьте получателя.", show_alert=True)
            await self.show_draft(callback.message.chat.id, post_id, callback.message)
            return
        if scheduled:
            self.context.state.awaiting_event.pop(callback.from_user.id, None)
            await callback.message.edit_text(f"Публикация #{post_id} поставлена в очередь.")
        else:
            await callback.answer("Выберите хотя бы одну цель", show_alert=True)

    async def ask_schedule(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        post_id = int(callback.data.split(":")[1])
        post = await self.context.db.post(post_id)
        if not post or not post["deliveries"]:
            await callback.answer("Выберите хотя бы одну цель", show_alert=True)
            return
        if await self.context.db.pending_posts_limit_reached():
            await callback.answer(
                "Превышен лимит: в очереди уже пять публикаций.",
                show_alert=True,
            )
            return
        self.context.state.awaiting_event.pop(callback.from_user.id, None)
        self.context.state.awaiting_schedule[callback.from_user.id] = (post_id, callback.data.startswith("dm_schedule:"))
        await callback.message.answer(
            f"Введите дату и время в формате ДД.ММ.ГГГГ ЧЧ:ММ. "
            f"Часовой пояс: {self.context.settings.timezone_name}."
        )
        await callback.answer()

    async def cancel(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        post_id = int(callback.data.split(":")[1])
        self.context.state.awaiting_schedule.pop(callback.from_user.id, None)
        self.context.state.awaiting_event.pop(callback.from_user.id, None)
        post = await self.context.db.post(post_id)
        if await self.context.db.cancel(post_id):
            # Retain assets for the shared publication history/preview.
            await callback.message.edit_text(f"Публикация #{post_id} отменена.")
        else:
            await callback.answer("Публикацию уже нельзя отменить", show_alert=True)
