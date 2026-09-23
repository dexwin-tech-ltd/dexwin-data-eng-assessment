import pandas as pd

from pipeline.config import REPORTING_CCY, REPORTING_TZ, SOURCE_TZ

# Vendor names for the order event time, oldest layout first.
EVENT_TS_ALIASES = ["created_at", "order_ts"]
REQUIRED_ORDER_COLUMNS = ["order_id", "customer_id", "product_id", "amount", "currency", "status"]

# Trailing `Z` or `+hh:mm` / `-hhmm` marks a timestamp that carries its own offset.
_TZ_SUFFIX = r"(?:Z|[+-]\d{2}:?\d{2})$"


def transform_customers(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["signup_at"] = pd.to_datetime(out["signup_at"], utc=True, errors="coerce")
    return out[["customer_id", "email", "full_name", "country", "signup_at"]]


def transform_products(df: pd.DataFrame) -> pd.DataFrame:
    return df[["product_id", "sku", "name", "category"]].copy()


def transform_fx_rates(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["rate_date"] = pd.to_datetime(out["rate_date"], errors="coerce").dt.date
    out["rate"] = pd.to_numeric(out["rate"], errors="coerce")
    return out[["rate_date", "base_ccy", "quote_ccy", "rate"]]


def parse_event_ts(series: pd.Series) -> pd.Series:
    """Parse export timestamps to tz-aware UTC.

    Offsets and `Z` are honoured; naive values are source-local (SOURCE_TZ).
    Unparseable or empty values become NaT.
    """
    text = series.astype("string").str.strip()
    aware = text.str.contains(_TZ_SUFFIX, regex=True, na=False)
    naive = ~aware & text.notna() & (text != "")

    out = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns, UTC]")
    if aware.any():
        out[aware] = pd.to_datetime(text[aware], utc=True, errors="coerce", format="ISO8601")
    if naive.any():
        local = pd.to_datetime(text[naive], errors="coerce", format="ISO8601")
        out[naive] = local.dt.tz_localize(SOURCE_TZ, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    return out


def clean_amount(series: pd.Series) -> pd.Series:
    # Empty cells and junk strings stay NaN (NULL in the warehouse) — never 0 revenue.
    return pd.to_numeric(series, errors="coerce")


def reporting_date_from_ts(series: pd.Series) -> pd.Series:
    ts = series if isinstance(series.dtype, pd.DatetimeTZDtype) else parse_event_ts(series)
    return ts.dt.tz_convert(REPORTING_TZ).dt.date


def apply_fx(orders: pd.DataFrame, fx: pd.DataFrame) -> pd.DataFrame:
    """Add amount_ghs using the rate for each order's reporting date.

    A missing rate leaves amount_ghs NaN rather than guessing.
    """
    rates = (
        fx.loc[fx["quote_ccy"] == REPORTING_CCY, ["rate_date", "base_ccy", "rate"]]
        .drop_duplicates(["rate_date", "base_ccy"], keep="last")
    )
    out = orders.copy()
    merged = out[["reporting_date", "currency"]].merge(
        rates,
        how="left",
        left_on=["reporting_date", "currency"],
        right_on=["rate_date", "base_ccy"],
    )
    out["fx_rate"] = merged["rate"].to_numpy()
    out["amount_ghs"] = (pd.to_numeric(out["amount"], errors="coerce") * out["fx_rate"]).round(2)
    return out


def dedupe_orders(df: pd.DataFrame) -> pd.DataFrame:
    """One row per order_id; a later export file restates an earlier one.

    Export names are `orders_YYYY-MM-DD.csv`, so they sort chronologically.
    Within a file the last occurrence wins.
    """
    out = df.copy()
    out["_row"] = range(len(out))
    sort_keys = ["source_file", "_row"] if "source_file" in out.columns else ["_row"]
    out = out.sort_values(sort_keys, kind="stable")
    out = out.drop_duplicates("order_id", keep="last").sort_values("_row")
    return out.drop(columns="_row")


def _coalesce_event_ts(df: pd.DataFrame) -> pd.Series:
    present = [col for col in EVENT_TS_ALIASES if col in df.columns]
    if not present:
        raise ValueError(f"orders have no event timestamp column (expected one of {EVENT_TS_ALIASES})")
    ts = df[present[0]]
    for col in present[1:]:
        ts = ts.fillna(df[col])
    return ts


def _reject_reason(df: pd.DataFrame) -> pd.Series:
    flags = pd.DataFrame(
        {
            "amount missing or not numeric": df["amount"].isna(),
            "event timestamp missing or unparseable": df["created_at"].isna(),
            "no FX rate for currency/date": (
                df["amount"].notna() & df["reporting_date"].notna() & df["amount_ghs"].isna()
            ),
        },
        index=df.index,
    )
    return flags.apply(lambda row: "; ".join(row.index[row]) or None, axis=1)


def transform_orders(raw: pd.DataFrame, fx: pd.DataFrame | None = None) -> pd.DataFrame:
    missing = [col for col in REQUIRED_ORDER_COLUMNS if col not in raw.columns]
    if missing:
        raise ValueError(f"orders are missing required columns: {missing}")

    df = raw.copy()
    payload_cols = [col for col in raw.columns if col != "source_file"]
    df["raw_payload"] = raw[payload_cols].apply(lambda row: row.dropna().to_json(), axis=1)

    df["created_at"] = parse_event_ts(_coalesce_event_ts(df))
    df["amount"] = clean_amount(df["amount"])
    qty = df["qty"] if "qty" in df.columns else pd.Series(1, index=df.index)
    df["qty"] = pd.to_numeric(qty, errors="coerce").fillna(1).astype(int)
    df["currency"] = df["currency"].str.strip().str.upper()
    df["status"] = df["status"].str.strip().str.lower()
    df["reporting_date"] = reporting_date_from_ts(df["created_at"])

    df = dedupe_orders(df)

    if fx is not None:
        df = apply_fx(df, fx)
    else:
        df["amount_ghs"] = df["amount"].where(df["currency"] == REPORTING_CCY)

    df["reject_reason"] = _reject_reason(df)

    cols = [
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
        "reject_reason",
        "raw_payload",
    ]
    if "source_file" in df.columns:
        cols = cols + ["source_file"]
    return df[cols].reset_index(drop=True)
