import unittest
from datetime import datetime, timezone

from app.backend import BackendDatabase, BackendError
from app.contracts import CapacityLimitReached


class FakeClient:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    async def close(self):
        pass


class AdministratorContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_roles_are_queried_for_each_action(self):
        client = FakeClient([{"telegram_ids": [123, 456]}, {"telegram_ids": [456]}])
        database = BackendDatabase(client)
        self.assertEqual(await database.administrator_ids(), {123, 456})
        self.assertEqual(await database.administrator_ids(), {456})
        self.assertEqual(client.calls, [("GET", "/internal/bot/v1/administrators", {})] * 2)

    async def test_malformed_role_list_is_not_a_valid_grant_or_revocation(self):
        for value in (None, {}, [], {"telegram_ids": None}, {"telegram_ids": [1, True]},
                      {"telegram_ids": ["123"]}, {"telegram_ids": [0]}):
            with self.subTest(value=value), self.assertRaises(BackendError):
                await BackendDatabase(FakeClient([value])).administrator_ids()


class BackendPublicationContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_schedule_pins_the_mode_and_recipient(self):
        client = FakeClient([{"scheduled": True}])
        database = BackendDatabase(client)
        when = datetime(2026, 12, 3, tzinfo=timezone.utc)
        self.assertTrue(await database.schedule(7, when, private_recipient_id=100))
        self.assertEqual(client.calls, [("POST", "/internal/bot/v1/publications/7/schedule", {
            "json": {"scheduled_at": when.isoformat(), "expected_delivery_mode": "admin_dm", "administrator_id": 100}
        })])

    async def test_registration_preserves_first_visit_contact(self):
        from app.backend import BackendError
        notice = {"registered": True, "first_visit_admin_username": "club_admin"}
        client = FakeClient([notice, {"registered": True}, BackendError(409, "event_unavailable")])
        database = BackendDatabase(client)
        self.assertEqual(await database.register(12, 9, 60), notice)
        self.assertEqual(await database.register(12, 9, 60), {"registered": True})
        self.assertEqual(await database.register(12, 9, 60), {"registered": False})

    async def test_participant_event_and_reminder_contract(self):
        from app.backend import BackendError
        client = FakeClient([[], {"updated": True}, BackendError(409, "registration_unavailable"), None])
        database = BackendDatabase(client)
        self.assertEqual(await database.upcoming_events(12), [])
        self.assertTrue(await database.update_reminder(12, 9, None))
        self.assertFalse(await database.update_reminder(12, 9, 30))
        await database.mark_reminder_sent(12, 9, 60)
        self.assertEqual(client.calls, [
            ("GET", "/internal/bot/v1/events", {"params": {"view": "upcoming", "telegram_id": 12}}),
            ("PATCH", "/internal/bot/v1/events/9/registrations/12/reminder", {"json": {"reminder_offset_minutes": None}}),
            ("PATCH", "/internal/bot/v1/events/9/registrations/12/reminder", {"json": {"reminder_offset_minutes": 30}}),
            ("POST", "/internal/bot/v1/reminders/mark-sent",
             {"json": {"telegram_user_id": 12, "publication_id": 9, "reminder_offset_minutes": 60}}),
        ])

    async def test_claim_due_maps_backend_snake_case_delivery(self):
        database = BackendDatabase(FakeClient([{
            "id": 4, "publication_id": 9, "creator_telegram_id": 12,
            "target_key": "chat", "target_name": "Chat", "destination": "-100",
            "message_thread_id": 42, "text": "text", "entities": [],
            "rich_message": None, "media_paths": ["/app/data/a.jpg"],
            "attempts": 1, "event_enabled": True,
        }]))
        delivery = await database.claim_due()
        self.assertEqual(4, delivery.id)
        self.assertEqual(9, delivery.post_id)
        self.assertEqual(12, delivery.creator_id)
        self.assertEqual(42, delivery.message_thread_id)
        self.assertTrue(delivery.event_enabled)

    async def test_claim_due_handles_empty_queue(self):
        self.assertIsNone(await BackendDatabase(FakeClient([None])).claim_due())

    async def test_schedule_sends_utc_time_and_turns_capacity_into_domain_error(self):
        from app.backend import BackendError
        client = FakeClient([BackendError(409, "capacity_limit")])
        database = BackendDatabase(client)
        with self.assertRaises(CapacityLimitReached):
            await database.schedule(7, datetime(2026, 1, 1, 12, tzinfo=timezone.utc))
        self.assertEqual("POST", client.calls[0][0])
        self.assertEqual("/internal/bot/v1/publications/7/schedule", client.calls[0][1])


if __name__ == "__main__":
    unittest.main()
