import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import BufferedInputFile

from app.publishers import send_publication_content


class AnnouncementPhotoTests(unittest.IsolatedAsyncioTestCase):
    async def test_delivery_loads_object_backed_album_in_order(self):
        ids = ["a" * 32 + ".jpg", "b" * 32 + ".png"]
        reader = AsyncMock(side_effect=[b"first", b"second"])
        bot = SimpleNamespace(send_media_group=AsyncMock(return_value=[SimpleNamespace(message_id=10)]))
        await send_publication_content(
            bot, 1, text="", entities=[], rich_message=None,
            media_paths=[f"announcement/{item}" for item in ids], read_photo=reader,
        )
        self.assertEqual([call.args[0] for call in reader.await_args_list], ids)
        album = bot.send_media_group.await_args.args[1]
        self.assertTrue(all(isinstance(photo.media, BufferedInputFile) for photo in album))
        self.assertEqual([photo.media.data for photo in album], [b"first", b"second"])
