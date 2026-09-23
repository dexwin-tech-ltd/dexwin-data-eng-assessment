# FINDINGS — DexMart nightly warehouse load


## Summary

The inherited job exited 0 but produced wrong numbers, and a second run failed after it had already duplicated facts. Four problems explain Finance's ticket:

1. Nothing enforced the grain (duplicate facts, and later files did not win).
2. Loads were not transactional or idempotent.
3. Monday's `order_ts` column was dropped, so those orders had no date.
4. Missing amounts became 0 revenue, and there was no FX conversion, no refund filter, and no Nairobi reporting date.

All of these are **fixed**, and the pipeline now gives the same warehouse state on every run.

**Before, from a clean DB:**

|                 | Run 1   | Run 2                                            |
| --------------- | ------- | ------------------------------------------------ |
| Result          | exit 0  | exit 1 (`duplicate key … dim_customers_pkey`) |
| `fact_orders` | 14 rows | 28 rows                                          |
| `daily_gmv`   | empty   | 1 day, GMV 272.5, USD and GHS added together     |

**After, runs 1 and 2 are identical:**

- `fact_orders`: 12 rows, no duplicate keys
- `rejected_rows`: 2 (ORD-1006, ORD-1007)
- `daily_gmv`:

| Reporting date | Orders | GMV (GHS) |
| -------------- | ------ | --------- |
| 2026-03-10     | 4      | 2894.55   |
| 2026-03-11     | 5      | 1523.35   |

**Tests:** 7 of 19 passed before; now 24 of 24 pass (19 original plus 5 new regression tests). No existing assertion was weakened.

**Deploying:** `sql/init.sql` changed, and it only runs on a fresh volume. Locally, use `make reset && docker compose up -d`. In production, apply the migration described in "Schema change has no migration for an existing warehouse" first.

---

## Finding: Test/runtime environment segfaults (pandas 2.2.3 on Python 3.14)

- Location: `requirements.txt`, `.venv` (Python 3.14.2, numpy 2.5.3)
- Status: fixed
- Evidence:
  - `make test` died with `Fatal Python error: Segmentation fault` at `df["created_at"] = pd.NaT` (`transform.py:52`).
  - pandas 2.2.3 has no support for Python 3.14.
- Impact: The suite could not run, so there was no signal at all. The nightly job would crash on the same line whenever a file lacked `created_at`.
- Priority: P0 (blocks everything else)
- Proposed solution: Pin `pandas==2.3.3`, which ships wheels for 3.14.
- Verification: The suite runs to completion.
- Implementation notes: Longer term, pin the Python version as well (a `.python-version` file or a container).

## Finding: fact_orders has no grain — duplicates kept, restatements not applied

- Location: `transform.dedupe_orders` (a no-op); `sql/init.sql` (`fact_orders` had no key)
- Status: fixed
- Evidence:
  - ORD-1005 appears twice in the 10 Mar file.
  - ORD-1004 is restated in the 11 Mar file (12.00 → 10.00 USD).
  - Both were loaded as 2 rows each; `test_fact_orders_has_unique_order_ids` and `test_restated_order_keeps_the_later_amount` failed.
- Impact: GMV was double-counted, and the restated amount was ignored.
- Priority: P0
- Proposed solution:
  - Keep the last row per `order_id`, ordered by source file then row position. Export names are `orders_YYYY-MM-DD.csv`, so they sort by date.
  - Add `PRIMARY KEY (order_id)` to `fact_orders`.
- Verification:
  - Warehouse tests pass.
  - `make status` shows no duplicate keys.
  - ORD-1004 = 10.00 USD, dated 2026-03-11.
- Implementation notes: Deduplication runs before FX, so the surviving row's own reporting date picks the rate. Exact duplicates (ORD-1005) collapse the same way.

## Finding: Reloads are not idempotent and loads are not atomic

- Location: `load.insert_frame` / `load.load_warehouse`
- Status: fixed
- Evidence:
  - Every load was a plain `INSERT`, and each table committed on its own.
  - Run 2 committed 14 more facts, then crashed on the `dim_customers` primary key, leaving the warehouse at 28 facts.
- Impact: This is "re-running the job changes the numbers". A crash also leaves a half-loaded warehouse behind.
- Priority: P0
- Proposed solution:
  - Wrap the whole load in one transaction (`with conn:`).
  - Upsert dimensions and facts with `ON CONFLICT … DO UPDATE`.
  - Guard facts with `WHERE EXCLUDED.source_file >= fact_orders.source_file`, so re-loading an older export cannot overwrite a later restatement.
