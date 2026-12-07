import asyncio
import html
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Set

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot_avito.handlers import ReviewCb
from core.avito_client import AvitoAPIError, AvitoClient, AvitoRateLimitError
from core.config import Settings
from core.repositories.avito_repo import AvitoRepository

log = logging.getLogger("bot_avito.pollers")

PAYWALL_STUB = "Перейдите на подписку с API мессенджера"
MAX_CHAT_RETRIES = 10


def _parse_seen_ids(raw: str | None) -> List[str]:
    if not raw:
        return []
    if raw.startswith("["):
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(x) for x in data]
        except json.JSONDecodeError:
            pass
    return [raw]


def _pack_seen_ids(ids: List[str], max_len: int = 40) -> str:
    deduped = list(dict.fromkeys(ids))
    return json.dumps(deduped[-max_len:], ensure_ascii=False)


def _extract_body(msg: Dict[str, Any]) -> str:
    msg_type = msg.get("type", "text")
    content = msg.get("content") or {}

    if msg_type == "text":
        return content.get("text", "")
    if msg_type == "image":
        return "[Изображение]"
    if msg_type == "voice":
        return "[Голосовое сообщение]"
    if msg_type == "link":
        link_data = content.get("link") or {}
        return f"[Ссылка] {link_data.get('text') or link_data.get('url', '')}"
    if msg_type == "item":
        item_data = content.get("item") or {}
        return f"[Объявление] {item_data.get('title', '')}"
    if msg_type == "call":
        return "[Звонок]"
    if msg_type == "location":
        return "[Геолокация]"
    if msg_type == "system":
        return content.get("text", "[Системное сообщение]")
    return f"[{msg_type}]"


def _format_chat_messages(chat: Dict[str, Any], messages: List[Dict[str, Any]]) -> str:
    first_author = messages[0].get("author_id")
    sender = next(
        (u.get("name") for u in chat.get("users", []) if u.get("id") == first_author),
        "Покупатель",
    )
    ctx_val = (chat.get("context") or {}).get("value") or {}
    title = ctx_val.get("title") or "Чат Авито"
    chat_id = chat["id"]
    chat_url = f"https://www.avito.ru/profile/messenger/channel/{chat_id}"

    last_ts = messages[-1].get("created")
    t_str = datetime.fromtimestamp(last_ts).strftime("%d.%m %H:%M") if last_ts else ""
    body = "\n".join(m["_extracted_body"] for m in messages if m.get("_extracted_body"))

    return (
        f"<b>Новое сообщение на Авито</b> {t_str}\n"
        f"<b>Товар:</b> {html.escape(title)}\n"
        f"<b>От:</b> {html.escape(sender)}\n\n"
        f"{html.escape(body)}\n\n"
        f"<a href=\"{chat_url}\">Открыть диалог</a>"
    )


def _format_fallback_alert(chat: Dict[str, Any]) -> str:
    ctx_val = (chat.get("context") or {}).get("value") or {}
    title = ctx_val.get("title") or "Чат Авито"
    chat_id = chat["id"]
    chat_url = f"https://www.avito.ru/profile/messenger/channel/{chat_id}"
    return (
        f"<b>Новое сообщение на Авито</b>\n"
        f"<b>Товар:</b> {html.escape(title)}\n\n"
        f"[Текст скрыт API Авито, откройте диалог]\n\n"
        f"<a href=\"{chat_url}\">Открыть диалог</a>"
    )


async def _fetch_v3_with_fast_retry(client: AvitoClient, chat_id: str) -> List[Dict[str, Any]]:
    try:
        return await client.get_chat_messages(chat_id, limit=15)
    except AvitoAPIError as exc:
        if exc.status == 402:
            await asyncio.sleep(2)
            return await client.get_chat_messages(chat_id, limit=15)
        raise


