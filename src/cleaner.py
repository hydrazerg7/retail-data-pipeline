"""Turn the raw extracts into clean frames.

Every source row ends up in exactly one place: a clean frame, or the excluded frame
with the first reason it failed. The pipeline checks that the counts add up.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from config import DATE_LAYOUTS, EXPECTED_COLUMNS, FILL_REGION_FROM_STATE, STATE_REGION, TEXT_COLUMNS


class InputContractError(ValueError):
    """A source file is missing, unreadable or empty, or its columns differ from config.EXPECTED_COLUMNS."""


# ---------------------------------------------------------------- parsing helpers


def read_raw(path: Path) -> pd.DataFrame:
    """Read a source CSV and check its columns. IDs and zip codes stay text; pandas types the rest."""
    if not path.is_file():
        raise InputContractError(f"{path.name}: file not found in {path.parent}")
    try:
        df = pd.read_csv(path, dtype={col: str for col in TEXT_COLUMNS})
    except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError) as err:
        raise InputContractError(f"{path.name}: cannot be read as CSV ({type(err).__name__}: {err})") from err
    expected = EXPECTED_COLUMNS.get(path.name)
    if expected is None:
        raise InputContractError(f"{path.name}: no column contract in src/config.py EXPECTED_COLUMNS")
    missing = [col for col in expected if col not in df.columns]
    unexpected = [col for col in df.columns if col not in expected]
    if missing or unexpected:
        raise InputContractError(
            f"{path.name}: columns differ from src/config.py EXPECTED_COLUMNS "
            f"(missing: {', '.join(missing) or 'none'}; unexpected: {', '.join(unexpected) or 'none'})"
        )
    if df.empty:
        raise InputContractError(f"{path.name}: has a header but no data rows")
    return df


def parse_dates(values: pd.Series, layouts: dict[str, str] = DATE_LAYOUTS) -> pd.Series:
    """Parse text dates with one format per shape, so pandas never guesses whether 01-04-2026
    is January 4 or April 1. An unknown shape, or an impossible date like 02/30/2026, gives NaT."""
    text = values.astype(str).str.strip()
    shapes = text.str.replace(r"\d", "9", regex=True)
    parsed = pd.Series(pd.NaT, index=values.index, dtype="datetime64[ns]")
    for shape, fmt in layouts.items():
        match = shapes == shape
        if match.any():
            parsed[match] = pd.to_datetime(text[match], format=fmt, errors="coerce")
    return parsed


def parse_amounts(values: pd.Series) -> pd.Series:
    """Parse money such as "$1,185.40" to a float rounded to cents. Anything else gives NaN."""
    text = values.astype(str).str.strip().str.replace(r"[$,]", "", regex=True)
    return pd.to_numeric(text, errors="coerce").round(2)


# ---------------------------------------------------------------- cleaning


def clean_transactions(raw: pd.DataFrame, as_of: date) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (clean sales and returns, excluded rows with a reason)."""
    dates = parse_dates(raw["transaction_date"])
    quantity = pd.to_numeric(raw["quantity"], errors="coerce")
    unit_price = pd.to_numeric(raw["unit_price"], errors="coerce")
    amount = parse_amounts(raw["total_amount"])

    reason = _first_reason(
        raw.index,
        [
            ("exact_duplicate", raw.duplicated(keep="first")),
            ("missing_key", raw[["transaction_id", "store_id", "product_id"]].isna().any(axis=1)),
            ("bad_date", dates.isna()),
            ("bad_number", quantity.isna() | unit_price.isna() | amount.isna()),
            ("after_extract_date", dates.dt.normalize() > pd.Timestamp(as_of)),
            ("zero_quantity", quantity == 0),
            ("sign_mismatch", (quantity < 0) != (amount < 0)),
        ],
    )
    # Same transaction_id on rows that are not exact copies: we cannot tell which one
    # is right, so hold all of them for the client instead of picking a winner.
    open_ids = raw["transaction_id"].where(reason.isna())
    reason = reason.mask(open_ids.notna() & open_ids.duplicated(keep=False), "duplicate_transaction_id")

    keep = reason.isna()
    clean = pd.DataFrame(
        {
            "transaction_id": raw["transaction_id"],
            "transaction_date": dates,
            "store_id": raw["store_id"],
            "product_id": raw["product_id"],
            "customer_id": raw["customer_id"],  # NaN means a guest sale
            "quantity": quantity,
            "unit_price": unit_price,
            "total_amount": amount,
        }
    )[keep].copy()
    clean["quantity"] = clean["quantity"].astype(int)
    clean["is_return"] = clean["quantity"] < 0
    # Positive when the customer paid less than quantity x unit_price. "+ 0.0" turns -0.0 into 0.0.
    clean["discount_amount"] = (clean["quantity"] * clean["unit_price"] - clean["total_amount"]).round(2) + 0.0

    return clean, _excluded(raw, reason, "transactions.csv", "transaction_id", amount)


