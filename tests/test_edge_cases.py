import json
import sqlite3
import pytest


async def test_analytics_marketing_v2_overrides_v1_and_prorates_subscription(
    db, account_id, inv_svc, sales_svc, an_svc
):
    seller = await inv_svc.get_or_create_seller(account_id, "CN Supplier")
    prod = await inv_svc.get_or_create_product(account_id, "Soundcore Space 2", "Black")
    po = await inv_svc.create_purchase_order(
        account_id, seller["id"], [{"product_id": prod["id"], "ordered_qty": 2, "unit_cost_kop": 400_000}]
    )
    async with db.session() as conn:
        poi_id = (
            await (
                await conn.execute(
                    "SELECT id FROM purchase_order_items WHERE purchase_order_id = ?", (po["id"],)
                )
            ).fetchone()
        )[0]
    await inv_svc.receive_po_item(account_id, poi_id)

    sale = await sales_svc.create_sale_order(
        account_id=account_id,
        customer_name="Игорь",
        delivery_method="Avito Delivery",
        lines=[{"product_id": prod["id"], "quantity": 1, "sale_price_kop": 789_900}],
        avito_commission_kop=15_000,
    )
    day_1 = sale["sale_date"]

    async with db.session(write=True) as conn:
        await conn.execute(
            "INSERT INTO avito_items (avito_item_id, account_id, title) VALUES (?, ?, ?)",
            (8178471561, account_id, "Soundcore Space 2"),
        )
        # День 1: есть stats_v2 (gross 50_000 - commission 10_000 = clean 40_000)
        # и есть запись в v1_fallback (30_000) — должна взяться ТОЛЬКО v2 (40_000)
        await conn.execute(
            """
            INSERT INTO avito_daily_item_stats (
                account_id, avito_item_id, stat_date,
                impressions, views, contacts, gross_spend_kop, commission_kop, data_source
            ) VALUES (?, ?, ?, 1000, 100, 10, 50000, 10000, 'stats_v2')
            """,
            (account_id, 8178471561, day_1),
        )
        await conn.execute(
            """
            INSERT INTO avito_daily_account_expenses (
                account_id, expense_date, total_spend_kop, views_spend_kop
            ) VALUES (?, ?, 30000, 30000)
            """,
            (account_id, day_1),
        )
        # День 2: stats_v2 нет, работает v1_fallback (25_000)
        await conn.execute(
            """
            INSERT INTO avito_daily_account_expenses (
                account_id, expense_date, total_spend_kop, views_spend_kop
            ) VALUES (?, '2099-01-02', 25000, 25000)
            """,
            (account_id,),
        )
        # Подписка на 10 дней (300_000 коп. = 30_000 коп./день), в период попадает 1 день
        await conn.execute(
            """
            INSERT INTO view_subscription_costs (account_id, amount_kop, period_from, period_to)
            VALUES (?, 300000, ?, date(?, '+9 days'))
            """,
            (account_id, day_1, day_1),
        )

    pnl_day1 = await an_svc.get_pnl_report(account_id, day_1, day_1)
    cur = pnl_day1["current"]

    assert cur["avito_ad_spend_kop"] == 40_000
    assert cur["subscription_spend_kop"] == 30_000
    assert cur["total_mkt_kop"] == 70_000
    # Gross: 789_900 - 400_000 = 389_900; Op: 389_900 - 15_000 = 374_900; Net: 374_900 - 70_000 = 304_900
    assert cur["op_profit_kop"] == 374_900
    assert cur["net_profit_kop"] == 304_900
    assert cur["cac_kop"] == 70_000
    assert cur["cpl_kop"] == 7_000
    assert cur["cpv_kop"] == 700

    # Проверяем, что за 2099-01-02 подхватился v1_fallback
    pnl_day2 = await an_svc.get_pnl_report(account_id, "2099-01-02", "2099-01-02")
    assert pnl_day2["current"]["avito_ad_spend_kop"] == 25_000


