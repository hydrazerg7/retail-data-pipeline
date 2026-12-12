"""Every figure in the README from "Answers" to "Reconciliation" is rebuilt from a fresh pipeline run
and must appear on the README line that states it, so the docs cannot drift from the code. Change a
rule, rerun, and these tests name each README line to update."""

import csv
import json
import re
import sqlite3
from datetime import date

import analytics
from config import EXTRACT_DATE, RAW_DIR, ROOT

README_LINES = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
MONTHS = "January February March April May June July August September October November December".split()
COUNT_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def money(value: float) -> str:
    return f"{value:,.2f}"


def day(d: date) -> str:
    """Jun 2, the way the README writes a day."""
    return f"{MONTHS[d.month - 1][:3]} {d.day}"


def readme_has(*parts: str) -> bool:
    """True when one README line contains every part."""
    return any(all(part in line for part in parts) for line in README_LINES)


def readme_line(start: str) -> str:
    return next(line for line in README_LINES if line.startswith(start))


def warehouse(real_run) -> sqlite3.Connection:
    return sqlite3.connect(real_run[1] / "warehouse.db")


def test_readme_answers_match_the_run(real_run):
    answers, db = real_run[0]["analytics"], warehouse(real_run)

    q1 = answers["q1_top_5_stores_by_net_revenue_last_30_days"]
    start, end = date.fromisoformat(q1["window"]["start"]), date.fromisoformat(q1["window"]["end"])
    heading = f"**Q1. Top {len(q1['results'])} stores by net revenue, {day(start)} to {day(end)}, {end.year}**"
    assert readme_has(heading, f"(the last {q1['window']['days']} days of data)")
    for r in q1["results"]:
        region = r["region"] if r["region_source"] == "file" else f"{r['region']}, from its state"
        assert readme_has(f"| {r['store_id']} {r['store_name']} | {region} | {money(r['net_revenue'])} |"), r

    q2 = answers["q2_month_over_month_revenue_change_by_category"]
    partial = [MONTHS[int(m["year_month"][5:]) - 1] for m in q2["months"] if m["partial_month"]]
    full = [m["year_month"] for m in q2["months"] if not m["partial_month"]]
    assert len(full) == 2, full
    prior, latest = (MONTHS[int(ym[5:]) - 1] for ym in full)
    assert readme_has(f"{' and '.join(partial)} are partial months, so {latest} vs {prior} is the only full pair")
    for r in q2["results"]:
        if r["year_month"] == full[1]:
            pct, counts = f"| {r['mom_change_pct']:+.1f}% |", f"| {r['prior_transactions']} to {r['transactions']} |"
            assert readme_has(f"| {r['category']} |", pct, counts), r
    # The two products behind most of the Office Supplies drop.
    drop: dict[str, float] = {}
    for product_id, year_month, amount in db.execute(
        """SELECT p.product_id, d.year_month, SUM(f.total_amount) FROM fact_sales f
           JOIN dim_product p USING (product_key) JOIN dim_date d USING (date_key)
           WHERE p.category = 'Office Supplies' AND d.year_month IN (?, ?) GROUP BY 1, 2""",
        full,
    ):
        drop[product_id] = drop.get(product_id, 0.0) + (amount if year_month == full[0] else -amount)
    (first, a), (second, b) = sorted(drop.items(), key=lambda kv: -kv[1])[:2]
    assert readme_has(
        f"{first} and {second} make up {100 * (a + b) / sum(drop.values()):.0f}% of the Office Supplies drop"
    )

    q3 = answers["q3_return_rate_by_store"]
    flagged = [r for r in q3["results"] if r["flagged"]]
    q3_line = readme_line("**Q3.")
    assert f"{COUNT_WORDS[len(flagged)].capitalize()} stores are above {q3['flag_threshold_pct']:g}%" in q3_line
    for r in flagged:
        assert f"{r['store_id']} {r['store_name']} at {r['return_rate_pct']:.1f}%" in q3_line, r

    q4 = answers["q4_avg_transaction_value_by_region"]
    q4_line = readme_line("**Q4.")
    for r in q4["results"]:
        # The region name must sit right next to its own average and count, so swapped figures fail.
        pattern = rf"\b{re.escape(r['region'])}( averages)? {re.escape(money(r['avg_transaction_value']))} over {r['sale_transactions']}\b"
        assert re.search(pattern, q4_line), r
    filled = [s for r in q4["results"] for s in r["region_filled_from_state"]]
    assert readme_has(f"The {COUNT_WORDS[len(filled)]} Oregon stores have no region")
    # FILL_REGION_FROM_STATE = False would leave those stores with no region, so West keeps only the
    # stores whose region came from the file.
    west_avg, west_sales = db.execute(
        """SELECT AVG(f.total_amount), COUNT(*) FROM fact_sales f JOIN dim_store s USING (store_key)
           WHERE s.region = 'West' AND s.region_source = 'file' AND f.is_return = 0"""
    ).fetchone()
    assert readme_has("`FILL_REGION_FROM_STATE = False`", f"puts West at {money(west_avg)} over {west_sales} sales")
    for r in q4["unknown_stores"]:
        assert readme_has("missing from stores.csv average", money(r["avg_transaction_value"])), r

    for r in answers["q5_top_10_customers_by_lifetime_spend"]["results"]:
        row = f"| {r['customer_id']} | {money(r['lifetime_spend'])} | {r['transaction_count']} | {money(r['avg_order_value'])} |"
        assert readme_has(row), r


