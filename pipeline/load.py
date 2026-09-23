import pandas as pd
from psycopg2.extras import execute_values

FACT_COLS = [
    "order_id",
    "customer_id",
    "product_id",
    "created_at",
    "reporting_date",
    "amount",
    "currency",
    "amount_ghs",
    "qty",
    "status",
    "source_file",
]
REJECT_COLS = ["order_id", "source_file", "reject_reason", "raw_payload"]


def _records(df: pd.DataFrame) -> list[tuple]:
    # astype(object) first: where(..., None) on a float column keeps NaN,
    # which psycopg2 would write as NUMERIC 'NaN' instead of NULL.
    cleaned = df.astype(object).where(pd.notnull(df), None)
    return [tuple(row) for row in cleaned.itertuples(index=False, name=None)]


def upsert_frame(cur, table: str, df: pd.DataFrame, key: str, where: str | None = None) -> int:
    """INSERT ... ON CONFLICT (key) DO UPDATE every other column."""
    if df.empty:
        return 0
    # Postgres rejects one statement touching the same key twice; last row wins.
    df = df.drop_duplicates(key, keep="last")
    cols = list(df.columns)
    updates = ", ".join(f"{col} = EXCLUDED.{col}" for col in cols if col != key)
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s "
        f"ON CONFLICT ({key}) DO UPDATE SET {updates}"
    )
    if where:
        sql += f" WHERE {where}"
    execute_values(cur, sql, _records(df))
    return len(df)


def replace_rejects(cur, orders: pd.DataFrame) -> int:
    """Rewrite rejected_rows for the source files in this batch."""
    files = sorted(orders["source_file"].dropna().unique().tolist())
    cur.execute("DELETE FROM rejected_rows WHERE source_file = ANY(%s)", (files,))
    rejects = orders.loc[orders["reject_reason"].notna(), REJECT_COLS]
    if rejects.empty:
        return 0
    execute_values(
        cur,
        "INSERT INTO rejected_rows (order_id, source_file, reason, raw_payload) VALUES %s",
        _records(rejects),
    )
    return len(rejects)


def refresh_daily_gmv(cur) -> None:
    """Rebuild the mart from fact_orders. GMV is GHS, excluding refunds and unknown amounts."""
    cur.execute("DELETE FROM daily_gmv")
    cur.execute(
        """
        INSERT INTO daily_gmv (reporting_date, order_count, gmv)
        SELECT reporting_date,
               COUNT(*)::int,
               SUM(amount_ghs)
        FROM fact_orders
        WHERE reporting_date IS NOT NULL
          AND status <> 'refunded'
          AND amount_ghs IS NOT NULL
        GROUP BY reporting_date
        """
    )


def load_warehouse(conn, customers: pd.DataFrame, products: pd.DataFrame, orders: pd.DataFrame) -> dict:
    """Write dims, facts, rejects, then the mart — all in one transaction.

    Safe to re-run: dims and facts upsert on their keys, rejects are replaced
    per source file, and daily_gmv is rebuilt from the loaded facts. A failure
    anywhere rolls back the whole run.
    """
    with conn:  # commit on success, roll back on exception
        with conn.cursor() as cur:
            counts = {
                "dim_customers": upsert_frame(cur, "dim_customers", customers, "customer_id"),
                "dim_products": upsert_frame(cur, "dim_products", products, "product_id"),
                # A re-run of an older export must not overwrite a later restatement.
                "fact_orders": upsert_frame(
                    cur,
                    "fact_orders",
                    orders[FACT_COLS],
                    "order_id",
                    where="EXCLUDED.source_file >= fact_orders.source_file",
                ),
                "rejected_rows": replace_rejects(cur, orders),
            }
            refresh_daily_gmv(cur)
    return counts
