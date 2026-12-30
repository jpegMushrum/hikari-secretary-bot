"""Private-chat buttons and commands. The saved recipients never grant access."""
import asyncio
import json
import logging
from pathlib import Path
from weakref import WeakValueDictionary

from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    BotCommand, BotCommandScopeChat, MenuButtonCommands, MenuButtonDefault,
    MenuButtonWebApp, WebAppInfo,
)

from .access import AdminAccess
from .runtime import AppContext

log = logging.getLogger(__name__)

ADMIN_COMMANDS = [
    BotCommand(command="start", description="Открыть панель администратора"),
    BotCommand(command="queue", description="Очередь публикаций"),
    BotCommand(command="registrations", description="Мероприятия и участники"),
    BotCommand(command="events", description="Ближайшие мероприятия"),
    BotCommand(command="profile", description="Настройка профиля"),
    BotCommand(command="help", description="Помощь"),
]


def club_menu(settings, *, admin=False):
    url = getattr(settings, 'miniapp_url', None)
    if not url:
        return MenuButtonCommands()
    path = '/admin/events' if admin else '/events'
    return MenuButtonWebApp(text='Панель клуба', web_app=WebAppInfo(url=url + path))


async def set_personal_menu(bot, settings, user_id: int, *, admin: bool) -> bool:
    button = club_menu(settings, admin=True) if admin else MenuButtonDefault()
    scope = BotCommandScopeChat(chat_id=user_id)
    ok = True
    try:
        await bot.set_chat_menu_button(chat_id=user_id, menu_button=button)
    except TelegramAPIError:
        log.warning("Could not update personal menu")
        ok = False
    try:
        if admin:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=scope)
        else:
            await bot.delete_my_commands(scope=scope)
    except TelegramAPIError:
        log.warning("Could not update personal commands")
        ok = False
    return ok


class PersonalMenus:
    def __init__(self, context: AppContext, access: AdminAccess):
        self.context = context
        self.access = access
        # Serialize writes to one chat without delaying other users' /start.
        self.locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self.path = Path(context.settings.media_dir).parent / "miniapp-menu-admins.json"
        self.recipients = self._load()
        self.configured: set[int] = set()

    def _load(self) -> set[int]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(value, list):
                return {v for v in value if type(v) is int and v > 0}
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            log.warning("Could not read saved menu recipients")
        return set()

    def _save(self) -> None:
        try:
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(sorted(self.recipients)), encoding="utf-8")
            temporary.replace(self.path)
        except OSError:
            log.warning("Could not save menu recipients")

    async def _apply(self, user_id: int, admin: bool) -> None:
        # Remember a grant before either Telegram call, even if the bot stops
        # between them. Forget a removal only when both resets succeeded.
        if admin and user_id not in self.recipients:
            self.recipients.add(user_id)
            self._save()
        ok = await set_personal_menu(self.context.bot, self.context.settings, user_id, admin=admin)
        self.configured.discard(user_id)
        if ok and admin:
            self.configured.add(user_id)
        elif ok and user_id in self.recipients:
            self.recipients.remove(user_id)
            self._save()

    async def refresh(self, user_id: int) -> bool:
        """Use the same fresh role for /start and its Telegram menu."""
        async with self.locks.setdefault(user_id, asyncio.Lock()):
            ids = await self.access.current_ids()
            if ids is None:
                return False
            admin = user_id in ids
            await self._apply(user_id, admin)
            return admin

    async def reconcile(self) -> None:
        ids = await self.access.current_ids()
        if ids is None:
            return
        pending = sorted(self.recipients - ids) + sorted(ids - self.configured)
        for user_id in pending:
            # A slow Telegram call for another chat can outlive a role change.
            # Recheck under the same per-chat lock used by /start.
            await self.refresh(user_id)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await self.reconcile()
            except Exception:
                log.exception("Could not refresh personal menus")