def test_readme_reference_date_matches_the_run(real_run):
    window, db = real_run[0]["analytics"]["data_window"], warehouse(real_run)
    first, last = date.fromisoformat(window["first_date"]), date.fromisoformat(window["last_date"])
    days_with_sales = db.execute("SELECT COUNT(DISTINCT date_key) FROM fact_sales").fetchone()[0]
    assert days_with_sales == (last - first).days + 1, "the README says sales run every day"

    ids = {r for (r,) in db.execute("SELECT record_id FROM excluded_rows WHERE reason = 'after_extract_date'")}
    with open(RAW_DIR / "transactions.csv", encoding="utf-8", newline="") as f:
        stray = sorted(
            date.fromisoformat(r["transaction_date"]) for r in csv.DictReader(f) if r["transaction_id"] in ids
        )
    assert len({d.month for d in stray}) == 1, stray
    days = [day(stray[0])] + [str(d.day) for d in stray[1:]]
    stray_text = days[0] if len(days) == 1 else f"{', '.join(days[:-1])} and {days[-1]}"

    assert readme_has(f"I count them from the extract date, {day(EXTRACT_DATE)}, {EXTRACT_DATE.year}")
    assert readme_has(f"Sales run every day from {day(first)} to {day(last)}, then stray rows appear on {stray_text}.")
    assert readme_has(f"Q1's window would end {day(stray[-1])}.")
    seed = (ROOT / "scripts" / "seed_data.py").read_text(encoding="utf-8")
    assert f"TODAY = datetime({EXTRACT_DATE.year}, {EXTRACT_DATE.month}, {EXTRACT_DATE.day})" in seed


