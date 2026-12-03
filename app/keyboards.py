from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from .config import Settings
from .presentation import event_title, reminder_offset_label


def draft_keyboard(
    post_id: int,
    selected: set[str],
    settings: Settings,
    event_enabled: bool = False,
    event_limit_reached: bool = False,
    private_delivery: bool = False,
    other_recipient: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if url := getattr(settings, "miniapp_url", None):
        rows.append([InlineKeyboardButton(text="Продолжить в панели", web_app=WebAppInfo(url=f"{url}/admin/publications/{post_id}"))])
    if private_delivery:
        if settings.targets:
            rows.append([InlineKeyboardButton(text="Выбрать площадки", callback_data=f"mode:{post_id}:separate")])
    else:
        rows.append([InlineKeyboardButton(text="Отправить в личный чат", callback_data=f"mode:{post_id}:admin_dm")])
        for target in settings.targets:
            mark = "✅" if target.key in selected else "⬜"
            rows.append([InlineKeyboardButton(
                text=f"{mark} {target.name}", callback_data=f"target:{post_id}:{target.index}"
            )])
    event_mark = "✅" if event_enabled else "⬜"
    event_text = (
        "Превышен лимит"
        if event_limit_reached and not event_enabled
        else f"{event_mark} Регистрация на мероприятие"
    )
    rows.append([InlineKeyboardButton(text=event_text, callback_data=f"event:{post_id}")])
    if other_recipient:
        rows.append([InlineKeyboardButton(text="Выбрать меня получателем", callback_data=f"mode:{post_id}:admin_dm")])
    else:
        rows.extend([
            [InlineKeyboardButton(text="Отправить мне сейчас" if private_delivery else "🚀 Опубликовать сейчас",
                                  callback_data=f"dm_now:{post_id}" if private_delivery else f"now:{post_id}")],
            [InlineKeyboardButton(text="🕒 Запланировать",
                                  callback_data=f"dm_schedule:{post_id}" if private_delivery else f"schedule:{post_id}")],
        ])
    rows.append([InlineKeyboardButton(text="✖ Отменить", callback_data=f"cancel:{post_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def queue_cancel_keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Отменить публикацию", callback_data=f"cancel:{post_id}"
    )]])


def binary_registration_keyboard(post_id: int, field: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="✅ Да", callback_data=f"registration_answer:{post_id}:{field}:1"
        ),
        InlineKeyboardButton(
            text="❌ Нет", callback_data=f"registration_answer:{post_id}:{field}:0"
        ),
    ]])


