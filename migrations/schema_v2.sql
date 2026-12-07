PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA user_version = 2;

-- =========================================================
-- 1. ACCOUNTS, ACCESS ROLES & SETTINGS
-- =========================================================

CREATE TABLE accounts (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id             INTEGER NOT NULL UNIQUE,
    username                TEXT,
    shop_name               TEXT,
    timezone                TEXT    NOT NULL DEFAULT 'Europe/Moscow',
    avito_client_id         TEXT,
    avito_client_secret_enc TEXT,   -- encrypted via Fernet when AVITO_FERNET_KEY is set
    avito_user_id           INTEGER,
    onboarding_complete     INTEGER NOT NULL DEFAULT 0 CHECK (onboarding_complete IN (0, 1)),
    created_at              TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE account_users (
    telegram_id INTEGER NOT NULL,
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    role        TEXT    NOT NULL DEFAULT 'owner' CHECK (role IN ('owner', 'manager')),
    username    TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (telegram_id, account_id)
);

CREATE TABLE settings (
    account_id              INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    multi_item_sales        INTEGER NOT NULL DEFAULT 0 CHECK (multi_item_sales IN (0, 1)),
    serial_number_tracking  INTEGER NOT NULL DEFAULT 0 CHECK (serial_number_tracking IN (0, 1))
);

-- =========================================================
-- 2. CATALOG (SELLERS & PRODUCTS)
-- =========================================================

CREATE TABLE sellers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL CHECK (length(trim(name)) > 0),
    name_norm       TEXT    NOT NULL CHECK (length(trim(name_norm)) > 0),
    url             TEXT,
    contact_info    TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (account_id, name_norm)
);

CREATE TABLE products (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id                  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    category                    TEXT    NOT NULL DEFAULT 'General',
    name                        TEXT    NOT NULL CHECK (length(trim(name)) > 0),
    variant                     TEXT    NOT NULL CHECK (length(trim(variant)) > 0),
    name_norm                   TEXT    NOT NULL CHECK (length(trim(name_norm)) > 0),
    variant_norm                TEXT    NOT NULL CHECK (length(trim(variant_norm)) > 0),
    sku_code                    TEXT,
    total_quantity              INTEGER NOT NULL DEFAULT 0 CHECK (total_quantity >= 0),
    average_purchase_price_kop  INTEGER NOT NULL DEFAULT 0 CHECK (average_purchase_price_kop >= 0),
    is_archived                 INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    created_at                  TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (account_id, name_norm, variant_norm)
);

-- =========================================================
-- 3. PURCHASE ORDERS, SUPPLIES & INVENTORY LEDGER
-- =========================================================

CREATE TABLE purchase_orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    seller_id       INTEGER NOT NULL REFERENCES sellers(id),
    status          TEXT    NOT NULL DEFAULT 'ordered'
                    CHECK (status IN ('ordered', 'partial_received', 'received', 'canceled')),
    notes           TEXT,
    ordered_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    legacy_group_id TEXT
);

CREATE TABLE purchase_order_items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id          INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    purchase_order_id   INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    product_id          INTEGER NOT NULL REFERENCES products(id),
    ordered_qty         INTEGER NOT NULL CHECK (ordered_qty > 0),
    received_qty        INTEGER NOT NULL DEFAULT 0 CHECK (received_qty >= 0),
    unit_cost_kop       INTEGER NOT NULL CHECK (unit_cost_kop >= 0),
    status              TEXT    NOT NULL DEFAULT 'ordered'
                        CHECK (status IN ('ordered', 'received', 'canceled')),
    is_backfill         INTEGER NOT NULL DEFAULT 0 CHECK (is_backfill IN (0, 1)),
    received_at         TEXT
);

