"""Answer the five business questions with SQL against the warehouse.

Each answer carries its own definitions (window dates, how returns count, partial
months) so the numbers can be read without this code.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from config import Q1_WINDOW_DAYS, RETURN_RATE_FLAG

# Q1. Net revenue per store inside a date window. :inferred = 0 ranks the known stores;
# :inferred = 1 lists sales at store IDs missing from stores.csv. LIMIT -1 means no limit.
Q1_SQL = """
SELECT s.store_id,
       s.store_name,
       s.region,
       s.region_source,
       ROUND(SUM(f.total_amount), 2) AS net_revenue,
       SUM(1 - f.is_return)          AS sales,
       SUM(f.is_return)              AS returns
FROM fact_sales f
JOIN dim_date  d ON d.date_key  = f.date_key
JOIN dim_store s ON s.store_key = f.store_key
WHERE d.full_date BETWEEN :start AND :end
  AND s.is_inferred = :inferred
GROUP BY s.store_key, s.store_id, s.store_name, s.region, s.region_source
ORDER BY SUM(f.total_amount) DESC, s.store_id
LIMIT :limit
"""

# Q2. Net revenue per category per month, next to the prior month. The grid makes sure a
# category with no sales in a month shows 0 instead of silently skipping that month.
# A change in percent needs a positive prior month: from zero it is undefined, and from a
# negative month (more returns than sales) the sign would point the wrong way.
Q2_SQL = """
WITH months AS (
    SELECT year_month, COUNT(*) AS days_covered, MAX(days_in_month) AS days_in_month
    FROM dim_date
    GROUP BY year_month
),
categories AS (
    SELECT DISTINCT category FROM dim_product
    UNION ALL
    SELECT 'All categories'
),
revenue AS (
    SELECT p.category, d.year_month, SUM(f.total_amount) AS net_revenue, COUNT(*) AS transactions
    FROM fact_sales f
    JOIN dim_product p ON p.product_key = f.product_key
    JOIN dim_date    d ON d.date_key    = f.date_key
    GROUP BY p.category, d.year_month
    UNION ALL
    SELECT 'All categories', d.year_month, SUM(f.total_amount), COUNT(*)
    FROM fact_sales f
    JOIN dim_date d ON d.date_key = f.date_key
    GROUP BY d.year_month
),
grid AS (
    SELECT c.category, m.year_month, m.days_covered, m.days_in_month,
           COALESCE(r.net_revenue, 0.0) AS net_revenue,
           COALESCE(r.transactions, 0)  AS transactions
    FROM categories c
    CROSS JOIN months m
    LEFT JOIN revenue r ON r.category = c.category AND r.year_month = m.year_month
),
with_prior AS (
    SELECT g.*,
           LAG(year_month)    OVER w AS prior_month,
           LAG(net_revenue)   OVER w AS prior_revenue,
           LAG(transactions)  OVER w AS prior_transactions,
           LAG(days_covered)  OVER w AS prior_days_covered,
           LAG(days_in_month) OVER w AS prior_days_in_month
    FROM grid g
    WINDOW w AS (PARTITION BY category ORDER BY year_month)
)
SELECT category,
       year_month,
       days_covered,
       days_in_month,
       ROUND(net_revenue, 2) AS net_revenue,
       transactions,
       prior_month,
       ROUND(prior_revenue, 2) AS prior_revenue,
       prior_transactions,
       CASE WHEN prior_revenue > 0
            THEN ROUND(100.0 * (net_revenue - prior_revenue) / prior_revenue, 1) END AS mom_change_pct,
       CASE WHEN prior_revenue > 0
            THEN ROUND(100.0 * (net_revenue / days_covered - prior_revenue / prior_days_covered)
                       / (prior_revenue / prior_days_covered), 1) END AS mom_change_pct_per_day,
       CASE WHEN prior_month IS NULL THEN NULL
            WHEN days_covered = days_in_month AND prior_days_covered = prior_days_in_month THEN 1
            ELSE 0 END AS both_months_complete
FROM with_prior
ORDER BY category = 'All categories', category, year_month
"""

# Q3. Return rate per store over all loaded data. :inferred works as in Q1.
Q3_SQL = """
SELECT s.store_id,
       s.store_name,
       COUNT(f.transaction_id)                                         AS total_transactions,
       COALESCE(SUM(f.is_return), 0)                                   AS return_transactions,
       ROUND(100.0 * SUM(f.is_return) / COUNT(f.transaction_id), 1)    AS return_rate_pct,
       CASE WHEN 1.0 * SUM(f.is_return) / COUNT(f.transaction_id) > :threshold
            THEN 1 ELSE 0 END                                          AS flagged
