"""Run the whole pipeline: profile, clean, load, reconcile, answer the questions.

Usage, from the repo root:
    python src/pipeline.py

Writes to output/: profiling_report.json, warehouse.db, reconciliation.json, analytics.json and
run_manifest.json. Exit codes: 0 when everything balances, 1 when rows or money do not reconcile,
2 when an input file is missing, unreadable or empty, or its columns differ from the contract in
config.py (nothing is written).
"""

from __future__ import annotations

import hashlib
import json
import platform
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import analytics
import cleaner
import loader
from config import (
    DATE_LAYOUTS,
    EXTRACT_DATE,
    FILL_REGION_FROM_STATE,
    OUTPUT_DIR,
    Q1_WINDOW_DAYS,
    RAW_DIR,
    RETURN_RATE_FLAG,
    STATE_REGION,
)
from profiler import profile

SOURCES = ["transactions", "stores", "products"]
LOADED_INTO = {"transactions.csv": "fact_sales", "stores.csv": "dim_store", "products.csv": "product_price"}


def run(raw_dir: Path = RAW_DIR, out_dir: Path = OUTPUT_DIR, as_of: date = EXTRACT_DATE) -> dict:
    raw = {name: cleaner.read_raw(raw_dir / f"{name}.csv") for name in SOURCES}  # stops on a broken input
    out_dir.mkdir(parents=True, exist_ok=True)

    # Part 1: profile the files as delivered. The layouts let the profiler read this extract's dates.
    report = {
        "source_files": {f"{name}.csv": profile(df, f"{name}.csv", as_of, DATE_LAYOUTS) for name, df in raw.items()}
    }

    # Part 2: clean. Products come after transactions because the price check uses sales.
    sales, excluded_sales = cleaner.clean_transactions(raw["transactions"], as_of)
    stores, excluded_stores = cleaner.clean_stores(raw["stores"])
    products, prices, excluded_products = cleaner.clean_products(raw["products"], sales)

    # The same profiler on the clean frames shows what cleaning changed.
    report["after_cleaning"] = {
        "transactions": profile(sales, "transactions (clean)", as_of),
        "stores": profile(stores, "stores (clean)", as_of),
        "products": profile(products, "products (clean)", as_of),
    }
    _write_json(out_dir / "profiling_report.json", report)

    # Part 3: model and load.
    tables = loader.build_star(stores, products, sales)
    tables["product_price"] = prices
    tables["excluded_rows"] = pd.concat([excluded_sales, excluded_stores, excluded_products], ignore_index=True)
    db_path = out_dir / "warehouse.db"
    loader.write_warehouse(tables, db_path)

    # Check what actually landed in the database against the raw files.
    recon = reconcile(raw, db_path)
    _write_json(out_dir / "reconciliation.json", recon)

    # Part 4: analytics.
    answers = analytics.run_all(db_path)
    _write_json(out_dir / "analytics.json", answers)

    # A receipt for the run: which inputs, settings and versions made these numbers.
    _write_json(out_dir / "run_manifest.json", run_manifest(raw_dir, raw, as_of, recon["all_balanced"]))
    return {"reconciliation": recon, "analytics": answers, "out_dir": out_dir}


def run_manifest(raw_dir: Path, raw: dict[str, pd.DataFrame], as_of: date, balanced: bool) -> dict:
    """Input hashes, settings, a fingerprint of config.py and library versions. When two engineers get different numbers,
    comparing their manifests shows whether the input, a setting or a version differs."""
    inputs = {}
    for name, df in raw.items():
        data = (raw_dir / f"{name}.csv").read_bytes()
        inputs[f"{name}.csv"] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "rows": len(df)}
    return {
        "run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of_date": as_of.isoformat(),
        # Any change to any rule in config.py changes this hash, including the ones not listed below.
        "config_py_sha256": hashlib.sha256((Path(__file__).parent / "config.py").read_bytes()).hexdigest(),
        "inputs": inputs,
        "settings": {
            "DATE_LAYOUTS": DATE_LAYOUTS,
            "FILL_REGION_FROM_STATE": FILL_REGION_FROM_STATE,
            "Q1_WINDOW_DAYS": Q1_WINDOW_DAYS,
            "RETURN_RATE_FLAG": RETURN_RATE_FLAG,
        },
        "versions": {
            "python": platform.python_version(),
            "pandas": pd.__version__,
            "numpy": np.__version__,
            "sqlite": sqlite3.sqlite_version,
        },
        "all_balanced": balanced,
    }


