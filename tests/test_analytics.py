"""Load a small controlled fixture into SQLite and check each query against answers worked out by hand.

Fixture (window = Jun 1 to Jun 30, 2026, the last 30 days of data):
  Store A (East):  May 31 sale of 1000 (outside the window), 8 sales of 10 in June, 1 return of 10.
                   10 transactions, 1 return = exactly 10%, which must NOT be flagged.
  Store B (West):  8 sales of 100 in late June, 2 returns of 100 (one on Jun 30, the last day).
                   10 transactions, 2 returns = 20%, flagged.
  Store C (West):  1 guest sale of 2 x 100 charged 180. Its region was filled from its state.
  Store Z:         1 sale of 900, but Z is not in the store list. It would rank first if ranked.
"""

import sqlite3
from contextlib import closing

import pandas as pd
import pytest

import analytics
import loader

STORES = pd.DataFrame(
    {
        "store_id": ["A", "B", "C"],
        "store_name": ["Alpha", "Beta", "Gamma"],
        "city": ["Albany", "Boise", "Chico"],
        "state": ["NY", "ID", "CA"],
        "zip_code": ["12207", "83702", "95926"],
        "zip_is_valid": [True, True, True],
        "region": ["East", "West", "West"],
        "region_source": ["file", "file", "filled from state"],
        "opened_date": pd.to_datetime(["2020-01-01"] * 3),
    }
)
PRODUCTS = pd.DataFrame(
    {
        "product_id": ["P1", "P2"],
        "product_name": ["One", "Two"],
        "category": ["Toys", "Food"],
        "supplier_id": ["SUP1", "SUP2"],
        "list_price": [10.0, 100.0],
        "price_note": [None, None],
    }
)


def _sale(tid, day, store, product, customer, qty, price, amount=None):
    amount = qty * price if amount is None else amount
    return {
        "transaction_id": tid,
        "transaction_date": pd.Timestamp(day),
        "store_id": store,
        "product_id": product,
        "customer_id": customer,
        "quantity": qty,
        "unit_price": price,
        "total_amount": float(amount),
        "is_return": qty < 0,
        "discount_amount": qty * price - amount,
    }


def _sales() -> pd.DataFrame:
    rows = [_sale("A00", "2026-05-31", "A", "P2", "C1", 10, 100.0)]
    rows += [_sale(f"A{i:02d}", f"2026-06-{i:02d}", "A", "P1", "C1", 1, 10.0) for i in range(1, 9)]
    rows += [_sale("A09", "2026-06-09", "A", "P1", "C1", -1, 10.0)]
    rows += [_sale(f"B{i:02d}", f"2026-06-{19 + i:02d}", "B", "P2", "C2", 1, 100.0) for i in range(1, 9)]
    rows += [
        _sale("B09", "2026-06-28", "B", "P2", "C2", -1, 100.0),
        _sale("B10", "2026-06-30", "B", "P2", "C2", -1, 100.0),
        _sale("C01", "2026-06-30", "C", "P2", None, 2, 100.0, amount=180.0),
        _sale("Z01", "2026-06-15", "Z", "P1", "C3", 90, 10.0),
    ]
    return pd.DataFrame(rows)


def _warehouse(tmp_path, sales: pd.DataFrame):
    db_path = tmp_path / "warehouse.db"
    loader.write_warehouse(loader.build_star(STORES, PRODUCTS, sales), db_path)
    return closing(sqlite3.connect(db_path))


@pytest.fixture
def conn(tmp_path):
    with _warehouse(tmp_path, _sales()) as connection:
        yield connection


def test_q1_window_is_30_days_inclusive_and_returns_reduce_revenue(conn):
    q1 = analytics.top_stores_by_net_revenue(conn)

    assert (q1["window"]["start"], q1["window"]["end"]) == ("2026-06-01", "2026-06-30")
    # A = 8 x 10 - 10 = 70: Jun 1 is in, the May 31 sale of 1000 is out.
    # B = 800 - 200 = 600: the return on Jun 30, the last day, is in.
    assert [(r["store_id"], r["net_revenue"]) for r in q1["results"]] == [("B", 600.0), ("C", 180.0), ("A", 70.0)]
    assert [(r["store_id"], r["net_revenue"]) for r in q1["not_ranked_unknown_stores"]] == [("Z", 900.0)]


