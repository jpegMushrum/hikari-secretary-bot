from __future__ import annotations

import asyncio
import logging

import aiohttp
from aiogram.types import CallbackQuery, InaccessibleMessage, Message

from .backend import BackendError
from .runtime import AppContext

log = logging.getLogger(__name__)


class AdminAccess:
    def __init__(self, context: AppContext):
        self.context = context

    async def current_ids(self) -> frozenset[int] | None:
        try:
            ids = await self.context.db.administrator_ids()
        except (BackendError, aiohttp.ClientError, asyncio.TimeoutError):
            log.warning("Could not verify administrator roles")
            return None

        # Discard only privileged input. Registration and profile flows are
        # independent and remain in the backend when an administrator leaves.
        state = self.context.state
        for pending in (state.awaiting_schedule, state.awaiting_event):
            for user_id in pending.keys() - ids:
                del pending[user_id]
        for key in list(state.albums):
            if key[0] not in ids:
                album = state.albums.pop(key)
                if album.task:
                    album.task.cancel()
        return ids

    async def is_admin(self, user_id: int) -> bool:
        ids = await self.current_ids()
        return ids is not None and user_id in ids

    async def guard_message(self, message: Message) -> bool:
        if not message.from_user or message.chat.type != "private":
            return False
        return await self.is_admin(message.from_user.id)

    async def guard_callback(self, callback: CallbackQuery) -> bool:
        if isinstance(callback.message, InaccessibleMessage):
            await callback.answer("Сообщение уже недоступно. Откройте /start.", show_alert=True)
            return False
        if (
            not callback.message
            or callback.message.chat.type != "private"
            or not await self.is_admin(callback.from_user.id)
        ):
            log.info(
                "Admin callback rejected: user_id=%s data=%r",
                callback.from_user.id,
                callback.data,
            )
            await callback.answer("Доступ запрещён", show_alert=True)
            return False
        return True