- Verification:
  - `test_reload_is_idempotent` and `test_rerun_keeps_restated_event_time` pass.
  - Running the pipeline twice leaves the same row counts.
  - Manual check: a full load followed by `--raw-dir` pointing at only the 10 Mar file leaves ORD-1004 at 10.00 from `orders_2026-03-11.csv`, and GMV does not change.
- Implementation notes: `upsert_frame` deduplicates on the key before `execute_values`, because Postgres rejects one statement that updates the same row twice. The reported counts are rows sent, not rows changed.

## Finding: daily_gmv built before facts, append-only, and summing the wrong thing

- Location: `load.refresh_daily_gmv`, `load.load_warehouse`
- Status: fixed
- Evidence:
  - The mart was refreshed *before* the fact insert, so it was empty after run 1.
  - It used plain `INSERT`, so run 3 would violate its primary key.
  - It summed raw `amount` across currencies and included refunds.
- Impact: The table Finance reads was empty, stale, or wrong.
- Priority: P0
- Proposed solution:
  - Rebuild it *last*, inside the same transaction: `DELETE` then `INSERT … SELECT`.
  - Sum `amount_ghs`, and exclude `status = 'refunded'` and NULL amounts.
  - `order_count` is the number of orders that contribute to GMV.
- Verification: `test_daily_gmv_is_refreshed_from_loaded_facts` and the new `test_daily_gmv_is_ghs_by_nairobi_date_excluding_refunds` pass. The second checks the exact values, which I worked out by hand.
- Implementation notes: A full rebuild is cheap at this size. At scale, rebuild only the reporting dates touched by the batch.

## Finding: Monday's export (`order_ts`) loads with NULL timestamps

- Location: `transform.transform_orders`, `extract.extract_orders`
- Status: fixed
- Evidence:
  - The 11 Mar file renames `created_at` to `order_ts`.
  - After `concat`, those rows had `created_at = NaN`, so ORD-1010, 1011 and 1012 loaded with no date and never reached GMV.
  - `test_day2_orders_are_loaded_with_event_times` failed.
- Impact: This is "mostly loaded": a whole day of orders had no reporting date.
- Priority: P0
- Proposed solution:
  - Coalesce the known aliases (`created_at`, `order_ts`).
  - Fail loudly (`ValueError`) when no known timestamp column exists or a required column is missing.
- Verification: Warehouse tests pass. The new `test_unknown_event_timestamp_layout_fails_loudly` passes.
- Implementation notes: The alias list lives in `EVENT_TS_ALIASES`. The new `channel` column is ignored for now; it isn't in the fact contract.

## Finding: Missing / invalid amounts become 0 revenue

- Location: `transform.clean_amount` (`fillna(0)`); `extract._read_csv`
- Status: fixed
- Evidence:
  - ORD-1006 (empty amount) and ORD-1007 (`N/A`) were loaded as `0.00`.
  - `pd.read_csv` also silently turned `"N/A"` into NaN, so the raw value was lost.
- Impact: This is "paid orders at 0.00". Revenue was understated, and nothing showed that data was bad.
- Priority: P1
- Proposed solution:
  - Leave invalid amounts NULL.
  - Keep the fact row, so the order still exists and the grain holds.
  - Write the row to `rejected_rows` with a reason and the raw payload.
  - Read CSVs with `keep_default_na=False, na_values=[""]` so the literal `N/A` is kept in the payload.
  - Rejected rows are replaced per source file, so re-runs do not duplicate them.
- Verification: `test_missing_and_invalid_amounts_are_not_coerced_to_zero`, `test_invalid_amounts_do_not_land_as_zero_revenue`, and the new `test_invalid_rows_are_logged_once_across_reloads` pass.
- Implementation notes: `_records` now calls `astype(object)` before `where(…, None)`. Otherwise float NaN could reach Postgres as `NUMERIC 'NaN'` instead of NULL.

## Finding: Timestamps not interpreted per contract; reporting date not in Nairobi time

- Location: `transform.parse_event_ts`, `transform.reporting_date_from_ts`, `fact_orders.created_at TIMESTAMP`
- Status: fixed
- Evidence:
  - A single `pd.to_datetime` over mixed formats inferred the format from the first value.
  - ORD-1002 (naive) was loaded with no timestamp. ORD-1003 (`+03:00`) got a timestamp but no reporting date.
  - The reporting date was the UTC date: ORD-1009, at 21:30Z = 00:30 EAT, was dated 10 Mar instead of 11 Mar.
  - The column type dropped time-zone information.
