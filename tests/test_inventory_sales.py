import pytest

from core.services.analytics_service import AnalyticsService
from core.services.inventory_service import InventoryService
from core.services.sales_service import SalesService


async def _get_account_id(db) -> int:
    async with db.session() as conn:
        cur = await conn.execute("SELECT id FROM accounts ORDER BY id LIMIT 1")
        row = await cur.fetchone()
        if row:
            return int(row["id"])

    async with db.session(write=True) as conn:
            cur = await conn.execute(
                """
                INSERT INTO accounts (telegram_id, username, shop_name, onboarding_complete)
                VALUES (?, ?, ?, ?)
                """,
                (100001, "test_user", "Test Shop", 1),
            )
            return int(cur.lastrowid)

async def _get_po_item_ids(db, po_id: int) -> list[int]:
    async with db.session() as conn:
        cur = await conn.execute(
            "SELECT id FROM purchase_order_items WHERE purchase_order_id = ? ORDER BY id",
            (po_id,),
        )
        return [int(r["id"]) for r in await cur.fetchall()]


async def _count_push_stock_jobs(db, account_id: int) -> int:
    async with db.session() as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM sync_jobs WHERE account_id = ? AND job_type = 'push_stock'",
            (account_id,),
        )
        return int((await cur.fetchone())[0])


async def _assert_ledger_reconciled(db, inv: InventoryService, account_id: int) -> None:
    async with db.session() as conn:
        cur = await conn.execute(
            "SELECT product_id, cached_qty, ledger_qty, diff FROM v_stock_reconciliation WHERE account_id = ?",
            (account_id,),
        )
        rows = [dict(r) for r in await cur.fetchall()]
    assert rows, "v_stock_reconciliation should return products"
    for r in rows:
        assert r["diff"] == 0, f"Ledger mismatch for product {r['product_id']}: {r}"
    integrity = await inv.check_ledger_integrity(account_id)
    assert all(r.get("diff", 0) == 0 for r in integrity)


async def test_purchase_order_weighted_avg_cost_and_statuses(db):
    account_id = await _get_account_id(db)
    inv = InventoryService(db)

    seller = await inv.get_or_create_seller(account_id, "Shenzhen Audio")
    prod_a = await inv.get_or_create_product(account_id, "Soundcore Space One", "Black", category="Audio")
    prod_b = await inv.get_or_create_product(account_id, "Soundcore Liberty 4 NC", "White", category="Audio")

    po1 = await inv.create_purchase_order(
        account_id=account_id,
        seller_id=seller["id"],
        lines=[
            {"product_id": prod_a["id"], "ordered_qty": 4, "unit_cost_kop": 500_000},
            {"product_id": prod_b["id"], "ordered_qty": 2, "unit_cost_kop": 400_000},
        ],
    )
    item_a1, item_b1 = await _get_po_item_ids(db, po1["id"])

    # Приемка первой позиции переводит заказ в partial_received
    rec_a1 = await inv.receive_po_item(account_id, item_a1)
    assert rec_a1["received_qty"] == 4
    assert rec_a1["is_backfill"] is True
    assert rec_a1["product"]["total_quantity"] == 4
    assert rec_a1["product"]["average_purchase_price_kop"] == 500_000

    async with db.session() as conn:
        status_after_1 = (
            await (await conn.execute("SELECT status FROM purchase_orders WHERE id = ?", (po1["id"],))).fetchone()
        )[0]
    assert status_after_1 == "partial_received"

    # Приемка второй позиции закрывает заказ в received
    rec_b1 = await inv.receive_po_item(account_id, item_b1)
    assert rec_b1["product"]["total_quantity"] == 2
    assert rec_b1["product"]["average_purchase_price_kop"] == 400_000

    async with db.session() as conn:
        status_after_2 = (
            await (await conn.execute("SELECT status FROM purchase_orders WHERE id = ?", (po1["id"],))).fetchone()
        )[0]
    assert status_after_2 == "received"

    # Повторная приемка той же позиции запрещена
    with pytest.raises(ValueError):
        await inv.receive_po_item(account_id, item_a1)

    # Вторая поставка по товару A: (4 * 500_000 + 6 * 600_000) / 10 = 560_000
    po2 = await inv.create_purchase_order(
        account_id=account_id,
        seller_id=seller["id"],
        lines=[{"product_id": prod_a["id"], "ordered_qty": 6, "unit_cost_kop": 600_000}],
    )
    (item_a2,) = await _get_po_item_ids(db, po2["id"])
    rec_a2 = await inv.receive_po_item(account_id, item_a2)
    assert rec_a2["product"]["total_quantity"] == 10
    assert rec_a2["product"]["average_purchase_price_kop"] == 560_000

    assert await _count_push_stock_jobs(db, account_id) == 3
    await _assert_ledger_reconciled(db, inv, account_id)


