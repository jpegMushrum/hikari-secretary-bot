from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.types import FSInputFile, InputMediaPhoto

from .contracts import Delivery
from .formatting import entities_from_json, rich_message_from_json


log = logging.getLogger(__name__)


async def send_publication_content(
    bot: Bot,
    chat_id: int | str,
    *,
    text: str,
    entities: list[dict],
    rich_message: dict | None,
    media_paths: list[str],
    message_thread_id: int | None = None,
    registration_url: str | None = None,
) -> str:
    if rich_message:
        message = await bot.send_rich_message(
            chat_id, rich_message_from_json(rich_message, registration_url),
            message_thread_id=message_thread_id,
        )
        return str(message.message_id)

    if registration_url:
        separator = "\n\n" if text else ""
        text = f"{text}{separator}Регистрация: {registration_url}"
    formatting = entities_from_json(entities) or None
    if not media_paths:
        message = await bot.send_message(
            chat_id, text, entities=formatting, message_thread_id=message_thread_id,
        )
        return str(message.message_id)

    if len(media_paths) == 1 and len(text) <= 1024:
        message = await bot.send_photo(
            chat_id, FSInputFile(media_paths[0]), caption=text or None,
            caption_entities=formatting, message_thread_id=message_thread_id,
        )
        return str(message.message_id)

    text_message_id = None
    if text:
        message = await bot.send_message(
            chat_id, text, entities=formatting, message_thread_id=message_thread_id,
        )
        text_message_id = message.message_id
    if len(media_paths) == 1:
        message = await bot.send_photo(
            chat_id, FSInputFile(media_paths[0]), message_thread_id=message_thread_id,
        )
        return str(text_message_id or message.message_id)
    media = [InputMediaPhoto(media=FSInputFile(path)) for path in media_paths]
    messages = await bot.send_media_group(chat_id, media, message_thread_id=message_thread_id)
    return str(text_message_id or messages[0].message_id)


class TelegramPublisher:
    def __init__(self, bot: Bot):
        self.bot = bot

    async def publish(self, delivery: Delivery, registration_url: str | None = None) -> str:
        chat_id: int | str = int(delivery.destination) if delivery.destination.lstrip("-").isdigit() else delivery.destination
        log.info(
            "Telegram publish started: delivery_id=%s post_id=%s target=%s destination=%s "
            "thread_id=%s text_len=%s media_count=%s entities=%s registration=%s",
            delivery.id, delivery.post_id, delivery.target_key, delivery.destination,
            delivery.message_thread_id, len(delivery.text), len(delivery.media_paths),
            [item.get("type") for item in delivery.entities], registration_url is not None,
        )
        external_id = await send_publication_content(
            self.bot, chat_id, text=delivery.text, entities=delivery.entities,
            rich_message=delivery.rich_message, media_paths=delivery.media_paths,
            message_thread_id=delivery.message_thread_id, registration_url=registration_url,
        )
        log.info(
            "Telegram publish completed: delivery_id=%s message_id=%s",
            delivery.id, external_id,
        )
        return external_id
