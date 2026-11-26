import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.workers.scheduler import SchedulerWorker


class FirstVisitDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_transient_failure_retries_before_marking_delivered(self):
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=[TimeoutError("timeout"), None]))
        db = SimpleNamespace(notification_succeeded=AsyncMock(), notification_failed=AsyncMock())
        worker = SchedulerWorker(SimpleNamespace(bot=bot, db=db, settings=SimpleNamespace(max_delivery_attempts=5)))
        notice = {
            "id": 11, "topic": "registration.first_visit", "telegram_user_id": 234,
            "first_visit_admin_username": "club_admin",
        }

        with self.assertLogs("app.workers.scheduler", level="ERROR"):
            await worker._deliver_notification(notice)
        db.notification_failed.assert_awaited_once_with(11, "timeout", 5)
        db.notification_succeeded.assert_not_awaited()

        await worker._deliver_notification(notice)
        bot.send_message.assert_awaited_with(
            234, "Перед первой встречей обязательно напишите администратору @club_admin в личные сообщения. "
            "Для оформления пропуска понадобятся ваши персональные данные.\n\n"
            "В дальнейшем при записи на встречу регистрация пройдёт автоматически. Повторно писать администратору не нужно.", parse_mode=None,
        )
        db.notification_succeeded.assert_awaited_once_with(11)
