import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.access import AdminAccess
from app.backend import BackendError
from app.config import load_settings
from app.contracts import Delivery
from app.handlers.publications import PublicationHandlers
from app.handlers.registrations import RegistrationHandlers
from app.runtime import AppContext
from app.workers.scheduler import SchedulerWorker


class AdministratorRoleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = AsyncMock()
        self.db.administrator_ids.return_value = {123}
        self.bot = AsyncMock()
        settings = SimpleNamespace(targets=(), timezone_name="UTC", max_delivery_attempts=5)
        self.context = AppContext(settings, self.bot, self.db)
        self.access = AdminAccess(self.context)
        self.publications = PublicationHandlers(self.context, self.access)
        self.message = SimpleNamespace(
            chat=SimpleNamespace(type="private", id=123), from_user=SimpleNamespace(id=123),
            text="01.01.2099 12:00", answer=AsyncMock(), media_group_id=None,
        )
        self.callback = SimpleNamespace(from_user=self.message.from_user, message=self.message,
                                        data="dm_schedule:42", answer=AsyncMock())

    def test_load_settings_without_environment_admin_list(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        targets = folder / "targets.json"
        targets.write_text('{"telegram":[{"key":"club","name":"Club","chat_id":"-123"}]}')
        env = {"TELEGRAM_BOT_TOKEN": "test", "TARGETS_PATH": str(targets),
               "MEDIA_DIR": str(folder / "media")}
        with patch.dict(os.environ, env, clear=True):
            settings = load_settings()
        self.assertEqual(settings.targets[0].key, "club")

    async def test_revocation_between_callback_and_schedule_input_clears_only_privileged_state(self):
        self.db.post.return_value = {"deliveries": [{"target_key": "admin_dm"}]}
        self.db.pending_posts_limit_reached.return_value = False
        await self.publications.ask_schedule(self.callback)
        self.assertIn(123, self.context.state.awaiting_schedule)
        self.db.administrator_ids.return_value = {456}
        await self.publications.content(self.message)
        self.assertNotIn(123, self.context.state.awaiting_schedule)
        self.db.schedule.assert_not_awaited()
        self.db.create_post.assert_not_awaited()
        self.db.delete_registration_flow.assert_not_awaited()
        self.assertEqual(self.db.administrator_ids.await_count, 2)

    async def test_stale_callback_checks_role_on_each_press_and_denies_an_outage(self):
        self.db.administrator_ids.side_effect = [
            {456}, BackendError(503, "unavailable"), TimeoutError(), {123},
        ]
        self.db.queue.return_value = []
        self.callback.data = "admin_queue"
        for _ in range(3):
            await self.publications.queue_button(self.callback)
            self.callback.answer.assert_awaited_with("Доступ запрещён", show_alert=True)
            self.db.queue.assert_not_awaited()
            self.message.answer.assert_not_awaited()
        await self.publications.queue_button(self.callback)
        self.db.queue.assert_awaited_once()
        self.message.answer.assert_awaited_once()

    async def test_album_is_rechecked_when_delayed_draft_is_created(self):
        self.db.administrator_ids.side_effect = [{123}, {456}]
        self.message.media_group_id = "album"
        with patch("app.handlers.publications.asyncio.sleep", new=AsyncMock()):
            await self.publications.content(self.message)
            await self.context.state.albums[(123, "album")].task
        self.db.create_post.assert_not_awaited()
        self.bot.download.assert_not_awaited()
        self.assertFalse(self.context.state.albums)

    async def test_participant_events_remain_available_when_role_check_fails(self):
        self.db.administrator_ids.side_effect = TimeoutError()
        self.db.upcoming_events.return_value = []
        registrations = RegistrationHandlers(self.context, self.access)
        await registrations.my_events(self.message)
        self.message.answer.assert_awaited_once()
        markup = self.message.answer.await_args.kwargs["reply_markup"]
        self.assertNotIn("admin_home", [b.callback_data for row in markup.inline_keyboard for b in row])

    async def test_revoked_recipient_does_not_receive_queued_private_publication(self):
        self.db.administrator_ids.return_value = {456}
        delivery = Delivery(id=7, post_id=42, creator_id=456, target_key="admin_dm",
                            target_name="Лично", destination="123", message_thread_id=None,
                            text="draft", entities=[], rich_message=None, media_paths=[],
                            attempts=0, delivery_mode="admin_dm")
        worker = SchedulerWorker(self.context)
        worker.publisher.publish = AsyncMock()
        await worker._deliver(delivery)
        worker.publisher.publish.assert_not_awaited()
        self.assertEqual(self.db.delivery_failed.await_args.args[::2], (7, 1))
        self.db.delivery_succeeded.assert_not_awaited()

    async def test_private_statuses_are_suppressed_and_ai_alerts_follow_new_roles(self):
        self.db.administrator_ids.return_value = {456}
        worker = SchedulerWorker(self.context)
        await worker._notify_admin(123, "status")
        self.db.terminal_notifications.return_value = [
            {"id": 7, "creator_id": 123, "status": "sent", "deliveries": []}
        ]
        await worker._send_terminal_notifications()
        self.db.mark_notified.assert_awaited_once_with(7)
        self.bot.send_message.assert_not_awaited()
        self.db.ai_failure_notifications.return_value = [{"id": 1, "attempts": 2, "error": "failed"}]
        await worker._send_ai_failure_notifications()
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_args.args[0], 456)
        self.db.mark_ai_failure_notified.assert_awaited_once_with(1)
