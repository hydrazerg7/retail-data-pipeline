"""End-to-end: run the whole pipeline on the real extract into a temp folder."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date

import pipeline
from config import RAW_DIR, ROOT


def test_pipeline_balances_on_the_real_extract(real_run):
    result, out_dir, before, after = real_run

    assert after == before  # the raw files are never modified
    for name in ["profiling_report.json", "warehouse.db", "reconciliation.json", "analytics.json", "run_manifest.json"]:
        assert (out_dir / name).exists()

    # The run receipt names the exact input files and settings behind these numbers.
    manifest = json.loads((out_dir / "run_manifest.json").read_text())
    assert {name: f["sha256"] for name, f in manifest["inputs"].items()} == before
    assert (manifest["as_of_date"], manifest["all_balanced"]) == ("2026-06-02", True)
    assert manifest["config_py_sha256"] == hashlib.sha256((ROOT / "src" / "config.py").read_bytes()).hexdigest()

    recon = result["reconciliation"]
    assert recon["all_balanced"]
    assert recon["rows"]["transactions.csv"]["excluded_by_reason"] == {
        "after_extract_date": 3,
        "exact_duplicate": 15,
        "zero_quantity": 5,
    }
    assert (recon["rows"]["transactions.csv"]["raw"], recon["rows"]["transactions.csv"]["loaded"]) == (505, 482)
    assert recon["money"]["raw_total"] == round(recon["money"]["loaded_total"] + recon["money"]["excluded_total"], 2)

    # Every raw date parses and the latest is Jun 27 (a misread 12-03-2026 would make it Dec 3).
    # test_cleaner.py proves each layout reads one way only.
    profiled = json.loads((out_dir / "profiling_report.json").read_text())
    tx_date = profiled["source_files"]["transactions.csv"]["columns"]["transaction_date"]["as_dates"]
    assert (tx_date["unparsed"], tx_date["max_date"], tx_date["future_count_vs_as_of"]) == (0, "2026-06-27", 3)

    with closing(sqlite3.connect(out_dir / "warehouse.db")) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM fact_sales").fetchone()[0] == 482


def test_golden_answers_on_the_real_extract(real_run):
    # The answers in the README. A change to cleaning or SQL that moves any of them fails here.
    answers = real_run[0]["analytics"]

    q1 = answers["q1_top_5_stores_by_net_revenue_last_30_days"]
    assert (q1["window"]["start"], q1["window"]["end"]) == ("2026-05-03", "2026-06-01")
    assert [(r["store_id"], r["net_revenue"]) for r in q1["results"]] == [
        ("S011", 7342.43),
        ("S008", 6770.08),
        ("S001", 6179.91),
        ("S014", 4979.12),
        ("S012", 4938.18),
    ]

    q2 = answers["q2_month_over_month_revenue_change_by_category"]["results"]
    assert {r["category"]: r["mom_change_pct"] for r in q2 if r["year_month"] == "2026-05"} == {
        "Apparel": 34.3,
        "Electronics": 61.0,
        "Food & Beverage": 31.0,
        "Home & Garden": 64.6,
        "Office Supplies": -38.1,
        "Unknown": 47.3,
        "All categories": 14.7,
    }

    assert answers["q3_return_rate_by_store"]["flagged_stores"] == ["S015", "S006", "S008"]

    q4 = answers["q4_avg_transaction_value_by_region"]
    assert {r["region"]: (r["sale_transactions"], r["avg_transaction_value"]) for r in q4["results"]} == {
        "Northeast": (167, 387.72),
        "South": (84, 382.85),
        "Midwest": (46, 375.82),
        "West": (150, 364.02),
    }
    assert [(r["sale_transactions"], r["avg_transaction_value"]) for r in q4["unknown_stores"]] == [(5, 253.14)]

    q5 = answers["q5_top_10_customers_by_lifetime_spend"]["results"]
    assert [r["customer_id"] for r in q5] == [
        "CUST0213",
        "CUST0170",
        "CUST0287",
        "CUST0060",
        "CUST0142",
        "CUST0255",
        "CUST0186",
        "CUST0085",
        "CUST0084",
        "CUST0118",
    ]
    assert (q5[0]["lifetime_spend"], q5[0]["avg_order_value"]) == (3077.96, 769.49)


def test_crosscheck_script_agrees_with_the_pipeline(real_run):
    out_dir = real_run[1]
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "crosscheck.py"), str(RAW_DIR), str(out_dir / "analytics.json")],
        capture_output=True,
        text=True,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "DIFF" not in done.stdout and "ALL SAME" in done.stdout


def test_reference_date_decides_what_counts_as_future(tmp_path):
    # Measured against the day this was built (Dec 9, 2026) nothing looks like the future, so the
    # three stray June rows load and Q1's window slides to end on Jun 27. That is why the
    # pipeline measures against the extract date in config.py.
    result = pipeline.run(out_dir=tmp_path, as_of=date(2026, 12, 9))

    assert result["reconciliation"]["rows"]["transactions.csv"]["loaded"] == 485
    window = result["analytics"]["q1_top_5_stores_by_net_revenue_last_30_days"]["window"]
    assert (window["start"], window["end"]) == ("2026-05-29", "2026-06-27")


def test_a_renamed_column_stops_the_run_with_exit_code_2(tmp_path):
    raw_dir, out_dir = tmp_path / "raw", tmp_path / "out"
    shutil.copytree(RAW_DIR, raw_dir)
    tx = raw_dir / "transactions.csv"
    tx.write_bytes(tx.read_bytes().replace(b"quantity", b"qty", 1))  # the header is the first match

    assert pipeline.main(raw_dir, out_dir) == 2
    assert not out_dir.exists()  # nothing was written