async def test_edit_last_supply_recalculates_avg_and_guards(db):
    account_id = await _get_account_id(db)
    inv = InventoryService(db)
    sales = SalesService(db)

    seller = await inv.get_or_create_seller(account_id, "Bike Parts CN")
    prod_a = await inv.get_or_create_product(account_id, "Shimano XT M8220", "Set", category="Bike")
    prod_b = await inv.get_or_create_product(account_id, "Shimano RT86", "180mm", category="Bike")

    po1 = await inv.create_purchase_order(
        account_id, seller["id"], [{"product_id": prod_a["id"], "ordered_qty": 4, "unit_cost_kop": 500_000}]
    )
    (poi1,) = await _get_po_item_ids(db, po1["id"])
    sup1 = await inv.receive_po_item(account_id, poi1)

    po2 = await inv.create_purchase_order(
        account_id, seller["id"], [{"product_id": prod_a["id"], "ordered_qty": 6, "unit_cost_kop": 600_000}]
    )
    (poi2,) = await _get_po_item_ids(db, po2["id"])
    sup2 = await inv.receive_po_item(account_id, poi2)

    # Нельзя редактировать не последнюю поставку
    with pytest.raises(ValueError):
        await inv.edit_last_supply(account_id, sup1["supply_id"], new_qty=5, new_unit_cost_kop=500_000)

    # Правка последней поставки: было 4@500_000 до прихода, стало +4@700_000 -> итого 8 шт., avg = 600_000
    edited = await inv.edit_last_supply(account_id, sup2["supply_id"], new_qty=4, new_unit_cost_kop=700_000)
    assert edited["delta_qty"] == -2
    assert edited["product"]["total_quantity"] == 8
    assert edited["product"]["average_purchase_price_kop"] == 600_000

    # Продаем 5 шт. (остаток 3 шт.) и пробуем обнулить последнюю поставку (4 шт.): остаток уйдет в -1
    await sales.create_sale_order(
        account_id=account_id,
        customer_name="Иван",
        delivery_method="Personal Meeting",
        lines=[{"product_id": prod_a["id"], "quantity": 5, "sale_price_kop": 900_000}],
    )
    with pytest.raises(ValueError):
        await inv.edit_last_supply(account_id, sup2["supply_id"], new_qty=0)

    # Полная отмена единственной поставки другого товара обнуляет остаток, себестоимость и статус PO item
    po_b = await inv.create_purchase_order(
        account_id, seller["id"], [{"product_id": prod_b["id"], "ordered_qty": 3, "unit_cost_kop": 300_000}]
    )
    (poi_b,) = await _get_po_item_ids(db, po_b["id"])
    sup_b = await inv.receive_po_item(account_id, poi_b)

    canceled = await inv.edit_last_supply(account_id, sup_b["supply_id"], new_qty=0)
    assert canceled["delta_qty"] == -3
    assert canceled["product"]["total_quantity"] == 0
    assert canceled["product"]["average_purchase_price_kop"] == 0

    poi_b_row = await inv.get_po_item(account_id, poi_b)
    assert poi_b_row["status"] == "canceled"
    assert poi_b_row["received_qty"] == 0

    await _assert_ledger_reconciled(db, inv, account_id)


async def test_sale_order_commission_stock_push_and_guards(db):
    account_id = await _get_account_id(db)
    inv = InventoryService(db)
    sales = SalesService(db)

    seller = await inv.get_or_create_seller(account_id, "Supplier 1")
    prod_a = await inv.get_or_create_product(account_id, "AirPods Pro 2", "USB-C")
    prod_b = await inv.get_or_create_product(account_id, "DJI Mic Mini", "2TX+1RX")

    po = await inv.create_purchase_order(
        account_id,
        seller["id"],
        [
            {"product_id": prod_a["id"], "ordered_qty": 3, "unit_cost_kop": 500_000},
            {"product_id": prod_b["id"], "ordered_qty": 2, "unit_cost_kop": 1_000_000},
        ],
    )
    for poi_id in await _get_po_item_ids(db, po["id"]):
        await inv.receive_po_item(account_id, poi_id)

    jobs_before = await _count_push_stock_jobs(db, account_id)

    # Нельзя продать больше, чем есть на складе
    with pytest.raises(ValueError):
        await sales.create_sale_order(
            account_id=account_id,
            customer_name="Покупатель",
            delivery_method="Personal Meeting",
            lines=[{"product_id": prod_a["id"], "quantity": 4, "sale_price_kop": 750_000}],
        )

    # Личная встреча: комиссия распределяется пропорционально, push_stock ставится в очередь по каждому товару
    order1 = await sales.create_sale_order(
        account_id=account_id,
        customer_name="  Алексей  ",
        delivery_method="Personal Meeting",
        lines=[
            {
                "product_id": prod_a["id"],
                "quantity": 2,
                "sale_price_kop": 750_000,
                "serial_numbers": ["SN-A1", "SN-A2"],
            },
            {"product_id": prod_b["id"], "quantity": 1, "sale_price_kop": 1_500_000},
        ],
        avito_commission_kop=30_000,
    )
    assert order1["customer_name"] == "Алексей"
    assert order1["units_count"] == 3
    assert order1["revenue_kop"] == 3_000_000
    assert order1["cogs_kop"] == 2_000_000
    assert order1["gross_profit_kop"] == 1_000_000
    assert order1["op_profit_kop"] == 970_000
    assert [it["allocated_commission_kop"] for it in order1["items"]] == [7_500, 7_500, 15_000]
    assert [it["serial_number"] for it in order1["items"]] == ["SN-A1", "SN-A2", None]
    assert order1["stock_push_queued"] is True
    assert await _count_push_stock_jobs(db, account_id) == jobs_before + 2

    # Авито Доставка: push_stock не ставится в очередь
    jobs_mid = await _count_push_stock_jobs(db, account_id)
    order2 = await sales.create_sale_order(
        account_id=account_id,
        customer_name="Мария",
        delivery_method="Avito Delivery",
        lines=[{"product_id": prod_a["id"], "quantity": 1, "sale_price_kop": 800_000}],
        avito_commission_kop=56_000,
    )
    assert order2["stock_push_queued"] is False
    assert await _count_push_stock_jobs(db, account_id) == jobs_mid

    p_a_after = await inv.get_product(account_id, prod_a["id"])
    p_b_after = await inv.get_product(account_id, prod_b["id"])
    assert p_a_after["total_quantity"] == 0
    assert p_b_after["total_quantity"] == 1
    await _assert_ledger_reconciled(db, inv, account_id)


