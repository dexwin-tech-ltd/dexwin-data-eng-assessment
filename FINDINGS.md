# Findings: Dexwin Data Eng Assessment

Findings 1–10 come from stage 1 (reading `data/raw/` and `sql/init.sql`). Findings 11–13 and the confirmations of Findings 2–6 come from running the pipeline against Postgres.

| # | Finding | Status | Priority |
| --- | --- | --- | --- |
| 1 | Duplicate order rows (ORD-1005) | fixed | P1 |
| 2 | Monday export renames/adds columns | confirmed | P1 |
| 3 | Mixed timestamp formats | confirmed | P1 |
| 4 | Null / `N/A` amounts | confirmed | P1 |
| 5 | Mixed currencies summed without FX conversion | confirmed | P1 |
| 6 | `created_at` / `reporting_date` typing and derivation unclear | confirmed | P1 |
| 7 | Order references unknown product (P-15) | observed | P2 |
| 8 | Amount currency semantics unconfirmed | suspected | P2 |
| 9 | Identity FX rows (GHS→GHS) | observed | P3 |
| 10 | No history tracking (SCD) on dimensions | observed | P3 / deferred |
| 11 | Re-runs duplicate facts and crash mid-load | fixed | P1 |
| 12 | `daily_gmv` refreshed before facts load | fixed | P1 |
| 13 | Refunded orders counted in GMV | confirmed | P1 |

## Current state of the mart (after Findings 1, 11, 12 were fixed)

Observed after `make reset` and `make pipeline` (the result is now stable across re-runs):

| reporting_date | order_count | gmv |
| --- | --- | --- |
| 2026-03-10 | 5 | 161.5 |

Only one day is present, and the figure is wrong. 161.5 = ORD-1001 45 GHS + ORD-1005 99 **USD** + ORD-1007 **0** (was `N/A`) + ORD-1008 2.5 **USD refunded** + ORD-1009 15 GHS. Each defect has its own finding:

| Symptom | Orders affected | Finding |
| --- | --- | --- |
| No `created_at` / `reporting_date`: the 03-11 file's `order_ts` column is never read | ORD-1004, 1010, 1011, 1012 | 2 |
| No `created_at`: naive timestamp fails to parse alongside zoned ones | ORD-1002 | 3 |
| `created_at` parsed, but `reporting_date` null: re-parse of an `+03:00` value fails | ORD-1003 | 3, 6 |
| ORD-1009 (00:30 EAT on 03-11) counted on 03-10 (UTC date) | ORD-1009 | 3, 6 |
| Empty / `N/A` amount loaded as `0.0` | ORD-1006, 1007 | 4 |
| USD and GHS summed as one number | every USD order | 5 |
| Refunded order counted in GMV | ORD-1008 | 13 |

**Target values after the fixes**, assuming `amount` is the line total and FX uses the order's EAT reporting date (to confirm with Finance; see Findings 5 and 8). Only paid orders with a valid amount are counted:

| reporting_date | orders | gmv (GHS) | made up of |
| --- | --- | --- | --- |
| 2026-03-10 | 4 | 2,894.55 | ORD-1001 45 + ORD-1002 2.5×15.70 + ORD-1003 80×15.70 + ORD-1005 99×15.70 |
| 2026-03-11 | 5 | 1,523.35 | ORD-1004 10×15.82 + ORD-1009 15 + ORD-1010 80×15.82 + ORD-1011 2.5×15.82 + ORD-1012 45 |

Excluded: ORD-1006 (no timestamp, no amount), ORD-1007 (`N/A` amount), ORD-1008 (refunded). These figures are the reconciliation check for Findings 2–6 and 13.

**Proposed fix order** (all in `pipeline/transform.py`, plus `refresh_daily_gmv` and one schema change):

1. Column aliases (Finding 2). This brings the four 03-11 orders back, so it has the biggest effect.
2. Timestamp parsing and EAT reporting date (Findings 3 and 6). This is needed before FX, because the rate is chosen by reporting date.
3. Invalid amounts stay NULL (Finding 4).
4. FX to GHS (Finding 5).
5. Exclude refunds and NULL amounts in the mart (Finding 13).

