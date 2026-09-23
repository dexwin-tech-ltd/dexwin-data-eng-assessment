# FINDINGS explained — plain-language guide to the DexMart fixes

A plain-language companion to [FINDINGS.md](FINDINGS.md), which has the technical detail. Same findings, statuses and priorities, with worked examples from the actual order files.

## Summary in plain terms

Every night this job reads order files and fills in the tables Finance reports from. The old job **said it succeeded but gave wrong numbers**, and **running it a second time made things worse**.

Four problems explain Finance's ticket:

| Finance's complaint | What was actually going on | Example |
|---|---|---|
| "Re-running the job changes the numbers" | Each run added another copy of every order | After two runs there were 28 order rows for 12 real orders |
| "Monday's export mostly loaded" | Monday's file renamed the time column, so the job lost the time | ORD-1010, 1011 and 1012 loaded with no date, so they were missing from GMV |
| "Paid orders appear as 0.00" | Blank or `N/A` amounts were replaced with 0 | ORD-1007 (`N/A`) showed as 0.00 revenue |
| "Ghana-week GMV doesn't match" | Wrong day, no currency conversion, refunds and duplicates counted | 80 USD was counted as 80 GHS instead of 1,256 GHS |

**All of these are fixed.** The job now gives the same answer no matter how many times it runs.

**Before (old job, empty database):**

| | Run 1 | Run 2 |
|---|---|---|
| Result | "success" | crashed (`duplicate key … dim_customers_pkey`) |
| Order rows | 14 (should be 12) | 28, because the crash happened *after* the orders were saved again |
| Daily GMV table | empty | 1 day, 272.5, with USD and GHS added together |

**After (run 1 and run 2 give exactly the same result):**

| Reporting date (Nairobi) | Orders counted | GMV (GHS) |
|---|---|---|
| 2026-03-10 | 4 | 2,894.55 |
| 2026-03-11 | 5 | 1,523.35 |

Plus 12 order rows (one per order) and 2 rows set aside as bad data (ORD-1006, ORD-1007).

**Tests:** 7 of 19 passed before; now 24 of 24 pass (19 original plus 5 new). I didn't loosen any existing test to make it pass.

**Deploying:** The table definitions changed, and `sql/init.sql` only runs on a brand-new database. Locally, run `make reset && docker compose up -d`. For a real warehouse, see "Schema change has no migration for an existing warehouse" below.

### How the 10 March GMV is built, as a worked example

| Order | File says | Counted? | GHS |
|---|---|---|---|
| ORD-1001 | 45.00 GHS, 20:15 UTC (23:15 Nairobi) | yes | 45.00 |
| ORD-1002 | 2.50 USD, 23:30 Nairobi (no zone given) | yes | 2.50 × 15.70 = 39.25 |
| ORD-1003 | 80.00 USD, 21:45 at +03:00 | yes | 80 × 15.70 = 1,256.00 |
| ORD-1005 | 99.00 USD (appears twice in file) | once | 99 × 15.70 = 1,554.30 |
| ORD-1007 | amount `N/A` | no, set aside as bad data | — |
| ORD-1008 | 2.50 USD, **refunded** | no | — |
| ORD-1009 | 21:30 UTC = **00:30 on 11 Mar** in Nairobi | moves to 11 Mar | — |
| **Total** | | **4 orders** | **2,894.55** |

### Words used below

- **Grain:** what one row in a table stands for. Here, one row per order.
- **Idempotent / reload-safe:** running the job twice leaves the same result as running it once.
- **Transaction:** a group of database changes that all succeed together or are all undone together.
- **Upsert:** "insert this row, or update it if it's already there". Re-sending the same order updates it instead of copying it.
- **Restatement:** a later file correcting an order sent earlier.
- **Mart (`daily_gmv`):** the summary table Finance reads.

---

# Fixed

## Finding: The test setup crashed before most tests could run

