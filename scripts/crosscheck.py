"""Recompute the five answers from the raw CSVs with plain pandas and compare them, field by
field, with output/analytics.json. It shares no code with src/ on purpose.

Usage, from the repo root, after the pipeline has run:
    python scripts/crosscheck.py [raw_dir] [analytics.json]

Prints SAME or DIFF for each check and exits with code 1 if anything differs. The decisions
below repeat the ones in src/config.py; if you change one there, change it here too.
"""

import json
import sys
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXTRACT_DATE = pd.Timestamp("2026-06-02")
WINDOW_DAYS = 30
RETURN_FLAG = 0.10
FILL_REGION_FROM_STATE = True
CENSUS = {
    "Northeast": "CT ME MA NH RI VT NJ NY PA",
    "Midwest": "IL IN MI OH WI IA KS MN MO NE ND SD",
    "South": "DE DC FL GA MD NC SC VA WV AL KY MS TN AR LA OK TX",
    "West": "AZ CO ID MT NV NM UT WY AK CA HI OR WA",
}
STATE_REGION = {state: region for region, states in CENSUS.items() for state in states.split()}
differences = 0


def check(label, fields, mine, theirs):
    """Compare two lists of records on the named fields and print SAME or DIFF."""
    global differences
    mine = [tuple(r[f] for f in fields) for r in mine]
    theirs = [tuple(r[f] for f in fields) for r in theirs]
    print(f"{'SAME' if mine == theirs else 'DIFF'}  {label}: {', '.join(fields)}")
    if mine != theirs:
        differences += 1
        for m, t in zip(mine, theirs, strict=False):  # lengths may differ; reported below
            if m != t:
                print(f"        mine   {m}\n        theirs {t}")
        if len(mine) != len(theirs):
            print(f"        mine has {len(mine)} rows, analytics.json has {len(theirs)}")


def to_date(text):
    """Slashes are month first, dashes are day first, everything else is ISO."""
    if "/" in text:
        return datetime.strptime(text, "%m/%d/%Y")
    if text[2] == "-":
        return datetime.strptime(text, "%d-%m-%Y")
    return datetime.strptime(text, "%Y-%m-%d")


