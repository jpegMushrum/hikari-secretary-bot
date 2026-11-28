from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable
from zoneinfo import ZoneInfo

from aiogram.types import InputRichMessage, MessageEntity, RichMessage

REGISTRATION_LABEL = "Зарегистрироваться"


def _button_label(text) -> str:
    if isinstance(text, str):
        return text
    if isinstance(text, list):
        return "".join(_button_label(part) for part in text)
    if isinstance(text, dict):
        return _button_label(text.get("text", text.get("items")))
    return ""


def _remove_registration_buttons(value) -> None:
    if isinstance(value, list):
        for child in value:
            _remove_registration_buttons(child)
    elif isinstance(value, dict):
        for child in value.values():
            _remove_registration_buttons(child)
        blocks = value.get("blocks")
        if isinstance(blocks, list):
            for block in blocks[:]:
                if block.get("type") != "buttons":
                    continue
                block["buttons"] = [
                    button for button in block["buttons"]
                    if _button_label(button["text"]).strip().casefold() != REGISTRATION_LABEL.casefold()
                ]
                if not block["buttons"]:
                    blocks.remove(block)


def entities_to_json(entities: Iterable[MessageEntity] | None) -> list[dict]:
    if not entities:
        return []
    return [entity.model_dump(mode="json", exclude_none=True) for entity in entities]


def entities_from_json(items: list[dict]) -> list[MessageEntity]:
    return [MessageEntity.model_validate(item) for item in items]


def rich_message_to_json(message: RichMessage | None) -> dict | None:
    if message is None:
        return None
    return message.model_dump(mode="json", exclude_none=True)


def rich_message_from_json(
    item: dict, registration_url: str | None = None, *, forwardable_link: bool = False
) -> InputRichMessage:
    converted = _convert_rich_media(item)
    if registration_url:
        _remove_registration_buttons(converted)
        converted["blocks"] = [
            *converted.get("blocks", []),
            *([{"type": "paragraph", "text": registration_url}] if forwardable_link else []),
            {
                "type": "buttons",
                "buttons": [
                    {
                        "text": REGISTRATION_LABEL,
                        "url": registration_url,
                        "style": "success",
                    }
                ],
            },
        ]
    return InputRichMessage.model_validate(converted)


def _convert_rich_media(value):
    if isinstance(value, list):
        return [_convert_rich_media(item) for item in value]
    if not isinstance(value, dict):
        return value

    converted = {key: _convert_rich_media(item) for key, item in value.items()}
    block_type = converted.get("type")
    media_field = {
        "animation": "animation",
        "audio": "audio",
        "document": "document",
        "photo": "photo",
        "video": "video",
        "voice_note": "voice_note",
    }.get(block_type)
    if not media_field or media_field not in converted:
        return converted

    media = converted[media_field]
    if media_field == "photo" and isinstance(media, list):
        if not media:
            raise ValueError("Rich Message содержит пустой блок фотографии")
        media = max(
            media,
            key=lambda photo: (
                int(photo.get("file_size") or 0),
                int(photo.get("width") or 0) * int(photo.get("height") or 0),
            ),
        )
    if not isinstance(media, dict) or not media.get("file_id"):
        raise ValueError(f"Rich Message содержит неподдерживаемый медиаблок: {block_type}")
    input_media = {"media": media["file_id"]}
    if converted.pop("has_spoiler", None):
        input_media["has_spoiler"] = True
    converted[media_field] = input_media
    return converted


def rich_message_preview(item: dict | None) -> str:
    if not item:
        return ""
    parts: list[str] = []

    def collect(value) -> None:
        if isinstance(value, list):
            for child in value:
                collect(child)
            return
        if not isinstance(value, dict):
            return
        text = value.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
        elif isinstance(text, (dict, list)):
            collect(text)
        alternative_text = value.get("alternative_text")
        if isinstance(alternative_text, str) and alternative_text.strip():
            parts.append(alternative_text.strip())
        for key in ("blocks", "items", "caption"):
            if key in value:
                collect(value[key])

    collect(item.get("blocks", []))
    return "\n".join(parts)


def rich_photos(item: dict | None) -> list[dict]:
    """Ordered photo blocks; matches the read-only miniapp preview traversal."""
    photos: list[dict] = []
    def visit(value):
        if isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, dict):
            if value.get("type") == "photo" and isinstance(value.get("photo"), list) and value["photo"]:
                photos.append(max(value["photo"], key=lambda p: (p.get("width", 0) * p.get("height", 0), p.get("file_size", 0))))
            for key in ("blocks", "items"):
                if key in value:
                    visit(value[key])
    visit(item)
    return photos


def parse_schedule(value: str, local_tz: ZoneInfo, now: datetime | None = None) -> datetime:
    clean = " ".join(value.strip().split())
    local_now = (now or datetime.now(timezone.utc)).astimezone(local_tz)
    parsed: datetime | None = None
    for fmt in ("%d.%m.%Y %H:%M", "%d.%m.%y %H:%M"):
        try:
            parsed = datetime.strptime(clean, fmt)
            break
        except ValueError:
            pass
    if parsed is None:
        try:
            short = datetime.strptime(clean, "%d.%m %H:%M")
            parsed = short.replace(year=local_now.year)
            candidate = parsed.replace(tzinfo=local_tz)
            if candidate <= local_now:
                parsed = parsed.replace(year=local_now.year + 1)
        except ValueError as exc:
            raise ValueError("Используйте формат ДД.ММ.ГГГГ ЧЧ:ММ") from exc
    aware = parsed.replace(tzinfo=local_tz)
    if aware <= local_now:
        raise ValueError("Время публикации должно быть в будущем")
    return aware.astimezone(timezone.utc)


def format_local(utc_iso: str, local_tz: ZoneInfo) -> str:
    return datetime.fromisoformat(utc_iso).astimezone(local_tz).strftime("%d.%m.%Y %H:%M")