CREATE TABLE supplies (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id              INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    product_id              INTEGER NOT NULL REFERENCES products(id),
    purchase_order_item_id  INTEGER REFERENCES purchase_order_items(id) ON DELETE SET NULL,
    quantity                INTEGER NOT NULL CHECK (quantity >= 0),
    unit_cost_kop           INTEGER NOT NULL CHECK (unit_cost_kop >= 0),
    qty_before              INTEGER CHECK (qty_before >= 0),
    avg_cost_before_kop     INTEGER CHECK (avg_cost_before_kop >= 0),
    is_canceled             INTEGER NOT NULL DEFAULT 0 CHECK (is_canceled IN (0, 1)),
    created_at              TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE supply_edits (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id          INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    supply_id           INTEGER NOT NULL REFERENCES supplies(id) ON DELETE CASCADE,
    old_quantity        INTEGER NOT NULL CHECK (old_quantity >= 0),
    old_unit_cost_kop   INTEGER NOT NULL CHECK (old_unit_cost_kop >= 0),
    new_quantity        INTEGER NOT NULL CHECK (new_quantity >= 0),
    new_unit_cost_kop   INTEGER NOT NULL CHECK (new_unit_cost_kop >= 0),
    created_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE inventory_ledger (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    product_id      INTEGER NOT NULL REFERENCES products(id),
    event_type      TEXT    NOT NULL
                    CHECK (event_type IN ('supply', 'sale', 'sale_cancel', 'supply_edit', 'adjustment')),
    qty_delta       INTEGER NOT NULL CHECK (qty_delta != 0),
    unit_cost_kop   INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_kop >= 0),
    ref_type        TEXT    NOT NULL,   -- 'supply', 'sales_order_item', 'manual'
    ref_id          INTEGER,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- =========================================================
-- 4. SALES (ORDER HEADERS & LINE ITEMS)
-- =========================================================

CREATE TABLE sales_orders (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id              INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    customer_name           TEXT    NOT NULL CHECK (length(trim(customer_name)) > 0),
    avito_chat_id           TEXT,
    buyer_avito_id          INTEGER,
    delivery_method         TEXT    NOT NULL DEFAULT 'Avito Delivery'
                            CHECK (delivery_method IN ('Avito Delivery', 'Personal Meeting', 'Other')),
    avito_commission_kop    INTEGER NOT NULL DEFAULT 0 CHECK (avito_commission_kop >= 0),
    status                  TEXT    NOT NULL DEFAULT 'completed'
                            CHECK (status IN ('completed', 'partial_canceled', 'canceled')),
    cancel_reason           TEXT
                            CHECK (cancel_reason IS NULL OR cancel_reason IN ('customer_refusal', 'input_error', 'return', 'other')),
    sale_date               TEXT    NOT NULL,   -- YYYY-MM-DD in account timezone (MSK)
    sold_at                 TEXT    NOT NULL DEFAULT (datetime('now')),
    legacy_group_id         TEXT,
    avito_order_id          TEXT
);

CREATE TABLE sales_order_items (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id                  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    sales_order_id              INTEGER NOT NULL REFERENCES sales_orders(id) ON DELETE CASCADE,
    product_id                  INTEGER NOT NULL REFERENCES products(id),
    sale_price_kop              INTEGER NOT NULL CHECK (sale_price_kop >= 0),
    cost_at_sale_kop            INTEGER NOT NULL CHECK (cost_at_sale_kop >= 0),
    gross_profit_kop            INTEGER GENERATED ALWAYS AS (sale_price_kop - cost_at_sale_kop) STORED,
    allocated_commission_kop    INTEGER NOT NULL DEFAULT 0 CHECK (allocated_commission_kop >= 0),
    serial_number               TEXT,
    status                      TEXT    NOT NULL DEFAULT 'completed'
                                CHECK (status IN ('completed', 'canceled')),
    canceled_at                 TEXT
);

-- =========================================================
-- 5. AVITO INTEGRATION (LISTINGS, M:N LINKS, STATS V2, CHATS, REVIEWS)
-- =========================================================

CREATE TABLE avito_items (
    avito_item_id       INTEGER PRIMARY KEY,
    account_id          INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    title               TEXT    NOT NULL,
    status              TEXT    NOT NULL DEFAULT 'active',
    url                 TEXT,
    current_price_kop   INTEGER CHECK (current_price_kop IS NULL OR current_price_kop >= 0),
    cpx_bid_kop         INTEGER CHECK (cpx_bid_kop IS NULL OR cpx_bid_kop >= 0),
    cpx_daily_limit_kop INTEGER CHECK (cpx_daily_limit_kop IS NULL OR cpx_daily_limit_kop >= 0),
    last_synced_stock   INTEGER CHECK (last_synced_stock IS NULL OR last_synced_stock >= 0),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE product_avito_items (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id              INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    product_id              INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    avito_item_id           INTEGER NOT NULL REFERENCES avito_items(avito_item_id) ON DELETE CASCADE,
    is_primary_for_stock    INTEGER NOT NULL DEFAULT 1 CHECK (is_primary_for_stock IN (0, 1)),
    created_at              TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (account_id, product_id, avito_item_id)
);

CREATE TABLE avito_daily_item_stats (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id              INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    avito_item_id           INTEGER NOT NULL REFERENCES avito_items(avito_item_id) ON DELETE CASCADE,
    stat_date               TEXT    NOT NULL,   -- YYYY-MM-DD (MSK)
    impressions             INTEGER NOT NULL DEFAULT 0 CHECK (impressions >= 0),
    views                   INTEGER NOT NULL DEFAULT 0 CHECK (views >= 0),
    contacts                INTEGER NOT NULL DEFAULT 0 CHECK (contacts >= 0),
    contacts_phone          INTEGER NOT NULL DEFAULT 0 CHECK (contacts_phone >= 0),
    contacts_messenger      INTEGER NOT NULL DEFAULT 0 CHECK (contacts_messenger >= 0),
    favorites               INTEGER NOT NULL DEFAULT 0 CHECK (favorites >= 0),
    ordered_items           INTEGER NOT NULL DEFAULT 0 CHECK (ordered_items >= 0),
    delivered_items         INTEGER NOT NULL DEFAULT 0 CHECK (delivered_items >= 0),
    ordered_revenue_kop     INTEGER NOT NULL DEFAULT 0 CHECK (ordered_revenue_kop >= 0),
    delivered_revenue_kop   INTEGER NOT NULL DEFAULT 0 CHECK (delivered_revenue_kop >= 0),
    gross_spend_kop         INTEGER NOT NULL DEFAULT 0 CHECK (gross_spend_kop >= 0),
    commission_kop          INTEGER NOT NULL DEFAULT 0 CHECK (commission_kop >= 0),
    clean_ad_spend_kop      INTEGER GENERATED ALWAYS AS (MAX(0, gross_spend_kop - commission_kop)) STORED,
    data_source             TEXT    NOT NULL DEFAULT 'stats_v2' CHECK (data_source IN ('stats_v1', 'stats_v2')),
    fetched_at              TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (account_id, avito_item_id, stat_date)
);

CREATE TABLE avito_daily_account_expenses (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id          INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    expense_date        TEXT    NOT NULL,   -- YYYY-MM-DD (MSK)
    total_spend_kop     INTEGER NOT NULL DEFAULT 0 CHECK (total_spend_kop >= 0),
    views_spend_kop     INTEGER NOT NULL DEFAULT 0 CHECK (views_spend_kop >= 0),
    other_spend_kop     INTEGER NOT NULL DEFAULT 0 CHECK (other_spend_kop >= 0),
    api_commission_kop  INTEGER NOT NULL DEFAULT 0 CHECK (api_commission_kop >= 0),
    api_rest_kop        INTEGER NOT NULL DEFAULT 0 CHECK (api_rest_kop >= 0),
    split_known         INTEGER NOT NULL DEFAULT 0 CHECK (split_known IN (0, 1)),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (account_id, expense_date)
);

CREATE TABLE view_subscription_costs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    amount_kop  INTEGER NOT NULL CHECK (amount_kop >= 0),
    period_from TEXT    NOT NULL,   -- YYYY-MM-DD
    period_to   TEXT    NOT NULL,   -- YYYY-MM-DD
    note        TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    CHECK (period_to >= period_from)
);

CREATE TABLE avito_chat_state (
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    chat_id         TEXT    NOT NULL,
    last_message_id TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, chat_id)
);

CREATE TABLE avito_chats (
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    chat_id         TEXT    NOT NULL,
    avito_item_id   INTEGER REFERENCES avito_items(avito_item_id) ON DELETE SET NULL,
    item_title      TEXT,
    buyer_avito_id  INTEGER,
    buyer_name      TEXT,
    chat_url        TEXT,
    created_at      TEXT,
    last_message_at TEXT,
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, chat_id)
);