def reminder_choice_keyboard(
    post_id: int, options_minutes: tuple[int, ...], *, editing: bool = False
) -> InlineKeyboardMarkup:
    action = "update_reminder" if editing else "reminder"
    rows = [[InlineKeyboardButton(
        text=f"🔔 {reminder_offset_label(minutes)}",
        callback_data=f"{action}:{post_id}:{minutes}",
    )] for minutes in options_minutes]
    rows.append([InlineKeyboardButton(
        text="🔕 Не напоминать", callback_data=f"{action}:{post_id}:0"
    )])
    if editing:
        rows.append([InlineKeyboardButton(text="← Назад", callback_data=f"manage:{post_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_menu_keyboard(show_admin_return: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="📅 Ближайшие мероприятия", callback_data="my_events")],
        [InlineKeyboardButton(
            text="💬 Оставить обратную связь", callback_data="feedback_manual"
        )],
        [InlineKeyboardButton(text="👤 Мой профиль", callback_data="profile_settings")],
    ]
    if show_admin_return:
        rows.append([InlineKeyboardButton(
            text="⚙️ Панель администратора", callback_data="admin_home"
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_menu_keyboard(publication_limit_reached: bool) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text="Превышен лимит" if publication_limit_reached else "✍️ Создать публикацию",
            callback_data="admin_new_post",
        )],
        [InlineKeyboardButton(text="📅 Ближайшие мероприятия", callback_data="admin_registrations")],
        [InlineKeyboardButton(text="🕒 Очередь публикаций", callback_data="admin_queue")],
        [InlineKeyboardButton(text="👤 Меню участника", callback_data="show_user_interface")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _navigation_row(prefix: str, page: int, pages: int) -> list[InlineKeyboardButton]:
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(InlineKeyboardButton(
            text="← Назад", callback_data=f"{prefix}:{page - 1}"
        ))
    row.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page + 1 < pages:
        row.append(InlineKeyboardButton(
            text="Вперёд →", callback_data=f"{prefix}:{page + 1}"
        ))
    return row


def user_events_keyboard(
    events: list[dict], show_admin_return: bool = False, page: int = 0, pages: int = 1
) -> InlineKeyboardMarkup:
    rows = []
    for event in events:
        label, action = ("Управление записью", "manage") if event["registered"] else ("Зарегистрироваться", "register_event")
        row = [InlineKeyboardButton(
            text=f"{label} · {event_title(event)[:38]}",
            callback_data=f"{action}:{event['post_id']}",
        )]
        if url := event.get("announcement_url"):
            row.append(InlineKeyboardButton(text="Анонс", url=url))
        rows.append(row)
    if pages > 1:
        rows.append(_navigation_row("my_events_page", page, pages))
    rows.append([InlineKeyboardButton(text="← Главное меню", callback_data="user_home")])
    if show_admin_return:
        rows.append([InlineKeyboardButton(
            text="⚙️ Панель администратора", callback_data="admin_home"
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_events_keyboard(events: list[dict]) -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton(text=f"Участники · №{event['post_id']}", callback_data=f"participants:{event['post_id']}"),
        InlineKeyboardButton(text="Отменить", callback_data=f"cancel_event:{event['post_id']}"),
    ] for event in events]
    rows.append([InlineKeyboardButton(text="← Панель администратора", callback_data="admin_home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def participants_keyboard(
    post_id: int, page: int, pages: int, sort_by: str = "name"
) -> InlineKeyboardMarkup:
    sort_options = (
        ("name", "ФИО"),
        ("pass", "Нужен пропуск"),
        ("registered_at", "Время регистрации"),
    )
    rows = [[
        InlineKeyboardButton(
            text=f"{'✓ ' if key == sort_by else ''}{label}",
            callback_data=f"participants:{post_id}:{key}:0",
        )
        for key, label in sort_options
    ]]
    rows.append(_navigation_row(f"participants:{post_id}:{sort_by}", page, pages))
    rows.append([InlineKeyboardButton(
        text="← Мероприятия", callback_data="admin_registrations"
    )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_keyboard(
    show_admin_return: bool = False, feedback_enabled: bool = True
) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✏️ Изменить профиль", callback_data="edit_profile")],
        [InlineKeyboardButton(
            text=(
                "💬 Предлагать отзывы: ✅"
                if feedback_enabled else "💬 Предлагать отзывы: ❌"
            ),
            callback_data="feedback_toggle",
        )],
        [InlineKeyboardButton(text="← Главное меню", callback_data="user_home")],
    ]
    if show_admin_return:
        rows.append([InlineKeyboardButton(
            text="⚙️ Панель администратора", callback_data="admin_home"
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_answer_keyboard(field: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да", callback_data=f"profile_answer:{field}:1"),
        InlineKeyboardButton(text="❌ Нет", callback_data=f"profile_answer:{field}:0"),
    ]])


def manage_registration_keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Управление записью", callback_data=f"manage:{post_id}")
    ]])


def registration_actions_keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Изменить напоминание", callback_data=f"edit_reminder:{post_id}")],
        [InlineKeyboardButton(text="Отменить регистрацию", callback_data=f"unregister:{post_id}:list")],
        [InlineKeyboardButton(text="← Ближайшие мероприятия", callback_data="my_events")],
    ])


def attendance_keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Да", callback_data=f"attendance:{post_id}:1"),
        InlineKeyboardButton(text="Нет", callback_data=f"attendance:{post_id}:0"),
    ]])


def feedback_offer_keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="Да", callback_data=f"feedback_offer:{post_id}:yes"
            ),
            InlineKeyboardButton(
                text="Нет", callback_data=f"feedback_offer:{post_id}:no"
            ),
        ],
        [InlineKeyboardButton(
            text="Никогда не спрашивать больше",
            callback_data=f"feedback_offer:{post_id}:never",
        )],
    ])


def feedback_skip_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Пропустить", callback_data="feedback_skip"
    )]])


def confirm_event_cancellation_keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="Да, отменить мероприятие",
            callback_data=f"confirm_cancel_event:{post_id}",
        )],
        [InlineKeyboardButton(text="Нет", callback_data="dismiss_cancel_event")],
    ])
