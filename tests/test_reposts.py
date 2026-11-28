import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.publishers import send_publication_content
from app.workers.reposts import deliver_repost


class RepostTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = SimpleNamespace(forward_messages=AsyncMock())
        self.db = SimpleNamespace(finish_repost=AsyncMock())
        self.context = SimpleNamespace(bot=self.bot, db=self.db)
        self.job = {"id": 1, "attempts": 1, "destination": "@target",
                    "source_chat_id": "@source", "message_thread_id": 7,
                    "message_ids": [31, 32, 33]}

    async def test_album_is_forwarded_in_order_to_selected_topic(self):
        self.bot.forward_messages.return_value = [SimpleNamespace(message_id=i) for i in (71, 72, 73)]
        await deliver_repost(self.context, self.job)
        self.bot.forward_messages.assert_awaited_once_with(
            chat_id="@target", from_chat_id="@source", message_ids=[31, 32, 33],
            message_thread_id=7,
        )
        self.db.finish_repost.assert_awaited_once_with(self.job, "sent", message_ids=[71, 72, 73])

    async def test_partial_forward_stops_until_admin_decides(self):
        self.bot.forward_messages.return_value = [SimpleNamespace(message_id=71)]
        await deliver_repost(self.context, self.job)
        args = self.db.finish_repost.await_args
        self.assertEqual(args.args, (self.job, "source_unavailable"))
        self.assertEqual(args.kwargs["message_ids"], [71])

    async def test_split_text_and_album_all_remain_part_of_the_original(self):
        bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=10)),
                              send_media_group=AsyncMock(return_value=[SimpleNamespace(message_id=i) for i in (11, 12)]))
        ids = []
        first = await send_publication_content(bot, "@club", text="Встреча", entities=[],
                                              rich_message=None, media_paths=["a.jpg", "b.jpg"],
                                              message_ids=ids, registration_url="https://t.me/bot?start=event_1")
        self.assertEqual(first, "10")
        self.assertEqual(ids, [10, 11, 12])
        self.assertIn("start=event_1", bot.send_message.await_args.args[1])