- Impact: This is "Ghana-week GMV does not match": orders fell on the wrong day or on no day.
- Priority: P1
- Proposed solution:
  - Parse values with an offset or `Z` as UTC.
  - Treat naive values as `SOURCE_TZ` (Africa/Nairobi) and convert them to UTC.
  - Set `reporting_date` to the `REPORTING_TZ` date.
  - Change `created_at` to `TIMESTAMPTZ`.
- Verification: The three timestamp tests in `test_transform.py` pass, and so does the exact-GMV test.
- Implementation notes: Naive input zone (`SOURCE_TZ`) and reporting zone (`REPORTING_TZ`) are separate config values: both are Nairobi today, but they mean different things. Nairobi has no DST, but ambiguous or nonexistent local times become NaT and are rejected rather than guessed.

## Finding: FX not applied — USD and GHS summed together

- Location: `transform.apply_fx` (a no-op)
- Status: fixed
- Evidence: `amount_ghs = amount`, and it was never loaded anyway.
- Impact: GMV added USD and GHS at a 1:1 rate. Every USD order was understated by about 15.7×.
- Priority: P1
- Proposed solution:
  - Join on (`reporting_date`, `currency`) to the `→GHS` rate.
  - Store `amount_ghs` (rounded to 2 dp) next to the original `amount`/`currency`.
  - A missing rate leaves the amount NULL and is logged to `rejected_rows` ("no FX rate").
- Verification: `test_usd_amount_is_converted_to_ghs_for_the_reporting_date` passes, and so does the exact-GMV test.
- Implementation notes:
  - I used the rate for the reporting date (the Nairobi date), not the UTC date. Finance should confirm.
  - A missing currency is no longer silently treated as GHS; it becomes an FX reject.

## Finding: `--raw-dir` CLI option crashes

- Location: `run.run_pipeline`
- Status: fixed
- Evidence: `python -m pipeline --raw-dir X` failed with `unsupported operand type(s) for /: 'str' and 'str'`.
- Impact: The job could not be pointed at another drop directory, for example to backfill.
- Priority: P2
- Proposed solution: Wrap the argument in `Path(...)`.
- Verification: The day-1-only reload above ran successfully.
- Implementation notes: `staging_dir` is normalised the same way.

## Finding: Unknown product_id must still load

- Location: `sql/init.sql`
- Status: confirmed (already correct; kept deliberately)
- Evidence: ORD-1002 references P-15, which is not in `dim_products`. The fact row loads.
- Impact: Adding FKs naively, as the old schema comment suggested, would drop or fail these orders.
- Priority: P2
- Proposed solution: No FKs for now. See "No referential integrity to dimensions" below for the "unknown member" approach.
- Verification: `test_unknown_product_is_not_dropped` passes.
- Implementation notes: I rewrote the old `init.sql` header comment ("Finance asked for … FKs") so nobody adds them naively.

---

# Deferred

## Finding: Schema change has no migration for an existing warehouse

- Location: `sql/init.sql`, `docker-compose.yml` (init scripts run only on an empty volume)
- Status: deferred
- Evidence: The new primary key, `TIMESTAMPTZ`, `amount_ghs` and `source_file` only took effect after `make reset` wiped the volume.
- Impact: Deploying the code to a warehouse that already exists fails. Adding the primary key also fails while the existing duplicate facts remain.
- Priority: P0 before production deploy
- Proposed solution: Run a one-off migration in a single transaction:

  - `TRUNCATE fact_orders, daily_gmv, rejected_rows`
  - `ALTER COLUMN created_at TYPE timestamptz USING created_at AT TIME ZONE 'UTC'`
  - add the `amount_ghs` and `source_file` columns
  - `ADD PRIMARY KEY (order_id)`

  Then run a full reload. Adopt a migration tool (Alembic, sqitch or Flyway) for future changes.
- Verification:

  - Restore a copy of the old-schema DB.
  - Run the migration, then the pipeline twice.
  - Compare against the Summary numbers.
- Implementation notes: Truncating is safe because facts are fully rebuilt from `data/raw/`. Confirm that raw history is retained before relying on this.

## Finding: "Later file wins" depends on file names sorting by date

- Location: `transform.dedupe_orders`, `load.load_warehouse` (the `source_file >=` guard)
- Status: suspected
- Evidence: Ordering is the lexical order of `orders_YYYY-MM-DD.csv`. Nothing validates the name pattern.
- Impact: An intraday re-drop (`orders_2026-03-11_v2.csv`) or a vendor naming change could make an older restatement win, silently.
- Priority: P2
- Proposed solution:
  - Validate file names against a pattern and fail on unknown names.
  - Better: order by an export sequence number or arrival time recorded in a load-audit table.