Re-run twice after each step, and run `make test`, to check that re-runs stay idempotent.

---

## Finding 1: Duplicate order rows in source export

- Location: `data/raw/orders_2026-03-10.csv` lines 6–7; `pipeline/transform.py` `dedupe_orders` (was a no-op)
- Status: fixed
- Evidence: `ORD-1005,C-104,P-14,2026-03-10T10:00:00Z,99.00,USD,1,paid` appears twice, byte-for-byte identical. `fact_orders` in `sql/init.sql` has no primary key or unique constraint on `order_id`, so nothing stops both copies from loading.
- Impact: Breaks the contract of one row per `order_id`. ORD-1005's GMV is counted twice (99 USD ≈ 1,554 GHS too much on 2026-03-10).
- Priority: P1 (corrupts grain and GMV).
- Proposed solution: Deduplicate on `order_id` in transform (keep the row from the latest file, last occurrence). Add `PRIMARY KEY (order_id)` to `fact_orders` and load with `INSERT ... ON CONFLICT (order_id) DO UPDATE`.
- Verification: `SELECT order_id, count(*) FROM fact_orders GROUP BY 1 HAVING count(*) > 1` returns no rows. Add a unit test on transform output.
- Implementation notes: The same mechanism must also apply "later file wins" across files (e.g. ORD-1004 appears in both exports). Fixed: `dedupe_orders` does a stable sort by `source_file` (the date-stamped filename) and keeps the last row per `order_id`; `fact_orders.order_id` is now the `PRIMARY KEY`. After a run: 12 rows for 12 orders, ORD-1004 = 10.00; `test_duplicate_order_id_keeps_a_single_latest_row`, `test_fact_orders_has_unique_order_ids` and `test_restated_order_keeps_the_later_amount` pass.

## Finding 2: Monday export has renamed and added columns