def avg_half_up(amounts):
    total = sum(Decimal(f"{a:.2f}") for a in amounts)
    return float((total / len(amounts)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def load(raw_dir, fill_region=FILL_REGION_FROM_STATE):
    """Loaded transactions, stores and products, by the README's rules."""
    tx = pd.read_csv(raw_dir / "transactions.csv", dtype=str).drop_duplicates()
    stores = pd.read_csv(raw_dir / "stores.csv", dtype=str).drop_duplicates("store_id").set_index("store_id")
    products = pd.read_csv(raw_dir / "products.csv", dtype=str).drop_duplicates("product_id").set_index("product_id")
    tx["day"] = pd.to_datetime(tx["transaction_date"].map(to_date))
    tx["amount"] = tx["total_amount"].str.replace("[$,]", "", regex=True).astype(float)
    tx["qty"] = tx["quantity"].astype(int)
    tx = tx[(tx["day"] <= EXTRACT_DATE) & (tx["qty"] != 0)].copy()
    tx["is_return"] = tx["qty"] < 0
    tx["month"] = tx["day"].dt.strftime("%Y-%m")
    tx["category"] = tx["product_id"].map(products["category"]).fillna("Unknown")
    tx["known_store"] = tx["store_id"].isin(stores.index)

    blank = stores["region"].isna()
    if fill_region:
        stores["region"] = stores["region"].fillna(stores["state"].map(STATE_REGION))
    stores["region_source"] = "file"
    stores.loc[blank, "region_source"] = "filled from state"
    stores.loc[stores["region"].isna(), "region_source"] = "none"
    stores["region"] = stores["region"].fillna("Unknown")
    return tx, stores, products


def q1(tx, stores, a):
    end = tx["day"].max()
    start = end - timedelta(days=WINDOW_DAYS - 1)
    check("Q1 window", ["start", "end"], [{"start": f"{start:%Y-%m-%d}", "end": f"{end:%Y-%m-%d}"}], [a["window"]])
    w = tx[tx["day"].between(start, end)].assign(sale=lambda d: ~d["is_return"])
    g = (
        w.groupby("store_id")
        .agg(net=("amount", "sum"), sales=("sale", "sum"), returns=("is_return", "sum"))
        .reset_index()
        .sort_values(["net", "store_id"], ascending=[False, True])
    )
    rows = [
        {
            "store_id": r.store_id,
            "net_revenue": round(float(r.net), 2),
            "sales": int(r.sales),
            "returns": int(r.returns),
            "known": r.store_id in stores.index,
        }
        for r in g.itertuples()
    ]
    known = [
        dict(r, **stores.loc[r["store_id"], ["store_name", "region", "region_source"]]) for r in rows if r["known"]
    ]
    check(
        "Q1 top 5 stores",
        ["store_id", "store_name", "region", "region_source", "net_revenue", "sales", "returns"],
        known[:5],
        a["results"],
    )
    check(
        "Q1 store IDs missing from stores.csv",
        ["store_id", "net_revenue", "sales", "returns"],
        [r for r in rows if not r["known"]],
        a["not_ranked_unknown_stores"],
    )


def change(now, before):
    return round(100 * (now - before) / before, 1) if before is not None and before > 0 else None


def q2(tx, products, a):
    cal = pd.DataFrame({"day": pd.date_range(tx["day"].min(), tx["day"].max(), freq="D")})
    cal["year_month"] = cal["day"].dt.strftime("%Y-%m")
    months = []
    for ym, g in cal.groupby("year_month"):
        covered, in_month = len(g), int(g["day"].iloc[0].days_in_month)
        months.append(
            {
                "year_month": ym,
                "first_day": f"{g['day'].min():%Y-%m-%d}",
                "last_day": f"{g['day'].max():%Y-%m-%d}",
                "days_covered": covered,
                "days_in_month": in_month,
                "partial_month": covered < in_month,
            }
        )
    check("Q2 months", list(months[0]), months, a["months"])

    categories = sorted(set(products["category"].fillna("Unknown")) | set(tx["category"])) + ["All categories"]
    mine = []
    for cat in categories:
        part = tx if cat == "All categories" else tx[tx["category"] == cat]
        prior = None
        for m in months:
            rows = part[part["month"] == m["year_month"]]
            now = {**m, "net": float(rows["amount"].sum()), "count": len(rows)}
            mine.append(
                {
                    "category": cat,
                    **{k: m[k] for k in ["year_month", "days_covered", "days_in_month", "partial_month"]},
                    "net_revenue": round(now["net"], 2),
                    "transactions": now["count"],
                    "prior_month": prior and prior["year_month"],
                    "prior_revenue": prior and round(prior["net"], 2),
                    "prior_transactions": prior and prior["count"],
                    "mom_change_pct": change(now["net"], prior and prior["net"]),
                    "mom_change_pct_per_day": change(
                        now["net"] / now["days_covered"], prior and prior["net"] / prior["days_covered"]
                    ),
                    "both_months_complete": prior and not (now["partial_month"] or prior["partial_month"]),
                }
            )
            prior = now
    order = lambda r: (r["category"], r["year_month"])  # noqa: E731
    theirs = sorted(a["results"], key=order)
    check("Q2 every category and month", list(mine[0]), sorted(mine, key=order), theirs)
    pairs = sorted({f"{r['year_month']} vs {r['prior_month']}" for r in mine if r["both_months_complete"]})
    check("Q2 like-for-like pairs", ["pairs"], [{"pairs": pairs}], [{"pairs": a["like_for_like_comparisons"]}])


def q3(tx, stores, a):
    def rates(part):
        g = part.groupby("store_id").agg(total=("is_return", "size"), returns=("is_return", "sum")).reset_index()
        g["rate"] = g["returns"] / g["total"]
        g = g.sort_values(["rate", "store_id"], ascending=[False, True])
        return [
            {
                "store_id": r.store_id,
                "total_transactions": int(r.total),
                "return_transactions": int(r.returns),
                "return_rate_pct": round(100 * r.returns / r.total, 1),
                "flagged": bool(r.rate > RETURN_FLAG),
            }
            for r in g.itertuples()
        ]

    known = [dict(r, store_name=stores.at[r["store_id"], "store_name"]) for r in rates(tx[tx["known_store"]])]
    fields = ["store_id", "total_transactions", "return_transactions", "return_rate_pct", "flagged"]
    check("Q3 every store", fields + ["store_name"], known, a["results"])
    check(
        "Q3 flagged stores",
        ["ids"],
        [{"ids": [r["store_id"] for r in known if r["flagged"]]}],
        [{"ids": a["flagged_stores"]}],
    )
    check("Q3 store IDs missing from stores.csv", fields, rates(tx[~tx["known_store"]]), a["unknown_stores"])


def q4_rows(sales):
    rows = []
    for region, g in sales.groupby("region"):
        rows.append(
            {
                "region": region,
                "sale_transactions": len(g),
                "sales_amount": round(float(g["amount"].sum()), 2),
                "avg_transaction_value": avg_half_up(g["amount"]),
                "stores": sorted(set(g["store_id"])),
                "region_filled_from_state": sorted(set(g.loc[g["source"] == "filled from state", "store_id"])),
                "mean": g["amount"].mean(),
            }
        )
    return sorted(rows, key=lambda r: (r["region"] == "Unknown", -r["mean"]))


def sales_by_region(tx, stores):
    return tx[~tx["is_return"]].assign(
        region=lambda d: d["store_id"].map(stores["region"]).fillna("Unknown"),
        source=lambda d: d["store_id"].map(stores["region_source"]),
    )


def q4(tx, stores, a):
    sales = sales_by_region(tx, stores)
    fields = [
        "region",
        "sale_transactions",
        "sales_amount",
        "avg_transaction_value",
        "stores",
        "region_filled_from_state",
    ]
    check("Q4 every region", fields, q4_rows(sales[sales["known_store"]]), a["results"])
    check("Q4 store IDs missing from stores.csv", fields, q4_rows(sales[~sales["known_store"]]), a["unknown_stores"])


def q5(tx, a):
    rows = []
    for cid, g in tx[tx["customer_id"].notna()].groupby("customer_id"):
        buys = g.loc[~g["is_return"], "amount"]
        rows.append(
            {
                "customer_id": cid,
                "net": g["amount"].sum(),
                "gross": buys.sum(),
                "lifetime_spend": round(float(g["amount"].sum()), 2),
                "gross_purchases": round(float(buys.sum()), 2),
                "transaction_count": len(g),
                "return_count": int(g["is_return"].sum()),
                "avg_order_value": avg_half_up(buys) if len(buys) else None,
            }
        )
    net = sorted(rows, key=lambda r: (-r["net"], r["customer_id"]))[:10]
    gross = sorted((r for r in rows if r["gross"] > 0), key=lambda r: (-r["gross"], r["customer_id"]))[:10]
    fields = [
        "customer_id",
        "lifetime_spend",
        "gross_purchases",
        "transaction_count",
        "return_count",
        "avg_order_value",
    ]
    check("Q5 top 10 customers", fields, net, a["results"])
    net_ids, gross_ids = [r["customer_id"] for r in net], [r["customer_id"] for r in gross]
    swap = {
        "would_join": [c for c in gross_ids if c not in net_ids],
        "would_drop": [c for c in net_ids if c not in gross_ids],
    }
    check("Q5 if ranked by gross purchases", ["would_join", "would_drop"], [swap], [a["if_ranked_by_gross_purchases"]])


def main():
    raw_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "raw"
    answers_path = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "output" / "analytics.json"
    answers = json.loads(answers_path.read_text(encoding="utf-8"))
    print(f"Raw files: {raw_dir}\nAnswers:   {answers_path}")
    tx, stores, products = load(raw_dir)

    window = {"first_date": f"{tx['day'].min():%Y-%m-%d}", "last_date": f"{tx['day'].max():%Y-%m-%d}"}
    check("data window", ["first_date", "last_date"], [window], [answers["data_window"]])
    q1(tx, stores, answers["q1_top_5_stores_by_net_revenue_last_30_days"])
    q2(tx, products, answers["q2_month_over_month_revenue_change_by_category"])
    q3(tx, stores, answers["q3_return_rate_by_store"])
    q4(tx, stores, answers["q4_avg_transaction_value_by_region"])
    q5(tx, answers["q5_top_10_customers_by_lifetime_spend"])

    # Two README facts that are not in analytics.json. Printed, not compared.
    sales = sales_by_region(*load(raw_dir, fill_region=False)[:2])
    for r in q4_rows(sales[sales["known_store"]]):
        if r["region"] in ("West", "Unknown"):
            print(
                f"INFO  Q4 with Oregon's region left blank: {r['region']} {r['avg_transaction_value']:,.2f} "
                f"over {r['sale_transactions']} sales"
            )
    office = tx[(tx["category"] == "Office Supplies") & tx["month"].isin(["2026-04", "2026-05"])]
    by_product = office.pivot_table(index="product_id", columns="month", values="amount", aggfunc="sum", fill_value=0)
    drop = (by_product["2026-05"] - by_product["2026-04"]).sort_values()
    print(
        f"INFO  Office Supplies April to May: {(office['month'] == '2026-04').sum()} to "
        f"{(office['month'] == '2026-05').sum()} transactions, {drop.sum():,.2f}; {drop.index[0]} and "
        f"{drop.index[1]} make up {drop.iloc[:2].sum() / drop.sum():.0%} of the drop"
    )

    print("ALL SAME" if differences == 0 else f"{differences} CHECKS DIFFER")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