CREATE TABLE avito_messages (
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    message_id  TEXT    NOT NULL,
    chat_id     TEXT    NOT NULL,
    author_id   INTEGER,
    direction   TEXT    NOT NULL CHECK (direction IN ('in', 'out')),
    msg_type    TEXT    NOT NULL DEFAULT 'text',
    body        TEXT,
    sent_at     TEXT    NOT NULL,
    saved_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, message_id),
    FOREIGN KEY (account_id, chat_id) REFERENCES avito_chats(account_id, chat_id) ON DELETE CASCADE
);

CREATE TABLE avito_reviews (
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    review_id   INTEGER NOT NULL,
    score       INTEGER CHECK (score BETWEEN 1 AND 5),
    review_text TEXT,
    answered    INTEGER NOT NULL DEFAULT 0 CHECK (answered IN (0, 1)),
    answer_id   INTEGER,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, review_id)
);

-- =========================================================
-- 6. OUTBOX QUEUE (ACCOUNTING BOT -> WORKER / AVITO BOT)
-- =========================================================

CREATE TABLE sync_jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    job_type     TEXT    NOT NULL CHECK (job_type IN ('push_stock', 'sync_stats', 'set_cpx_bid')),
    payload_json TEXT    NOT NULL,
    status       TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- =========================================================