def test_readme_reconciliation_and_data_quality_table_match_the_run(real_run):
    recon, db = real_run[0]["reconciliation"], warehouse(real_run)

    def ids(sql: str) -> list[str]:
        return [r for (r,) in db.execute(sql)]

    tx, m = recon["rows"]["transactions.csv"], recon["money"]
    assert recon["all_balanced"] and len(recon["rows"]) == 3
    assert readme_has("All three files balance.")
    assert readme_has(f"{tx['raw']} raw rows = {tx['loaded']} loaded + {tx['excluded']} excluded")
    assert readme_has(
        f"{money(m['raw_total'])} raw = {money(m['loaded_total'])} loaded + {money(m['excluded_total'])} excluded"
    )

    def row(label: str, file: str, count: int, amount: str = "", note: str = "") -> None:
        cells = [f"| {label} | {file} | {count} |"] + ([f"| {amount} |"] if amount else []) + ([note] if note else [])
        assert readme_has(*cells), cells

    # Rows the pipeline excluded, with their money.
    labels = {
        "exact_duplicate": "Exact duplicate rows",
        "after_extract_date": "Dated after the extract",
        "zero_quantity": "Zero quantity and amount",
    }
    for reason, count in tx["excluded_by_reason"].items():
        row(labels[reason], "transactions.csv", count, money(m["excluded_by_reason"][reason]))
    (s007,) = ids("SELECT record_id FROM excluded_rows WHERE source_file = 'stores.csv'")
    (p012,) = ids("SELECT record_id FROM excluded_rows WHERE source_file = 'products.csv'")
    row(
        f"{s007} twice, with two names",
        "stores.csv",
        recon["rows"]["stores.csv"]["excluded_by_reason"]["duplicate_store_id"],
    )
    row(f"{p012} twice", "products.csv", recon["rows"]["products.csv"]["excluded_by_reason"]["exact_duplicate"])

    # Values fixed while parsing. A slash date with a day above 12 fits only month first; a dash date
    # with a first number above 12 fits only day first.
    fixed = recon["fixed_while_parsing"]
    us, eu = fixed["dates written MM/DD/YYYY"], fixed["dates written DD-MM-YYYY"]
    with open(RAW_DIR / "transactions.csv", encoding="utf-8", newline="") as f:
        raw_dates = [r["transaction_date"] for r in csv.DictReader(f)]
    month_first = sum(int(d.split("/")[1]) > 12 for d in raw_dates if d.count("/") == 2)
    day_first = sum(int(d.split("-")[0]) > 12 for d in raw_dates if d.count("-") == 2 and len(d.split("-")[0]) == 2)
    row(
        "Dates in MM/DD/YYYY or DD-MM-YYYY",
        "transactions.csv",
        us["rows"] + eu["rows"],
        money(us["total_amount"] + eu["total_amount"]),
        f"{month_first} slash dates fit only month first. {day_first} dash dates fit only day first.",
    )
    dollar = fixed["amounts written with a $ sign"]
    row('Amounts like "$615.85"', "transactions.csv", dollar["rows"], money(dollar["total_amount"]))

    # Rows that loaded with a flag, and the reference rows behind them.
    kept = recon["sales_kept_with_a_flag"]
    ref = recon["reference_rows_with_a_flag"]
    below = kept["sales charged below quantity x unit_price (discount_amount > 0)"]
    low, high = db.execute(
        """SELECT MIN(100.0 * discount_amount / (quantity * unit_price)),
                  MAX(100.0 * discount_amount / (quantity * unit_price)) FROM fact_sales WHERE discount_amount > 0"""
    ).fetchone()
    row(
        "Charged below quantity x unit price",
        "transactions.csv",
        below["rows"],
        f"{money(below['below_list'])} below list",
        f"{low:.1f}% to {high:.1f}% off",
    )
    stores = ids("SELECT store_id FROM dim_store WHERE is_inferred = 1 ORDER BY store_id")
    products = ids("SELECT product_id FROM dim_product WHERE is_inferred = 1 ORDER BY product_id")
    store, product = (
        kept["sales at a store missing from stores.csv"],
        kept["sales of a product missing from products.csv"],
    )
    row(
        f"Unknown IDs {stores[0]} to {stores[-1]}, {', '.join(products)}",
        "transactions.csv",
        store["rows"] + product["rows"],
        money(store["total_amount"] + product["total_amount"]),
    )
    assert len(stores) == int(stores[-1][1:]) - int(stores[0][1:]) + 1, stores  # "S016 to S019" is a full range
    guests, returns = kept["guest sales (customer_id is NULL)"], kept["returns (negative quantity and amount)"]
    row("Guest sales", "transactions.csv", guests["rows"], money(guests["total_amount"]))
    row("Returns", "transactions.csv", returns["rows"], money(returns["total_amount"]))

    filled = ids("SELECT store_id FROM dim_store WHERE region_source = 'filled from state' ORDER BY store_id")
    from_file = len(ids("SELECT store_id FROM dim_store WHERE region_source = 'file'"))
    assert ref["stores whose region in the file is not the Census region of their state"] == 0
    row(
        f"No region for {', '.join(filled)} (Oregon)",
        "stores.csv",
        ref["stores with region filled from their state"],
        money(kept["sales at a store whose region was filled from its state"]["total_amount"]),
        f"All {from_file} other stores match their state's Census region.",
    )
    ((bad_zip_store, bad_zip),) = db.execute(
        "SELECT store_id, zip_code FROM dim_store WHERE zip_is_valid = 0"
    ).fetchall()
    row(f'Zip "{bad_zip}" for {bad_zip_store}', "stores.csv", ref["stores with a zip that is not 5 digits"])

    # A product listed at two prices: both catalog rows are kept, and dim_product keeps the one charged.
    (multi,) = ids("SELECT product_id FROM product_price GROUP BY product_id HAVING COUNT(*) > 1")
    prices = [
        p
        for (p,) in db.execute(
            "SELECT list_price FROM product_price WHERE product_id = ? ORDER BY source_line", (multi,)
        )
    ]
    (kept_price,) = db.execute("SELECT list_price FROM dim_product WHERE product_id = ?", (multi,)).fetchone()
    charged, loaded = db.execute(
        """SELECT SUM(f.unit_price = p.list_price), COUNT(*) FROM fact_sales f
           JOIN dim_product p USING (product_key) WHERE p.product_id = ?""",
        (multi,),
    ).fetchone()
    assert charged == loaded
    row(
        f"{multi} at {' and '.join(money(p) for p in prices)}",
        "products.csv",
        len(prices),
        "n/a",
        f"Kept, list price {money(kept_price)} | All {loaded} {multi} transactions were charged it.",
    )

    # A product whose catalog price is unusable: it loads with no list price.
    no_price = kept["sales of a product with no usable list price"]
    (zero_id,) = ids("SELECT product_id FROM dim_product WHERE list_price IS NULL AND is_inferred = 0")
    with open(RAW_DIR / "products.csv", encoding="utf-8", newline="") as f:
        (catalog_price,) = {float(r["unit_price"]) for r in csv.DictReader(f) if r["product_id"] == zero_id}
    with open(RAW_DIR / "transactions.csv", encoding="utf-8", newline="") as f:
        raw_rows = sum(r["product_id"] == zero_id for r in csv.DictReader(f))
    (sells_at,) = db.execute(
        """SELECT DISTINCT f.unit_price FROM fact_sales f JOIN dim_product p USING (product_key)
           WHERE p.product_id = ?""",
        (zero_id,),
    ).fetchall()
    assert readme_has(
        f"| {zero_id} price {money(catalog_price)} |",
        f"| {money(no_price['total_amount'])} |",
        f"It sells at {money(sells_at[0])}. The file has {raw_rows} rows of it and {no_price['rows']} load.",
    )

    no_category = kept["sales of a product with no category in products.csv"]
    unknown = ids(
        "SELECT product_id FROM dim_product WHERE category = 'Unknown' AND is_inferred = 0 ORDER BY product_id"
    )
    pairs = db.execute(
        "SELECT DISTINCT supplier_id, category FROM dim_product WHERE category != 'Unknown' AND is_inferred = 0"
    ).fetchall()
    one_to_one = len(pairs) == len({s for s, _ in pairs}) == len({c for _, c in pairs})
    row(
        f"No category for {', '.join(unknown)}",
        "products.csv",
        ref["products with no category (category = 'Unknown')"],
        money(no_category["total_amount"]),
        "supplier_id matches category one to one" if one_to_one else "supplier_id DOES NOT match category one to one",
    )


