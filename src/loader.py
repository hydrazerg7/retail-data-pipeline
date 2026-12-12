"""Build the star schema from the clean frames and write it to SQLite."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pandas as pd

SCHEMA = """
CREATE TABLE dim_date (
    date_key       INTEGER PRIMARY KEY,          -- YYYYMMDD
    full_date      TEXT    NOT NULL UNIQUE,      -- ISO YYYY-MM-DD
    year           INTEGER NOT NULL,
    quarter        INTEGER NOT NULL,
    month          INTEGER NOT NULL,
    month_name     TEXT    NOT NULL,
    year_month     TEXT    NOT NULL,             -- YYYY-MM
    days_in_month  INTEGER NOT NULL,
    day_of_month   INTEGER NOT NULL,
    day_of_week    INTEGER NOT NULL,             -- 1 = Monday
    day_name       TEXT    NOT NULL,
    is_weekend     INTEGER NOT NULL
);

CREATE TABLE dim_store (
    store_key      INTEGER PRIMARY KEY,          -- surrogate key
    store_id       TEXT    NOT NULL UNIQUE,      -- natural key from the source
    store_name     TEXT,
    city           TEXT,
    state          TEXT,
    zip_code       TEXT,                         -- text, so leading zeros survive
    zip_is_valid   INTEGER,                      -- 0 when the source zip is not 5 digits
    region         TEXT    NOT NULL,             -- 'Unknown' when there is none
    region_source  TEXT    NOT NULL,             -- 'file', 'filled from state' or 'none'
    opened_date    TEXT,
    is_inferred    INTEGER NOT NULL CHECK (is_inferred IN (0, 1))  -- 1 = seen in sales, missing from stores.csv
);

CREATE TABLE dim_product (
    product_key    INTEGER PRIMARY KEY,          -- surrogate key
    product_id     TEXT    NOT NULL UNIQUE,      -- natural key from the source
    product_name   TEXT,
    category       TEXT    NOT NULL,             -- 'Unknown' when the source has none
    supplier_id    TEXT,
    list_price     REAL,                         -- catalog price; NULL when the catalog value is unusable
    price_note     TEXT,
    is_inferred    INTEGER NOT NULL CHECK (is_inferred IN (0, 1))  -- 1 = seen in sales, missing from products.csv
);

CREATE TABLE fact_sales (
    transaction_id   TEXT    PRIMARY KEY,        -- one row per transaction
    date_key         INTEGER NOT NULL REFERENCES dim_date (date_key),
    store_key        INTEGER NOT NULL REFERENCES dim_store (store_key),
    product_key      INTEGER NOT NULL REFERENCES dim_product (product_key),
    customer_id      TEXT,                       -- NULL = guest sale
    quantity         INTEGER NOT NULL CHECK (quantity <> 0),  -- negative for returns
    unit_price       REAL    NOT NULL,           -- price actually charged per unit
    total_amount     REAL    NOT NULL,           -- amount actually charged; negative for returns
    discount_amount  REAL    NOT NULL,           -- quantity * unit_price - total_amount
    is_return        INTEGER NOT NULL CHECK (is_return IN (0, 1))
);

CREATE INDEX ix_fact_sales_date    ON fact_sales (date_key);
CREATE INDEX ix_fact_sales_store   ON fact_sales (store_key);
CREATE INDEX ix_fact_sales_product ON fact_sales (product_key);

-- Every price row in products.csv. dim_product keeps one list_price per product.
CREATE TABLE product_price (
    source_line    INTEGER PRIMARY KEY,          -- line in products.csv; the header is line 1
    product_id     TEXT    NOT NULL REFERENCES dim_product (product_id),
    list_price     REAL,                         -- NULL when the catalog value is zero or not a number
    times_charged  INTEGER NOT NULL              -- loaded transactions charged exactly this price
);