-- 7. INDEXES
-- =========================================================

CREATE INDEX idx_account_users_acc      ON account_users(account_id, role);
CREATE INDEX idx_products_acc_cat       ON products(account_id, category, is_archived);
CREATE INDEX idx_po_acc_status          ON purchase_orders(account_id, status, ordered_at);
CREATE INDEX idx_po_acc_seller          ON purchase_orders(account_id, seller_id);
CREATE INDEX idx_poi_order              ON purchase_order_items(purchase_order_id);
CREATE INDEX idx_poi_acc_status         ON purchase_order_items(account_id, status, is_backfill);
CREATE INDEX idx_supplies_acc_prod      ON supplies(account_id, product_id, created_at);
CREATE INDEX idx_ledger_acc_prod        ON inventory_ledger(account_id, product_id, created_at);
CREATE INDEX idx_so_acc_date            ON sales_orders(account_id, sale_date, status);
CREATE INDEX idx_so_acc_sold_at         ON sales_orders(account_id, sold_at);
CREATE INDEX idx_so_acc_chat            ON sales_orders(account_id, avito_chat_id);
CREATE INDEX idx_so_acc_buyer           ON sales_orders(account_id, buyer_avito_id);
CREATE INDEX idx_soi_order              ON sales_order_items(sales_order_id);
CREATE INDEX idx_soi_acc_prod_status    ON sales_order_items(account_id, product_id, status);
CREATE INDEX idx_avito_items_acc        ON avito_items(account_id, status);
CREATE INDEX idx_pai_acc_prod           ON product_avito_items(account_id, product_id);
CREATE INDEX idx_pai_acc_item           ON product_avito_items(account_id, avito_item_id);
CREATE INDEX idx_avito_stats_acc_date   ON avito_daily_item_stats(account_id, stat_date);
CREATE INDEX idx_avito_stats_item_date  ON avito_daily_item_stats(avito_item_id, stat_date);
CREATE INDEX idx_avito_exp_acc_date     ON avito_daily_account_expenses(account_id, expense_date);
CREATE INDEX idx_avito_chats_acc_last   ON avito_chats(account_id, last_message_at DESC);
CREATE INDEX idx_avito_chats_acc_buyer  ON avito_chats(account_id, buyer_avito_id);
CREATE INDEX idx_avito_msgs_chat_time   ON avito_messages(account_id, chat_id, sent_at);
CREATE INDEX idx_sync_jobs_status       ON sync_jobs(status, created_at);

