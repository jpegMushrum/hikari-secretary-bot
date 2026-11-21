from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from ..access import AdminAccess
from ..miniapp_menu import set_personal_menu
from ..keyboards import (
    admin_menu_keyboard,
    user_menu_keyboard,
)
from ..runtime import AppContext
from .registrations import RegistrationHandlers


class CoreHandlers:
    def __init__(
        self,
        context: AppContext,
        access: AdminAccess,
        registrations: RegistrationHandlers,
    ):
        self.context = context
        self.access = access
        self.registrations = registrations

    def register(self, router: Router) -> None:
        router.message.register(self.start, CommandStart())
        router.message.register(self.help, Command("help"))
        router.callback_query.register(
            self.show_user_interface, F.data == "show_user_interface"
        )
        router.callback_query.register(self.new_post, F.data == "admin_new_post")
        router.callback_query.register(
            self.admin_home, F.data == "admin_events_menu"
        )
        router.callback_query.register(self.help_button, F.data == "admin_help")
        # Consume retired controls so old messages cannot run removed tools.
        router.callback_query.register(
            self.retired_action,
            F.data.startswith(("ai_", "admin_feedback", "admin_statistics", "admin_events_page:past:"))
            | F.data.in_({"admin_ai_menu", "past_events"}),
        )
        router.message.register(self.retired_command, Command("statistics", "feedback"))
        router.callback_query.register(self.user_home, F.data == "user_home")
        router.callback_query.register(self.admin_home, F.data == "admin_home")

    async def start(self, message: Message) -> None:
        if not message.from_user or message.chat.type != "private":
            return
        await set_personal_menu(self.context.bot, self.context.settings, message.from_user.id)
        payload = (message.text or "").partition(" ")[2].strip()
        if payload.startswith("event_") and payload[6:].isdigit():
            await self.registrations.begin_registration(
                message.from_user, message.answer, int(payload[6:])
            )
            return
        if not self.access.is_admin(message.from_user.id):
            await self._send_user_home(message.answer, False)
            return
        await self._send_admin_home(message.answer)

    async def _send_admin_home(self, send) -> None:
        limit_reached = await self.context.db.pending_posts_limit_reached()
        await send(
            "⚙️ Панель администратора\n\n"
            "Чтобы создать публикацию, отправьте или перешлите анонс.",
            reply_markup=admin_menu_keyboard(self.context.settings, limit_reached),
        )

    async def retired_action(self, callback: CallbackQuery) -> None:
        if await self.access.guard_callback(callback):
            await callback.answer("Эта кнопка устарела. Откройте /start.", show_alert=True)

    async def retired_command(self, message: Message) -> None:
        if await self.access.guard_message(message):
            await message.answer("Этот раздел доступен в панели клуба.")

    async def _send_user_home(self, send, is_admin: bool) -> None:
        await send(
            "Привет, я хикари секретарь\n\n"
            "Тут ты можешь записаться на встречи клуба и получать напоминалки",
            reply_markup=user_menu_keyboard(show_admin_return=is_admin),
        )

    async def show_user_interface(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        await self._send_user_home(callback.message.edit_text, True)
        await callback.answer()

    async def user_home(self, callback: CallbackQuery) -> None:
        if not callback.message or callback.message.chat.type != "private":
            await callback.answer("Откройте личные сообщения с ботом", show_alert=True)
            return
        await self._send_user_home(
            callback.message.edit_text,
            self.access.is_admin(callback.from_user.id),
        )
        await callback.answer()

    async def admin_home(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        if callback.message.rich_message:
            # Telegram text edits cannot replace rich tables.
            await self._send_admin_home(callback.message.answer)
        else:
            await self._send_admin_home(callback.message.edit_text)
        await callback.answer()

    async def new_post(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        if await self.context.db.pending_posts_limit_reached():
            await callback.answer(
                "Превышен лимит: в очереди уже пять публикаций.",
                show_alert=True,
            )
            return
        await callback.message.answer(
            "Отправьте текст, фотографию с подписью, альбом или Rich Message. "
            "Я сохраню черновик и предложу выбрать, где продолжить."
        )
        await callback.answer()

    async def help_button(self, callback: CallbackQuery) -> None:
        if not await self.access.guard_callback(callback):
            return
        await self._send_help(callback.message.answer)
        await callback.answer()

    async def help(self, message: Message) -> None:
        if not await self.access.guard_message(message):
            return
        await self._send_help(message.answer)

    async def _send_help(self, send) -> None:
        await send(
            "Поддерживаются текст, ссылки, изображения и Rich Messages. "
            "Оформление Telegram сохраняется. "
            "К публикации можно добавить регистрацию на мероприятие. "
            "Время вводится в формате ДД.ММ.ГГГГ ЧЧ:ММ "
            f"({self.context.settings.timezone_name})."
        )