- Location: `requirements.txt`, `.venv` (Python 3.14.2)
- Status: fixed
- Evidence:
  - `make test` stopped with `Fatal Python error: Segmentation fault`, a hard crash rather than a normal test failure.
  - It happened on one line, `df["created_at"] = pd.NaT` (`transform.py:52`).
  - Cause: the pinned data library (pandas 2.2.3) was built before Python 3.14 existed.
- Impact:
  - Nobody could see which tests passed or failed.
  - The real job would crash the same way on any file without a `created_at` column, which is exactly Monday's file.
- Priority: P0 (blocks everything else)
- Proposed solution: Upgrade to `pandas==2.3.3`, which supports Python 3.14.
- Verification: The full test suite now runs to the end.
- Implementation notes: Longer term, pin the Python version too (a `.python-version` file or a container), so a machine upgrade can't break the job.

## Finding: The same order was stored more than once, and corrections were ignored

- Location: `transform.dedupe_orders`, which did nothing; `sql/init.sql`, where nothing stopped duplicate order IDs
- Status: fixed
- Evidence:
  - **Exact duplicate:** ORD-1005 (99.00 USD) appears twice in the 10 Mar file. Both copies were saved, so it was counted as 198 USD.
  - **Correction:** ORD-1004 was 12.00 USD on 10 Mar, then corrected to 10.00 USD in the 11 Mar file. Both versions were saved, so it was counted as 22 USD instead of 10.
  - The old code comment said: *"keep both so we do not lose money"*.
- Impact: Revenue was overstated, and Finance's corrections never took effect.
- Priority: P0
- Proposed solution:
  - Keep exactly one row per order. If an order appears more than once, keep the version from the latest file (and within a file, the last line).
  - Make `order_id` the table's primary key, so the database itself refuses a second copy.
- Verification:
  - `make status` shows no order ID more than once.
  - ORD-1004 = 10.00 USD, dated 11 Mar.
  - Both related tests pass.
- Implementation notes:
  - "Latest file" works because file names contain the date (`orders_2026-03-10.csv` sorts before `orders_2026-03-11.csv`).
  - Duplicates are removed *before* currency conversion, so the kept version's own date picks the exchange rate.

## Finding: Running the job twice doubled the data, then crashed halfway

- Location: `load.insert_frame`, `load.load_warehouse`
- Status: fixed
- Evidence:
  - The old job always added new rows and never checked what was already there.
  - Each table was saved on its own, not as one unit.
  - Second run:
    1. The 14 order rows were saved *again*, making 28.
    2. Customers were saved next, but they already existed and must be unique, so the job crashed.
    3. The duplicated orders stayed behind.
- Impact:
  - This is exactly "re-running the job changes the numbers".
  - A crash at any point left the warehouse half-updated.
- Priority: P0
- Proposed solution:
  - Save everything in **one transaction**: if anything fails, nothing is changed.
  - Use **upserts**: an order already in the table is updated, not copied.
  - Add a safety rule: an order is only overwritten by a file that is the same or newer. Re-loading an old file can't undo a correction.
- Verification:
  - Two runs in a row give identical tables.
  - Manual test:
    1. Load everything.
    2. Re-load *only* the 10 Mar file (`--raw-dir` pointing at a folder containing just that file).
    3. ORD-1004 stayed at the corrected 10.00 from the 11 Mar file, and GMV didn't change.
- Implementation notes:
  - If one batch contains the same key twice, the job keeps the last one before sending. The database rejects a single command that changes the same row twice.
  - The "Loaded …" counts printed by the job are rows *sent*, not rows *changed*.

## Finding: The GMV summary was built at the wrong time and added up the wrong numbers

