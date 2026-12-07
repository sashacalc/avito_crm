import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.db import Database


def _ts_to_utc_str(ts: Optional[int]) -> Optional[str]:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class AvitoRepository:
    def __init__(self, db: Database):
        self.db = db

    # ---------- ACCOUNTS & ACCESS ----------
    async def get_user_access(self, telegram_id: int) -> Optional[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT a.*, au.role
                FROM account_users au
                JOIN accounts a ON a.id = au.account_id
                WHERE au.telegram_id = ?
                ORDER BY au.role DESC
                LIMIT 1
                """,
                (telegram_id,),
            ) as cur:
                row = await cur.fetchone()
        return dict(row) if row else None

    async def get_configured_accounts(self) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT * FROM accounts
                WHERE onboarding_complete = 1
                  AND avito_client_id IS NOT NULL AND avito_client_id != ''
                  AND avito_client_secret_enc IS NOT NULL AND avito_client_secret_enc != ''
                  AND avito_user_id IS NOT NULL
                """
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def get_account_recipients(self, account_id: int) -> List[int]:
        async with self.db.session() as conn:
            async with conn.execute(
                "SELECT telegram_id FROM account_users WHERE account_id = ?",
                (account_id,),
            ) as cur:
                return [int(r[0]) for r in await cur.fetchall()]

    # ---------- ITEMS & STATS ----------
    async def upsert_items(self, account_id: int, items: List[Dict[str, Any]]) -> int:
        async with self.db.session(write=True) as conn:
            for item in items:
                price_kop = (
                    int(round(float(item["price"]) * 100))
                    if item.get("price") is not None
                    else None
                )
                await conn.execute(
                    """
                    INSERT INTO avito_items (
                        avito_item_id, account_id, title, status, url, current_price_kop, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(avito_item_id) DO UPDATE SET
                        title = excluded.title,
                        status = excluded.status,
                        url = COALESCE(excluded.url, avito_items.url),
                        current_price_kop = COALESCE(excluded.current_price_kop, avito_items.current_price_kop),
                        updated_at = datetime('now')
                    WHERE avito_items.account_id = excluded.account_id
                    """,
                    (
                        int(item["id"]),
                        account_id,
                        item.get("title", f"ID {item['id']}"),
                        item.get("status", "active"),
                        item.get("url"),
                        price_kop,
                    ),
                )
        return len(items)

    async def get_active_items(self, account_id: int) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT avito_item_id, title, status, current_price_kop, cpx_bid_kop, cpx_daily_limit_kop
                FROM avito_items
                WHERE account_id = ? AND status = 'active'
                ORDER BY title
                """,
                (account_id,),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def update_item_cpx_cache(
        self, account_id: int, item_id: int, bid_kop: Optional[int], daily_limit_kop: Optional[int]
    ) -> None:
        async with self.db.session(write=True) as conn:
            await conn.execute(
                """
                UPDATE avito_items
                SET cpx_bid_kop = ?, cpx_daily_limit_kop = ?, updated_at = datetime('now')
                WHERE account_id = ? AND avito_item_id = ?
                """,
                (bid_kop, daily_limit_kop, account_id, item_id),
            )

    async def upsert_daily_item_stats(
        self, account_id: int, stat_date: str, groupings: List[Dict[str, Any]]
    ) -> int:
        async with self.db.session(write=True) as conn:
            for g in groupings:
                item_id = g.get("id")
                if not item_id:
                    continue
                raw_m = g.get("metrics", [])
                m = (
                    {x["slug"]: x.get("value", 0) for x in raw_m if "slug" in x}
                    if isinstance(raw_m, list)
                    else raw_m
                )

                await conn.execute(
                    """
                    INSERT OR IGNORE INTO avito_items (avito_item_id, account_id, title, status)
                    VALUES (?, ?, ?, 'unknown')
                    """,
                    (int(item_id), account_id, f"ID {item_id}"),
                )
                await conn.execute(
                    """
                    INSERT INTO avito_daily_item_stats (
                        account_id, avito_item_id, stat_date,
                        impressions, views, contacts, contacts_phone, contacts_messenger,
                        favorites, ordered_items, delivered_items,
                        ordered_revenue_kop, delivered_revenue_kop,
                        gross_spend_kop, commission_kop, data_source, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'stats_v2', datetime('now'))
                    ON CONFLICT(account_id, avito_item_id, stat_date) DO UPDATE SET
                        impressions = excluded.impressions,
                        views = excluded.views,
                        contacts = excluded.contacts,
                        contacts_phone = excluded.contacts_phone,
                        contacts_messenger = excluded.contacts_messenger,
                        favorites = excluded.favorites,
                        ordered_items = excluded.ordered_items,
                        delivered_items = excluded.delivered_items,
                        ordered_revenue_kop = excluded.ordered_revenue_kop,
                        delivered_revenue_kop = excluded.delivered_revenue_kop,
                        gross_spend_kop = excluded.gross_spend_kop,
                        commission_kop = excluded.commission_kop,
                        data_source = 'stats_v2',
                        fetched_at = datetime('now')
                    """,
                    (
                        account_id,
                        int(item_id),
                        stat_date,
                        int(m.get("impressions", 0)),
                        int(m.get("views", 0)),
                        int(m.get("contacts", 0)),
                        int(m.get("contactsShowPhone", 0)),
                        int(m.get("contactsMessenger", 0)),
                        int(m.get("favorites", 0)),
                        int(m.get("orderedItems", 0)),
                        int(m.get("deliveredItems", 0)),
                        int(m.get("orderedItemsPrice", 0)),
                        int(m.get("deliveredItemsPrice", 0)),
                        int(m.get("allSpending", 0)),
                        int(m.get("commission", 0)),
                    ),
                )
        return len(groupings)

    async def get_recent_funnel_summary(self, account_id: int, days: int = 7) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT
                    s.avito_item_id,
                    COALESCE(i.title, 'ID ' || s.avito_item_id) AS title,
                    SUM(s.impressions) AS impressions,
                    SUM(s.views) AS views,
                    SUM(s.contacts) AS contacts,
                    SUM(s.ordered_items) AS ordered_items,
                    SUM(s.delivered_items) AS delivered_items,
                    SUM(s.clean_ad_spend_kop) AS clean_ad_spend_kop,
                    SUM(s.commission_kop) AS commission_kop,
                    SUM(s.delivered_revenue_kop) AS delivered_revenue_kop
                FROM avito_daily_item_stats s
                LEFT JOIN avito_items i ON i.avito_item_id = s.avito_item_id
                WHERE s.account_id = ?
                  AND s.stat_date >= date('now', '+3 hours', ?)
                GROUP BY s.avito_item_id
                ORDER BY clean_ad_spend_kop DESC
                LIMIT 10
                """,
                (account_id, f"-{days} days"),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    # ---------- CHAT STATE & MESSAGE ARCHIVE ----------
    async def get_chat_cursors(self, account_id: int) -> Dict[str, str]:
        async with self.db.session() as conn:
            async with conn.execute(
                "SELECT chat_id, last_message_id FROM avito_chat_state WHERE account_id = ?",
                (account_id,),
            ) as cur:
                return {str(r[0]): str(r[1]) for r in await cur.fetchall()}

    async def upsert_chat_cursors(self, account_id: int, cursors: Dict[str, str]) -> None:
        if not cursors:
            return
        async with self.db.session(write=True) as conn:
            for chat_id, msg_id in cursors.items():
                await conn.execute(
                    """
                    INSERT INTO avito_chat_state (account_id, chat_id, last_message_id, updated_at)
                    VALUES (?, ?, ?, datetime('now'))
                    ON CONFLICT(account_id, chat_id) DO UPDATE SET
                        last_message_id = excluded.last_message_id,
                        updated_at = datetime('now')
                    """,
                    (account_id, chat_id, msg_id),
                )

    async def upsert_chat_and_messages(
        self,
        account_id: int,
        chat: Dict[str, Any],
        owner_user_id: int,
        messages: List[Dict[str, Any]],
    ) -> int:
        """
        Сохраняет карточку чата в avito_chats и архивирует сообщения (входящие + исходящие)
        в avito_messages. Повторные вставки безопасно игнорируются.
        """
        chat_id = str(chat.get("id") or "")
        if not chat_id:
            return 0

        ctx = chat.get("context") or {}
        ctx_val = ctx.get("value") or {}
        raw_item_id = ctx_val.get("id") if ctx.get("type") == "item" else None
        avito_item_id = int(raw_item_id) if raw_item_id else None
        item_title = ctx_val.get("title")

        buyer = next(
            (u for u in chat.get("users", []) if u.get("id") and int(u["id"]) != owner_user_id),
            None,
        )
        buyer_avito_id = int(buyer["id"]) if buyer else None
        buyer_name = buyer.get("name") if buyer else None

        chat_url = f"https://www.avito.ru/profile/messenger/channel/{chat_id}"
        created_at = _ts_to_utc_str(chat.get("created"))
        last_msg_ts = max(
            [int(chat.get("updated") or 0)] + [int(m.get("created") or 0) for m in messages]
        )
        last_message_at = _ts_to_utc_str(last_msg_ts)

        saved_count = 0
        async with self.db.session(write=True) as conn:
            if avito_item_id:
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO avito_items (avito_item_id, account_id, title, status)
                    VALUES (?, ?, ?, 'unknown')
                    """,
                    (avito_item_id, account_id, item_title or f"ID {avito_item_id}"),
                )

            await conn.execute(
                """
                INSERT INTO avito_chats (
                    account_id, chat_id, avito_item_id, item_title,
                    buyer_avito_id, buyer_name, chat_url,
                    created_at, last_message_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(account_id, chat_id) DO UPDATE SET
                    avito_item_id = COALESCE(excluded.avito_item_id, avito_chats.avito_item_id),
                    item_title = COALESCE(excluded.item_title, avito_chats.item_title),
                    buyer_avito_id = COALESCE(excluded.buyer_avito_id, avito_chats.buyer_avito_id),
                    buyer_name = COALESCE(excluded.buyer_name, avito_chats.buyer_name),
                    last_message_at = MAX(
                        COALESCE(avito_chats.last_message_at, ''),
                        COALESCE(excluded.last_message_at, '')
                    ),
                    updated_at = datetime('now')
                """,
                (
                    account_id,
                    chat_id,
                    avito_item_id,
                    item_title,
                    buyer_avito_id,
                    buyer_name,
                    chat_url,
                    created_at,
                    last_message_at,
                ),
            )

            for m in messages:
                mid = str(m.get("id") or "")
                if not mid:
                    continue
                author_id = int(m["author_id"]) if m.get("author_id") is not None else None
                direction = m.get("direction")
                if direction not in ("in", "out"):
                    direction = "out" if author_id == owner_user_id else "in"
                sent_at = _ts_to_utc_str(m.get("created")) or datetime.now(timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )

                cur = await conn.execute(
                    """
                    INSERT OR IGNORE INTO avito_messages (
                        account_id, message_id, chat_id, author_id,
                        direction, msg_type, body, sent_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        account_id,
                        mid,
                        chat_id,
                        author_id,
                        direction,
                        str(m.get("type") or "text"),
                        m.get("_extracted_body", ""),
                        sent_at,
                    ),
                )
                saved_count += cur.rowcount

        return saved_count

    async def get_pending_order_chats_without_buyer(self, account_id: int) -> List[str]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT DISTINCT chat_id
                FROM avito_orders
                WHERE account_id = ?
                  AND crm_status = 'pending'
                  AND chat_id IS NOT NULL
                  AND (buyer_name IS NULL OR TRIM(buyer_name) = '')
                """,
                (account_id,),
            ) as cur:
                return [str(r["chat_id"]) for r in await cur.fetchall()]

    async def update_avito_order_buyer(
        self,
        account_id: int,
        chat_id: str,
        buyer_avito_id: Optional[int],
        buyer_name: Optional[str],
    ) -> None:
        clean_name = (buyer_name or "").strip() or None
        async with self.db.session(write=True) as conn:
            await conn.execute(
                """
                UPDATE avito_orders
                SET buyer_avito_id = COALESCE(?, buyer_avito_id),
                    buyer_name = COALESCE(?, buyer_name),
                    updated_at = datetime('now')
                WHERE account_id = ? AND chat_id = ?
                """,
                (buyer_avito_id, clean_name, account_id, chat_id),
            )
            await conn.execute(
                """
                UPDATE avito_chats
                SET buyer_avito_id = COALESCE(?, buyer_avito_id),
                    buyer_name = COALESCE(?, buyer_name)
                WHERE account_id = ? AND chat_id = ?
                  AND (buyer_name IS NULL OR TRIM(buyer_name) = '')
                """,
                (buyer_avito_id, clean_name, account_id, chat_id),
            )

    async def get_recent_chats_for_sale(
        self,
        account_id: int,
        product_id: Optional[int] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """
        Для Бота 1 (оформление продажи): возвращает последние чаты покупателей.
        Если передан product_id, сначала идут покупатели, писавшие именно по объявлениям этого товара.
        """
        async with self.db.session() as conn:
            if product_id is not None:
                async with conn.execute(
                    """
                    SELECT
                        c.chat_id,
                        c.buyer_avito_id,
                        COALESCE(c.buyer_name, 'Покупатель') AS buyer_name,
                        COALESCE(c.item_title, 'Чат') AS item_title,
                        c.last_message_at,
                        c.chat_url,
                        CASE WHEN pai.product_id IS NOT NULL THEN 1 ELSE 0 END AS is_same_product
                    FROM avito_chats c
                    LEFT JOIN product_avito_items pai
                           ON pai.account_id = c.account_id
                          AND pai.avito_item_id = c.avito_item_id
                          AND pai.product_id = ?
                    WHERE c.account_id = ?
                      AND c.buyer_avito_id IS NOT NULL
                    ORDER BY is_same_product DESC, c.last_message_at DESC
                    LIMIT ?
                    """,
                    (product_id, account_id, limit),
                ) as cur:
                    return [dict(r) for r in await cur.fetchall()]

            async with conn.execute(
                """
                SELECT
                    chat_id,
                    buyer_avito_id,
                    COALESCE(buyer_name, 'Покупатель') AS buyer_name,
                    COALESCE(item_title, 'Чат') AS item_title,
                    last_message_at,
                    chat_url,
                    0 AS is_same_product
                FROM avito_chats
                WHERE account_id = ?
                  AND buyer_avito_id IS NOT NULL
                ORDER BY last_message_at DESC
                LIMIT ?
                """,
                (account_id, limit),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def get_chat_history(
        self, account_id: int, chat_id: str, limit: int = 30
    ) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT message_id, author_id, direction, msg_type, body, sent_at
                FROM avito_messages
                WHERE account_id = ? AND chat_id = ?
                ORDER BY sent_at DESC
                LIMIT ?
                """,
                (account_id, chat_id, limit),
            ) as cur:
                rows = [dict(r) for r in await cur.fetchall()]
        rows.reverse()
        return rows

    # ---------- REVIEWS ----------
    async def save_new_reviews(
        self, account_id: int, reviews: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        unanswered_new: List[Dict[str, Any]] = []
        async with self.db.session(write=True) as conn:
            for r in reviews:
                rev_id = r.get("id")
                if not rev_id:
                    continue
                cur = await conn.execute(
                    "SELECT 1 FROM avito_reviews WHERE account_id = ? AND review_id = ?",
                    (account_id, int(rev_id)),
                )
                if await cur.fetchone():
                    continue

                answered = 1 if r.get("answer") else 0
                await conn.execute(
                    """
                    INSERT INTO avito_reviews (account_id, review_id, score, review_text, answered)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (account_id, int(rev_id), r.get("score"), r.get("text"), answered),
                )
                if not answered:
                    unanswered_new.append(r)
        return unanswered_new

    async def get_unanswered_reviews(self, account_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT review_id, score, review_text
                FROM avito_reviews
                WHERE account_id = ? AND answered = 0
                ORDER BY review_id DESC
                LIMIT ?
                """,
                (account_id, limit),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def mark_review_answered(self, account_id: int, review_id: int, answer_id: Optional[int]) -> None:
        async with self.db.session(write=True) as conn:
            await conn.execute(
                "UPDATE avito_reviews SET answered = 1, answer_id = ? WHERE account_id = ? AND review_id = ?",
                (answer_id, account_id, review_id),
            )

    # ---------- SYNC JOBS OUTBOX ----------
    async def claim_next_job(self) -> Optional[Dict[str, Any]]:
        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                """
                SELECT * FROM sync_jobs
                WHERE status = 'pending' AND attempts < 5
                ORDER BY id ASC
                LIMIT 1
                """
            )
            row = await cur.fetchone()
            if not row:
                return None
            job = dict(row)
            await conn.execute(
                """
                UPDATE sync_jobs
                SET status = 'processing', attempts = attempts + 1, updated_at = datetime('now')
                WHERE id = ?
                """,
                (job["id"],),
            )
        job["payload"] = json.loads(job["payload_json"])
        return job

    async def finish_job(self, job_id: int, ok: bool, error: Optional[str] = None) -> None:
        async with self.db.session(write=True) as conn:
            await conn.execute(
                """
                UPDATE sync_jobs
                SET status = ?, last_error = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                ("done" if ok else "failed", error, job_id),
            )

    async def get_stock_push_targets(self, account_id: int, product_id: int) -> Optional[Dict[str, Any]]:
        async with self.db.session() as conn:
            cur = await conn.execute(
                "SELECT total_quantity, name, variant FROM products WHERE id = ? AND account_id = ?",
                (product_id, account_id),
            )
            prod = await cur.fetchone()
            if not prod:
                return None
            cur = await conn.execute(
                """
                SELECT avito_item_id FROM product_avito_items
                WHERE account_id = ? AND product_id = ? AND is_primary_for_stock = 1
                """,
                (account_id, product_id),
            )
            item_ids = [int(r[0]) for r in await cur.fetchall()]
        return {"product": dict(prod), "item_ids": item_ids}

# ---------- AVITO ORDERS ----------
    async def upsert_avito_orders(
        self, account_id: int, orders: List[Dict[str, Any]]
    ) -> int:
        saved = 0
        async with self.db.session(write=True) as conn:
            for o in orders:
                oid = str(o.get("id") or "")
                if not oid:
                    continue
                items = o.get("items") or []
                first_chat_id = next((it.get("chatId") for it in items if it.get("chatId")), None)
                delivery = o.get("delivery") or {}
                prices = o.get("prices") or {}
                total_kop = int(round(float(prices.get("price", 0)) * 100))
                comm_kop = int(round(float(prices.get("commission", 0)) * 100))

                buyer_avito_id = None
                buyer_name = None
                if first_chat_id:
                    cur_c = await conn.execute(
                        "SELECT buyer_avito_id, buyer_name FROM avito_chats WHERE account_id = ? AND chat_id = ?",
                        (account_id, first_chat_id),
                    )
                    crow = await cur_c.fetchone()
                    if crow:
                        buyer_avito_id = crow["buyer_avito_id"]
                        buyer_name = crow["buyer_name"]

                await conn.execute(
                    """
                    INSERT INTO avito_orders (
                        account_id, avito_order_id, status, delivery_service, tracking_number,
                        chat_id, buyer_avito_id, buyer_name, items_json,
                        total_price_kop, api_commission_kop, avito_created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(account_id, avito_order_id) DO UPDATE SET
                        status = excluded.status,
                        delivery_service = COALESCE(excluded.delivery_service, avito_orders.delivery_service),
                        tracking_number = COALESCE(excluded.tracking_number, avito_orders.tracking_number),
                        buyer_avito_id = COALESCE(excluded.buyer_avito_id, avito_orders.buyer_avito_id),
                        buyer_name = COALESCE(NULLIF(TRIM(excluded.buyer_name), ''), avito_orders.buyer_name),
                        items_json = excluded.items_json,
                        updated_at = datetime('now')
                    """,
                    (
                        account_id,
                        oid,
                        str(o.get("status") or "unknown"),
                        delivery.get("serviceName"),
                        delivery.get("trackingNumber") or delivery.get("dispatchNumber"),
                        first_chat_id,
                        buyer_avito_id,
                        buyer_name,
                        json.dumps(items, ensure_ascii=False),
                        total_kop,
                        comm_kop,
                        o.get("createdAt"),
                    ),
                )
                saved += 1
        return saved

    async def get_pending_avito_orders(
        self, account_id: int, limit: int = 15
    ) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT * FROM avito_orders
                WHERE account_id = ? AND crm_status = 'pending' AND status != 'canceled'
                ORDER BY avito_created_at DESC
                LIMIT ?
                """,
                (account_id, limit),
            ) as cur:
                rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            r["items"] = json.loads(r["items_json"])
        return rows

    async def get_avito_order(
        self, account_id: int, avito_order_id: str
    ) -> Optional[Dict[str, Any]]:
        async with self.db.session() as conn:
            cur = await conn.execute(
                "SELECT * FROM avito_orders WHERE account_id = ? AND avito_order_id = ?",
                (account_id, avito_order_id),
            )
            row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["items"] = json.loads(d["items_json"])
        return d

    async def set_avito_order_crm_status(
        self,
        account_id: int,
        avito_order_id: str,
        crm_status: str,
        sales_order_id: Optional[int] = None,
    ) -> None:
        async with self.db.session(write=True) as conn:
            await conn.execute(
                """
                UPDATE avito_orders
                SET crm_status = ?, sales_order_id = COALESCE(?, sales_order_id), updated_at = datetime('now')
                WHERE account_id = ? AND avito_order_id = ?
                """,
                (crm_status, sales_order_id, account_id, avito_order_id),
            )

    async def get_products_for_avito_item(
        self, account_id: int, avito_item_id: int
    ) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT p.*
                FROM product_avito_items pai
                JOIN products p ON p.id = pai.product_id
                WHERE pai.account_id = ? AND pai.avito_item_id = ? AND p.is_archived = 0
                ORDER BY p.total_quantity DESC, p.id ASC
                """,
                (account_id, avito_item_id),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]