from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any

import aiohttp

from .contracts import CapacityLimitReached, Delivery, Page


class BackendError(RuntimeError):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(f"Backend request failed: {status} {code}")


class BackendClient:
    def __init__(self, base_url: str, service_token: str):
        self.base_url = base_url.rstrip("/")
        self.service_token = service_token
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {self.service_token}"},
                # AI generation is intentionally synchronous from the admin's
                # point of view and may take longer than ordinary CRUD calls.
                timeout=aiohttp.ClientTimeout(total=120),
            )
        return self._session

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        session = await self._get_session()
        async with session.request(method, path, json=json, params=params) as response:
            if response.status == 204:
                return None
            try:
                payload = await response.json()
            except (aiohttp.ContentTypeError, ValueError):
                payload = {"error": "invalid_backend_response"}
            if response.status >= 400:
                code = payload.get("error", "unknown") if isinstance(payload, dict) else "unknown"
                raise BackendError(response.status, str(code))
            return payload

    async def upload_photo(self, data: bytes) -> str:
        session = await self._get_session()
        async with session.post("/internal/bot/v1/media", data=data, allow_redirects=False) as response:
            if response.status != 201:
                raise BackendError(response.status, "media_upload_failed")
            return (await response.json())["path"]

    async def read_photo(self, media_id: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png)", media_id):
            raise ValueError("Invalid attachment identifier")
        session = await self._get_session()
        async with session.get(f"/internal/bot/v1/media/{media_id}", allow_redirects=False) as response:
            if response.status != 200:
                raise BackendError(response.status, "media_unavailable")
            return await response.read()

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