-- Audit table: every source row that did not load, with the reason.
CREATE TABLE excluded_rows (
    source_file    TEXT    NOT NULL,
    source_line    INTEGER NOT NULL,             -- line in the CSV; the header is line 1
    record_id      TEXT,
    reason         TEXT    NOT NULL,
    total_amount   REAL,                         -- transactions only
    raw_values     TEXT    NOT NULL,
    PRIMARY KEY (source_file, source_line)
);
"""

TABLE_ORDER = ["dim_date", "dim_store", "dim_product", "product_price", "fact_sales", "excluded_rows"]


def build_dim_date(dates: pd.Series) -> pd.DataFrame:
    """One row per calendar day from the first to the last sale, including days with no sales."""
    days = pd.date_range(dates.min(), dates.max(), freq="D")
    return pd.DataFrame(
        {
            "date_key": days.strftime("%Y%m%d").astype(int),
            "full_date": days.strftime("%Y-%m-%d"),
            "year": days.year,
            "quarter": days.quarter,
            "month": days.month,
            "month_name": days.month_name(),
            "year_month": days.strftime("%Y-%m"),
            "days_in_month": days.days_in_month,
            "day_of_month": days.day,
            "day_of_week": days.day_of_week + 1,
            "day_name": days.day_name(),
            "is_weekend": (days.day_of_week >= 5).astype(int),
        }
    )


def build_dim_store(stores: pd.DataFrame, sales: pd.DataFrame) -> pd.DataFrame:
    """Known stores plus an inferred row for each store_id that appears only in sales."""
    dim = stores.sort_values("store_id").assign(is_inferred=0)
    dim["opened_date"] = dim["opened_date"].dt.strftime("%Y-%m-%d")
    dim["zip_is_valid"] = dim["zip_is_valid"].astype(int)
    missing = sorted(set(sales["store_id"]) - set(stores["store_id"]))
    if missing:
        inferred = pd.DataFrame(
            {
                "store_id": missing,
                "store_name": "Unknown (not in stores.csv)",
                "region": "Unknown",
                "region_source": "none",
                "is_inferred": 1,
            }
        )
        dim = pd.concat([dim, inferred], ignore_index=True)
    dim.insert(0, "store_key", range(1, len(dim) + 1))
    return dim[
        [
            "store_key",
            "store_id",
            "store_name",
            "city",
            "state",
            "zip_code",
            "zip_is_valid",
            "region",
            "region_source",
            "opened_date",
            "is_inferred",
        ]
    ]


def build_dim_product(products: pd.DataFrame, sales: pd.DataFrame) -> pd.DataFrame:
    """Known products plus an inferred row for each product_id that appears only in sales."""
    dim = products.sort_values("product_id").assign(is_inferred=0)
    missing = sorted(set(sales["product_id"]) - set(products["product_id"]))
    if missing:
        inferred = pd.DataFrame(
            {
                "product_id": missing,
                "product_name": "Unknown (not in products.csv)",
                "category": "Unknown",
                "is_inferred": 1,
            }
        )
        dim = pd.concat([dim, inferred], ignore_index=True)
    dim.insert(0, "product_key", range(1, len(dim) + 1))
    return dim[
        [
            "product_key",
            "product_id",
            "product_name",
            "category",
            "supplier_id",
            "list_price",
            "price_note",
            "is_inferred",
        ]
    ]


def build_fact_sales(sales: pd.DataFrame, dim_store: pd.DataFrame, dim_product: pd.DataFrame) -> pd.DataFrame:
    """One row per transaction, keyed to the dimensions."""
    fact = pd.DataFrame(
        {
            "transaction_id": sales["transaction_id"],
            "date_key": sales["transaction_date"].dt.strftime("%Y%m%d").astype(int),
            "store_key": sales["store_id"].map(dim_store.set_index("store_id")["store_key"]),
            "product_key": sales["product_id"].map(dim_product.set_index("product_id")["product_key"]),
            "customer_id": sales["customer_id"],
            "quantity": sales["quantity"],
            "unit_price": sales["unit_price"],
            "total_amount": sales["total_amount"],
            "discount_amount": sales["discount_amount"],
            "is_return": sales["is_return"].astype(int),
        }
    )
    if fact[["store_key", "product_key"]].isna().any().any():
        raise ValueError("a sale has no store or product key; inferred members should prevent this")
    return fact.sort_values(["date_key", "transaction_id"]).reset_index(drop=True)


def build_star(stores: pd.DataFrame, products: pd.DataFrame, sales: pd.DataFrame) -> dict[str, pd.DataFrame]:
    dim_store = build_dim_store(stores, sales)
    dim_product = build_dim_product(products, sales)
    return {
        "dim_date": build_dim_date(sales["transaction_date"]),
        "dim_store": dim_store,
        "dim_product": dim_product,
        "fact_sales": build_fact_sales(sales, dim_store, dim_product),
    }


def write_warehouse(tables: dict[str, pd.DataFrame], db_path: Path) -> None:
    """Rebuild the database from scratch: create the schema, then insert dimensions before facts.
    A table missing from `tables` is created empty."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        for name in TABLE_ORDER:
            if name in tables:
                tables[name].to_sql(name, conn, if_exists="append", index=False)
        conn.commit()
