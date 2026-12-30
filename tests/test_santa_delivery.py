import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMessage
from app.workers.scheduler import SchedulerWorker


class SantaDeliveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = SimpleNamespace(send_message=AsyncMock())
        self.db = SimpleNamespace(notification_succeeded=AsyncMock(), notification_failed=AsyncMock(),
                                  administrator_ids=AsyncMock(return_value={234}))
        settings = SimpleNamespace(miniapp_url="https://club.example", max_delivery_attempts=5)
        self.worker = SchedulerWorker(SimpleNamespace(bot=self.bot, db=self.db, settings=settings))
        self.notice = dict(id=12, topic="santa.notice", telegram_user_id=234,
                           text="Откройте карточку подарка", path="/santa")

    async def test_delivers_to_recipient_with_personal_miniapp_link(self):
        await self.worker._deliver_notification(self.notice)
        args, kwargs = self.bot.send_message.await_args
        self.assertEqual(args, (234, self.notice["text"]))
        self.assertIsNone(kwargs["parse_mode"])
        self.assertEqual(kwargs["reply_markup"].inline_keyboard[0][0].web_app.url, "https://club.example/santa")
        self.db.notification_succeeded.assert_awaited_once_with(12)
        self.db.administrator_ids.assert_not_awaited()

    async def test_revoked_admin_does_not_receive_queued_participant_details(self):
        self.db.administrator_ids.return_value = {456}
        await self.worker._deliver_notification(dict(self.notice, path="/admin/santa"))
        self.bot.send_message.assert_not_awaited()
        self.db.notification_succeeded.assert_not_awaited()
        self.assertEqual(self.db.notification_failed.await_args.args[::2], (12, 1))

    async def test_blocked_recipient_does_not_block_other_notifications(self):
        self.bot.send_message.side_effect = TelegramForbiddenError(
            method=SendMessage(chat_id=234, text="test"), message="bot blocked")
        with self.assertLogs("app.workers.scheduler", level="ERROR"):
            await self.worker._deliver_notification(self.notice)
        self.assertEqual(self.db.notification_failed.await_args.args[::2], (12, 1))
        self.db.notification_succeeded.assert_not_awaited()

    async def test_admin_gets_participant_profile_separate_from_season(self):
        notice = dict(self.notice, path="/admin/santa", profile_url="https://t.me/club_member")
        await self.worker._deliver_notification(notice)
        profile, season = self.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual((profile[0].text, profile[0].url), ("Открыть профиль", notice["profile_url"]))
        self.assertEqual(season[0].web_app.url, "https://club.example/admin/santa")

    async def test_profile_by_id_without_miniapp(self):
        self.worker.context.settings.miniapp_url = None
        await self.worker._deliver_notification(dict(self.notice, path="/admin/santa", profile_url="tg://user?id=987"))
        [profile] = self.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(profile[0].url, "tg://user?id=987")

    async def test_profile_button_is_optional_and_limited_to_admin_notices(self):
        for fields in (
            {"path": "/admin/santa"},
            {"path": "/admin/santa", "profile_url": "https://t.me/club_member?start=other"},
            {"path": "/santa", "profile_url": "https://t.me/club_member"},
        ):
            with self.subTest(fields=fields):
                await self.worker._deliver_notification(dict(self.notice, **fields))
                [season] = self.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
                self.assertTrue(season[0].web_app.url.endswith(fields["path"]))

    async def test_unavailable_profile_does_not_suppress_admin_alert(self):
        self.bot.send_message.side_effect = [
            TelegramBadRequest(method=SendMessage(chat_id=234, text="test"), message="USER_ID_INVALID"), None,
        ]
        await self.worker._deliver_notification(dict(self.notice, path="/admin/santa", profile_url="tg://user?id=987"))
        [season] = self.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(season[0].web_app.url, "https://club.example/admin/santa")
        self.db.notification_succeeded.assert_awaited_once_with(12)