def reconcile(raw: dict[str, pd.DataFrame], db_path: Path) -> dict:
    """Rows: raw = loaded + excluded, per file. Money: raw total = loaded + excluded. Read back from the db.

    Also counts the rows that loaded with a flag, with the money on them.
    """
    with closing(sqlite3.connect(db_path)) as conn:

        def one(sql: str):
            return conn.execute(sql).fetchone()[0]

        loaded = {
            "transactions.csv": one("SELECT COUNT(*) FROM fact_sales"),
            "stores.csv": one("SELECT COUNT(*) FROM dim_store WHERE is_inferred = 0"),
            "products.csv": one("SELECT COUNT(*) FROM product_price"),
        }
        excluded = conn.execute("""
            SELECT source_file, reason, COUNT(*), ROUND(COALESCE(SUM(total_amount), 0), 2)
            FROM excluded_rows GROUP BY source_file, reason ORDER BY source_file, reason""").fetchall()
        loaded_money = one("SELECT ROUND(SUM(total_amount), 2) FROM fact_sales")
        fact = pd.read_sql_query(
            """
            SELECT f.total_amount, f.discount_amount, f.customer_id, f.is_return,
                   s.is_inferred AS store_inferred, s.region_source,
                   p.is_inferred AS product_inferred, p.category, p.list_price
            FROM fact_sales f
            JOIN dim_store   s ON s.store_key   = f.store_key
            JOIN dim_product p ON p.product_key = f.product_key""",
            conn,
        )
        reference_flags = {
            "stores with region filled from their state": one(
                "SELECT COUNT(*) FROM dim_store WHERE region_source = 'filled from state'"
            ),
            "stores with no region (region = 'Unknown')": one(
                "SELECT COUNT(*) FROM dim_store WHERE region_source = 'none' AND is_inferred = 0"
            ),
            "stores whose region in the file is not the Census region of their state": sum(
                STATE_REGION.get(state) != region
                for state, region in conn.execute("SELECT state, region FROM dim_store WHERE region_source = 'file'")
            ),
            "stores with a zip that is not 5 digits": one("SELECT COUNT(*) FROM dim_store WHERE zip_is_valid = 0"),
            "products with no category (category = 'Unknown')": one(
                "SELECT COUNT(*) FROM dim_product WHERE category = 'Unknown' AND is_inferred = 0"
            ),
            "products with a price note": one("SELECT COUNT(*) FROM dim_product WHERE price_note IS NOT NULL"),
            "products listed at more than one price (all rows in product_price)": one(
                "SELECT COUNT(*) FROM (SELECT product_id FROM product_price GROUP BY product_id HAVING COUNT(*) > 1)"
            ),
        }

    known_product = fact["product_inferred"] == 0
    discounted = fact["discount_amount"] > 0
    sales_flags = {
        "sales charged below quantity x unit_price (discount_amount > 0)": discounted,
        "guest sales (customer_id is NULL)": fact["customer_id"].isna(),
        "returns (negative quantity and amount)": fact["is_return"] == 1,
        "sales at a store missing from stores.csv": fact["store_inferred"] == 1,
        "sales of a product missing from products.csv": ~known_product,
        "sales at a store whose region was filled from its state": fact["region_source"] == "filled from state",
        "sales of a product with no category in products.csv": known_product & (fact["category"] == "Unknown"),
        "sales of a product with no usable list price": known_product & fact["list_price"].isna(),
    }
    kept_with_flag = {
        name: {"rows": int(mask.sum()), "total_amount": round(float(fact.loc[mask, "total_amount"].sum()), 2)}
        for name, mask in sales_flags.items()
    }
    kept_with_flag["sales charged below quantity x unit_price (discount_amount > 0)"]["below_list"] = round(
        float(fact.loc[discounted, "discount_amount"].sum()), 2
    )

    tx = raw["transactions"]
    amounts = cleaner.parse_amounts(tx["total_amount"])
    shapes = tx["transaction_date"].astype(str).str.replace(r"\d", "9", regex=True)
    parse_fixes = {
        "dates written MM/DD/YYYY": shapes == "99/99/9999",
        "dates written DD-MM-YYYY": shapes == "99-99-9999",
        "amounts written with a $ sign": tx["total_amount"].astype(str).str.contains("$", regex=False),
    }
    fixed_in_parsing = {
        name: {"rows": int(mask.sum()), "total_amount": round(float(amounts[mask].sum()), 2)}
        for name, mask in parse_fixes.items()
    }

    rows = {}
    for name, df in raw.items():
        file = f"{name}.csv"
        by_reason = {reason: n for f, reason, n, _ in excluded if f == file}
        rows[file] = {
            "raw": len(df),
            "loaded": loaded[file],
            "loaded_into": LOADED_INTO[file],
            "excluded": sum(by_reason.values()),
            "excluded_by_reason": by_reason,
            "balanced": len(df) == loaded[file] + sum(by_reason.values()),
        }

    raw_money = round(float(amounts.sum()), 2)
    excluded_money = {reason: amount for f, reason, _, amount in excluded if f == "transactions.csv"}
    money = {
        "raw_total": raw_money,
        "loaded_total": loaded_money,
        "excluded_total": round(sum(excluded_money.values()), 2),
        "excluded_by_reason": excluded_money,
        "balanced": abs(raw_money - loaded_money - sum(excluded_money.values())) < 0.005,
        "note": "Sums of total_amount in transactions.csv. Values that do not parse as numbers are in neither side.",
    }
    return {
        "rows": rows,
        "money": money,
        "fixed_while_parsing": fixed_in_parsing,
        "sales_kept_with_a_flag": kept_with_flag,
        "reference_rows_with_a_flag": reference_flags,
        "all_balanced": all(r["balanced"] for r in rows.values()) and money["balanced"],
    }


