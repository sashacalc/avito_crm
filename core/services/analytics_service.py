from datetime import date, datetime, timedelta
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

from core.db import Database


class AnalyticsService:
    def __init__(self, db: Database):
        self.db = db

    async def _get_prorated_subscriptions_kop(
        self, conn, account_id: int, date_from: str, date_to: str
    ) -> int:
        async with conn.execute(
            """
            SELECT amount_kop, period_from, period_to
            FROM view_subscription_costs
            WHERE account_id = ? AND period_from <= ? AND period_to >= ?
            """,
            (account_id, date_to, date_from),
        ) as cur:
            rows = await cur.fetchall()

        q_from = date.fromisoformat(date_from)
        q_to = date.fromisoformat(date_to)
        total = 0.0
        for r in rows:
            s_from = date.fromisoformat(r["period_from"])
            s_to = date.fromisoformat(r["period_to"])
            sub_days = max((s_to - s_from).days + 1, 1)
            ov_days = max((min(s_to, q_to) - max(s_from, q_from)).days + 1, 0)
            total += int(r["amount_kop"]) * (ov_days / sub_days)
        return int(round(total))

    async def _get_period_block(
        self, conn, account_id: int, date_from: str, date_to: str
    ) -> Dict[str, Any]:
        cur = await conn.execute(
            """
            SELECT
                COUNT(DISTINCT so.id) AS orders_count,
                COUNT(soi.id) AS units_sold,
                COALESCE(SUM(soi.sale_price_kop), 0) AS revenue_kop,
                COALESCE(SUM(soi.cost_at_sale_kop), 0) AS cogs_kop,
                COALESCE(SUM(soi.gross_profit_kop), 0) AS gross_profit_kop,
                COALESCE(SUM(soi.allocated_commission_kop), 0) AS commission_kop
            FROM sales_orders so
            JOIN sales_order_items soi ON soi.sales_order_id = so.id
            WHERE so.account_id = ?
              AND soi.status = 'completed'
              AND so.sale_date BETWEEN ? AND ?
            """,
            (account_id, date_from, date_to),
        )
        fin = dict(await cur.fetchone())

        cur_can = await conn.execute(
            """
            SELECT
                SUM(CASE WHEN COALESCE(cancel_reason, 'customer_refusal') != 'input_error' THEN 1 ELSE 0 END) AS real_cancels,
                SUM(CASE WHEN cancel_reason = 'input_error' THEN 1 ELSE 0 END) AS input_error_cancels
            FROM sales_orders
            WHERE account_id = ? AND status = 'canceled' AND sale_date BETWEEN ? AND ?
            """,
            (account_id, date_from, date_to),
        )
        can = dict(await cur_can.fetchone())

        cur_ad = await conn.execute(
            """
            WITH v2_days AS (
                SELECT stat_date,
                       SUM(clean_ad_spend_kop) AS clean_ad_kop,
                       SUM(impressions) AS impressions,
                       SUM(views) AS views,
                       SUM(contacts) AS contacts
                FROM avito_daily_item_stats
                WHERE account_id = ? AND data_source = 'stats_v2' AND stat_date BETWEEN ? AND ?
                GROUP BY stat_date
            ),
            v1_fallback AS (
                SELECT e.expense_date, e.views_spend_kop
                FROM avito_daily_account_expenses e
                LEFT JOIN v2_days v2 ON v2.stat_date = e.expense_date
                WHERE e.account_id = ? AND e.expense_date BETWEEN ? AND ? AND v2.stat_date IS NULL
            ),
            all_funnel AS (
                SELECT
                    COALESCE(SUM(impressions), 0) AS impressions,
                    COALESCE(SUM(views), 0) AS views,
                    COALESCE(SUM(contacts), 0) AS contacts
                FROM avito_daily_item_stats
                WHERE account_id = ? AND stat_date BETWEEN ? AND ?
            )
            SELECT
                (SELECT COALESCE(SUM(clean_ad_kop), 0) FROM v2_days)
                + (SELECT COALESCE(SUM(views_spend_kop), 0) FROM v1_fallback) AS avito_ad_spend_kop,
                (SELECT impressions FROM all_funnel) AS impressions,
                (SELECT views FROM all_funnel) AS views,
                (SELECT contacts FROM all_funnel) AS contacts
            """,
            (
                account_id, date_from, date_to,
                account_id, date_from, date_to,
                account_id, date_from, date_to,
            ),
        )
        mkt = dict(await cur_ad.fetchone())

        sub_kop = await self._get_prorated_subscriptions_kop(conn, account_id, date_from, date_to)
        total_mkt_kop = int(mkt["avito_ad_spend_kop"]) + sub_kop

        revenue_kop = int(fin["revenue_kop"])
        gross_kop = int(fin["gross_profit_kop"])
        comm_kop = int(fin["commission_kop"])
        op_profit_kop = gross_kop - comm_kop
        net_profit_kop = op_profit_kop - total_mkt_kop
        orders = int(fin["orders_count"])
        views = int(mkt["views"])
        contacts = int(mkt["contacts"])

        return {
            "date_from": date_from,
            "date_to": date_to,
            "orders_count": orders,
            "units_sold": int(fin["units_sold"]),
            "real_cancels": int(can["real_cancels"] or 0),
            "input_error_cancels": int(can["input_error_cancels"] or 0),
            "revenue_kop": revenue_kop,
            "cogs_kop": int(fin["cogs_kop"]),
            "gross_profit_kop": gross_kop,
            "gross_margin_pct": (gross_kop / revenue_kop * 100) if revenue_kop else 0.0,
            "commission_kop": comm_kop,
            "op_profit_kop": op_profit_kop,
            "avito_ad_spend_kop": int(mkt["avito_ad_spend_kop"]),
            "subscription_spend_kop": sub_kop,
            "total_mkt_kop": total_mkt_kop,
            "net_profit_kop": net_profit_kop,
            "net_margin_pct": (net_profit_kop / revenue_kop * 100) if revenue_kop else 0.0,
            "impressions": int(mkt["impressions"]),
            "views": views,
            "contacts": contacts,
            "cac_kop": round(total_mkt_kop / orders) if orders else None,
            "cpl_kop": round(total_mkt_kop / contacts) if contacts else None,
            "cpv_kop": round(total_mkt_kop / views) if views else None,
        }

    async def get_dashboard_summary(
        self, account_id: int, tz_name: str = "Europe/Moscow"
    ) -> Dict[str, Any]:
        today = datetime.now(ZoneInfo(tz_name)).date()
        today_str = today.isoformat()
        d30_start = (today - timedelta(days=29)).isoformat()

        async with self.db.session() as conn:
            cur_today = await conn.execute(
                """
                SELECT
                    COUNT(DISTINCT so.id) AS orders_count,
                    COUNT(soi.id) AS units_sold,
                    COALESCE(SUM(soi.sale_price_kop), 0) AS revenue_kop,
                    COALESCE(SUM(soi.gross_profit_kop - soi.allocated_commission_kop), 0) AS op_profit_kop
                FROM sales_orders so
                JOIN sales_order_items soi ON soi.sales_order_id = so.id
                WHERE so.account_id = ?
                  AND soi.status = 'completed'
                  AND so.sale_date = ?
                """,
                (account_id, today_str),
            )
            today_stats = dict(await cur_today.fetchone())

            period_30d = await self._get_period_block(conn, account_id, d30_start, today_str)

            cur_inv = await conn.execute(
                """
                SELECT
                    SUM(CASE WHEN total_quantity > 0 THEN 1 ELSE 0 END) AS sku_in_stock,
                    COALESCE(SUM(total_quantity), 0) AS total_units,
                    COALESCE(SUM(total_quantity * average_purchase_price_kop), 0) AS total_value_kop
                FROM products
                WHERE account_id = ? AND is_archived = 0
                """,
                (account_id,),
            )
            inv = dict(await cur_inv.fetchone())

            cur_po = await conn.execute(
                """
                SELECT
                    COUNT(*) AS open_lines,
                    COALESCE(SUM(ordered_qty), 0) AS open_units,
                    COALESCE(SUM(ordered_qty * unit_cost_kop), 0) AS open_value_kop
                FROM purchase_order_items
                WHERE account_id = ? AND status = 'ordered'
                """,
                (account_id,),
            )
            po = dict(await cur_po.fetchone())

            cur_meta = await conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM avito_chats WHERE account_id = ?) AS chats_count,
                    (SELECT COUNT(*) FROM sync_jobs WHERE account_id = ? AND status = 'pending') AS sync_pending,
                    (SELECT COUNT(*) FROM sync_jobs WHERE account_id = ? AND status = 'failed') AS sync_failed
                """,
                (account_id, account_id, account_id),
            )
            meta = dict(await cur_meta.fetchone())

        return {
            "today_date": today_str,
            "today": today_stats,
            "period_30d": period_30d,
            "inventory": inv,
            "open_po": po,
            "meta": meta,
        }

    async def get_pnl_report(
        self, account_id: int, date_from: str, date_to: str
    ) -> Dict[str, Any]:
        d_from = date.fromisoformat(date_from)
        d_to = date.fromisoformat(date_to)
        span_days = (d_to - d_from).days + 1
        prev_to = d_from - timedelta(days=1)
        prev_from = prev_to - timedelta(days=span_days - 1)

        async with self.db.session() as conn:
            current = await self._get_period_block(conn, account_id, date_from, date_to)
            previous = await self._get_period_block(
                conn, account_id, prev_from.isoformat(), prev_to.isoformat()
            )
            cur_deliv = await conn.execute(
                """
                SELECT delivery_method, COUNT(*) AS cnt
                FROM sales_orders
                WHERE account_id = ? AND status != 'canceled' AND sale_date BETWEEN ? AND ?
                GROUP BY delivery_method
                """,
                (account_id, date_from, date_to),
            )
            delivery_split = {r["delivery_method"]: int(r["cnt"]) for r in await cur_deliv.fetchall()}

        return {
            "current": current,
            "previous": previous,
            "delivery_split": delivery_split,
        }

    async def get_sku_cac_report(
        self, account_id: int, date_from: str, date_to: str, limit: int = 10
    ) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                WITH sku_sales AS (
                    SELECT
                        soi.product_id,
                        COUNT(DISTINCT so.id) AS orders_count,
                        COUNT(soi.id) AS units_sold,
                        SUM(soi.sale_price_kop) AS revenue_kop,
                        SUM(soi.gross_profit_kop - soi.allocated_commission_kop) AS op_profit_kop
                    FROM sales_order_items soi
                    JOIN sales_orders so ON so.id = soi.sales_order_id
                    WHERE soi.account_id = ? AND soi.status = 'completed'
                      AND so.sale_date BETWEEN ? AND ?
                    GROUP BY soi.product_id
                ),
                sku_ads AS (
                    SELECT
                        pai.product_id,
                        SUM(s.views) AS views,
                        SUM(s.contacts) AS contacts,
                        SUM(s.clean_ad_spend_kop) AS ad_spend_kop
                    FROM product_avito_items pai
                    JOIN avito_daily_item_stats s
                      ON s.account_id = pai.account_id
                     AND s.avito_item_id = pai.avito_item_id
                    WHERE pai.account_id = ?
                      AND s.data_source = 'stats_v2'
                      AND s.stat_date BETWEEN ? AND ?
                    GROUP BY pai.product_id
                )
                SELECT
                    p.id AS product_id,
                    p.name,
                    p.variant,
                    COALESCE(ss.orders_count, 0) AS orders_count,
                    COALESCE(ss.units_sold, 0) AS units_sold,
                    COALESCE(ss.revenue_kop, 0) AS revenue_kop,
                    COALESCE(ss.op_profit_kop, 0) AS op_profit_kop,
                    COALESCE(sa.views, 0) AS views,
                    COALESCE(sa.contacts, 0) AS contacts,
                    COALESCE(sa.ad_spend_kop, 0) AS ad_spend_kop
                FROM products p
                LEFT JOIN sku_sales ss ON ss.product_id = p.id
                LEFT JOIN sku_ads sa ON sa.product_id = p.id
                WHERE p.account_id = ?
                  AND (COALESCE(ss.units_sold, 0) > 0 OR COALESCE(sa.ad_spend_kop, 0) > 0)
                ORDER BY ad_spend_kop DESC, revenue_kop DESC
                LIMIT ?
                """,
                (account_id, date_from, date_to, account_id, date_from, date_to, account_id, limit),
            ) as cur:
                rows = [dict(r) for r in await cur.fetchall()]

        for r in rows:
            ad = int(r["ad_spend_kop"])
            orders = int(r["orders_count"])
            contacts = int(r["contacts"])
            r["cac_kop"] = round(ad / orders) if orders else None
            r["cpl_kop"] = round(ad / contacts) if contacts else None
            r["net_profit_kop"] = int(r["op_profit_kop"]) - ad
        return rows

    async def get_top_buyers_ltv(self, account_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        async with self.db.session() as conn:
            async with conn.execute(
                """
                SELECT * FROM v_buyer_ltv
                WHERE account_id = ?
                ORDER BY orders_count DESC, total_revenue_rub DESC
                LIMIT ?
                """,
                (account_id, limit),
            ) as cur:
                return [dict(r) for r in await cur.fetchall()]
