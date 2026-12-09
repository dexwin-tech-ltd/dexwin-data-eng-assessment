import pandas as pd
from psycopg2.extras import execute_values


def _records(df: pd.DataFrame) -> list[tuple]:
    cleaned = df.where(pd.notnull(df), None)
    return [tuple(row) for row in cleaned.itertuples(index=False, name=None)]


def upsert_frame(cur, table: str, df: pd.DataFrame, key: str) -> int:
    """Insert rows, updating existing ones on `key` conflict. Does not commit.

    `df` must hold at most one row per `key`: Postgres rejects an
    ON CONFLICT DO UPDATE batch that touches the same key twice.
    """
    if df.empty:
        return 0
    cols = list(df.columns)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != key)
    conflict = f"DO UPDATE SET {updates}" if updates else "DO NOTHING"
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s "
        f"ON CONFLICT ({key}) {conflict}"
    )
    execute_values(cur, sql, _records(df))
    return len(df)


def refresh_daily_gmv(cur) -> None:
    """Rebuild the mart from fact_orders. Does not commit.

    Full rebuild (delete + insert) so re-runs replace, rather than collide with,
    existing reporting_date rows.
    """
    cur.execute("DELETE FROM daily_gmv")
    cur.execute(
        """
        INSERT INTO daily_gmv (reporting_date, order_count, gmv)
        SELECT reporting_date,
               COUNT(*)::int,
               COALESCE(SUM(amount), 0)
        FROM fact_orders
        WHERE reporting_date IS NOT NULL
        GROUP BY reporting_date
        """
    )


def load_warehouse(conn, customers: pd.DataFrame, products: pd.DataFrame, orders: pd.DataFrame) -> dict:
    """Write dims, then facts, then rebuild the mart, in one transaction.

    Order matters: daily_gmv aggregates fact_orders, so it must run after the
    facts land. A single transaction makes the run all-or-nothing, and readers
    keep seeing the previous committed mart until the commit.
    """
    fact_cols = [
        "order_id",
        "customer_id",
        "product_id",
        "created_at",
        "reporting_date",
        "amount",
        "currency",
        "qty",
        "status",
    ]

    with conn:  # commits on success, rolls back on any exception
        with conn.cursor() as cur:
            counts = {
                "dim_customers": upsert_frame(cur, "dim_customers", customers, "customer_id"),
                "dim_products": upsert_frame(cur, "dim_products", products, "product_id"),
                "fact_orders": upsert_frame(cur, "fact_orders", orders[fact_cols], "order_id"),
            }
            refresh_daily_gmv(cur)
    return counts
