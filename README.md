# Retail data pipeline: Mindex data engineer challenge

[![CI](https://github.com/hydrazerg7/retail-data-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/hydrazerg7/retail-data-pipeline/actions/workflows/ci.yml)

Grant Lange. A Python and SQLite pipeline that profiles three retail extracts, cleans them, loads a star schema and answers five questions.

I directed this build and verified the results myself. Claude, an AI coding agent, helped write the code (see [About this build](#about-this-build)). The core is the pipeline, the answers and the data quality findings. The team setup (CI, CONTRIBUTING.md, AGENTS.md and CODEOWNERS) is an extra that shows how I would run this on a team.

## Run it

```bash
pip install -r requirements.txt
python src/pipeline.py          # builds output/. Exit 1: rows or money do not reconcile. Exit 2: an input file broke its contract
pytest tests/                   # golden answers, cleaning rules and every figure from Answers to Reconciliation
python scripts/crosscheck.py    # rechecks every answer in plain pandas
```

Python 3.10 or newer. CI runs these commands on the newest versions `requirements.txt` allows, and the tests on the oldest: Python 3.10 with pandas 2.2.2, numpy 2.0.0 and pytest 8.0.0. The team setup in [CONTRIBUTING.md](CONTRIBUTING.md) adds exact versions, ruff and pre-commit.

## Answers

**Q1. Top 5 stores by net revenue, May 3 to Jun 1, 2026** (the last 30 days of data)

| Store | Region | Net revenue |
|---|---|---|
| S011 Southpark Meadows | South | 7,342.43 |
| S008 Galleria at Crystal Run | Northeast | 6,770.08 |
| S001 Eastview Mall | Northeast | 6,179.91 |
| S014 Lloyd Center | West, from its state | 4,979.12 |
| S012 The Domain | South | 4,938.18 |

The window includes both end days. Starting a day later drops one May 3 sale of 786.95 at S011 and puts S008 first.

**Q2. Month-over-month revenue change by category.** March and June are partial months, so May vs April is the only full pair. `analytics.json` has every pair.

| Category | May vs April | Transactions |
|---|---|---|
| Apparel | +34.3% | 22 to 39 |
| Electronics | +61.0% | 17 to 30 |
| Food & Beverage | +31.0% | 18 to 23 |
| Home & Garden | +64.6% | 20 to 31 |
| Office Supplies | -38.1% | 43 to 34 |
| Unknown | +47.3% | 36 to 40 |
| All categories | +14.7% | 156 to 197 |

Counts this small let a few big sales swing a percentage. P015 and P010 make up 77% of the Office Supplies drop. Unknown holds the products with no category, plus P031 and P032, which are missing from products.csv.

**Q3. Return rate by store.** Three stores are above 10% and flagged: S015 Alderwood Mall at 15.4%, S006 Lakeside Shopping Ctr at 12.1% and S008 Galleria at Crystal Run at 11.4%.

**Q4. Average transaction value by region.** Northeast averages 387.72 over 167 sales, South 382.85 over 84, Midwest 375.82 over 46 and West 364.02 over 150.

The two Oregon stores have no region, so they count as West by their state. Setting `FILL_REGION_FROM_STATE = False` in `src/config.py` turns this off and puts West at 339.75 over 86 sales.

Sales at store IDs missing from stores.csv average 253.14 and stay outside every region.

**Q5. Top 10 customers by lifetime spend** (net of returns, guests left out)

| Customer | Lifetime spend | Transactions | Avg order |
|---|---|---|---|
| CUST0213 | 3,077.96 | 4 | 769.49 |
| CUST0170 | 2,854.52 | 5 | 570.90 |
| CUST0287 | 2,825.70 | 4 | 706.43 |
| CUST0060 | 2,414.60 | 2 | 1,207.30 |
| CUST0142 | 2,284.70 | 3 | 761.57 |
| CUST0255 | 2,181.57 | 5 | 436.31 |
| CUST0186 | 1,906.56 | 4 | 476.64 |
| CUST0085 | 1,846.65 | 4 | 461.66 |
| CUST0084 | 1,831.43 | 4 | 457.86 |
| CUST0118 | 1,655.79 | 2 | 827.90 |

## Reference date

The spec counts future dates from today. The profiling report gives both counts: 0 future dates against today and 3 against the extract date. I count them from the extract date, Jun 2, 2026 (`EXTRACT_DATE` in `src/config.py`). Sales run every day from Mar 5 to Jun 1, then stray rows appear on Jun 10, 18 and 27. The seed script's `TODAY` matches the extract date. Counted from today, the stray rows would load and Q1's window would end Jun 27.

## Data quality findings

Money is the total_amount of the transactions involved.

| Issue | File | Count | Money | Decision | Rationale |
|---|---|---|---|---|---|
| Exact duplicate rows | transactions.csv | 15 | 4,290.46 | Removed, first copy kept | Each sale would count twice. |
| Dated after the extract | transactions.csv | 3 | 713.56 | Removed | See Reference date. |
| Zero quantity and amount | transactions.csv | 5 | 0.00 | Removed | Neither a sale nor a return. |
| S007 twice, with two names | stores.csv | 1 | n/a | Removed, first row kept | Nothing says which name is current. |
| P012 twice | products.csv | 1 | n/a | Removed | An exact copy. |
| Dates in MM/DD/YYYY or DD-MM-YYYY | transactions.csv | 20 | 8,930.98 | Corrected: slash read month first, dash day first | 6 slash dates fit only month first. 7 dash dates fit only day first. |
| Amounts like "$615.85" | transactions.csv | 25 | 11,990.53 | Corrected: $ removed | Otherwise the column reads as text. |
| Charged below quantity x unit price | transactions.csv | 20 | 961.48 below list | Kept as charged, gap stored | 5.1% to 19.3% off, like discounts. |
| Unknown IDs S016 to S019, P031, P032 | transactions.csv | 8 | 2,069.18 | Kept on placeholder rows | The sales are real. P031 sells at the prices of P001 and P012. P032 sells at the price of P006. They may be keying errors. |
| Guest sales | transactions.csv | 40 | 12,164.03 | Kept, customer empty | They count everywhere except Q5. |
| Returns | transactions.csv | 30 | -9,952.03 | Kept as negative rows | No column links them to their sales. |
| No region for S013, S014 (Oregon) | stores.csv | 2 | 25,037.18 | Kept, West from the state | All 13 other stores match their state's Census region. |
| Zip "0938" for S003 | stores.csv | 1 | n/a | Kept as text, flagged | Padding it would invent a place. |
| P005 at 150.11 and 141.61 | products.csv | 2 | n/a | Kept, list price 141.61 | All 19 P005 transactions were charged it. |
| P027 price 0.00 | products.csv | 1 | 10,743.70 | Kept, list price empty | It sells at 195.34. The file has 19 rows of it and 17 load. |
| No category for P003, P009, P016, P023, P029 | products.csv | 5 | 23,236.51 | Kept, category Unknown | supplier_id matches category one to one, but the client must confirm it. |

Each issue type sits in its own block of transaction IDs, which points at one batch or export job.

## Reconciliation

The pipeline reads the loaded rows back from `warehouse.db`. All three files balance. In `transactions.csv`, 505 raw rows = 482 loaded + 23 excluded. Money: 165,117.49 raw = 160,113.47 loaded + 5,004.02 excluded.

## Schema

| Table | One row per | Key | Columns |
|---|---|---|---|
| `fact_sales` | Transaction | transaction_id | transaction_id, date_key, store_key, product_key, customer_id, quantity, unit_price, total_amount, discount_amount, is_return |
| `dim_date` | Day of data | date_key (YYYYMMDD) | date_key, full_date, year, quarter, month, month_name, year_month, days_in_month, day_of_month, day_of_week, day_name, is_weekend |
| `dim_store` | Store | store_key | store_key, store_id, store_name, city, state, zip_code, zip_is_valid, region, region_source, opened_date, is_inferred |
| `dim_product` | Product | product_key | product_key, product_id, product_name, category, supplier_id, list_price, price_note, is_inferred |
| `product_price` | Price line in products.csv | source_line | source_line, product_id, list_price, times_charged |
| `excluded_rows` | Rejected source row, with its reason | source_file, source_line | source_file, source_line, record_id, reason, total_amount, raw_values |

The DDL in `src/loader.py` enforces primary keys, foreign keys and CHECK constraints.

- **More than one price.** The fact keeps the price charged, so revenue never depends on the catalog. `product_price` keeps every catalog price, and `dim_product` keeps one.
- **Returns.** They are negative fact rows with is_return = 1. Sums net them out, Q3 counts them and averages skip them.
- **Unknown IDs.** They get placeholder rows with is_inferred = 1, the usual fix for a late-arriving dimension. The master record later fills the row in place, so no fact moves.
- **Excluded records.** Exact duplicates, rows dated after the extract and zero quantity rows stay out of `fact_sales`, and one repeated row each in stores.csv and products.csv stays out of the dimensions. Each goes to `excluded_rows` with its file, line, reason and raw values, so nothing disappears without a trace.
- **SQL for the analytics.** Each question is a few joins over the star, which tests the model. The SQL moves to Snowflake with small changes.

## Architecture

```
data/raw/*.csv  -> profiler.py   -> profiling_report.json
data/raw/*.csv  -> cleaner.py    -> loader.py -> warehouse.db
warehouse.db    -> pipeline.py   -> reconciliation.json
warehouse.db    -> analytics.py  -> analytics.json
inputs, config  -> pipeline.py   -> run_manifest.json (input hashes, settings, versions)
```

## How I would productionize it

On Matillion and Snowflake:

- **Orchestration.** One job per feed lands, profiles, cleans, loads, reconciles and publishes. A failed reconciliation stops the publish.
- **Incremental loads.** Each extract is a batch. Facts MERGE on transaction_id, so reruns cannot double count. Dimensions need stable surrogate keys from an identity column or key map.
- **Schema drift and quality.** The pipeline already stops when a column changes (exit code 2). On Snowflake, types are checked too, and cleaning checks become alert thresholds.
- **Observability.** Each batch logs its reconciliation to a table and alerts on a mismatch.
- **Parallel run.** Before sign-off, old and new run on the same inputs. Control totals by day, store and category must match. Then a row-level EXCEPT on keys and row hashes finds each difference.
- **AI built jobs.** A job that an AI tool converts or writes goes through the same parallel run as any other change. Nothing ships on the AI's word. A person reviews each difference and signs off.

## Working on it as a team

Set up for four engineers, a lead and an AI agent. [CONTRIBUTING.md](CONTRIBUTING.md) has the steps.

- **Same environment.** `constraints.txt` pins every package and `.python-version` pins Python. `.gitattributes` keeps line endings the same on Windows and Mac.
- **Checks on every pull request.** CI runs ruff and the commands above on the pinned, the newest and the oldest versions. A test checks every figure from Answers to Reconciliation against a fresh run, so the docs cannot drift.
- **People merge.** main takes a pull request only with green checks and a code owner's approval. The lead reviews changes to the rules in `src/config.py` and to the golden answers.
- **Agents propose.** An AI agent works from its own read only account and opens pull requests. GitHub will not count its approval or let it merge, so a person decides. [AGENTS.md](AGENTS.md) has its rules.
- **Inputs have a contract.** A missing, unreadable or empty file, or a missing, renamed or extra column, stops the run with exit code 2 before anything is written.
- **Each run leaves a receipt.** `output/run_manifest.json` records the input file hashes, the settings, a hash of `src/config.py` and the library versions, so two engineers with different numbers can see why.

## With more time

- Take the open questions to the client.
- Link each return to its sale.
- Add a customer dimension.
- Move each state's Census region from `src/config.py` into a reference table the load reads.

## Assumptions and open questions

- Where will future feeds carry the extract date?
- Which system writes each date layout?
- Which system or batch wrote these ID ranges?
- Are below-list charges discounts or errors?
- Is West right for the Oregon stores?
- Does supplier_id decide category?
- Are the unknown IDs new, or keying errors?
- Which of S007's names is current?
- Which P005 price is current?

## About this build

I built this with Claude, an AI coding agent. I directed the work, reviewed the code and every call on the messy data, and verified the results myself. I ran the pipeline and the tests, and I checked the warehouse tables and the answers in DBeaver. I read every file in the challenge, including `scripts/seed_data.py`, which describes the issues it plants. Every count here comes from the profiler and the pipeline, not from the script. The script also cannot show some things that only appear in the data: pandas misreading three of the day first dates, and P031 and P032 selling only at prices that belong to other products.
