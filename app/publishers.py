from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from aiogram import Bot
from aiogram.types import BufferedInputFile, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto

from .contracts import Delivery
from .formatting import REGISTRATION_LABEL, entities_from_json, rich_message_from_json


log = logging.getLogger(__name__)


async def send_publication_content(
    bot: Bot,
    chat_id: int | str,
    *,
    text: str,
    entities: list[dict],
    rich_message: dict | None,
    media_paths: list[str],
    read_photo: Callable[[str], Awaitable[bytes]] | None = None,
    message_thread_id: int | None = None,
    registration_url: str | None = None,
    message_ids: list[int] | None = None,
    private_delivery: bool = False,
) -> str:
    def remember(message_id: int) -> str:
        if message_ids is not None:
            message_ids.append(message_id)
        return str(message_id)

    if rich_message:
        message = await bot.send_rich_message(
            chat_id, rich_message_from_json(rich_message, registration_url),
            message_thread_id=message_thread_id,
        )
        return remember(message.message_id)

    link_message = None
    button = {}
    if registration_url:
        if private_delivery:
            button["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=REGISTRATION_LABEL, url=registration_url, style="success")
            ]])
        separator = "\n\n" if text else ""
        suffix = f"Регистрация: {registration_url}"
        combined = f"{text}{separator}{suffix}"
        if len(combined.encode("utf-16-le")) // 2 > 4096:
            link_message = suffix
        else:
            text = combined
    formatting = entities_from_json(entities) or None
    if not media_paths:
        message = await bot.send_message(
            chat_id, text, entities=formatting, message_thread_id=message_thread_id, **button,
        )
        first_id = remember(message.message_id)
        if link_message:
            link = await bot.send_message(chat_id, link_message, message_thread_id=message_thread_id)
            remember(link.message_id)
        return first_id

    photos = []
    for path in media_paths:
        if path.startswith("announcement/"):
            if read_photo is None:
                raise RuntimeError("Backend media reader unavailable")
            media_id = path.removeprefix("announcement/")
            photos.append(BufferedInputFile(await read_photo(media_id), filename=media_id))
        else:
            photos.append(FSInputFile(path))

    if len(media_paths) == 1 and len(text.encode("utf-16-le")) // 2 <= 1024:
        message = await bot.send_photo(
            chat_id, photos[0], caption=text or None,
            caption_entities=formatting, message_thread_id=message_thread_id, **button,
        )
        return remember(message.message_id)

    text_message_id = None
    if text:
        message = await bot.send_message(
            chat_id, text, entities=formatting, message_thread_id=message_thread_id, **button,
        )
        text_message_id = message.message_id
        remember(text_message_id)
    if link_message:
        link = await bot.send_message(chat_id, link_message, message_thread_id=message_thread_id)
        remember(link.message_id)
    if len(media_paths) == 1:
        message = await bot.send_photo(
            chat_id, photos[0], message_thread_id=message_thread_id,
        )
        remember(message.message_id)
        return str(text_message_id or message.message_id)
    media = [InputMediaPhoto(media=photo) for photo in photos]
    messages = await bot.send_media_group(chat_id, media, message_thread_id=message_thread_id)
    for message in messages:
        remember(message.message_id)
    return str(text_message_id or messages[0].message_id)


class TelegramPublisher:
    def __init__(self, bot: Bot, read_photo: Callable[[str], Awaitable[bytes]] | None = None):
        self.bot = bot
        self.read_photo = read_photo

    async def publish(self, delivery: Delivery, registration_url: str | None = None, *, message_ids: list[int] | None = None) -> str:
        chat_id: int | str = int(delivery.destination) if delivery.destination.lstrip("-").isdigit() else delivery.destination
        log.info(
            "Telegram publish started: delivery_id=%s post_id=%s target=%s "
            "thread_id=%s text_len=%s media_count=%s entities=%s registration=%s",
            delivery.id, delivery.post_id, delivery.target_key,
            delivery.message_thread_id, len(delivery.text), len(delivery.media_paths),
            [item.get("type") for item in delivery.entities], registration_url is not None,
        )
        external_id = await send_publication_content(
            self.bot, chat_id, text=delivery.text, entities=delivery.entities,
            rich_message=delivery.rich_message, media_paths=delivery.media_paths, read_photo=self.read_photo,
            message_thread_id=delivery.message_thread_id, registration_url=registration_url,
            message_ids=message_ids,
            private_delivery=delivery.delivery_mode == "admin_dm",
        )
        log.info(
            "Telegram publish completed: delivery_id=%s message_id=%s",
            delivery.id, external_id,
        )
        return external_id