- Location: `load.refresh_daily_gmv`, `load.load_warehouse`
- Status: fixed
- Evidence:
  - **Wrong time:** the summary was built *before* the orders were saved. On a fresh database it was empty after run 1. On later runs it showed the *previous* night's numbers.
  - **Never cleared:** it only ever added rows. A third run would have crashed trying to add a date that already existed.
  - **Wrong maths:**
    - It added raw amounts across currencies, so 80 USD counted as 80.
    - It included refunds: ORD-1008 (refunded) counted as revenue.
- Impact: The table Finance reads was empty, a day late, or wrong.
- Priority: P0
- Proposed solution:
  - Rebuild the summary **last**, after the orders are saved, inside the same transaction.
  - Clear it and recompute it each run.
  - Add up the **GHS** amount, and leave out refunded orders and orders with an unknown amount.
  - "Order count" means orders that actually contribute to GMV.
- Verification: A new test checks the exact figures above (10 Mar: 4 orders, 2,894.55; 11 Mar: 5 orders, 1,523.35), which I worked out by hand first.
- Implementation notes: Rebuilding the whole summary is instant at this size. At large volume, rebuild only the dates that changed.

## Finding: Monday's file loaded without order times

- Location: `transform.transform_orders`, `extract.extract_orders`
- Status: fixed
- Evidence:
  - The 10 Mar file calls the time column `created_at`; Monday's 11 Mar file calls it `order_ts` and adds a `channel` column.
  - The job only looked for `created_at`, so every Monday order got a blank time:

    | Order | File says (`order_ts`) | Old job stored |
    |---|---|---|
    | ORD-1010 | 2026-03-11T07:15:00+03:00 | *(blank)* |
    | ORD-1011 | 2026-03-11 22:40:00 | *(blank)* |
    | ORD-1012 | 2026-03-11T20:05:00Z | *(blank)* |

  - No time means no reporting date, so these orders never appeared in GMV.
- Impact: This is "Monday's export mostly loaded". The rows were there, but invisible to reports.
- Priority: P0
- Proposed solution:
  - Accept either name for the time column.
  - If a future file uses a name the job doesn't recognise, or is missing a required column, **stop with a clear error** instead of loading blanks.
- Verification: The Monday-file tests pass. A new test confirms a file with an unknown time column name (for example `placed_on`) stops the job.
- Implementation notes:
  - The list of accepted names is `EVENT_TS_ALIASES` in `transform.py`, so a new vendor name is a one-line change.
  - The new `channel` column is ignored for now; Finance's reports don't use it.

## Finding: Missing or invalid amounts were turned into 0 revenue

- Location: `transform.clean_amount`, `extract._read_csv`
- Status: fixed
- Evidence:
  - ORD-1006 has an empty amount (and no time); ORD-1007 has `N/A`. Both were saved as **0.00**.
  - The old code comment said: *"Empty cells and junk strings become 0 so SUM() keeps working."*
  - Also, the file reader quietly treated the text `N/A` as blank, so the original value was lost.
- Impact:
  - This is "paid orders appear as 0.00".
  - A 0 looks like a real, free order, so nobody could tell the data was bad.
  - The rule is that invalid amounts must never become 0.
- Priority: P1
- Proposed solution:
  - Store an unknown amount as **empty (NULL)**, not 0. It is then left out of GMV rather than counted as zero.
  - Still keep the order row, because the order did happen.
  - Also write it to the `rejected_rows` table with the reason and the original line, so someone can follow up. For example:

    | order_id | reason | original line (shortened) |
    |---|---|---|
    | ORD-1006 | amount missing or not numeric; event timestamp missing or unparseable | `{"order_id":"ORD-1006", … "status":"paid"}` |
    | ORD-1007 | amount missing or not numeric | `{"order_id":"ORD-1007", … "amount":"N/A", …}` |

  - Read files so that only truly empty cells count as blank, which keeps `N/A` visible in the record above.
  - Re-running doesn't list the same bad row twice.
- Verification: Existing tests for "not zero" pass. A new test confirms the two bad rows appear exactly once after two runs.
- Implementation notes: One behind-the-scenes fix is needed here. Without it, an empty number could reach the database as the special value `NaN` ("not a number") instead of empty. `_records` now converts correctly.

