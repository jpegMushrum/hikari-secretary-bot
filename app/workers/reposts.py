from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter


async def deliver_repost(context, job: dict) -> None:
    try:
        messages = await context.bot.forward_messages(
            chat_id=job["destination"], from_chat_id=job["source_chat_id"],
            message_ids=job["message_ids"], message_thread_id=job["message_thread_id"],
        )
    except TelegramRetryAfter as exc:
        status = "retry" if job["attempts"] < context.settings.max_delivery_attempts else "needs_decision"
        await context.db.finish_repost(job, status, reason="Telegram ограничил частоту отправки",
                                       retry_seconds=min(max(int(exc.retry_after), 1), 86400))
        return
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        message = exc.message.lower()
        source_unavailable = any(term in message for term in (
            "message to forward not found", "message can't be forwarded",
            "messages can't be forwarded", "protected content", "message_id_invalid",
        ))
        await context.db.finish_repost(
            job, "source_unavailable" if source_unavailable else "needs_decision",
            reason="Оригинал недоступен для пересылки" if source_unavailable else "Telegram отклонил пересылку в выбранный чат",
        )
        return
    except Exception:
        # A transport failure can occur after Telegram accepts the request.
        await context.db.finish_repost(job, "needs_decision", reason="Результат отправки неизвестен. Проверьте чат")
        return
    ids = [message.message_id for message in messages]
    if len(ids) != len(job["message_ids"]):
        await context.db.finish_repost(job, "source_unavailable", message_ids=ids,
                                       reason="Telegram переслал только часть оригинала. Проверьте чат")
        return
    await context.db.finish_repost(job, "sent", message_ids=ids)