def test_readme_notes_on_the_answers_match_the_run(real_run):
    """The notes beside the answers: Q1's first day, what Q2's Unknown row holds and the two future date counts."""
    db = warehouse(real_run)
    q1 = real_run[0]["analytics"]["q1_top_5_stores_by_net_revenue_last_30_days"]
    start, leader = date.fromisoformat(q1["window"]["start"]), q1["results"][0]["store_id"]
    sales, amount = db.execute(
        "SELECT COUNT(*), SUM(f.total_amount) FROM fact_sales f JOIN dim_date d ON d.date_key = f.date_key "
        "JOIN dim_store s ON s.store_key = f.store_key WHERE d.full_date = ? AND s.store_id = ?",
        (start.isoformat(), leader),
    ).fetchone()
    shorter = analytics.top_stores_by_net_revenue(db, window_days=q1["window"]["days"] - 1)["results"][0]["store_id"]
    assert sales == 1 and shorter != leader, (sales, shorter)
    assert readme_has(
        f"Starting a day later drops one {day(start)} sale of {money(amount)} at {leader} and puts {shorter} first."
    )

    inferred = [
        p for (p,) in db.execute("SELECT product_id FROM dim_product WHERE is_inferred = 1 ORDER BY product_id")
    ]
    assert readme_has(f"Unknown holds the products with no category, plus {' and '.join(inferred)}, which are missing")

    report = json.loads((real_run[1] / "profiling_report.json").read_text(encoding="utf-8"))
    dates = report["source_files"]["transactions.csv"]["columns"]["transaction_date"]["as_dates"]
    today, as_of = dates["future_count_vs_today"], dates["future_count_vs_as_of"]
    assert readme_has(f"{today} future dates against today and {as_of} against the extract date")