async def test_cancel_sale_item_and_pnl_report(db):
    account_id = await _get_account_id(db)
    inv = InventoryService(db)
    sales = SalesService(db)
    analytics = AnalyticsService(db)

    seller = await inv.get_or_create_seller(account_id, "Supplier 2")
    prod = await inv.get_or_create_product(account_id, "OnePlus Buds Pro 3", "Midnight")

    po = await inv.create_purchase_order(
        account_id, seller["id"], [{"product_id": prod["id"], "ordered_qty": 5, "unit_cost_kop": 500_000}]
    )
    (poi,) = await _get_po_item_ids(db, po["id"])
    await inv.receive_po_item(account_id, poi)

    # Заказ 1 (2 шт.): отменим 1 из 2 -> partial_canceled
    o1 = await sales.create_sale_order(
        account_id=account_id,
        customer_name="Дмитрий",
        delivery_method="Personal Meeting",
        lines=[{"product_id": prod["id"], "quantity": 2, "sale_price_kop": 800_000}],
        avito_commission_kop=20_000,
    )
    # Заказ 2 (1 шт.): отменим как отказ клиента -> canceled (real_cancels = 1)
    o2 = await sales.create_sale_order(
        account_id=account_id,
        customer_name="Ольга",
        delivery_method="Avito Delivery",
        lines=[{"product_id": prod["id"], "quantity": 1, "sale_price_kop": 900_000}],
        avito_commission_kop=63_000,
    )
    # Заказ 3 (1 шт.): отменим как ошибку ввода -> canceled (input_error_cancels = 1)
    o3 = await sales.create_sale_order(
        account_id=account_id,
        customer_name="Тест",
        delivery_method="Other",
        lines=[{"product_id": prod["id"], "quantity": 1, "sale_price_kop": 850_000}],
        avito_commission_kop=0,
    )

    c1 = await sales.cancel_sale_item(account_id, o1["items"][0]["id"], cancel_reason="customer_refusal")
    assert c1["order_status"] == "partial_canceled"

    # Повторная отмена той же позиции запрещена
    with pytest.raises(ValueError):
        await sales.cancel_sale_item(account_id, o1["items"][0]["id"], cancel_reason="customer_refusal")

    c2 = await sales.cancel_sale_item(account_id, o2["items"][0]["id"], cancel_reason="customer_refusal")
    assert c2["order_status"] == "canceled"

    c3 = await sales.cancel_sale_item(account_id, o3["items"][0]["id"], cancel_reason="input_error")
    assert c3["order_status"] == "canceled"

    # На складе было 5, продали 4, вернули 3 -> осталось 4 шт.
    p_after = await inv.get_product(account_id, prod["id"])
    assert p_after["total_quantity"] == 4

    sale_date = o1["sale_date"]
    pnl = await analytics.get_pnl_report(account_id, sale_date, sale_date)
    cur = pnl["current"]

    assert cur["orders_count"] == 1
    assert cur["units_sold"] == 1
    assert cur["revenue_kop"] == 800_000
    assert cur["cogs_kop"] == 500_000
    assert cur["gross_profit_kop"] == 300_000
    assert cur["commission_kop"] == 10_000
    assert cur["op_profit_kop"] == 290_000
    assert cur["net_profit_kop"] == 290_000
    assert cur["real_cancels"] == 1
    assert cur["input_error_cancels"] == 1
    assert pnl["delivery_split"] == {"Personal Meeting": 1}

    await _assert_ledger_reconciled(db, inv, account_id)