async def _poll_single_account(
    bot: Bot,
    repo: AvitoRepository,
    acc: Dict[str, Any],
    get_client,
    retry_counts: Dict[str, int],
) -> None:
    acc_id = acc["id"]
    owner_user_id = int(acc["avito_user_id"])
    client: AvitoClient = get_client(acc)

    chats = await client.get_chats(limit=20)
    raw_cursors = await repo.get_chat_cursors(acc_id)

    # При самом первом запуске сохраняем метаданные последних 20 чатов и ставим курсоры без пушей
    if not raw_cursors:
        initial_map: Dict[str, str] = {}
        for c in chats:
            cid = c.get("id")
            mid = (c.get("last_message") or {}).get("id")
            if cid and mid:
                initial_map[cid] = _pack_seen_ids([str(mid)])
                await repo.upsert_chat_and_messages(acc_id, c, owner_user_id, [])
        await repo.upsert_chat_cursors(acc_id, initial_map)
        log.info("Indexed %d chats for account_id=%s", len(initial_map), acc_id)
        return

    recipients = await repo.get_account_recipients(acc_id)
    updated_cursors: Dict[str, str] = {}

    for chat in chats:
        chat_id = chat.get("id")
        last_msg = chat.get("last_message") or {}
        latest_id = str(last_msg.get("id") or "")
        if not chat_id or not latest_id:
            continue

        seen_list = _parse_seen_ids(raw_cursors.get(chat_id))
        seen_set: Set[str] = set(seen_list)

        if latest_id in seen_set:
            retry_counts.pop(chat_id, None)
            continue

        is_outgoing_trigger = (
            last_msg.get("direction") == "out" or last_msg.get("author_id") == owner_user_id
        )

        # Забираем историю v3/messages и для входящих, и для твоих исходящих ответов
        try:
            raw_messages = await _fetch_v3_with_fast_retry(client, chat_id)
        except AvitoAPIError as exc:
            tries = retry_counts.get(chat_id, 0) + 1
            retry_counts[chat_id] = tries
            log.warning(
                "v3/messages failed for chat=%s (try %d/%d): %s",
                chat_id,
                tries,
                MAX_CHAT_RETRIES,
                exc,
            )
            if tries >= MAX_CHAT_RETRIES:
                updated_cursors[chat_id] = _pack_seen_ids(seen_list + [latest_id])
                retry_counts.pop(chat_id, None)
                await repo.upsert_chat_and_messages(acc_id, chat, owner_user_id, [])
                if not is_outgoing_trigger:
                    fallback_text = _format_fallback_alert(chat)
                    for tg_id in recipients:
                        try:
                            await bot.send_message(tg_id, fallback_text, disable_web_page_preview=True)
                        except Exception as send_exc:
                            log.warning("Failed to send fallback alert to %s: %s", tg_id, send_exc)
            continue

        archive_batch: List[Dict[str, Any]] = []
        new_incoming_alerts: List[Dict[str, Any]] = []
        confirmed_ids: List[str] = []
        has_stub = False

        for m in reversed(raw_messages):
            mid = str(m.get("id") or "")
            if not mid:
                continue

            body = _extract_body(m)
            if PAYWALL_STUB in body:
                has_stub = True
                continue

            enriched = dict(m)
            enriched["_extracted_body"] = body
            archive_batch.append(enriched)

            if mid in seen_set:
                continue

            confirmed_ids.append(mid)
            if m.get("direction") == "out" or m.get("author_id") == owner_user_id:
                continue
            if m.get("type") == "system":
                continue

            new_incoming_alerts.append(enriched)

        # Всегда сохраняем чат и все валидные сообщения (и входящие, и твои ответы) в БД
        saved_cnt = await repo.upsert_chat_and_messages(acc_id, chat, owner_user_id, archive_batch)
        if saved_cnt > 0:
            log.info("Archived %d message(s) for chat=%s", saved_cnt, chat_id)

        new_seen = seen_list + confirmed_ids
        if latest_id in set(new_seen):
            retry_counts.pop(chat_id, None)
        else:
            tries = retry_counts.get(chat_id, 0) + 1
            retry_counts[chat_id] = tries
            log.warning(
                "latest_id=%s not ready in v3/messages for chat=%s (stub=%s, try %d/%d)",
                latest_id[:10],
                chat_id,
                has_stub,
                tries,
                MAX_CHAT_RETRIES,
            )
            if tries >= MAX_CHAT_RETRIES:
                new_seen.append(latest_id)
                retry_counts.pop(chat_id, None)
                if not new_incoming_alerts and not is_outgoing_trigger:
                    fallback_text = _format_fallback_alert(chat)
                    for tg_id in recipients:
                        try:
                            await bot.send_message(tg_id, fallback_text, disable_web_page_preview=True)
                        except Exception as send_exc:
                            log.warning("Failed to send fallback alert to %s: %s", tg_id, send_exc)

        if new_seen != seen_list:
            updated_cursors[chat_id] = _pack_seen_ids(new_seen)

        if not new_incoming_alerts:
            continue

        log.info(
            "account_id=%s | chat=%s | sending %d new incoming message(s) to %s",
            acc_id,
            chat_id,
            len(new_incoming_alerts),
            recipients,
        )
        alert_text = _format_chat_messages(chat, new_incoming_alerts)
        for tg_id in recipients:
            try:
                await bot.send_message(tg_id, alert_text, disable_web_page_preview=True)
            except Exception as exc:
                log.warning("Failed to send chat alert to %s: %s", tg_id, exc)

    await repo.upsert_chat_cursors(acc_id, updated_cursors)