FROM dim_store s
LEFT JOIN fact_sales f ON f.store_key = s.store_key
WHERE s.is_inferred = :inferred
GROUP BY s.store_key, s.store_id, s.store_name
ORDER BY 1.0 * SUM(f.is_return) / COUNT(f.transaction_id) DESC, s.store_id
"""

# Averages are worked out in whole cents and rounded half up. SQLite has no decimal type, so a
# plain ROUND(AVG(x), 2) can turn an exact half cent like 827.895 into 827.89 instead of 827.90.

# Q4. Average value of a sale (returns left out) per region. :inferred works as in Q1, so sales
# at store IDs missing from stores.csv are reported apart instead of pooled into a region.
Q4_SQL = """
SELECT s.region,
       COUNT(*)                                                   AS sale_transactions,
       ROUND(SUM(f.total_amount), 2)                              AS sales_amount,
       ROUND(ROUND(SUM(f.total_amount) * 100) / COUNT(*)) / 100.0 AS avg_transaction_value,
       GROUP_CONCAT(DISTINCT s.store_id)                          AS stores,
       GROUP_CONCAT(DISTINCT CASE WHEN s.region_source = 'filled from state'
                                  THEN s.store_id END)            AS region_filled_from_state
FROM fact_sales f
JOIN dim_store s ON s.store_key = f.store_key
WHERE f.is_return = 0
  AND s.is_inferred = :inferred
GROUP BY s.region
ORDER BY s.region = 'Unknown', AVG(f.total_amount) DESC
"""

# Q5. Customers ranked by net spend. Guest sales have no customer_id and drop out here.
Q5_SQL = """
SELECT f.customer_id,
       ROUND(SUM(f.total_amount), 2)                                              AS lifetime_spend,
       ROUND(SUM(CASE WHEN f.is_return = 0 THEN f.total_amount ELSE 0 END), 2)    AS gross_purchases,
       COUNT(*)                                                                   AS transaction_count,
       SUM(f.is_return)                                                           AS return_count,
       ROUND(ROUND(SUM(CASE WHEN f.is_return = 0 THEN f.total_amount END) * 100)
             / SUM(1 - f.is_return)) / 100.0                                      AS avg_order_value
FROM fact_sales f
WHERE f.customer_id IS NOT NULL
GROUP BY f.customer_id
ORDER BY SUM(f.total_amount) DESC, f.customer_id
LIMIT :limit
"""

# Q5 the other way: ranked by purchases before returns, to show who would change places.
Q5_GROSS_SQL = """
SELECT f.customer_id
FROM fact_sales f
WHERE f.customer_id IS NOT NULL
  AND f.is_return = 0
