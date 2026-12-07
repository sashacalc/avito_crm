import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.db import Database


def norm_text(text: str) -> str:
    return " ".join(text.strip().split()).casefold()


class InventoryService:
    def __init__(self, db: Database):
        self.db = db

    # ---------- READS ----------
    async def get_products(
        self, account_id: int, in_stock_only: bool = False, include_archived: bool = False
    ) -> List[Dict[str, Any]]:
        conds = ["account_id = ?"]
        params: List[Any] = [account_id]
        if in_stock_only:
            conds.append("total_quantity > 0")
        if not include_archived:
            conds.append("is_archived = 0")
        where = " AND ".join(conds)

        async with self.db.session() as conn:
            async with conn.execute(
                f"SELECT * FROM products WHERE {where} ORDER BY category, name, variant",
                params,
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def get_product(self, account_id: int, product_id: int) -> Optional[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                "SELECT * FROM products WHERE id = ? AND account_id = ?",
                (product_id, account_id),
            ) as cur:
                row = await cur.fetchone()
        return dict(row) if row else None

    async def get_sellers(self, account_id: int) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                "SELECT * FROM sellers WHERE account_id = ? ORDER BY name",
                (account_id,),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def get_seller(self, account_id: int, seller_id: int) -> Optional[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                "SELECT * FROM sellers WHERE id = ? AND account_id = ?",
                (seller_id, account_id),
            ) as cur:
                row = await cur.fetchone()
        return dict(row) if row else None

    async def get_open_po_items(self, account_id: int, limit: int = 30) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT
                    poi.id AS po_item_id,
                    poi.purchase_order_id AS po_id,
                    poi.product_id,
                    poi.ordered_qty,
                    poi.unit_cost_kop,
                    po.ordered_at,
                    po.notes,
                    s.name AS seller_name,
                    p.name AS product_name,
                    p.variant AS product_variant
                FROM purchase_order_items poi
                JOIN purchase_orders po ON po.id = poi.purchase_order_id
                JOIN sellers s ON s.id = po.seller_id
                JOIN products p ON p.id = poi.product_id
                WHERE poi.account_id = ? AND poi.status = 'ordered'
                ORDER BY po.ordered_at DESC, poi.id DESC
                LIMIT ?
                """,
                (account_id, limit),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def get_po_item(self, account_id: int, po_item_id: int) -> Optional[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT
                    poi.*,
                    po.ordered_at,
                    po.notes,
                    s.name AS seller_name,
                    p.name AS product_name,
                    p.variant AS product_variant,
                    p.total_quantity AS current_stock,
                    p.average_purchase_price_kop AS current_avg_kop
                FROM purchase_order_items poi
                JOIN purchase_orders po ON po.id = poi.purchase_order_id
                JOIN sellers s ON s.id = po.seller_id
                JOIN products p ON p.id = poi.product_id
                WHERE poi.id = ? AND poi.account_id = ?
                """,
                (po_item_id, account_id),
            ) as cur:
                row = await cur.fetchone()
        return dict(row) if row else None

    async def get_seller_delivery_stats(self, account_id: int) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT * FROM v_seller_delivery_stats
                WHERE account_id = ? AND total_lines > 0
                ORDER BY total_spent_rub DESC
                LIMIT 20
                """,
                (account_id,),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def get_editable_supplies(self, account_id: int, limit: int = 12) -> List[Dict[str, Any]]:
        """Возвращает последние поставки по каждому SKU, доступные для правки."""
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT
                    s.id AS supply_id,
                    s.product_id,
                    s.quantity,
                    s.unit_cost_kop,
                    s.created_at,
                    p.name AS product_name,
                    p.variant AS product_variant,
                    p.total_quantity AS current_stock
                FROM supplies s
                JOIN (
                    SELECT product_id, MAX(id) AS max_id
                    FROM supplies
                    WHERE account_id = ?
                    GROUP BY product_id
                ) latest ON latest.max_id = s.id
                JOIN products p ON p.id = s.product_id
                WHERE s.account_id = ?
                  AND s.qty_before IS NOT NULL
                  AND s.avg_cost_before_kop IS NOT NULL
                ORDER BY s.id DESC
                LIMIT ?
                """,
                (account_id, account_id, limit),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def get_inventory_analytics(
        self, account_id: int, window_days: int = 30
    ) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                "SELECT * FROM products WHERE account_id = ? AND is_archived = 0 ORDER BY category, name, variant",
                (account_id,),
            ) as cur:
                products = [dict(r) for r in await cur.fetchall()]

            if not products:
                return []

            async with conn.execute(
                """
                SELECT
                    soi.product_id,
                    SUM(CASE WHEN so.sale_date >= date('now', '+3 hours', ?) THEN 1 ELSE 0 END) AS sold_window,
                    COUNT(*) AS sold_total,
                    MAX(so.sale_date) AS last_sale_date
                FROM sales_order_items soi
                JOIN sales_orders so ON so.id = soi.sales_order_id
                WHERE soi.account_id = ? AND soi.status = 'completed'
                GROUP BY soi.product_id
                """,
                (f"-{window_days} days", account_id),
            ) as cur:
                sales_map = {int(r["product_id"]): dict(r) for r in await cur.fetchall()}

        out: List[Dict[str, Any]] = []
        for p in products:
            pid = int(p["id"])
            s = sales_map.get(pid, {})
            sold_window = int(s.get("sold_window") or 0)
            sold_total = int(s.get("sold_total") or 0)
            qty = int(p["total_quantity"])
            avg_kop = int(p["average_purchase_price_kop"])
            value_kop = qty * avg_kop
            daily_rate = sold_window / window_days if window_days else 0.0
            days_left = (qty / daily_rate) if daily_rate > 0 else None

            out.append(
                {
                    **p,
                    "inventory_value_kop": value_kop,
                    "sold_window": sold_window,
                    "sold_total": sold_total,
                    "last_sale_date": s.get("last_sale_date"),
                    "daily_sales_rate": daily_rate,
                    "days_of_stock_left": days_left,
                    "is_dead_stock": qty > 0 and sold_window == 0,
                }
            )
        return out

    async def check_ledger_integrity(self, account_id: int) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                "SELECT * FROM v_stock_reconciliation WHERE account_id = ? AND diff != 0",
                (account_id,),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]

    # ---------- CATALOG MUTATIONS ----------
    async def get_or_create_seller(
        self, account_id: int, name: str, url: Optional[str] = None, contact_info: Optional[str] = None
    ) -> Dict[str, Any]:
        clean = " ".join(name.strip().split())
        if not clean:
            raise ValueError("Имя поставщика не может быть пустым.")
        n = norm_text(clean)

        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT * FROM sellers WHERE account_id = ? AND name_norm = ?",
                (account_id, n),
            )
            row = await cur.fetchone()
            if row:
                return dict(row)

            cur = await conn.execute(
                """
                INSERT INTO sellers (account_id, name, name_norm, url, contact_info)
                VALUES (?, ?, ?, ?, ?)
                """,
                (account_id, clean, n, url, contact_info),
            )
            cur2 = await conn.execute("SELECT * FROM sellers WHERE id = ?", (cur.lastrowid,))
            return dict(await cur2.fetchone())

    async def get_or_create_product(
        self, account_id: int, name: str, variant: str, category: str = "General"
    ) -> Dict[str, Any]:
        c_name = " ".join(name.strip().split())
        c_var = " ".join(variant.strip().split())
        if not c_name or not c_var:
            raise ValueError("Название и вариант товара обязательны.")
        nn, vn = norm_text(c_name), norm_text(c_var)

        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT * FROM products WHERE account_id = ? AND name_norm = ? AND variant_norm = ?",
                (account_id, nn, vn),
            )
            row = await cur.fetchone()
            if row:
                return dict(row)

            cur = await conn.execute(
                """
                INSERT INTO products (
                    account_id, category, name, variant, name_norm, variant_norm,
                    total_quantity, average_purchase_price_kop
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0)
                """,
                (account_id, category, c_name, c_var, nn, vn),
            )
            cur2 = await conn.execute("SELECT * FROM products WHERE id = ?", (cur.lastrowid,))
            return dict(await cur2.fetchone())

    # ---------- PURCHASE ORDERS & SUPPLIES (FULLY ATOMIC) ----------
    async def create_purchase_order(
        self,
        account_id: int,
        seller_id: int,
        lines: List[Dict[str, int]],
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not lines:
            raise ValueError("Заказ должен содержать хотя бы одну позицию.")

        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT 1 FROM sellers WHERE id = ? AND account_id = ?", (seller_id, account_id)
            )
            if not await cur.fetchone():
                raise ValueError("Поставщик не найден.")

            cur = await conn.execute(
                "INSERT INTO purchase_orders (account_id, seller_id, status, notes) VALUES (?, ?, 'ordered', ?)",
                (account_id, seller_id, notes),
            )
            po_id = cur.lastrowid

            for ln in lines:
                pid = int(ln["product_id"])
                qty = int(ln["ordered_qty"])
                cost_kop = int(ln["unit_cost_kop"])
                if qty <= 0 or cost_kop < 0:
                    raise ValueError("Количество должно быть > 0, цена >= 0.")

                chk = await conn.execute(
                    "SELECT 1 FROM products WHERE id = ? AND account_id = ?", (pid, account_id)
                )
                if not await chk.fetchone():
                    raise ValueError(f"Товар id={pid} не найден.")

                await conn.execute(
                    """
                    INSERT INTO purchase_order_items (
                        account_id, purchase_order_id, product_id, ordered_qty, unit_cost_kop, status
                    ) VALUES (?, ?, ?, ?, ?, 'ordered')
                    """,
                    (account_id, po_id, pid, qty, cost_kop),
                )

            cur_po = await conn.execute("SELECT * FROM purchase_orders WHERE id = ?", (po_id,))
            return dict(await cur_po.fetchone())

    async def cancel_po_item(self, account_id: int, po_item_id: int) -> Dict[str, Any]:
        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT * FROM purchase_order_items WHERE id = ? AND account_id = ?",
                (po_item_id, account_id),
            )
            row = await cur.fetchone()
            if not row:
                raise ValueError("Позиция закупки не найдена.")
            poi = dict(row)
            if poi["status"] != "ordered":
                raise ValueError(f"Нельзя отменить позицию в статусе '{poi['status']}'.")

            await conn.execute(
                "UPDATE purchase_order_items SET status = 'canceled', received_qty = 0 WHERE id = ?",
                (po_item_id,),
            )

            cur_st = await conn.execute(
                "SELECT status FROM purchase_order_items WHERE purchase_order_id = ?",
                (poi["purchase_order_id"],),
            )
            statuses = [r[0] for r in await cur_st.fetchall()]
            if all(s == "canceled" for s in statuses):
                po_status = "canceled"
            elif all(s in ("received", "canceled") for s in statuses):
                po_status = "received"
            elif any(s == "received" for s in statuses):
                po_status = "partial_received"
            else:
                po_status = "ordered"

            await conn.execute(
                "UPDATE purchase_orders SET status = ? WHERE id = ?",
                (po_status, poi["purchase_order_id"]),
            )
            return {"po_item_id": po_item_id, "po_status": po_status}

    async def receive_po_item(
        self,
        account_id: int,
        po_item_id: int,
        received_qty: Optional[int] = None,
    ) -> Dict[str, Any]:
        now_utc = datetime.now(timezone.utc)
        now_str = now_utc.strftime("%Y-%m-%d %H:%M:%S")

        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                """
                SELECT poi.*, po.ordered_at
                FROM purchase_order_items poi
                JOIN purchase_orders po ON po.id = poi.purchase_order_id
                WHERE poi.id = ? AND poi.account_id = ?
                """,
                (po_item_id, account_id),
            )
            row = await cur.fetchone()
            if not row:
                raise ValueError("Позиция заказа не найдена.")
            poi = dict(row)
            if poi["status"] != "ordered":
                raise ValueError(f"Нельзя принять позицию в статусе '{poi['status']}'.")

            qty = int(received_qty) if received_qty is not None else int(poi["ordered_qty"])
            if qty <= 0:
                raise ValueError("Принятое количество должно быть больше 0.")

            pid = int(poi["product_id"])
            cost_kop = int(poi["unit_cost_kop"])

            cur_p = await conn.execute(
                "SELECT * FROM products WHERE id = ? AND account_id = ?", (pid, account_id)
            )
            prod = dict(await cur_p.fetchone())
            old_qty = int(prod["total_quantity"])
            old_avg = int(prod["average_purchase_price_kop"])
            new_qty = old_qty + qty
            new_avg = cost_kop if old_qty == 0 else round((old_qty * old_avg + qty * cost_kop) / new_qty)

            await conn.execute(
                "UPDATE products SET total_quantity = ?, average_purchase_price_kop = ? WHERE id = ?",
                (new_qty, new_avg, pid),
            )

            cur_sup = await conn.execute(
                """
                INSERT INTO supplies (
                    account_id, product_id, purchase_order_item_id,
                    quantity, unit_cost_kop, qty_before, avg_cost_before_kop
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (account_id, pid, po_item_id, qty, cost_kop, old_qty, old_avg),
            )
            supply_id = cur_sup.lastrowid

            await conn.execute(
                """
                INSERT INTO inventory_ledger (
                    account_id, product_id, event_type, qty_delta, unit_cost_kop, ref_type, ref_id
                ) VALUES (?, ?, 'supply', ?, ?, 'supply', ?)
                """,
                (account_id, pid, qty, cost_kop, supply_id),
            )

            is_backfill = 0
            try:
                ordered_dt = datetime.fromisoformat(poi["ordered_at"]).replace(tzinfo=timezone.utc)
                if (now_utc - ordered_dt).total_seconds() < 300:
                    is_backfill = 1
            except ValueError:
                pass

            await conn.execute(
                """
                UPDATE purchase_order_items
                SET status = 'received', received_qty = ?, is_backfill = ?, received_at = ?
                WHERE id = ?
                """,
                (qty, is_backfill, now_str, po_item_id),
            )

            cur_st = await conn.execute(
                "SELECT status FROM purchase_order_items WHERE purchase_order_id = ?",
                (poi["purchase_order_id"],),
            )
            statuses = [r[0] for r in await cur_st.fetchall()]
            if all(s in ("received", "canceled") for s in statuses):
                po_status = "received"
            elif any(s == "received" for s in statuses):
                po_status = "partial_received"
            else:
                po_status = "ordered"

            await conn.execute(
                "UPDATE purchase_orders SET status = ? WHERE id = ?",
                (po_status, poi["purchase_order_id"]),
            )

            await conn.execute(
                "INSERT INTO sync_jobs (account_id, job_type, payload_json) VALUES (?, 'push_stock', ?)",
                (account_id, json.dumps({"product_id": pid})),
            )

            cur_up = await conn.execute("SELECT * FROM products WHERE id = ?", (pid,))
            return {
                "supply_id": supply_id,
                "product": dict(await cur_up.fetchone()),
                "received_qty": qty,
                "is_backfill": bool(is_backfill),
            }

    async def edit_last_supply(
        self, account_id: int, supply_id: int, new_qty: int, new_unit_cost_kop: Optional[int] = None
    ) -> Dict[str, Any]:
        if new_qty < 0:
            raise ValueError("Количество не может быть отрицательным.")
        if new_qty > 0 and (new_unit_cost_kop is None or new_unit_cost_kop < 0):
            raise ValueError("Укажи корректную цену закупки.")

        async with self.db.session(write=True) as conn:
            cur = await conn.execute(
                "SELECT * FROM supplies WHERE id = ? AND account_id = ?", (supply_id, account_id)
            )
            row = await cur.fetchone()
            if not row:
                raise ValueError("Поставка не найдена.")
            sup = dict(row)
            pid = int(sup["product_id"])

            cur_max = await conn.execute(
                "SELECT MAX(id) FROM supplies WHERE product_id = ? AND account_id = ?",
                (pid, account_id),
            )
            if (await cur_max.fetchone())[0] != supply_id:
                raise ValueError("Можно править только последнюю поставку этого товара.")

            if sup["qty_before"] is None or sup["avg_cost_before_kop"] is None:
                raise ValueError("У этой поставки нет снимка состояния до прихода.")

            prod = dict(
                await (await conn.execute("SELECT * FROM products WHERE id = ?", (pid,))).fetchone()
            )

            old_qty = int(sup["quantity"])
            delta_qty = new_qty - old_qty
            new_stock = int(prod["total_quantity"]) + delta_qty
            if new_stock < 0:
                raise ValueError(f"Остаток уйдет в минус ({new_stock} шт.), часть товара уже продана.")

            qty_before = int(sup["qty_before"])
            avg_before = int(sup["avg_cost_before_kop"])

            if new_qty == 0:
                final_cost = int(sup["unit_cost_kop"])
                new_avg = avg_before if qty_before > 0 else 0
            else:
                final_cost = int(new_unit_cost_kop)
                new_avg = (
                    final_cost
                    if qty_before == 0
                    else round((qty_before * avg_before + new_qty * final_cost) / (qty_before + new_qty))
                )

            await conn.execute(
                "UPDATE products SET total_quantity = ?, average_purchase_price_kop = ? WHERE id = ?",
                (new_stock, new_avg, pid),
            )
            await conn.execute(
                "UPDATE supplies SET quantity = ?, unit_cost_kop = ?, is_canceled = ? WHERE id = ?",
                (new_qty, final_cost, 1 if new_qty == 0 else 0, supply_id),
            )
            await conn.execute(
                """
                INSERT INTO supply_edits (
                    account_id, supply_id, old_quantity, old_unit_cost_kop, new_quantity, new_unit_cost_kop
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (account_id, supply_id, old_qty, sup["unit_cost_kop"], new_qty, final_cost),
            )

            if delta_qty != 0:
                await conn.execute(
                    """
                    INSERT INTO inventory_ledger (
                        account_id, product_id, event_type, qty_delta, unit_cost_kop, ref_type, ref_id
                    ) VALUES (?, ?, 'supply_edit', ?, ?, 'supply', ?)
                    """,
                    (account_id, pid, delta_qty, final_cost, supply_id),
                )

            if sup["purchase_order_item_id"]:
                if new_qty == 0:
                    await conn.execute(
                        "UPDATE purchase_order_items SET received_qty = 0, status = 'canceled', received_at = NULL WHERE id = ?",
                        (sup["purchase_order_item_id"],),
                    )
                else:
                    await conn.execute(
                        "UPDATE purchase_order_items SET received_qty = ?, unit_cost_kop = ? WHERE id = ?",
                        (new_qty, final_cost, sup["purchase_order_item_id"]),
                    )

            await conn.execute(
                "INSERT INTO sync_jobs (account_id, job_type, payload_json) VALUES (?, 'push_stock', ?)",
                (account_id, json.dumps({"product_id": pid})),
            )

            updated = dict(await (await conn.execute("SELECT * FROM products WHERE id = ?", (pid,))).fetchone())
            return {"supply_id": supply_id, "product": updated, "delta_qty": delta_qty}