async def chat_poller_loop(bot: Bot, repo: AvitoRepository, settings: Settings, get_client) -> None:
    log.info("Chat poller started (interval=%ss)", settings.chat_poll_interval_sec)
    acc_skip_until: Dict[int, float] = {}
    acc_backoff: Dict[int, int] = {}
    retry_counts: Dict[str, int] = {}

    while True:
        try:
            accounts = await repo.get_configured_accounts()
        except Exception as exc:
            log.exception("Failed to load accounts from DB: %s", exc)
            await asyncio.sleep(settings.chat_poll_interval_sec)
            continue

        now = asyncio.get_running_loop().time()
        for acc in accounts:
            acc_id = acc["id"]
            if now < acc_skip_until.get(acc_id, 0):
                continue
            try:
                await _poll_single_account(bot, repo, acc, get_client, retry_counts)
                acc_backoff[acc_id] = settings.chat_poll_interval_sec
            except AvitoRateLimitError as exc:
                delay = min(max(acc_backoff.get(acc_id, 30) * 2, exc.retry_after or 60), 300)
                acc_backoff[acc_id] = delay
                acc_skip_until[acc_id] = now + delay
                log.warning("account_id=%s hit 429, pausing this account for %ss", acc_id, delay)
            except (AvitoAPIError, Exception) as exc:
                delay = min(acc_backoff.get(acc_id, settings.chat_poll_interval_sec) * 2, 300)
                acc_backoff[acc_id] = delay
                acc_skip_until[acc_id] = now + delay
                log.warning("account_id=%s poll error (%s), pausing for %ss", acc_id, exc, delay)

        await asyncio.sleep(settings.chat_poll_interval_sec)


async def review_poller_loop(bot: Bot, repo: AvitoRepository, settings: Settings, get_client) -> None:
    log.info("Review poller started (interval=%ss)", settings.review_poll_interval_sec)
    while True:
        try:
            accounts = await repo.get_configured_accounts()
            for acc in accounts:
                try:
                    client: AvitoClient = get_client(acc)
                    reviews = await client.get_reviews(offset=0, limit=20)
                    new_unanswered = await repo.save_new_reviews(acc["id"], reviews)
                    if not new_unanswered:
                        continue

                    recipients = await repo.get_account_recipients(acc["id"])
                    for rev in new_unanswered:
                        kb = InlineKeyboardMarkup(
                            inline_keyboard=[
                                [
                                    InlineKeyboardButton(
                                        text="Ответить",
                                        callback_data=ReviewCb(
                                            action="reply", review_id=int(rev["id"])
                                        ).pack(),
                                    )
                                ]
                            ]
                        )
                        msg = (
                            f"<b>Новый отзыв на Авито ({rev.get('score')}*)</b>\n"
                            f"ID: <code>{rev['id']}</code>\n\n"
                            f"{html.escape(rev.get('text') or '(без текста)')}"
                        )
                        for tg_id in recipients:
                            try:
                                await bot.send_message(tg_id, msg, reply_markup=kb)
                            except Exception as exc:
                                log.warning("Failed to send review alert to %s: %s", tg_id, exc)
                except Exception as exc:
                    log.warning("Review poll error for account_id=%s: %s", acc["id"], exc)
        except Exception as exc:
            log.exception("Review poller DB error: %s", exc)

        await asyncio.sleep(settings.review_poll_interval_sec)