- Location: `data/raw/orders_2026-03-11.csv` header; `pipeline/extract.py` `extract_orders`; `pipeline/transform.py` `transform_orders`
- Status: confirmed
- Evidence: The 03-10 header has `created_at`; the 03-11 header has `order_ts` in its place plus a new trailing `channel` column. At runtime, `extract_orders` concatenates both files, so the 03-11 rows get `created_at = NaN` and their value sits unused in `order_ts`. All four 03-11 rows (ORD-1004, 1010, 1011, 1012) load with NULL `created_at` and `reporting_date`, so they never reach `daily_gmv`. Failing tests: `test_order_ts_alias_is_used_when_created_at_missing`, `test_day2_orders_are_loaded_with_event_times`, `test_full_extract_includes_both_export_days`.
- Impact: If extract/transform reads `created_at` by name, Monday's rows come through with null timestamps and therefore no `reporting_date`. This matches the ticket's "mostly loaded" for Monday. `channel` is silently dropped.
- Priority: P1 (Monday's rows are dated incorrectly or missing from GMV).
- Proposed solution: Map known aliases to one canonical schema in extract (`order_ts → created_at`). Fail loudly, or reject the row, if a required column is missing after mapping. Decide whether to persist `channel` (nullable column).
  - Concretely: in `transform_orders`, coalesce the two columns *per row* (`df["created_at"] = df["created_at"].fillna(df["order_ts"])` when `order_ts` exists). A rename isn't enough, because after the concat both columns exist side by side. Alternatively, rename in `_read_csv` per file before the concat, using `COLUMN_ALIASES = {"order_ts": "created_at"}`.
- Verification: Every 03-11 order has a non-null `created_at` and `reporting_date` in `fact_orders`. Add a test that loads both header layouts. The three tests listed under Evidence pass.
- Implementation notes: Prefer an explicit alias map to positional reads. Renaming per file in extract is the more robust option: it also handles a future file that has *only* the new layout.

## Finding 3: Multiple timestamp formats in order exports

- Location: `orders_2026-03-10.csv`, `orders_2026-03-11.csv` (`created_at` / `order_ts`); `pipeline/transform.py` `parse_event_ts`, `reporting_date_from_ts`
- Status: confirmed
- Evidence: Three forms appear:
  - UTC `Z`, e.g. `2026-03-10T20:15:00Z` (ORD-1001)
  - explicit offset, e.g. `2026-03-10T21:45:00+03:00` (ORD-1003)
  - naive with a space separator, e.g. `2026-03-10 23:30:00` (ORD-1002, ORD-1011)

  ORD-1006's timestamp is empty.

  At runtime, `parse_event_ts` calls `pd.to_datetime(series, errors="coerce")` with no format and no `utc=True`. Pandas warns "parsing datetimes with mixed time zones will raise an error" and returns an object column of mixed values.
  - ORD-1002 (naive) is coerced to NaT.
  - ORD-1003 keeps its value, but `reporting_date_from_ts` parses it a second time and gets NaT, so its `reporting_date` is NULL.
  - Every date that does survive is the UTC date: ORD-1009 (21:30Z = 00:30 EAT on 03-11) is reported on 03-10.

  The code comment "Finance confirmed source timestamps are already UTC" contradicts the README contract. `test_utc_evening_lands_on_next_nairobi_date` fails.
- Impact: Under the contract, naive timestamps are Nairobi local time, while `Z` and offsets must be honoured. Parsing everything as UTC, or dropping the offsets, puts orders near midnight on the wrong `reporting_date`. ORD-1001 (20:15Z = 23:15 EAT) and ORD-1009 (21:30Z = 00:30 EAT on 03-11) sit right on the boundary.
- Priority: P1 (wrong-day GMV).
- Proposed solution: Parse to timezone-aware values: localise naive values to `Africa/Nairobi` and keep any explicit offset. Store as UTC `TIMESTAMPTZ`, and derive `reporting_date` in `Africa/Nairobi`. Send rows with a missing or unparseable timestamp to `rejected_rows`.
  - Concretely: in `parse_event_ts`, parse each value on its own (`pd.Timestamp(v)` via `.map`). Call `.tz_localize(REPORTING_TZ)` on any value without a timezone, then `.tz_convert("UTC")`. This returns a `datetime64[ns, UTC]` column.
  - In `reporting_date_from_ts`, stop re-parsing: use `series.dt.tz_convert(REPORTING_TZ).dt.date`.
- Verification: Unit test each format against its expected `reporting_date`. ORD-1009 should land on 2026-03-11. ORD-1002 and ORD-1003 should both have a 03-10 reporting date. `test_utc_evening_lands_on_next_nairobi_date`, `test_naive_timestamp_is_interpreted_as_nairobi_not_utc` and `test_offset_timestamp_uses_the_embedded_offset` should pass. No pandas mixed-timezone warning.
- Implementation notes: See Finding 6 for the column type.

## Finding 4: Null and `N/A` amounts

- Location: `orders_2026-03-10.csv` lines 8–9; `pipeline/transform.py` `clean_amount`
- Status: confirmed
- Evidence: ORD-1006 has an empty `amount` (and an empty timestamp). ORD-1007 has `amount = N/A`. Both are `paid`. At runtime, `clean_amount` does `pd.to_numeric(..., errors="coerce").fillna(0)` ("so SUM() keeps working"), and both orders load with `amount = 0.0`. ORD-1007 has a valid date, so it is counted in `daily_gmv`'s `order_count` for 03-10 with 0 revenue. This is the "paid orders appear as 0.00 revenue" ticket. Failing tests: `test_missing_and_invalid_amounts_are_not_coerced_to_zero`, `test_invalid_amounts_do_not_land_as_zero_revenue`.
- Impact: If these are coerced to `0` (e.g. `fillna(0)`), paid orders show `0.00` revenue. This matches the Finance ticket and breaks the contract rule that invalid amounts must not become 0.
- Priority: P1.
- Proposed solution: Treat `""` and `N/A` as NULL, never 0. Record the row in `rejected_rows` with a reason (or load it with NULL amount and leave it out of GMV). Pick one approach and document it.
  - Concretely: remove `.fillna(0)` from `clean_amount`, so the value stays NaN and loads as NULL. In `refresh_daily_gmv`, filter `WHERE amount IS NOT NULL`. `SUM` already ignores NULLs, but `COUNT(*)` does not. Also write these rows to `rejected_rows` (`reason = 'invalid_amount'`, plus the raw payload) so Finance can see and chase them.
  - Recommended: keep the fact row with a NULL amount rather than dropping it. That keeps "one row per order" and matches the existing test, which accepts NULL.
- Verification: `SELECT * FROM fact_orders WHERE amount = 0` returns nothing for these orders, and they appear in `rejected_rows` with a reason.
- Implementation notes: Confirm with Finance whether the order should still appear in `fact_orders` with a NULL amount.

## Finding 5: Mixed currencies per product; risk of summing without conversion

- Location: `orders_*.csv` (`currency`), `sql/init.sql` (`fact_orders.amount`, `daily_gmv.gmv`)
- Status: confirmed
- Evidence: P-12 is sold in USD (ORD-1008, ORD-1011) and GHS (ORD-1009). Orders overall mix USD and GHS. `fact_orders` stores `amount` and `currency` side by side, with no reporting-currency amount column. At runtime, `apply_fx` ignores the rates ("Amounts are already fine") and sets `amount_ghs = amount`, which is never loaded anyway. `refresh_daily_gmv` does `SUM(amount)`, so the 03-10 figure of 161.5 adds 99 USD (ORD-1005) and 2.5 USD (ORD-1008) to GHS values. Converted, ORD-1005 alone is 1,554.30 GHS. `test_usd_amount_is_converted_to_ghs_for_the_reporting_date` fails.
- Impact: If `daily_gmv` sums `amount` directly, USD and GHS values are added together. GMV is then neither USD nor GHS, which is a likely cause of "Ghana-week GMV does not match."
- Priority: P1.
- Proposed solution: Convert to GHS with `fx_rates` on the order's `reporting_date`, store it as e.g. `amount_ghs`, and build `daily_gmv` from `amount_ghs`. Reject or flag rows that have no matching rate.
  - Concretely: in `apply_fx`, left-merge orders onto `fx` on (`reporting_date` = `rate_date`, `currency` = `base_ccy`, `quote_ccy` = `REPORTING_CCY`), then set `amount_ghs = amount * rate`. This runs after Findings 3 and 6, because it needs a correct EAT `reporting_date`.
  - Add `amount_ghs NUMERIC` to `fact_orders`, and to `fact_cols` in `load.py`. Change the mart to `SUM(amount_ghs)`.
  - Keep `amount` as the local-currency value: `test_restated_order_keeps_the_later_amount` expects 10.00 there.
  - If an order has an amount but no matching rate, log it to `rejected_rows` and leave `amount_ghs` NULL. Never fall back to the unconverted amount.
- Verification: Recompute GMV by hand for 2026-03-10 / 03-11 and compare it with `daily_gmv`. Add a test that the mart contains no rows with an unconverted currency.
- Implementation notes: Confirm whether the FX date should be the order's reporting date (EAT) or its UTC date.

## Finding 6: `created_at` / `reporting_date` types and derivation need confirming

- Location: `sql/init.sql` (`fact_orders.created_at TIMESTAMP`, `reporting_date DATE`); `pipeline/transform.py` `reporting_date_from_ts`
- Status: confirmed
- Evidence: `created_at` is `TIMESTAMP` (no time zone), while `dim_customers.signup_at` is `TIMESTAMPTZ`. Nothing in the schema says which source column feeds `created_at` (`created_at` vs `order_ts`) or how `reporting_date` is derived. At runtime, `reporting_date` is the UTC calendar date (`ts.dt.date` with no timezone conversion), so ORD-1009 lands on 03-10 instead of 03-11. ORD-1003 is stored as `2026-03-10 18:45:00`: correct in UTC, but nothing in the column says so. The source column is `created_at` only; `order_ts` is never used (Finding 2).
- Impact: A timestamp with no zone discards offset information, so whatever zone the writer assumed is baked in. `reporting_date` may be derived in UTC instead of EAT, putting orders on the wrong day.
- Priority: P1 (tied to Findings 2 and 3).
- Proposed solution: Change `created_at` to `TIMESTAMPTZ` and derive `reporting_date` as `(created_at AT TIME ZONE 'Africa/Nairobi')::date`, either in transform or in SQL, but in one place only. Document the source column mapping.
- Verification: Spot-check boundary orders (ORD-1001, ORD-1009, ORD-1011) against hand-computed EAT dates.
- Implementation notes: Changing the schema requires a fresh volume (`init.sql` only runs on first init) or a migration.

## Finding 7: Order references a product missing from `products.csv`

- Location: `orders_2026-03-10.csv` line 3 (ORD-1002); `data/raw/products.csv`
- Status: observed
- Evidence: ORD-1002 has `product_id = P-15`. `products.csv` only lists P-10 to P-14.
- Impact: The contract requires the order to load anyway. An inner join to `dim_products`, or a future foreign key, would silently drop it, understating GMV by 2.50 USD.
- Priority: P2.
- Proposed solution: Use left joins and keep the order. Optionally insert an "unknown" placeholder row into `dim_products` so a future foreign key holds, and log the orphan for follow-up.
- Verification: ORD-1002 is present in `fact_orders` and counted in GMV for its reporting date.
- Implementation notes: Ask the catalogue owner whether P-15 is new or a data-entry error.

## Finding 8: Currency of `amount` needs confirming

- Location: `sql/init.sql` (`fact_orders.amount`, `currency`); order exports
- Status: suspected
- Evidence: `amount` is a bare `NUMERIC`. Nothing says whether it is a unit price or a line total (`qty` > 1 on ORD-1004 and ORD-1006), or whether it was ever converted.
- Impact: GMV could be off by a factor of `qty`, or come out in mixed currencies (see Finding 5).
- Priority: P2 (needs a business answer before changing the logic).
- Proposed solution: Confirm with Finance or the vendor that `amount` is the line total in `currency`. Name the columns explicitly (`amount_local`, `currency`, `amount_ghs`).
- Verification: Reconcile one or two orders against the vendor or Finance.
- Implementation notes: (none)

## Finding 9: Identity FX rows (GHS→GHS)

- Location: `data/raw/fx_rates.csv` lines 4–5
- Status: observed
- Evidence: `2026-03-10,GHS,GHS,1` and `2026-03-11,GHS,GHS,1`.
- Impact: Low. They look redundant, but they let a single join convert GHS orders without a special case. The risk is the opposite: a date with a USD rate but no GHS identity row would leave that day's GHS orders unconverted, if the join depends on these rows.
- Priority: P3.
- Proposed solution: Keep them, or handle `currency = 'GHS'` in code (rate 1) so the pipeline doesn't depend on them. Validate that every (date, currency) in the orders has a rate.
- Verification: A test that every order resolves to a rate.
- Implementation notes: (none)

## Finding 10: No history tracking (SCD) on dimensions

- Location: `sql/init.sql` (`dim_customers`, `dim_products`)
- Status: observed
- Evidence: The dimensions are keyed only by natural ID, with no `valid_from` / `valid_to` / `is_current`. Separately, `fact_orders` has no key at all (the file header notes that the uniqueness and FKs Finance asked for are missing).
- Impact: Changes to customer or product attributes (e.g. country, category) overwrite history, so past GMV by category or country restates silently.
- Priority: P3 / deferred. The contract does not require history, and fixing grain and reloads comes first.
- Proposed solution: Later, use SCD2 on attributes that drive reporting (product category, customer country). For now, make dimension loads idempotent upserts.
- Verification: n/a until implemented.
- Implementation notes: Deferred; listed under "with more time."

## Finding 11: Re-runs duplicate facts and crash mid-load

- Location: `pipeline/load.py` (`insert_frame`, `load_warehouse`); `sql/init.sql` (`fact_orders`)
- Status: fixed
- Evidence: `insert_frame` did a plain `INSERT` and committed after each table. `fact_orders` had no key, so every run appended another full copy of the orders. The warehouse held 28 fact rows for 12 distinct orders. The `dim_customers` insert then failed on its primary key (`test_reload_is_idempotent` failed with `psycopg2.errors.UniqueViolation`), but the duplicate facts had already been committed.
- Impact: Each re-run inflated GMV and left the warehouse half-loaded. This is the cause of "Re-running the job changes the numbers."
- Priority: P1
- Proposed solution: Upsert on natural keys (`ON CONFLICT (key) DO UPDATE`). Run the whole load in a single transaction so a run is all-or-nothing.
- Verification: Ran the pipeline 3× on a fresh volume: identical counts each time (6 customers, 5 products, 12 facts, no duplicate keys), exit 0. Forced the fact upsert to fail (bad amount): the dimension change in the same run was rolled back, and the facts and `daily_gmv` were unchanged. `test_reload_is_idempotent` passes.
- Implementation notes: Replaced `insert_frame` with `upsert_frame(cur, table, df, key)`, which takes a cursor and does not commit. `load_warehouse` wraps everything in `with conn:`. The new `fact_orders` primary key needs a fresh volume (`make reset`), because `init.sql` only runs on first init. Existing environments need a one-off reset, or a migration that dedupes and then runs `ALTER TABLE fact_orders ADD PRIMARY KEY (order_id)`. With more time, add a migration step so schema changes don't depend on wiping the volume.

## Finding 12: `daily_gmv` refreshed before facts load

- Location: `pipeline/load.py` (`load_warehouse`, `refresh_daily_gmv`)
- Status: fixed
- Evidence: `load_warehouse` called `refresh_daily_gmv` before inserting facts (the comment said "so dashboards are not empty during the load"). On a fresh database the mart stayed empty after run 1 (`test_daily_gmv_is_refreshed_from_loaded_facts` failed). On later runs it reflected the previous run's facts. Because it was a plain `INSERT` into a table keyed by `reporting_date`, any run after the mart was populated would fail.
- Impact: The mart was always one run stale, or empty, and blocked re-runs.
- Priority: P1
- Proposed solution: Load in dependency order (dims → facts → mart). Rebuild the mart in full (`DELETE` + `INSERT ... SELECT`) in the same transaction as the facts.
- Verification: `daily_gmv` is populated after the first run and identical after re-runs. `test_daily_gmv_is_refreshed_from_loaded_facts` passes.
- Implementation notes: The single transaction covers the original comment's concern: readers see the previous committed mart until the new one commits. The aggregation itself is unchanged, so GMV values are still wrong because of Findings 2–5 and 13. See "Current state of the mart" above.

## Finding 13: Refunded orders counted in GMV

- Location: `pipeline/load.py` `refresh_daily_gmv`
- Status: confirmed
- Evidence: The mart query aggregates every `fact_orders` row with a `reporting_date`, with no filter on `status`. ORD-1008 (`refunded`, 2.5 USD) is included in 03-10's `order_count` (5) and `gmv` (161.5).
- Impact: GMV and order count are overstated by every refund. This breaks the contract rule "`refunded`: keep the fact row; exclude from GMV."
- Priority: P1. The fix is a one-line filter with no dependencies, so it can be done alongside Finding 4.
- Proposed solution: Keep refunded rows in `fact_orders`, and filter only in the mart: `WHERE reporting_date IS NOT NULL AND status = 'paid' AND amount_ghs IS NOT NULL` (use `amount IS NOT NULL` until Finding 5 lands). Using `status = 'paid'` (an allow-list) rather than `status <> 'refunded'` keeps future statuses (`cancelled`, `pending`) out of GMV until someone decides how to treat them.
- Verification: ORD-1008 is still in `fact_orders` with `status = 'refunded'`. 03-10 `order_count` drops by 1. Once Findings 2–5 are fixed, `daily_gmv` should match the target table above (2,894.55 / 1,523.35 GHS).
- Implementation notes: Confirm the allow-list with Finance. Normalise status values (`lower(trim(status))`) in transform so `Paid` or `paid ` don't slip through.