class BackendDatabase:
    """Backend API facade. The bot never opens the application database."""

    def __init__(self, client: BackendClient):
        self.client = client

    async def upload_photo(self, data: bytes) -> str:
        return await self.client.upload_photo(data)

    async def read_photo(self, media_id: str) -> bytes:
        return await self.client.read_photo(media_id)

    async def initialize(self) -> None:
        await self.client.request("POST", "/internal/bot/v1/deliveries/recover")

    async def close(self) -> None:
        await self.client.close()

    async def administrator_ids(self) -> frozenset[int]:
        # A role lookup also runs on participant screens. Don't wait for the
        # long request timeout used by the publication API.
        async with asyncio.timeout(5):
            payload = await self.client.request("GET", "/internal/bot/v1/administrators")
        ids = payload.get("telegram_ids") if isinstance(payload, dict) else None
        if not isinstance(ids, list) or any(type(value) is not int or value <= 0 for value in ids):
            raise BackendError(502, "invalid_administrators_response")
        return frozenset(ids)

    async def profile(self, user_id: int) -> dict | None:
        try:
            profile = await self.client.request(
                "GET", f"/internal/bot/v1/people/{user_id}"
            )
        except BackendError as error:
            if error.status == 404:
                return None
            raise
        # Identity synchronization creates a backend person before the first
        # registration form. Keep the old bot contract: such a technical row
        # is not yet a completed profile and must still ask for full_name.
        if (
            not profile.get("full_name")
            and profile.get("is_russian_citizen") is None
            and profile.get("is_itmo_student") is None
        ):
            return None
        return profile

    async def update_telegram_identity(
        self,
        user_id: int,
        telegram_username: str | None,
        telegram_first_name: str | None,
        telegram_last_name: str | None,
    ) -> None:
        display_name = " ".join(
            value.strip()
            for value in (telegram_first_name or "", telegram_last_name or "")
            if value and value.strip()
        ) or f"Пользователь #{user_id}"
        await self.client.request(
            "POST",
            "/internal/bot/v1/people/profile",
            json={
                "telegram_user_id": user_id,
                "username": telegram_username or "",
                "display_name": display_name,
            },
        )

    async def save_profile(
        self,
        user_id: int,
        full_name: str,
        telegram_username: str | None,
        telegram_first_name: str | None,
        telegram_last_name: str | None,
    ) -> None:
        display_name = " ".join(
            value.strip()
            for value in (telegram_first_name or "", telegram_last_name or "")
            if value and value.strip()
        ) or f"Пользователь #{user_id}"
        await self.client.request(
            "POST",
            "/internal/bot/v1/people/profile",
            json={
                "telegram_user_id": user_id,
                "username": telegram_username or "",
                "display_name": display_name,
                "full_name": full_name,
            },
        )

    async def update_profile_answers(
        self,
        user_id: int,
        *,
        is_russian_citizen: bool | None = None,
        is_itmo_student: bool | None = None,
    ) -> None:
        profile = await self.profile(user_id)
        if not profile:
            return
        await self.client.request(
            "POST",
            "/internal/bot/v1/people/profile",
            json={
                "telegram_user_id": user_id,
                "username": profile.get("telegram_username") or "",
                "display_name": profile.get("telegram_first_name") or f"Пользователь #{user_id}",
                "is_russian_citizen": is_russian_citizen,
                "is_itmo_student": is_itmo_student,
            },
        )

    async def feedback_enabled(self, user_id: int) -> bool:
        profile = await self.profile(user_id)
        return bool(profile and profile.get("feedback_enabled"))

    async def toggle_feedback_enabled(self, user_id: int) -> bool | None:
        if await self.profile(user_id) is None:
            return None
        try:
            result = await self.client.request(
                "POST", f"/internal/bot/v1/people/{user_id}/feedback/toggle"
            )
        except BackendError as error:
            if error.status == 404:
                return None
            raise
        return bool(result["feedback_enabled"])

    async def set_feedback_enabled(self, user_id: int, enabled: bool) -> bool:
        current = await self.feedback_enabled(user_id)
        if current != enabled:
            result = await self.toggle_feedback_enabled(user_id)
            return result is not None
        return True

    async def _flow(self, user_id: int, kind: str) -> dict | None:
        try:
            return await self.client.request(
                "GET", f"/internal/bot/v1/flows/{user_id}/{kind}"
            )
        except BackendError as error:
            if error.status == 404:
                return None
            raise

    async def _store_flow(
        self,
        user_id: int,
        kind: str,
        *,
        post_id: int | None = None,
        stage: str | None = None,
    ) -> None:
        await self.client.request(
            "PUT",
            f"/internal/bot/v1/flows/{user_id}/{kind}",
            json={"publication_id": post_id, "stage": stage},
        )

    async def _delete_flow(self, user_id: int, kind: str) -> None:
        await self.client.request(
            "DELETE", f"/internal/bot/v1/flows/{user_id}/{kind}"
        )

    async def begin_profile_edit(self, user_id: int) -> None:
        await self._store_flow(user_id, "profile_edit", stage="full_name")

    async def profile_edit_flow(self, user_id: int) -> dict | None:
        return await self._flow(user_id, "profile_edit")

    async def update_profile_edit(self, user_id: int, stage: str) -> None:
        await self._store_flow(user_id, "profile_edit", stage=stage)

    async def delete_profile_edit(self, user_id: int) -> None:
        await self._delete_flow(user_id, "profile_edit")

    async def begin_registration_flow(self, user_id: int, post_id: int, stage: str) -> None:
        await self._store_flow(user_id, "registration", post_id=post_id, stage=stage)

    async def registration_flow(self, user_id: int) -> dict | None:
        return await self._flow(user_id, "registration")

    async def update_registration_flow(self, user_id: int, stage: str) -> None:
        flow = await self.registration_flow(user_id)
        if flow is not None:
            await self._store_flow(
                user_id, "registration", post_id=flow.get("post_id"), stage=stage
            )

    async def delete_registration_flow(self, user_id: int, post_id: int, stage: str) -> bool:
        result = await self.client.request(
            "DELETE", f"/internal/bot/v1/flows/{user_id}/registration",
            params={"publication_id": post_id, "stage": stage},
        )
        return bool(result["deleted"])

    async def set_event(
        self, post_id: int, title: str, starts_at: datetime, ends_at: datetime
    ) -> bool:
        try:
            await self.client.request(
                "POST",
                "/internal/bot/v1/events",
                json={
                    "publication_id": post_id,
                    "title": title,
                    "starts_at": starts_at.astimezone(timezone.utc).isoformat(),
                    "ends_at": ends_at.astimezone(timezone.utc).isoformat(),
                    "creator_telegram_id": 0,
                },
            )
        except BackendError as error:
            if error.code == "capacity_limit":
                raise CapacityLimitReached(5, "активных мероприятий") from error
            if error.status >= 500:
                raise
            return False
        return True

    async def remove_event(self, post_id: int) -> bool:
        try:
            await self.client.request("DELETE", f"/internal/bot/v1/events/{post_id}")
        except BackendError as error:
            if error.status == 404:
                return False
            if error.status >= 500:
                raise
            return False
        return True

    async def mark_event_published(self, post_id: int) -> None:
        try:
            await self.client.request(
                "POST", f"/internal/bot/v1/events/{post_id}/published"
            )
        except Exception:
            # Delivery itself is already recorded locally. The scheduler's
            # reconciliation pass will retry this idempotent state update.
            return

    async def active_events_limit_reached(self) -> bool:
        result = await self.client.request(
            "GET", "/internal/bot/v1/events", params={"view": "active_count"}
        )
        return bool(result.get("limit_reached", False))

    async def event_for_registration(self, post_id: int) -> dict | None:
        try:
            return await self.client.request("GET", f"/internal/bot/v1/events/{post_id}")
        except BackendError as error:
            if error.status == 404:
                return None
            raise

    async def upcoming_events(self, user_id: int) -> list[dict]:
        return await self.client.request(
            "GET",
            "/internal/bot/v1/events",
            params={"view": "upcoming", "telegram_id": user_id},
        )

    async def registration(self, user_id: int, post_id: int) -> dict | None:
        try:
            return await self.client.request(
                "GET", f"/internal/bot/v1/events/{post_id}/registrations/{user_id}"
            )
        except BackendError as error:
            if error.status == 404:
                return None
            raise

    async def register(
        self, user_id: int, post_id: int, reminder_offset_minutes: int | None
    ) -> dict:
        try:
            return await self.client.request(
                "POST",
                f"/internal/bot/v1/events/{post_id}/registrations",
                json={
                    "telegram_user_id": user_id,
                    "reminder_offset_minutes": reminder_offset_minutes,
                },
            )
        except BackendError as error:
            if error.code == "capacity_limit":
                raise CapacityLimitReached(5, "активных мероприятий") from error
            if error.code == "event_unavailable":
                return {"registered": False}
            raise

    async def update_reminder(self, user_id: int, post_id: int, minutes: int | None) -> bool:
        try:
            result = await self.client.request(
                "PATCH",
                f"/internal/bot/v1/events/{post_id}/registrations/{user_id}/reminder",
                json={"reminder_offset_minutes": minutes},
            )
        except BackendError as error:
            if error.status == 409 or (error.status == 400 and error.code == "invalid_reminder"):
                return False
            raise
        return bool(result["updated"])

    async def cancel_registration(self, user_id: int, post_id: int) -> bool:
        result = await self.client.request(
            "DELETE",
            f"/internal/bot/v1/events/{post_id}/registrations/{user_id}",
        )
        return bool(result.get("cancelled"))

    async def admin_events(self) -> list[dict]:
        result = await self.client.request(
            "GET", "/internal/bot/v1/events", params={"past": "false", "page_size": 100}
        )
        return result["items"]

    async def cancel_event(self, post_id: int) -> list[dict] | None:
        try:
            participants = await self.client.request(
                "POST", f"/internal/bot/v1/events/{post_id}/cancel"
            )
        except BackendError as error:
            if error.status == 404:
                return None
            raise
        return participants

    async def event_registrations_page(
        self, post_id: int, page: int, page_size: int = 10, sort_by: str = "name"
    ) -> Page:
        result = await self.client.request(
            "GET",
            f"/internal/bot/v1/events/{post_id}/registrations",
            params={"page": page, "page_size": page_size, "sort": sort_by},
        )
        return self._page(result)

    async def due_reminders(self) -> list[dict]:
        return await self.client.request("GET", "/internal/bot/v1/reminders/due")

    async def mark_reminder_sent(self, user_id: int, post_id: int, minutes: int) -> None:
        await self.client.request(
            "POST",
            "/internal/bot/v1/reminders/mark-sent",
            json={"telegram_user_id": user_id, "publication_id": post_id, "reminder_offset_minutes": minutes},
        )

    async def due_attendance_prompts(self) -> list[dict]:
        return await self.client.request("GET", "/internal/bot/v1/attendance-prompts/due")

    async def mark_attendance_prompt_sent(self, user_id: int, post_id: int) -> None:
        await self.client.request(
            "POST",
            "/internal/bot/v1/attendance-prompts/mark-sent",
            json={"telegram_user_id": user_id, "publication_id": post_id},
        )

    async def record_attendance(self, user_id: int, post_id: int, attended: bool) -> bool:
        result = await self.client.request(
            "POST",
            "/internal/bot/v1/attendance",
            json={"telegram_user_id": user_id, "publication_id": post_id, "attended": attended},
        )
        return bool(result.get("recorded"))

    async def begin_feedback_flow(self, user_id: int, post_id: int | None) -> bool:
        if post_id is not None:
            registration = await self.registration(user_id, post_id)
            if not registration or not registration.get("attended"):
                return False
        await self._store_flow(user_id, "feedback", post_id=post_id)
        return True

    async def feedback_flow(self, user_id: int) -> dict | None:
        return await self._flow(user_id, "feedback")

    async def delete_feedback_flow(self, user_id: int) -> None:
        await self._delete_flow(user_id, "feedback")

    async def save_feedback_from_flow(self, user_id: int, text: str) -> dict | None:
        flow = await self.feedback_flow(user_id)
        if not flow:
            return None
        post_id = flow.get("post_id")
        result = await self.client.request(
            "POST",
            "/internal/bot/v1/feedback",
            json={
                "telegram_user_id": user_id,
                "publication_id": post_id,
                "text": text,
            },
        )
        await self.delete_feedback_flow(user_id)
        return {"id": result["id"], "post_id": post_id}

    async def create_post(self, creator_id: int, text: str, entities: list[dict], media_paths: list[str], rich_message: dict | None = None, *, source: str = "admin", source_key: str | None = None) -> int:
        result = await self.client.request("POST", "/internal/bot/v1/publications", json={"creator_id": creator_id, "text": text, "entities": entities, "media_paths": media_paths, "rich_message": rich_message, "source": source, "source_key": source_key or ""})
        return int(result["id"])

    async def create_scheduled_post(self, creator_id: int, text: str, entities: list[dict], media_paths: list[str], targets: list[dict], scheduled_at: datetime, *, source: str, source_key: str | None = None, rich_message: dict | None = None) -> int:
        try:
            result = await self.client.request("POST", "/internal/bot/v1/publications/scheduled", json={"creator_id": creator_id, "text": text, "entities": entities, "media_paths": media_paths, "rich_message": rich_message, "source": source, "source_key": source_key or "", "targets": targets, "scheduled_at": scheduled_at.astimezone(timezone.utc).isoformat()})
        except BackendError as error:
            if error.code == "capacity_limit":
                raise CapacityLimitReached(5, "публикаций в очереди") from error
            raise
        return int(result["id"])

    async def post(self, post_id: int) -> dict | None:
        try:
            return await self.client.request("GET", f"/internal/bot/v1/publications/{post_id}")
        except BackendError as error:
            if error.status == 404:
                return None
            raise

    async def toggle_delivery(self, post_id: int, target_key: str, target_name: str, destination: str, message_thread_id: int | None) -> None:
        await self.client.request("POST", f"/internal/bot/v1/publications/{post_id}/targets/toggle", json={"key": target_key, "name": target_name, "destination": destination, "message_thread_id": message_thread_id})

    async def set_delivery_mode(self, post_id: int, mode: str, administrator_id: int) -> None:
        await self.client.request("PUT", f"/internal/bot/v1/publications/{post_id}/delivery-mode",
                                  json={"delivery_mode": mode, "administrator_id": administrator_id})

    async def schedule(self, post_id: int, when: datetime, *, private_recipient_id: int | None = None) -> bool:
        body = {"scheduled_at": when.astimezone(timezone.utc).isoformat()}
        if private_recipient_id is not None:
            body.update(expected_delivery_mode="admin_dm", administrator_id=private_recipient_id)
        try:
            result = await self.client.request("POST", f"/internal/bot/v1/publications/{post_id}/schedule", json=body)
        except BackendError as error:
            if error.code == "capacity_limit":
                raise CapacityLimitReached(5, "публикаций в очереди") from error
            raise
        return bool(result["scheduled"])

    async def pending_posts_limit_reached(self) -> bool:
        return len(await self.queue(limit=5)) >= 5

    async def queue(self, limit: int = 20) -> list[dict]:
        return await self.client.request("GET", "/internal/bot/v1/publications", params={"limit": limit})

    async def cancel(self, post_id: int) -> bool:
        result = await self.client.request("POST", f"/internal/bot/v1/publications/{post_id}/cancel")
        return bool(result["cancelled"])

    async def claim_due(self) -> Delivery | None:
        result = await self.client.request("POST", "/internal/bot/v1/deliveries/claim")
        if result is None:
            return None
        return Delivery(id=int(result["id"]), post_id=int(result["publication_id"]), creator_id=int(result["creator_telegram_id"]), target_key=result["target_key"], target_name=result["target_name"], destination=result["destination"], message_thread_id=result.get("message_thread_id"), text=result["text"], entities=result.get("entities") or [], rich_message=result.get("rich_message"), media_paths=result.get("media_paths") or [], attempts=int(result["attempts"]), event_enabled=bool(result.get("event_enabled")), delivery_mode=result.get("delivery_mode", "separate"))

    async def claim_repost(self) -> dict | None:
        return await self.client.request("POST", "/internal/bot/v1/reposts/claim")

    async def finish_repost(self, job: dict, status: str, *, reason: str = "", message_ids: list[int] | None = None, retry_seconds: int = 0) -> None:
        await self.client.request("POST", f"/internal/bot/v1/reposts/{job['id']}/result", json={
            "attempt": job["attempts"], "status": status, "reason": reason,
            "message_ids": message_ids or [], "retry_seconds": retry_seconds,
        })

    async def delivery_succeeded(self, delivery_id: int, external_id: str, message_ids: list[int] | None = None) -> None:
        await self.client.request("POST", f"/internal/bot/v1/deliveries/{delivery_id}/succeeded", json={"external_id": external_id, "message_ids": message_ids or []})

    async def delivery_failed(self, delivery_id: int, error: str, max_attempts: int) -> None:
        await self.client.request("POST", f"/internal/bot/v1/deliveries/{delivery_id}/failed", json={"reason": error, "max_attempts": max_attempts})

    async def terminal_notifications(self) -> list[dict]:
        return await self.client.request("GET", "/internal/bot/v1/publication-notifications")

    async def mark_notified(self, post_id: int) -> None:
        await self.client.request("POST", f"/internal/bot/v1/publication-notifications/{post_id}/sent")

    async def ai_failure_notifications(self) -> list[dict]:
        return await self.client.request(
            "GET", "/internal/bot/v1/ai-topics/failure-notifications"
        )

    async def mark_ai_failure_notified(self, job_id: int) -> None:
        await self.client.request(
            "POST",
            f"/internal/bot/v1/ai-topics/failure-notifications/{job_id}/sent",
        )

    async def claim_notification(self) -> dict | None:
        return await self.client.request(
            "POST", "/internal/bot/v1/outbox/notifications/claim"
        )

    async def notification_succeeded(self, notification_id: int) -> None:
        await self.client.request(
            "POST",
            f"/internal/bot/v1/outbox/notifications/{notification_id}/succeeded",
        )

    async def notification_failed(
        self, notification_id: int, reason: str, max_attempts: int
    ) -> None:
        await self.client.request(
            "POST",
            f"/internal/bot/v1/outbox/notifications/{notification_id}/failed",
            json={"reason": reason[:1000], "max_attempts": max_attempts},
        )

    @staticmethod
    def _page(payload: dict) -> Page:
        return Page(
            items=payload["items"],
            page=int(payload["page"]),
            page_size=int(payload["page_size"]),
            total=int(payload["total"]),
        )