## Finding: Order times were read in the wrong time zone, so orders fell on the wrong day

- Location: `transform.parse_event_ts`, `transform.reporting_date_from_ts`, `fact_orders.created_at`
- Status: fixed
- Evidence:
  - The rules: report by **Nairobi** date (UTC+3); a time with `Z` or `+03:00` means what it says; a time with no zone is Nairobi local time.
  - The old job ignored all of this and used the UTC date. It also mis-read mixed formats in the same file:

    | Order | File says | Correct Nairobi date | Old job |
    |---|---|---|---|
    | ORD-1009 | 2026-03-10T21:30:00Z | **11 Mar** (00:30 Nairobi) | 10 Mar (wrong day) |
    | ORD-1002 | 2026-03-10 23:30:00 (no zone) | 10 Mar | blank time, no date |
    | ORD-1003 | 2026-03-10T21:45:00+03:00 | 10 Mar | time saved, but no date |
    | ORD-1011 | 2026-03-11 22:40:00 (no zone) | 11 Mar | blank (Monday file) |

  - Why the "no zone = Nairobi" rule matters: if ORD-1011 were wrongly read as UTC, 22:40 UTC would be 01:40 on **12 Mar** in Nairobi, the next day.
  - The database column also threw away the time-zone part of the time.
- Impact: This is "Ghana-week GMV doesn't match". Orders near midnight shifted to the wrong day, and some had no day at all.
- Priority: P1
- Proposed solution:
  - Times with `Z` or an offset: use them as given.
  - Times with no zone: treat them as Nairobi time.
  - Store every time in UTC, and work out the reporting date by converting to Nairobi.
  - Change the column type to one that keeps the time zone (`TIMESTAMPTZ`).
- Verification: All three time-zone tests pass, and so does the exact-GMV test (which depends on ORD-1009 landing on 11 Mar).
- Implementation notes:
  - "Zone of times with no offset" (`SOURCE_TZ`) and "zone for reporting" (`REPORTING_TZ`) are separate settings. Both are Nairobi today, but they could differ.
  - A time that doesn't exist or is ambiguous locally is set aside, not guessed. Nairobi has no daylight saving, so this can't happen today.

## Finding: US dollars were added to Ghana cedis without conversion

- Location: `transform.apply_fx`, which did nothing
- Status: fixed
- Evidence:
  - The exchange-rate file was read and then ignored. The old comment said: *"Amounts are already fine."*
  - So 80.00 USD (ORD-1003) was counted as 80.00 in a GHS report. At that day's rate of 15.70 it should be **1,256.00 GHS**.
- Impact: Every USD order was undercounted by about 15.7 times. GMV was far too low.
- Priority: P1
- Proposed solution:
  - For each order, look up the USD→GHS rate for the order's Nairobi date and store the converted amount in a new `amount_ghs` column.
  - Keep the original amount and currency as sent.
  - Examples:
    - ORD-1003: 80 USD × 15.70 = 1,256.00 GHS (10 Mar)
    - ORD-1010: 80 USD × 15.82 = 1,265.60 GHS (11 Mar)
  - If there is no rate for that currency and date, leave the GHS amount empty and log it in `rejected_rows`, rather than guess.
- Verification: The currency test passes (2.50 USD → 39.25 GHS), and so does the exact-GMV test.
- Implementation notes:
  - I chose the rate for the order's **Nairobi** date. Finance should confirm that's their rule.
  - The old job quietly treated a missing currency as GHS. Now it's flagged instead.
  - Amounts are rounded to 2 decimal places.

## Finding: The `--raw-dir` option always crashed