def test_q3_flags_rates_above_10_pct_but_not_exactly_10(conn):
    q3 = analytics.return_rate_by_store(conn)
    rates = {
        r["store_id"]: (r["total_transactions"], r["return_transactions"], r["return_rate_pct"], r["flagged"])
        for r in q3["results"]
    }

    assert rates == {"B": (10, 2, 20.0, True), "A": (10, 1, 10.0, False), "C": (1, 0, 0.0, False)}
    assert q3["flagged_stores"] == ["B"]
    assert [r["store_id"] for r in q3["unknown_stores"]] == ["Z"]


def test_q4_and_q5_leave_out_returns_and_guests(conn):
    q4 = analytics.avg_transaction_value_by_region(conn)
    # East = (1000 + 8 x 10) / 9 sales. West = (8 x 100 + 180) / 9 sales. Returns are not sales.
    assert {r["region"]: r["avg_transaction_value"] for r in q4["results"]} == {"East": 120.0, "West": 108.89}
    assert [r["region_filled_from_state"] for r in q4["results"] if r["region"] == "West"] == [["C"]]
    # Store Z is not in the store list, so its sale is reported apart, never pooled into a region.
    assert [(r["stores"], r["avg_transaction_value"]) for r in q4["unknown_stores"]] == [(["Z"], 900.0)]

    q5 = analytics.top_customers_by_spend(conn)["results"]
    # C1 spends 1080 and returns 10. The guest sale at store C has no customer and is left out.
    assert [
        (r["customer_id"], r["lifetime_spend"], r["transaction_count"], r["return_count"], r["avg_order_value"])
        for r in q5
    ] == [("C1", 1070.0, 10, 1, 120.0), ("C3", 900.0, 1, 0, 900.0), ("C2", 600.0, 10, 2, 100.0)]


def test_q2_flags_partial_months_and_survives_a_zero_prior_month(conn):
    q2 = analytics.mom_revenue_change_by_category(conn)

    assert {m["year_month"]: (m["days_covered"], m["partial_month"]) for m in q2["months"]} == {
        "2026-05": (1, True),
        "2026-06": (30, False),
    }
    june = {r["category"]: r for r in q2["results"] if r["year_month"] == "2026-06"}
    assert june["Food"]["mom_change_pct"] == -22.0  # 780 vs 1000
    assert june["Food"]["mom_change_pct_per_day"] == -97.4  # 26 a day vs 1000 a day
    assert (june["Food"]["prior_transactions"], june["Food"]["transactions"]) == (1, 11)
    assert june["Toys"]["mom_change_pct"] is None  # no Toys revenue in May: no percentage
    assert june["All categories"]["mom_change_pct"] == 75.0  # 1750 vs 1000
    assert june["Food"]["both_months_complete"] is False
    assert q2["like_for_like_comparisons"] == []


def test_q2_gives_no_percentage_after_a_negative_month(tmp_path):
    # May holds only a return, so May is -10. (20 - -10) / -10 would print -300% for a month that improved.
    sales = pd.DataFrame(
        [_sale("R1", "2026-05-31", "A", "P1", "C1", -1, 10.0), _sale("S1", "2026-06-01", "A", "P1", "C1", 2, 10.0)]
    )
    with _warehouse(tmp_path, sales) as conn:
        q2 = analytics.mom_revenue_change_by_category(conn)
    june = [r for r in q2["results"] if r["category"] == "Toys" and r["year_month"] == "2026-06"][0]

    assert (june["prior_revenue"], june["net_revenue"]) == (-10.0, 20.0)
    assert june["mom_change_pct"] is None and june["mom_change_pct_per_day"] is None
