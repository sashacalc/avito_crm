import json
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from core.db import Database


def _allocate_commission(unit_prices_kop: List[int], total_comm_kop: int) -> List[int]:
    n = len(unit_prices_kop)
    if n == 0 or total_comm_kop <= 0:
        return [0] * n
    total_rev = sum(unit_prices_kop)
    if total_rev <= 0:
        base, rem = divmod(total_comm_kop, n)
        return [base + (1 if i < rem else 0) for i in range(n)]

    allocated = [(total_comm_kop * p) // total_rev for p in unit_prices_kop]
    rem = total_comm_kop - sum(allocated)
    if rem > 0:
        max_idx = max(range(n), key=lambda i: unit_prices_kop[i])
        allocated[max_idx] += rem
    return allocated


class SalesService:
    def __init__(self, db: Database, default_tz: str = "Europe/Moscow"):
        self.db = db
        self.default_tz = default_tz

    # ---------- SETTINGS & ACCESS ----------
    async def get_account_settings(self, account_id: int) -> Dict[str, bool]:
        async with self.db.session() as conn:
            cur = await conn.execute(
                "SELECT multi_item_sales, serial_number_tracking FROM settings WHERE account_id = ?",
                (account_id,),
            )
            row = await cur.fetchone()
        if not row:
            return {"multi_item_sales": False, "serial_number_tracking": False}
        return {
            "multi_item_sales": bool(row["multi_item_sales"]),
            "serial_number_tracking": bool(row["serial_number_tracking"]),
        }

    async def toggle_setting(self, account_id: int, field: str) -> Dict[str, bool]:
        if field not in ("multi_item_sales", "serial_number_tracking"):
            raise ValueError("Неизвестная настройка.")
        current = await self.get_account_settings(account_id)
        new_val = 0 if current[field] else 1
        async with self.db.session(write=True) as conn:
            await conn.execute(
                """
                INSERT INTO settings (account_id, multi_item_sales, serial_number_tracking)
                VALUES (?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    multi_item_sales = excluded.multi_item_sales,
                    serial_number_tracking = excluded.serial_number_tracking
                """,
                (
                    account_id,
                    new_val if field == "multi_item_sales" else int(current["multi_item_sales"]),
                    new_val if field == "serial_number_tracking" else int(current["serial_number_tracking"]),
                ),
            )
        return await self.get_account_settings(account_id)

    async def get_account_users(self, account_id: int) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT telegram_id, role, username, created_at
                FROM account_users
                WHERE account_id = ?
                ORDER BY role DESC, created_at ASC
                """,
                (account_id,),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def add_manager(
        self, account_id: int, telegram_id: int, username: Optional[str] = None
    ) -> None:
        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT role FROM account_users WHERE telegram_id = ? AND account_id = ?",
                (telegram_id, account_id),
            )
            row = await cur.fetchone()
            if row and row["role"] == "owner":
                raise ValueError("Этот Telegram ID уже владелец магазина.")
            await conn.execute(
                """
                INSERT INTO account_users (telegram_id, account_id, role, username)
                VALUES (?, ?, 'manager', ?)
                ON CONFLICT(telegram_id, account_id) DO UPDATE SET
                    username = COALESCE(excluded.username, account_users.username)
                """,
                (telegram_id, account_id, username),
            )

    async def remove_manager(self, account_id: int, telegram_id: int) -> bool:
        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "DELETE FROM account_users WHERE account_id = ? AND telegram_id = ? AND role = 'manager'",
                (account_id, telegram_id),
            )
            return cur.rowcount > 0

    # ---------- HISTORY READS ----------
    async def get_recent_orders(
        self, account_id: int, limit: int = 8, offset: int = 0
    ) -> Dict[str, Any]:
        async with self.db.session() as conn:
            total = (
                await (
                    await conn.execute(
                        "SELECT COUNT(*) FROM sales_orders WHERE account_id = ?", (account_id,)
                    )
                ).fetchone()
            )[0]
            async with conn.execute(
                """
                SELECT
                    so.id,
                    so.sale_date,
                    so.customer_name,
                    so.delivery_method,
                    so.status,
                    so.avito_chat_id,
                    so.avito_commission_kop,
                    COUNT(soi.id) AS items_cnt,
                    COALESCE(SUM(CASE WHEN soi.status = 'completed' THEN soi.sale_price_kop ELSE 0 END), 0) AS revenue_kop,
                    COALESCE(SUM(CASE WHEN soi.status = 'completed' THEN soi.gross_profit_kop - soi.allocated_commission_kop ELSE 0 END), 0) AS op_profit_kop
                FROM sales_orders so
                LEFT JOIN sales_order_items soi ON soi.sales_order_id = so.id
                WHERE so.account_id = ?
                GROUP BY so.id
                ORDER BY so.id DESC
                LIMIT ? OFFSET ?
                """,
                (account_id, limit, offset),
            ) as cur:
                rows = [dict(r) for r in await cur.fetchall()]
        return {"total": int(total), "orders": rows}

    async def get_order_details(self, account_id: int, order_id: int) -> Optional[Dict[str, Any]]:
        async with self.db.session() as conn:
            cur = await conn.execute(
                "SELECT * FROM sales_orders WHERE id = ? AND account_id = ?",
                (order_id, account_id),
            )
            row = await cur.fetchone()
            if not row:
                return None
            order = dict(row)

            async with conn.execute(
                """
                SELECT
                    soi.*,
                    p.name AS product_name,
                    p.variant AS product_variant
                FROM sales_order_items soi
                JOIN products p ON p.id = soi.product_id
                WHERE soi.sales_order_id = ? AND soi.account_id = ?
                ORDER BY soi.id ASC
                """,
                (order_id, account_id),
            ) as cur_i:
                order["items"] = [dict(r) for r in await cur_i.fetchall()]
        return order

    # ---------- SALES MUTATIONS ----------
    async def create_sale_order(
        self,
        account_id: int,
        customer_name: str,
        delivery_method: str,
        lines: List[Dict[str, Any]],
        avito_commission_kop: int = 0,
        avito_chat_id: Optional[str] = None,
        buyer_avito_id: Optional[int] = None,
        tz_name: Optional[str] = None,
        avito_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not lines:
            raise ValueError("Корзина пуста.")
        clean_customer = customer_name.strip()
        if not clean_customer:
            raise ValueError("Имя покупателя обязательно.")
        if delivery_method not in ("Avito Delivery", "Personal Meeting", "Other"):
            raise ValueError("Недопустимый способ доставки.")
        if avito_commission_kop < 0:
            raise ValueError("Комиссия не может быть отрицательной.")

        units: List[Dict[str, Any]] = []
        needed_by_prod: Dict[int, int] = {}
        for ln in lines:
            pid = int(ln["product_id"])
            qty = int(ln["quantity"])
            price_kop = int(ln["sale_price_kop"])
            if qty <= 0 or price_kop < 0:
                raise ValueError("Количество должно быть > 0, цена >= 0.")
            serials = ln.get("serial_numbers") or [None] * qty
            if len(serials) != qty:
                raise ValueError("Число серийников не совпадает с количеством.")
            needed_by_prod[pid] = needed_by_prod.get(pid, 0) + qty
            for sn in serials:
                units.append({"product_id": pid, "sale_price_kop": price_kop, "serial_number": sn})

        allocated_comms = _allocate_commission(
            [u["sale_price_kop"] for u in units], avito_commission_kop
        )
        sale_date_local = datetime.now(ZoneInfo(tz_name or self.default_tz)).strftime("%Y-%m-%d")

        async with self.db.session(write=True) as conn:
            products_map: Dict[int, Dict[str, Any]] = {}
            for pid, need_qty in needed_by_prod.items():
                cur = await conn.execute(
                    "SELECT * FROM products WHERE id = ? AND account_id = ?", (pid, account_id)
                )
                row = await cur.fetchone()
                if not row:
                    raise ValueError(f"Товар id={pid} не найден.")
                prod = dict(row)
                if int(prod["total_quantity"]) < need_qty:
                    raise ValueError(
                        f"Недостаточно товара '{prod['name']} ({prod['variant']})': "
                        f"на складе {prod['total_quantity']} шт., нужно {need_qty} шт."
                    )
                products_map[pid] = prod

            cur_so = await conn.execute(
                """
                INSERT INTO sales_orders (
                    account_id, customer_name, avito_chat_id, buyer_avito_id,
                    delivery_method, avito_commission_kop, status, sale_date, avito_order_id
                ) VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?)
                """,
                (
                    account_id,
                    clean_customer,
                    avito_chat_id,
                    buyer_avito_id,
                    delivery_method,
                    avito_commission_kop,
                    sale_date_local,
                    avito_order_id,
                ),
            )
        
            order_id = cur_so.lastrowid

            if avito_order_id:
                await conn.execute(
                    """
                    UPDATE avito_orders
                    SET crm_status = 'imported', sales_order_id = ?, updated_at = datetime('now')
                    WHERE account_id = ? AND avito_order_id = ?
                    """,
                    (order_id, account_id, avito_order_id),
                )

            total_rev_kop = 0
            total_cost_kop = 0
            created_items: List[Dict[str, Any]] = []

            for unit, comm_kop in zip(units, allocated_comms):
                pid = unit["product_id"]
                prod = products_map[pid]
                cost_kop = int(prod["average_purchase_price_kop"])
                price_kop = unit["sale_price_kop"]

                await conn.execute(
                    "UPDATE products SET total_quantity = total_quantity - 1 WHERE id = ?",
                    (pid,),
                )
                cur_item = await conn.execute(
                    """
                    INSERT INTO sales_order_items (
                        account_id, sales_order_id, product_id, sale_price_kop,
                        cost_at_sale_kop, allocated_commission_kop, serial_number, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'completed')
                    """,
                    (
                        account_id,
                        order_id,
                        pid,
                        price_kop,
                        cost_kop,
                        comm_kop,
                        unit["serial_number"],
                    ),
                )
                soi_id = cur_item.lastrowid

                await conn.execute(
                    """
                    INSERT INTO inventory_ledger (
                        account_id, product_id, event_type, qty_delta, unit_cost_kop, ref_type, ref_id
                    ) VALUES (?, ?, 'sale', -1, ?, 'sales_order_item', ?)
                    """,
                    (account_id, pid, cost_kop, soi_id),
                )

                total_rev_kop += price_kop
                total_cost_kop += cost_kop
                created_items.append(
                    {
                        "id": soi_id,
                        "product_id": pid,
                        "name": prod["name"],
                        "variant": prod["variant"],
                        "sale_price_kop": price_kop,
                        "cost_at_sale_kop": cost_kop,
                        "allocated_commission_kop": comm_kop,
                        "serial_number": unit["serial_number"],
                    }
                )

            stock_push_queued = False
            if delivery_method != "Avito Delivery":
                for pid in needed_by_prod.keys():
                    await conn.execute(
                        "INSERT INTO sync_jobs (account_id, job_type, payload_json) VALUES (?, 'push_stock', ?)",
                        (account_id, json.dumps({"product_id": pid})),
                    )
                stock_push_queued = True

        gross_profit_kop = total_rev_kop - total_cost_kop
        op_profit_kop = gross_profit_kop - avito_commission_kop

        return {
            "order_id": order_id,
            "sale_date": sale_date_local,
            "customer_name": clean_customer,
            "avito_chat_id": avito_chat_id,
            "buyer_avito_id": buyer_avito_id,
            "delivery_method": delivery_method,
            "units_count": len(created_items),
            "revenue_kop": total_rev_kop,
            "cogs_kop": total_cost_kop,
            "gross_profit_kop": gross_profit_kop,
            "commission_kop": avito_commission_kop,
            "op_profit_kop": op_profit_kop,
            "items": created_items,
            "stock_push_queued": stock_push_queued,
        }

    async def update_sale_item_price(
        self, account_id: int, item_id: int, new_price_kop: int
    ) -> int:
        if new_price_kop < 0:
            raise ValueError("Цена не может быть отрицательной.")
        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT sales_order_id FROM sales_order_items WHERE id = ? AND account_id = ?",
                (item_id, account_id),
            )
            row = await cur.fetchone()
            if not row:
                raise ValueError("Позиция продажи не найдена.")
            order_id = int(row["sales_order_id"])
            await conn.execute(
                "UPDATE sales_order_items SET sale_price_kop = ? WHERE id = ?",
                (new_price_kop, item_id),
            )
            return order_id

    async def cancel_sale_item(
        self, account_id: int, item_id: int, cancel_reason: str = "customer_refusal"
    ) -> Dict[str, Any]:
        if cancel_reason not in ("customer_refusal", "input_error", "return", "other"):
            raise ValueError("Недопустимая причина отмены.")

        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT * FROM sales_order_items WHERE id = ? AND account_id = ?",
                (item_id, account_id),
            )
            row = await cur.fetchone()
            if not row:
                raise ValueError("Позиция продажи не найдена.")
            item = dict(row)
            if item["status"] == "canceled":
                raise ValueError("Позиция уже отменена.")

            pid = int(item["product_id"])
            order_id = int(item["sales_order_id"])

            await conn.execute(
                "UPDATE sales_order_items SET status = 'canceled', canceled_at = datetime('now') WHERE id = ?",
                (item_id,),
            )
            await conn.execute(
                "UPDATE products SET total_quantity = total_quantity + 1 WHERE id = ?",
                (pid,),
            )
            await conn.execute(
                """
                INSERT INTO inventory_ledger (
                    account_id, product_id, event_type, qty_delta, unit_cost_kop, ref_type, ref_id
                ) VALUES (?, ?, 'sale_cancel', 1, ?, 'sales_order_item', ?)
                """,
                (account_id, pid, item["cost_at_sale_kop"], item_id),
            )

            cur_st = await conn.execute(
                "SELECT status FROM sales_order_items WHERE sales_order_id = ?", (order_id,)
            )
            statuses = [r[0] for r in await cur_st.fetchall()]
            hdr_status = "canceled" if all(s == "canceled" for s in statuses) else "partial_canceled"
            await conn.execute(
                "UPDATE sales_orders SET status = ?, cancel_reason = ? WHERE id = ?",
                (hdr_status, cancel_reason, order_id),
            )
            await conn.execute(
                "INSERT INTO sync_jobs (account_id, job_type, payload_json) VALUES (?, 'push_stock', ?)",
                (account_id, json.dumps({"product_id": pid})),
            )
            return {"item_id": item_id, "order_id": order_id, "product_id": pid, "order_status": hdr_status}
