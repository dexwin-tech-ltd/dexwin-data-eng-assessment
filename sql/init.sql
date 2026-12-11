-- DexMart warehouse schema as inherited.
-- Finance asked for uniqueness and FKs; neither made it into this file.

CREATE TABLE IF NOT EXISTS dim_customers (
    customer_id INT PRIMARY KEY, -- wrong datatype; should be INT
    email VARCHAR(50), -- Most TEXT dtypes should be VARCHAR(n) instead
    full_name VARCHAR(50),
    country VARCHAR(50),
    signup_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS dim_products (
    product_id INTEGER PRIMARY KEY,
    sku VARCHAR(50),
    name VARCHAR(50),
    category VARCHAR(50)
);

CREATE TABLE IF NOT EXISTS fact_orders (
    order_id INTEGER, -- no Primary Key constraint
    customer_id INTEGER NOT NULL REFERENCES dim_customers(customer_id) ON DELETE CASCADE, -- no Foreign Key constraint, should be INT or reference dim_customers(customer_id)
    product_id INTEGER PRIMARY KEY, -- INT instead of TEXT
    created_at DATETIME,
    reporting_date DATETIME, --TIMESTAMPZ/DATETIME  
    amount NUMERIC,  -- check against negative amounts
    currency VARCHAR(50),  
    qty INTEGER,
    status VARCHAR(50)
);

CREATE TABLE IF NOT EXISTS daily_gmv (
    reporting_date DATE PRIMARY KEY, -- DATETIME/TIMESTAMPZ
    order_count INTEGER,
    gmv NUMERIC
);

CREATE TABLE IF NOT EXISTS rejected_rows (
    order_id INTEGER NOT NULL REFERENCES fact_orders(order_id) ON DELETE CASCADE, -- INT 
    source_file VARCHAR(50),
    reason TEXT,
    raw_payload TEXT
);
