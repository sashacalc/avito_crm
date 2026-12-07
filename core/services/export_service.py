import io
from typing import Any, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.db import Database

HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True)
TOTAL_FONT = Font(bold=True)
MONEY_FMT = "#,##0.00"


def _style_header(ws, headers: List[str]) -> None:
    ws.append(headers)
    for idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center")
    ws.freeze_panes = "A2"


def _autofit(ws) -> None:
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val = "" if cell.value is None else str(cell.value)
            if val.startswith("="):
                max_len = max(max_len, 14)
            else:
                max_len = max(max_len, len(val))
        ws.column_dimensions[col_letter].width = min(max_len + 3, 42)


class ExportService:
    def __init__(self, db: Database):
        self.db = db

    async def build_account_xlsx(self, account_id: int) -> bytes:
        async with self.db.session() as conn:
            products = [
                dict(r)
                for r in await (
                    await conn.execute(
                        "SELECT * FROM products WHERE account_id = ? AND is_archived = 0 ORDER BY category, name, variant",
                        (account_id,),
                    )
                ).fetchall()
            ]
            sales = [
                dict(r)
                for r in await (
                    await conn.execute(
                        """
                        SELECT
                            so.id AS order_id,
                            so.sale_date,
                            so.customer_name,
                            so.delivery_method,
                            so.avito_chat_id,
                            p.name AS product_name,
                            p.variant AS product_variant,
                            soi.serial_number,
                            soi.status,
                            soi.sale_price_kop,
                            soi.cost_at_sale_kop,
                            soi.allocated_commission_kop
                        FROM sales_order_items soi
                        JOIN sales_orders so ON so.id = soi.sales_order_id
                        JOIN products p ON p.id = soi.product_id
                        WHERE soi.account_id = ?
                        ORDER BY so.sale_date DESC, so.id DESC, soi.id ASC
                        """,
                        (account_id,),
                    )
                ).fetchall()
            ]
            purchases = [
                dict(r)
                for r in await (
                    await conn.execute(
                        """
                        SELECT
                            po.id AS po_id,
                            substr(po.ordered_at, 1, 10) AS ordered_date,
                            s.name AS seller_name,
                            p.name AS product_name,
                            p.variant AS product_variant,
                            poi.ordered_qty,
                            poi.received_qty,
                            poi.unit_cost_kop,
                            poi.status,
                            substr(COALESCE(poi.received_at, ''), 1, 10) AS received_date,
                            poi.is_backfill
                        FROM purchase_order_items poi
                        JOIN purchase_orders po ON po.id = poi.purchase_order_id
                        JOIN sellers s ON s.id = po.seller_id
                        JOIN products p ON p.id = poi.product_id
                        WHERE poi.account_id = ?
                        ORDER BY po.id DESC, poi.id ASC
                        """,
                        (account_id,),
                    )
                ).fetchall()
            ]
            ad_row = await (
                await conn.execute(
                    """
                    WITH v2_days AS (
                        SELECT stat_date, SUM(clean_ad_spend_kop) AS clean_ad_kop
                        FROM avito_daily_item_stats
                        WHERE account_id = ? AND data_source = 'stats_v2'
                        GROUP BY stat_date
                    ),
                    v1_fallback AS (
                        SELECT e.views_spend_kop
                        FROM avito_daily_account_expenses e
                        LEFT JOIN v2_days v2 ON v2.stat_date = e.expense_date
                        WHERE e.account_id = ? AND v2.stat_date IS NULL
                    )
                    SELECT
                        (SELECT COALESCE(SUM(clean_ad_kop), 0) FROM v2_days)
                        + (SELECT COALESCE(SUM(views_spend_kop), 0) FROM v1_fallback) AS ad_kop,
                        (SELECT COALESCE(SUM(amount_kop), 0) FROM view_subscription_costs WHERE account_id = ?) AS sub_kop
                    """,
                    (account_id, account_id, account_id),
                )
            ).fetchone()

        wb = Workbook()

        # 1. Сводка P&L
        ws_pnl = wb.active
        ws_pnl.title = "Сводка P&L"
        _style_header(ws_pnl, ["Показатель", "Значение"])

        # 2. Склад
        ws_inv = wb.create_sheet("Склад")
        _style_header(
            ws_inv,
            ["ID", "Категория", "Товар", "Вариант", "Остаток", "Ср. закупка (₽)", "Стоимость (₽)"],
        )
        for idx, p in enumerate(products, start=2):
            ws_inv.append(
                [
                    p["id"],
                    p["category"],
                    p["name"],
                    p["variant"],
                    int(p["total_quantity"]),
                    round(int(p["average_purchase_price_kop"]) / 100.0, 2),
                    f"=E{idx}*F{idx}",
                ]
            )
            ws_inv[f"F{idx}"].number_format = MONEY_FMT
            ws_inv[f"G{idx}"].number_format = MONEY_FMT

        inv_last = len(products) + 1
        if inv_last >= 2:
            tot_r = inv_last + 1
            ws_inv[f"D{tot_r}"] = "ИТОГО"
            ws_inv[f"E{tot_r}"] = f"=SUM(E2:E{inv_last})"
            ws_inv[f"G{tot_r}"] = f"=SUM(G2:G{inv_last})"
            ws_inv[f"G{tot_r}"].number_format = MONEY_FMT
            for col in ("D", "E", "G"):
                ws_inv[f"{col}{tot_r}"].font = TOTAL_FONT

        # 3. Продажи
        ws_sales = wb.create_sheet("Продажи")
        _style_header(
            ws_sales,
            [
                "Заказ #", "Дата", "Покупатель", "Доставка", "Товар", "Вариант",
                "Серийник", "Статус", "Выручка (₽)", "COGS (₽)", "Валовая (₽)",
                "Комиссия (₽)", "Опер. прибыль (₽)", "Чат Авито",
            ],
        )
        for idx, s in enumerate(sales, start=2):
            ws_sales.append(
                [
                    s["order_id"],
                    s["sale_date"],
                    s["customer_name"],
                    s["delivery_method"],
                    s["product_name"],
                    s["product_variant"],
                    s["serial_number"] or "",
                    s["status"],
                    round(int(s["sale_price_kop"]) / 100.0, 2),
                    round(int(s["cost_at_sale_kop"]) / 100.0, 2),
                    f"=I{idx}-J{idx}",
                    round(int(s["allocated_commission_kop"]) / 100.0, 2),
                    f"=K{idx}-L{idx}",
                    f"https://www.avito.ru/profile/messenger/channel/{s['avito_chat_id']}"
                    if s["avito_chat_id"]
                    else "",
                ]
            )
            for col in ("I", "J", "K", "L", "M"):
                ws_sales[f"{col}{idx}"].number_format = MONEY_FMT

        sales_last = len(sales) + 1

        # 4. Закупки
        ws_po = wb.create_sheet("Закупки")
        _style_header(
            ws_po,
            [
                "PO #", "Дата заказа", "Поставщик", "Товар", "Вариант",
                "Заказано", "Принято", "Цена (₽)", "Сумма (₽)", "Статус", "Принято дата", "Backfill",
            ],
        )
        for idx, po in enumerate(purchases, start=2):
            ws_po.append(
                [
                    po["po_id"],
                    po["ordered_date"],
                    po["seller_name"],
                    po["product_name"],
                    po["product_variant"],
                    int(po["ordered_qty"]),
                    int(po["received_qty"]),
                    round(int(po["unit_cost_kop"]) / 100.0, 2),
                    f"=G{idx}*H{idx}",
                    po["status"],
                    po["received_date"],
                    "Да" if po["is_backfill"] else "Нет",
                ]
            )
            ws_po[f"H{idx}"].number_format = MONEY_FMT
            ws_po[f"I{idx}"].number_format = MONEY_FMT

        # Заполняем лист Сводка P&L формулами
        ad_rub = round(int(ad_row["ad_kop"] or 0) / 100.0, 2)
        sub_rub = round(int(ad_row["sub_kop"] or 0) / 100.0, 2)

        if sales_last >= 2:
            rev_f = f'=SUMIF(Продажи!H2:H{sales_last},"completed",Продажи!I2:I{sales_last})'
            cogs_f = f'=SUMIF(Продажи!H2:H{sales_last},"completed",Продажи!J2:J{sales_last})'
            comm_f = f'=SUMIF(Продажи!H2:H{sales_last},"completed",Продажи!L2:L{sales_last})'
            units_f = f'=COUNTIF(Продажи!H2:H{sales_last},"completed")'
        else:
            rev_f = cogs_f = comm_f = units_f = 0

        inv_val_f = f"=SUM(Склад!G2:G{inv_last})" if inv_last >= 2 else 0

        pnl_rows: List[tuple[str, Any, str]] = [
            ("Продано единиц (completed)", units_f, "#,##0"),
            ("Выручка (₽)", rev_f, MONEY_FMT),
            ("Себестоимость COGS (₽)", cogs_f, MONEY_FMT),
            ("Валовая прибыль (₽)", "=B3-B4", MONEY_FMT),
            ("Комиссии Авито Доставки (₽)", comm_f, MONEY_FMT),
            ("Операционная прибыль (₽)", "=B5-B6", MONEY_FMT),
            ("Чистая реклама Авито (₽)", ad_rub, MONEY_FMT),
            ("Подписки на просмотры (₽)", sub_rub, MONEY_FMT),
            ("Чистая прибыль (₽)", "=B7-B8-B9", MONEY_FMT),
            ("Капитал в товаре на складе (₽)", inv_val_f, MONEY_FMT),
        ]
        for idx, (label, formula, num_fmt) in enumerate(pnl_rows, start=2):
            ws_pnl.append([label, formula])
            ws_pnl[f"B{idx}"].number_format = num_fmt
            if label in ("Валовая прибыль (₽)", "Операционная прибыль (₽)", "Чистая прибыль (₽)"):
                ws_pnl[f"A{idx}"].font = TOTAL_FONT
                ws_pnl[f"B{idx}"].font = TOTAL_FONT

        for ws in (ws_pnl, ws_inv, ws_sales, ws_po):
            _autofit(ws)

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