async def test_duplicate_avito_order_import_blocked_by_unique_index(
    db, account_id, avito_repo, inv_svc, sales_svc
):
    seller = await inv_svc.get_or_create_seller(account_id, "Supplier")
    prod = await inv_svc.get_or_create_product(account_id, "Liberty 4 Pro", "White")
    po = await inv_svc.create_purchase_order(
        account_id, seller["id"], [{"product_id": prod["id"], "ordered_qty": 3, "unit_cost_kop": 450_000}]
    )
    async with db.session() as conn:
        poi_id = (
            await (
                await conn.execute(
                    "SELECT id FROM purchase_order_items WHERE purchase_order_id = ?", (po["id"],)
                )
            ).fetchone()
        )[0]
    await inv_svc.receive_po_item(account_id, poi_id)

    await avito_repo.upsert_avito_orders(
        account_id,
        [
            {
                "id": "55000000999",
                "status": "delivered",
                "prices": {"price": 7200, "commission": 140},
                "items": [{"avitoId": "123", "chatId": "u2i-1", "count": 1, "title": "Liberty 4 Pro"}],
            }
        ],
    )

    created = await sales_svc.create_sale_order(
        account_id=account_id,
        customer_name="Кира",
        delivery_method="Avito Delivery",
        lines=[{"product_id": prod["id"], "quantity": 1, "sale_price_kop": 720_000}],
        avito_commission_kop=14_000,
        avito_order_id="55000000999",
    )

    ao = await avito_repo.get_avito_order(account_id, "55000000999")
    assert ao["crm_status"] == "imported"
    assert ao["sales_order_id"] == created["order_id"]

    # Повторный импорт того же avito_order_id должен упасть по UNIQUE индексу
    with pytest.raises(sqlite3.IntegrityError):
        await sales_svc.create_sale_order(
            account_id=account_id,
            customer_name="Кира",
            delivery_method="Avito Delivery",
            lines=[{"product_id": prod["id"], "quantity": 1, "sale_price_kop": 720_000}],
            avito_commission_kop=14_000,
            avito_order_id="55000000999",
        )

    # Остаток не должен списаться дважды (было 3, продали 1 -> осталось 2)
    prod_after = await inv_svc.get_product(account_id, prod["id"])
    assert prod_after["total_quantity"] == 2


async def test_sync_jobs_queue_claim_and_finish(db, account_id, avito_repo):
    async with db.session(write=True) as conn:
        await conn.execute(
            "INSERT INTO sync_jobs (account_id, job_type, payload_json) VALUES (?, 'push_stock', ?)",
            (account_id, json.dumps({"product_id": 10})),
        )
        await conn.execute(
            "INSERT INTO sync_jobs (account_id, job_type, payload_json) VALUES (?, 'sync_stats', ?)",
            (account_id, json.dumps({"days": 7})),
        )

    job1 = await avito_repo.claim_next_job()
    assert job1 is not None
    assert job1["job_type"] == "push_stock"
    async with db.session() as conn:
        db_status = (
            await (await conn.execute("SELECT status FROM sync_jobs WHERE id = ?", (job1["id"],))).fetchone()
        )[0]
    assert db_status == "processing"
    await avito_repo.finish_job(job1["id"], ok=True)


    job2 = await avito_repo.claim_next_job()
    assert job2 is not None
    assert job2["job_type"] == "sync_stats"
    await avito_repo.finish_job(job2["id"], ok=False, error="Timeout")

    assert await avito_repo.claim_next_job() is None

    async with db.session() as conn:
        rows = {
            r["job_type"]: (r["status"], r["last_error"])
            for r in await (await conn.execute("SELECT job_type, status, last_error FROM sync_jobs")).fetchall()
        }
    assert rows["push_stock"] == ("done", None)
    assert rows["sync_stats"] == ("failed", "Timeout")