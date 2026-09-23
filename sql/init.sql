-- DexMart warehouse schema.
-- FKs from fact_orders to the dims are deliberately absent: orders with an
-- unknown product/customer must still load (see FINDINGS.md).

CREATE TABLE IF NOT EXISTS dim_customers (
    customer_id TEXT PRIMARY KEY,
    email TEXT,
    full_name TEXT,
    country TEXT,
    signup_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS dim_products (
    product_id TEXT PRIMARY KEY,
    sku TEXT,
    name TEXT,
    category TEXT
);

-- Grain: one row per order_id. amount/currency are as exported; amount_ghs is
-- the reporting-currency value (NULL when amount or FX rate is unknown).
CREATE TABLE IF NOT EXISTS fact_orders (
    order_id TEXT PRIMARY KEY,
    customer_id TEXT,
    product_id TEXT,
    created_at TIMESTAMPTZ,
    reporting_date DATE,
    amount NUMERIC,
    currency TEXT,
    amount_ghs NUMERIC,
    qty INTEGER,
    status TEXT,
    source_file TEXT
);

CREATE TABLE IF NOT EXISTS daily_gmv (
    reporting_date DATE PRIMARY KEY,
    order_count INTEGER,
    gmv NUMERIC
);

CREATE TABLE IF NOT EXISTS rejected_rows (
    order_id TEXT,
    source_file TEXT,
    reason TEXT,
    raw_payload TEXT
);