-- =========================================================
-- 8. ANALYTICAL VIEWS
-- =========================================================

CREATE VIEW v_stock_reconciliation AS
SELECT
    p.account_id,
    p.id AS product_id,
    p.name,
    p.variant,
    p.total_quantity AS cached_qty,
    COALESCE(SUM(l.qty_delta), 0) AS ledger_qty,
    p.total_quantity - COALESCE(SUM(l.qty_delta), 0) AS diff
FROM products p
LEFT JOIN inventory_ledger l ON l.product_id = p.id
GROUP BY p.id;

CREATE VIEW v_daily_sales_pnl AS
SELECT
    so.account_id,
    so.sale_date,
    COUNT(DISTINCT so.id) AS orders_count,
    COUNT(soi.id) AS units_sold,
    ROUND(SUM(soi.sale_price_kop) / 100.0, 2) AS revenue_rub,
    ROUND(SUM(soi.cost_at_sale_kop) / 100.0, 2) AS cogs_rub,
    ROUND(SUM(soi.gross_profit_kop) / 100.0, 2) AS gross_profit_rub,
    ROUND(SUM(soi.allocated_commission_kop) / 100.0, 2) AS commission_rub,
    ROUND((SUM(soi.gross_profit_kop) - SUM(soi.allocated_commission_kop)) / 100.0, 2) AS operational_profit_rub
FROM sales_orders so
JOIN sales_order_items soi ON soi.sales_order_id = so.id
WHERE soi.status = 'completed'
GROUP BY so.account_id, so.sale_date;

CREATE VIEW v_seller_delivery_stats AS
SELECT
    s.account_id,
    s.id AS seller_id,
    s.name AS seller_name,
    COUNT(poi.id) AS total_lines,
    SUM(CASE WHEN poi.status = 'received' THEN 1 ELSE 0 END) AS received_lines,
    SUM(CASE WHEN poi.status = 'received' AND poi.is_backfill = 0 THEN 1 ELSE 0 END) AS tracked_delivery_lines,
    ROUND(AVG(
        CASE WHEN poi.status = 'received' AND poi.is_backfill = 0 AND poi.received_at IS NOT NULL
        THEN julianday(poi.received_at) - julianday(po.ordered_at)
        END
    ), 2) AS avg_real_delivery_days,
    ROUND(SUM(CASE WHEN poi.status = 'received' THEN poi.received_qty * poi.unit_cost_kop ELSE 0 END) / 100.0, 2) AS total_spent_rub
FROM sellers s
LEFT JOIN purchase_orders po ON po.seller_id = s.id
LEFT JOIN purchase_order_items poi ON poi.purchase_order_id = po.id
GROUP BY s.id;

CREATE VIEW v_buyer_ltv AS
SELECT
    so.account_id,
    so.buyer_avito_id,
    MAX(so.customer_name) AS buyer_name,
    COUNT(DISTINCT so.id) AS orders_count,
    COUNT(soi.id) AS units_bought,
    ROUND(SUM(soi.sale_price_kop) / 100.0, 2) AS total_revenue_rub,
    ROUND((SUM(soi.gross_profit_kop) - SUM(soi.allocated_commission_kop)) / 100.0, 2) AS total_op_profit_rub,
    MIN(so.sale_date) AS first_order_date,
    MAX(so.sale_date) AS last_order_date
FROM sales_orders so
JOIN sales_order_items soi ON soi.sales_order_id = so.id
WHERE so.buyer_avito_id IS NOT NULL
  AND soi.status = 'completed'
GROUP BY so.account_id, so.buyer_avito_id;

CREATE UNIQUE INDEX IF NOT EXISTS idx_so_acc_avito_order
    ON sales_orders(account_id, avito_order_id)
    WHERE avito_order_id IS NOT NULL;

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