def test_readme_schema_lists_every_table_and_column(real_run):
    """Part 3 asks for the schema in the README: one row per table, its columns in table order."""
    db = warehouse(real_run)
    tables = [t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    rows = {}
    for line in README_LINES:
        m = re.match(r"\| `(\w+)` \|.*\| ([\w, ]+) \|$", line)
        if m and m.group(1) in tables:
            rows[m.group(1)] = m.group(2)
    assert sorted(rows) == tables, rows
    for table in tables:
        columns = ", ".join(r[1] for r in db.execute(f"PRAGMA table_info({table})"))
        assert rows[table] == columns, (table, rows[table], columns)


def test_readme_names_the_unknown_products_that_sell_at_catalog_prices(real_run):
    """Both unknown products sell only at prices that belong to catalog products: a sign of keying errors."""
    db = warehouse(real_run)
    borrowers = {}
    for (product,) in db.execute("SELECT product_id FROM dim_product WHERE is_inferred = 1 ORDER BY product_id"):
        owners = db.execute(
            "SELECT DISTINCT pp.product_id FROM product_price pp WHERE pp.list_price IN ("
            " SELECT f.unit_price FROM fact_sales f JOIN dim_product p ON p.product_key = f.product_key"
            " WHERE p.product_id = ?) ORDER BY pp.product_id",
            (product,),
        ).fetchall()
        if owners:
            borrowers[product] = [o for (o,) in owners]
    named = {m for line in README_LINES for m in re.findall(r"(P\d{3}) sells at the prices? of", line)}
    assert named == set(borrowers), (named, borrowers)
    for product, owners in borrowers.items():
        noun = "prices" if len(owners) > 1 else "price"
        assert readme_has(f"{product} sells at the {noun} of {' and '.join(owners)}.")
    assert readme_has("They may be keying errors.")
    assert readme_has(f"and {' and '.join(borrowers)} selling only at prices that belong to other products.")