GROUP BY f.customer_id
ORDER BY SUM(f.total_amount) DESC, f.customer_id
LIMIT :limit
"""


def _rows(conn: sqlite3.Connection, sql: str, params: dict | None = None) -> list[dict]:
    cursor = conn.execute(sql, params or {})
    names = [col[0] for col in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def top_stores_by_net_revenue(conn: sqlite3.Connection, window_days: int = Q1_WINDOW_DAYS, limit: int = 5) -> dict:
    end = conn.execute(
        "SELECT MAX(d.full_date) FROM fact_sales f JOIN dim_date d ON d.date_key = f.date_key"
    ).fetchone()[0]
    start = (date.fromisoformat(end) - timedelta(days=window_days - 1)).isoformat()
    window = {"start": start, "end": end}
    return {
        "definition": (
            f"Net revenue = sum of total_amount, so returns subtract. The window is the last {window_days} "
            "days of loaded data, both ends included. It ends on the latest sale date after rows dated "
            "past the extract date were removed. Stores missing from stores.csv are not ranked; their "
            "window revenue is listed under not_ranked_unknown_stores."
        ),
        "window": {**window, "days": window_days, "both_ends_included": True},
        "results": _rows(conn, Q1_SQL, {**window, "inferred": 0, "limit": limit}),
        "not_ranked_unknown_stores": _rows(conn, Q1_SQL, {**window, "inferred": 1, "limit": -1}),
    }


def mom_revenue_change_by_category(conn: sqlite3.Connection) -> dict:
    rows = _rows(conn, Q2_SQL)
    for row in rows:
        row["partial_month"] = row["days_covered"] < row["days_in_month"]
        if row["both_months_complete"] is not None:
            row["both_months_complete"] = bool(row["both_months_complete"])
    months = _rows(
        conn,
        """
        SELECT year_month, MIN(full_date) AS first_day, MAX(full_date) AS last_day,
               COUNT(*) AS days_covered, MAX(days_in_month) AS days_in_month
        FROM dim_date GROUP BY year_month ORDER BY year_month""",
    )
    for m in months:
        m["partial_month"] = m["days_covered"] < m["days_in_month"]
    fair = sorted({f"{r['year_month']} vs {r['prior_month']}" for r in rows if r["both_months_complete"]})
    partial = "; ".join(
        f"{m['year_month']} has {m['days_covered']} of {m['days_in_month']} days" for m in months if m["partial_month"]
    )
    return {
        "definition": (
            "Revenue = net revenue (sales minus returns) per calendar month. transactions counts sales "
            "and returns in the month, so a percentage on few transactions is easy to spot. "
            "mom_change_pct compares raw monthly totals. mom_change_pct_per_day compares revenue per day "
            "of data, which is fairer when a month is only partly covered, but a month with a day or two "
            "of data is not a fair comparison either way. Only pairs where both_months_complete is true "
            "are like-for-like. No percentage is given when the prior month is zero or negative. Products "
            "with no category in products.csv, and product IDs missing from it, are grouped as Unknown."
        ),
        "partial_months": partial or "none",
        "months": months,
        "like_for_like_comparisons": fair,
        "results": rows,
    }


def return_rate_by_store(conn: sqlite3.Connection, threshold: float = RETURN_RATE_FLAG) -> dict:
    rows = _rows(conn, Q3_SQL, {"threshold": threshold, "inferred": 0})
    unknown = _rows(conn, Q3_SQL, {"threshold": threshold, "inferred": 1})
    for row in rows + unknown:
        row["flagged"] = bool(row["flagged"])
    return {
        "definition": (
            "Return rate = return transactions / all loaded transactions (sales plus returns) at the "
            "store, over the whole data window. Duplicates and zero quantity rows were removed before "
            f"loading, so they are in neither count. flagged = rate above {threshold:.0%}; exactly "
            f"{threshold:.0%} is not flagged. Store IDs missing from stores.csv are listed separately."
        ),
        "flag_threshold_pct": round(threshold * 100, 1),
        "flagged_stores": [r["store_id"] for r in rows if r["flagged"]],
        "results": rows,
        "unknown_stores": unknown,
    }


def avg_transaction_value_by_region(conn: sqlite3.Connection) -> dict:
    rows = _rows(conn, Q4_SQL, {"inferred": 0})
    unknown = _rows(conn, Q4_SQL, {"inferred": 1})
    for row in rows + unknown:
        row["stores"] = sorted(row["stores"].split(","))
        filled = row["region_filled_from_state"]
        row["region_filled_from_state"] = sorted(filled.split(",")) if filled else []
    return {
        "definition": (
            "Average total_amount over sale transactions only; returns are left out. Zero quantity rows "
            "were never loaded, so they do not drag the average down. Discounted sales count at the amount "
            "actually charged. A store with no region in stores.csv gets the US Census region of its state; "
            "region_filled_from_state lists those stores. Sales at store IDs missing from stores.csv have "
            "no region and are reported apart under unknown_stores."
        ),
        "results": rows,
        "unknown_stores": unknown,
    }


def top_customers_by_spend(conn: sqlite3.Connection, limit: int = 10) -> dict:
    net = _rows(conn, Q5_SQL, {"limit": limit})
    gross = _rows(conn, Q5_GROSS_SQL, {"limit": limit})
    net_ids = [r["customer_id"] for r in net]
    gross_ids = [r["customer_id"] for r in gross]
    return {
        "definition": (
            "lifetime_spend = net spend over the whole data window: purchases minus returns. Guest sales "
            "(no customer_id) are left out. transaction_count includes returns and return_count says how "
            "many. avg_order_value = purchase amount / number of purchases, returns left out (same rule "
            "as Q4). Ties break by customer_id."
        ),
        "results": net,
        "if_ranked_by_gross_purchases": {
            "note": "Ranking by purchases before returns changes who makes the list.",
            "would_join": [c for c in gross_ids if c not in net_ids],
            "would_drop": [c for c in net_ids if c not in gross_ids],
        },
    }


def run_all(db_path: Path) -> dict:
    with closing(sqlite3.connect(db_path)) as conn:
        first, last = conn.execute("SELECT MIN(full_date), MAX(full_date) FROM dim_date").fetchone()
        return {
            "data_window": {"first_date": first, "last_date": last},
            "q1_top_5_stores_by_net_revenue_last_30_days": top_stores_by_net_revenue(conn),
            "q2_month_over_month_revenue_change_by_category": mom_revenue_change_by_category(conn),
            "q3_return_rate_by_store": return_rate_by_store(conn),
            "q4_avg_transaction_value_by_region": avg_transaction_value_by_region(conn),
            "q5_top_10_customers_by_lifetime_spend": top_customers_by_spend(conn),
        }