def clean_stores(
    raw: pd.DataFrame, fill_region_from_state: bool = FILL_REGION_FROM_STATE
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (one row per store, excluded rows). The first row wins when a store_id repeats.

    region_source is "file", "filled from state" (US Census region, see config.py) or "none".
    """
    reason = _first_reason(
        raw.index,
        [
            ("exact_duplicate", raw.duplicated(keep="first")),
            ("missing_key", raw["store_id"].isna()),
            ("duplicate_store_id", raw["store_id"].duplicated(keep="first")),
        ],
    )
    clean = raw[reason.isna()].copy()
    blank = clean["region"].isna()
    if fill_region_from_state:
        clean["region"] = clean["region"].fillna(clean["state"].map(STATE_REGION))
    clean["region_source"] = "file"
    clean.loc[blank, "region_source"] = "filled from state"
    clean.loc[clean["region"].isna(), "region_source"] = "none"
    clean["region"] = clean["region"].fillna("Unknown")
    clean["zip_is_valid"] = clean["zip_code"].str.fullmatch(r"\d{5}", na=False)
    clean["opened_date"] = parse_dates(clean["opened_date"])
    return clean, _excluded(raw, reason, "stores.csv", "store_id")


def clean_products(raw: pd.DataFrame, sales: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return (one row per product, every price row on file, excluded rows).

    When the catalog lists one product at two prices, both rows go to the price list and the
    product keeps the price that was charged most often in `sales`. A catalog price of zero
    or less becomes unknown (NaN).
    """
    price = pd.to_numeric(raw["unit_price"], errors="coerce")
    charged = sales.groupby(["product_id", "unit_price"]).size()
    times_charged = pd.Series(
        [int(charged.get((pid, p), 0)) for pid, p in zip(raw["product_id"], price, strict=True)], index=raw.index
    )

    reason = _first_reason(
        raw.index,
        [
            ("exact_duplicate", raw.duplicated(keep="first")),
            ("missing_key", raw["product_id"].isna()),
        ],
    )
    on_file = raw[reason.isna()]
    prices = pd.DataFrame(
        {
            "source_line": on_file.index + 2,
            "product_id": on_file["product_id"],
            "list_price": price.where(price > 0)[on_file.index],
            "times_charged": times_charged[on_file.index],
        }
    )
    # One row per product: the price charged most often wins; a tie keeps the first row in the file.
    keep = (
        prices.sort_values(["product_id", "times_charged"], ascending=[True, False], kind="stable")
        .drop_duplicates("product_id")
        .index
    )
    clean = raw.loc[keep].sort_index().copy()
    clean["unit_price"] = price[clean.index]
    clean["category"] = clean["category"].fillna("Unknown")  # labeled, not guessed (README, supplier pattern)
    clean["list_price"] = clean["unit_price"].where(clean["unit_price"] > 0)

    prices_on_file: dict[str, set] = {}
    for pid, p in zip(on_file["product_id"], price[on_file.index], strict=True):
        if pd.notna(p):
            prices_on_file.setdefault(pid, set()).add(p)
    notes = []
    for pid, kept, n in zip(clean["product_id"], clean["unit_price"], times_charged[clean.index], strict=True):
        others = sorted(prices_on_file.get(pid, set()) - {kept})
        if pd.isna(kept):
            notes.append("catalog price is not a number; treated as unknown")
        elif kept <= 0:
            notes.append(f"catalog price is {kept:.2f}; treated as unknown")
        elif others:
            listed = ", ".join(f"{o:.2f}" for o in others)
            notes.append(f"catalog also lists {listed}; kept {kept:.2f}, the price on {n} loaded transactions")
        else:
            notes.append(None)
    clean["price_note"] = notes
    return clean, prices.reset_index(drop=True), _excluded(raw, reason, "products.csv", "product_id")


# ---------------------------------------------------------------- helpers


def _first_reason(index: pd.Index, checks: list[tuple[str, pd.Series]]) -> pd.Series:
    """For each row, the name of the first check it fails, or NA when it passes them all."""
    reason = pd.Series(pd.NA, index=index, dtype="object")
    for name, failed in checks:
        reason = reason.mask(reason.isna() & failed.fillna(False).astype(bool), name)
    return reason


def _excluded(
    raw: pd.DataFrame, reason: pd.Series, source_file: str, id_col: str, amount: pd.Series | None = None
) -> pd.DataFrame:
    """Excluded rows in the shape of the excluded_rows table. source_line counts the header as line 1."""
    rows = raw[reason.notna()]
    values = rows.astype(object).where(rows.notna(), "").astype(str)
    return pd.DataFrame(
        {
            "source_file": source_file,
            "source_line": rows.index + 2,
            "record_id": rows[id_col],
            "reason": reason[rows.index],
            "total_amount": amount[rows.index] if amount is not None else float("nan"),
            "raw_values": values.agg(",".join, axis=1) if len(rows) else pd.Series(dtype=str),
        }
    )