- Verification: A unit test with a `_v2` file and one with a bad name.
- Implementation notes: The current data follows the pattern, so this was not observed.

## Finding: GMV status filter is a deny-list; source deletions are never applied

- Location: `load.refresh_daily_gmv`, `load.upsert_frame`
- Status: suspected
- Evidence:
  - GMV excludes only `refunded`, so any other status (for example `cancelled`) would count.
  - Upserts never remove an order that disappears from later files.
  - The current data has only `paid` and `refunded`.
- Impact: GMV would be overstated if the vendor introduces new statuses or drops orders.
- Priority: P2
- Proposed solution:
  - Confirm the status list with Finance and switch to an allow-list (`status = 'paid'`).
  - Alert on unseen status values.
  - Agree deletion semantics with the vendor.
- Verification: A unit test with an unknown status, and an alert fixture.
- Implementation notes: This is a contract question, not only a code one.

## Finding: No referential integrity to dimensions

- Location: `sql/init.sql`
- Status: deferred
- Evidence: `fact_orders` has no FKs. ORD-1002 references P-15, which is missing from `dim_products`.
- Impact: Joins to the dimensions silently drop orders, and orphan keys go unnoticed.
- Priority: P3
- Proposed solution: Insert placeholder "unknown" rows (late-arriving dimension stubs) for missing keys in the same transaction, then add FKs.
- Verification: `test_unknown_product_is_not_dropped` still passes with FKs enabled. The stub row exists for P-15.
- Implementation notes: Stubs must be upserted before facts in the load order.

## Finding: No data-quality gates, audit columns, or retry

- Location: `pipeline/run.py`, `pipeline/db.py`
- Status: deferred
- Evidence:
  - The job exits 0 whatever the reject count or day-over-day swing.
  - There is no `run_id` / `loaded_at`.
  - `db.connect` makes a single attempt.
- Impact: Bad files load silently. It is hard to trace which run wrote a row. A transient DB blip fails the night.
- Priority: P2
- Proposed solution:
  - Fail or alert above a reject-rate threshold and on large per-file row-count or GMV deltas.
  - Add a `load_runs` audit table and a `run_id` on facts and rejects.
  - Add bounded connection retries with backoff.
- Verification: Unit tests for thresholds; an integration test with Postgres stopped briefly.
- Implementation notes: Rejects are already logged, so the threshold check is cheap to add.

## Finding: Money arithmetic uses float64

- Location: `transform.apply_fx`
- Status: deferred
- Evidence: `amount * rate` is computed in float, then rounded to 2 dp. `2.50 × 15.82` would otherwise be `39.550000000000004`.
- Impact: Possible rounding differences of a pesewa at aggregate level versus Finance's own calculation.
- Priority: P3
- Proposed solution:
  - Parse amounts and rates as `Decimal`, or compute `amount_ghs` in SQL with `NUMERIC`.
  - Agree the rounding rule with Finance (per line vs per day).
- Verification: Reconcile a day's GMV to Finance's figure to the pesewa.
- Implementation notes: No discrepancy was observed on the current data.

## Finding: Integration tests truncate the development warehouse

- Location: `tests/test_warehouse.py` (`clean_warehouse` fixture)
- Status: observed
- Evidence: The fixture runs `TRUNCATE` on all five tables in the same DB that `make pipeline` uses.
- Impact: Running tests wipes local data; pointed at a shared DB, it would wipe everyone's.
- Priority: P3
- Proposed solution: Point tests at a dedicated database or schema (`TEST_DATABASE_URL`), and refuse to run against a non-test DB name.
- Verification: `make test` leaves the dev warehouse's row counts unchanged.
- Implementation notes: None.

## Finding: Default DB credentials hardcoded

- Location: `pipeline/config.py`, `pipeline/db.py`, `Makefile`, `docker-compose.yml`
- Status: observed
- Evidence: `postgresql://dexmart:dexmart@…` is the fallback when `DATABASE_URL` is unset. The IDE secret scanner flagged it.
- Impact: In production, the job could connect with default credentials or to the wrong host without anyone noticing.
- Priority: P3
- Proposed solution: Require `DATABASE_URL` outside local development (fail if unset), and keep defaults only in `.env.example` and compose.
- Verification: The job exits non-zero with a clear message when `DATABASE_URL` is unset.
- Implementation notes: The fictional local-only credentials are acceptable for this repo.