- Location: `run.run_pipeline`
- Status: fixed
- Evidence: `python -m pipeline --raw-dir some/folder` failed immediately with `unsupported operand type(s) for /: 'str' and 'str'`. The folder name was never turned into a proper path.
- Impact: The job couldn't be pointed at another folder, for example to reload one day's files.
- Priority: P2
- Proposed solution: Convert the folder name to a path before using it.
- Verification: The "reload only the 10 Mar file" check above uses this option and works.
- Implementation notes: The staging-folder setting got the same fix.

## Finding: Orders for unknown products must still load (already correct)

- Location: `sql/init.sql`
- Status: confirmed (working; kept on purpose)
- Evidence: ORD-1002 is for product **P-15**, which isn't in the product list. The order still loads, as the rules require.
- Impact: The old schema comment suggested adding strict links (foreign keys) from orders to products. Doing that naively would reject ORD-1002 and lose its revenue.
- Priority: P2
- Proposed solution: No strict links for now. See "No links to the customer and product tables" below for the safe way to add them.
- Verification: `test_unknown_product_is_not_dropped` passes.
- Implementation notes: I rewrote the misleading schema comment so nobody adds the links without the safeguard.

---

# Deferred / suspected (not fixed yet)

## Finding: Schema change has no migration for an existing warehouse

- Location: `sql/init.sql`, `docker-compose.yml`
- Status: deferred
- Evidence: The new table layout only applied after I wiped the local database with `make reset`. `init.sql` only runs on an empty database. The new layout includes one row per order, time-zone-aware times, and the `amount_ghs` and `source_file` columns.
- Impact:
  - Deploying this code to a warehouse that already has data would fail: the new columns wouldn't exist.
  - Adding the "one row per order" rule would also fail while the old duplicate rows are still there.
- Priority: P0 before deploying to production
- Proposed solution: A one-off upgrade script, run as a single transaction:
  1. Empty the order, summary and rejected-rows tables. They are fully rebuilt from the raw files anyway.
  2. Convert `created_at` to a time-zone-aware type.
  3. Add the `amount_ghs` and `source_file` columns.
  4. Add the one-row-per-order rule.
  5. Re-run the job.

  Afterwards, use a proper migration tool (Alembic, sqitch or Flyway) for schema changes.
- Verification: Take a copy of the old database, run the upgrade script, run the job twice, and check the numbers match the Summary.
- Implementation notes: Emptying the tables is only safe if every past raw file is still kept. Confirm that first.

## Finding: "Latest file wins" relies on file names sorting by date

- Location: `transform.dedupe_orders`, `load.load_warehouse`
- Status: suspected (not seen in the current data)
- Evidence: The job decides which file is newer by comparing names alphabetically. That works for `orders_2026-03-10.csv` vs `orders_2026-03-11.csv`. Nothing checks that names follow this pattern.
- Impact: Some names would make an older correction win, silently. For example:
  - a same-day re-send named `orders_2026-03-11_v2.csv`
  - a vendor switching to `orders_11-03-2026.csv`
- Priority: P2
- Proposed solution:
  - Reject files whose names don't match the expected pattern.
  - Better: record when each file arrived (or a sequence number from the vendor) and use that to decide "latest".
- Verification: Tests with a `_v2` file and with a badly named file.
- Implementation notes: None.

## Finding: GMV only excludes "refunded" status; deleted orders are never removed

- Location: `load.refresh_daily_gmv`, `load.upsert_frame`
- Status: suspected (not seen in the current data)
- Evidence:
  - GMV leaves out `refunded` and counts **every other** status. The current files only contain `paid` and `refunded`.
  - If an order disappears from a later file, it stays in the warehouse.
- Impact: GMV would be too high in some cases. For example:
  - The vendor starts sending `cancelled` or `pending`: those orders would count as revenue.
  - A vendor removes a fraudulent order from the file: it would still be counted.
- Priority: P2
- Proposed solution:
  - Ask Finance for the full list of statuses and count **only** the ones they approve, for example `status = 'paid'`.
  - Alert when a new status value appears.
  - Agree with the vendor how deletions are sent.
