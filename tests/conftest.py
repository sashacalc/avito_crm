from pathlib import Path
import pytest

from core.db import Database
from core.repositories.avito_repo import AvitoRepository
from core.services.analytics_service import AnalyticsService
from core.services.inventory_service import InventoryService
from core.services.sales_service import SalesService

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "migrations" / "schema_v2.sql"

EXTRA_AVITO_ORDERS_DDL = """
CREATE TABLE IF NOT EXISTS avito_orders (
    account_id          INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    avito_order_id      TEXT    NOT NULL,
    status              TEXT    NOT NULL,
    delivery_service    TEXT,
    tracking_number     TEXT,
    chat_id             TEXT,
    buyer_avito_id      INTEGER,
    buyer_name          TEXT,
    items_json          TEXT    NOT NULL,
    total_price_kop     INTEGER NOT NULL DEFAULT 0,
    api_commission_kop  INTEGER NOT NULL DEFAULT 0,
    crm_status          TEXT    NOT NULL DEFAULT 'pending'
                        CHECK (crm_status IN ('pending', 'imported', 'ignored')),
    sales_order_id      INTEGER REFERENCES sales_orders(id) ON DELETE SET NULL,
    avito_created_at    TEXT,
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, avito_order_id)
);
CREATE INDEX IF NOT EXISTS idx_avito_orders_acc_crm
    ON avito_orders(account_id, crm_status, avito_created_at DESC);
"""


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    db_file = tmp_path / "test_crm.db"
    database = Database(db_file)
    await database.init_schema(SCHEMA_PATH)

    async with database.session(write=False) as conn:
        cur = await conn.execute("PRAGMA table_info(sales_orders)")
        cols = {row[1] for row in await cur.fetchall()}
        if "avito_order_id" not in cols:
            await conn.execute("ALTER TABLE sales_orders ADD COLUMN avito_order_id TEXT")
            await conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_so_acc_avito_order
                ON sales_orders(account_id, avito_order_id)
                WHERE avito_order_id IS NOT NULL
                """
            )
        await conn.executescript(EXTRA_AVITO_ORDERS_DDL)

    return database


@pytest.fixture
async def account_id(db: Database) -> int:
    async with db.session(write=True) as conn:
        cur = await conn.execute(
            """
            INSERT INTO accounts (
                telegram_id, username, shop_name, timezone,
                avito_client_id, avito_client_secret_enc, avito_user_id, onboarding_complete
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (100001, "test_owner", "Test Shop", "Europe/Moscow", "cid_1", "sec_1", 999001),
        )
        acc_id = cur.lastrowid
        await conn.execute(
            "INSERT INTO settings (account_id, multi_item_sales, serial_number_tracking) VALUES (?, 0, 0)",
            (acc_id,),
        )
    return acc_id


@pytest.fixture
def avito_repo(db: Database) -> AvitoRepository:
    return AvitoRepository(db)


@pytest.fixture
def inv_svc(db: Database) -> InventoryService:
    return InventoryService(db)


@pytest.fixture
def sales_svc(db: Database) -> SalesService:
    return SalesService(db)


@pytest.fixture
def an_svc(db: Database) -> AnalyticsService:
    return AnalyticsService(db)