def print_summary(result: dict) -> None:
    recon, answers, out_dir = result["reconciliation"], result["analytics"], result["out_dir"]
    print(f"Output folder: {out_dir}")
    print("\nReconciliation (raw = loaded + excluded)")
    for file, r in recon["rows"].items():
        reasons = ", ".join(f"{k} {v}" for k, v in r["excluded_by_reason"].items()) or "none"
        status = "OK" if r["balanced"] else "MISMATCH"
        print(
            f"  {file:<17} {r['raw']:>4} = {r['loaded']:>4} loaded + {r['excluded']:>3} excluded ({reasons})  {status}"
        )
    m = recon["money"]
    status = "OK" if m["balanced"] else "MISMATCH"
    print(
        f"  {'money':<17} {m['raw_total']:,.2f} = {m['loaded_total']:,.2f} loaded + "
        f"{m['excluded_total']:,.2f} excluded  {status}"
    )

    q1 = answers["q1_top_5_stores_by_net_revenue_last_30_days"]
    print(f"\nQ1 top 5 stores, net revenue {q1['window']['start']} to {q1['window']['end']}:")
    for r in q1["results"]:
        region = r["region"] + (" (filled from state)" if r["region_source"] == "filled from state" else "")
        print(f"  {r['store_id']} {r['store_name']:<24} {r['net_revenue']:>10,.2f}  {region}")
    q2 = answers["q2_month_over_month_revenue_change_by_category"]
    print("Q2 like-for-like month pairs: " + ", ".join(q2["like_for_like_comparisons"]))
    for r in q2["results"]:
        if r["both_months_complete"]:
            print(
                f"  {r['category']:<16} {r['prior_month']} -> {r['year_month']}  {r['mom_change_pct']:+6.1f}%"
                f"  ({r['prior_transactions']} -> {r['transactions']} transactions)"
            )
    q3 = answers["q3_return_rate_by_store"]
    print(
        f"Q3 stores with return rate above {q3['flag_threshold_pct']:.0f}%: {', '.join(q3['flagged_stores']) or 'none'}"
    )
    q4 = answers["q4_avg_transaction_value_by_region"]
    print("Q4 average sale value by region:")
    for r in q4["results"]:
        filled = ", ".join(r["region_filled_from_state"])
        filled = f"; region filled from state: {filled}" if filled else ""
        print(f"  {r['region']:<10} {r['avg_transaction_value']:>8,.2f}  ({r['sale_transactions']} sales{filled})")
    for r in q4["unknown_stores"]:
        print(
            f"  Not in a region: {r['avg_transaction_value']:,.2f} ({r['sale_transactions']} sales at "
            f"{', '.join(r['stores'])}, store IDs missing from stores.csv)"
        )
    q5 = answers["q5_top_10_customers_by_lifetime_spend"]["results"]
    print(f"Q5 top customer: {q5[0]['customer_id']} {q5[0]['lifetime_spend']:,.2f}")


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")


def main(raw_dir: Path = RAW_DIR, out_dir: Path = OUTPUT_DIR) -> int:
    try:
        result = run(raw_dir, out_dir)
    except cleaner.InputContractError as err:
        print(f"Input problem, nothing new was written to {out_dir}: {err}", file=sys.stderr)
        return 2
    print_summary(result)
    if not result["reconciliation"]["all_balanced"]:
        print("\nReconciliation does not balance. See output/reconciliation.json.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