- Verification: A test with an unknown status like `cancelled` shows it excluded (or alerted).
- Implementation notes: This is a business-rule question as much as a code change.

## Finding: No links to the customer and product tables

- Location: `sql/init.sql`
- Status: deferred
- Evidence: Nothing ties an order's `product_id` to the product table. ORD-1002 refers to P-15, which doesn't exist there.
- Impact: A report that joins orders to products would silently drop ORD-1002, and nobody would notice the missing product.
- Priority: P3
- Proposed solution:
  - When an order mentions an unknown product or customer, first add a placeholder row (for example P-15 "unknown product").
  - Then add the strict links. Orders still load, and missing products become visible.
- Verification: With strict links on, ORD-1002 still loads and a placeholder P-15 row exists.
- Implementation notes: The placeholders must be written before the orders, in the same transaction.

## Finding: No data-quality alarms, run tracking, or retry

- Location: `pipeline/run.py`, `pipeline/db.py`
- Status: deferred
- Evidence:
  - The job reports success even if half the rows are rejected or GMV drops 90% overnight.
  - No record shows which run wrote which row.
  - The database connection is tried once only.
- Impact: For example:
  - A corrupted file loads "successfully".
  - A two-second database restart at 2 a.m. fails the whole night.
- Priority: P2
- Proposed solution:
  - Fail or alert when rejects pass a threshold (for example over 5% of rows) or when a day's order count or GMV changes sharply.
  - Record each run (start time, files, row counts) and tag rows with the run that wrote them.
  - Retry the connection a few times with a short wait.
- Verification: Tests for the thresholds, and a test that stops the database briefly during a run.
- Implementation notes: Bad rows are already logged, so the threshold check is a small addition.

## Finding: Currency maths uses approximate numbers

- Location: `transform.apply_fx`
- Status: deferred
- Evidence: Conversions use ordinary floating-point numbers, then round to 2 decimals. Without rounding, 2.50 × 15.82 comes out as `39.550000000000004`.
- Impact: Totals could occasionally differ from Finance's own calculation by a pesewa (0.01 GHS).
- Priority: P3
- Proposed solution:
  - Use exact decimal maths (Python `Decimal`, or do the conversion in the database).
  - Agree with Finance whether rounding happens per order or per day.
- Verification: Reconcile one day's GMV with Finance's figure to the pesewa.
- Implementation notes: No difference was seen on the current data.

## Finding: Running the tests wipes the local warehouse

- Location: `tests/test_warehouse.py` (the `clean_warehouse` fixture)
- Status: observed
- Evidence: Before each database test, the tests empty all five tables in the same database the job uses.
- Impact:
  - Running `make test` deletes whatever you had loaded locally.
  - If the tests were ever pointed at a shared database, they would wipe it for everyone.
- Priority: P3
- Proposed solution:
  - Use a separate test database (`TEST_DATABASE_URL`).
  - Make the tests refuse to run if the database name doesn't look like a test database.
- Verification: Row counts in the normal database are unchanged after `make test`.
- Implementation notes: None.

## Finding: A default database password is written into the code

- Location: `pipeline/config.py`, `pipeline/db.py`, `Makefile`, `docker-compose.yml`
- Status: observed
- Evidence: If `DATABASE_URL` isn't set, the job falls back to `postgresql://dexmart:dexmart@localhost…`. The editor's security scanner flagged this.
- Impact: In production, a missing setting wouldn't cause an error. The job would try default credentials and might connect somewhere unintended.
- Priority: P3
- Proposed solution: Outside local development, require `DATABASE_URL` and stop with a clear message if it's missing. Keep the defaults only in `.env.example` and the local Docker setup.
- Verification: With `DATABASE_URL` unset in production mode, the job exits with an error explaining what's missing.
- Implementation notes: These are made-up, local-only credentials, so this is fine for the assessment repo.
