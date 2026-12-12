"""Tests for the cleaning transformations, each against a small known input."""

from datetime import date

import pandas as pd
import pytest

from cleaner import (
    InputContractError,
    clean_products,
    clean_stores,
    clean_transactions,
    parse_amounts,
    parse_dates,
    read_raw,
)

EXTRACT_DATE = date(2026, 6, 2)
SALES_COLUMNS = [
    "transaction_id",
    "transaction_date",
    "store_id",
    "product_id",
    "customer_id",
    "quantity",
    "unit_price",
    "total_amount",
]


def test_parse_dates_reads_each_pattern_one_way():
    raw = pd.Series(["2026-05-30", "04/12/2026", "01-04-2026", "12-03-2026", "13/01/2026", "2026/05/30", None])
    parsed = parse_dates(raw)

    # Slashes are month first, dashes are day first. Guessing would turn 12-03-2026 into
    # December 3, a date after the extract was even pulled.
    assert parsed[:4].dt.strftime("%Y-%m-%d").tolist() == ["2026-05-30", "2026-04-12", "2026-04-01", "2026-03-12"]
    # Month 13, an unknown layout and a missing value are left as NaT, never guessed.
    assert parsed[4:].isna().all()


def test_parse_amounts_strips_dollar_signs_and_commas():
    parsed = parse_amounts(pd.Series(["$615.85", "-152.96", "0", "$1,185.40", "abc", None]))

    assert parsed[:4].tolist() == [615.85, -152.96, 0.0, 1185.40]
    assert parsed[4:].isna().all()


def test_read_raw_keeps_zip_codes_and_ids_as_text(tmp_path):
    path = tmp_path / "stores.csv"
    path.write_text(
        "store_id,store_name,city,state,zip_code,region,opened_date\nS003,Eastview Mall,Victor,NY,0938,Northeast,2015-03-01\n"
    )
    df = read_raw(path)

    assert df.loc[0, "zip_code"] == "0938"  # default parsing would give the number 938
    assert df.loc[0, "store_id"] == "S003"


def test_read_raw_stops_on_a_renamed_or_extra_column(tmp_path):
    # The run stops before anything is written and names the columns, instead of a KeyError later.
    path = tmp_path / "stores.csv"
    path.write_text("store_id,store_name,city,state,zip,region,opened_date,manager\n")

    with pytest.raises(InputContractError, match="missing: zip_code; unexpected: zip, manager"):
        read_raw(path)

    path.write_text("")  # an empty file is a bad input too, not a crash
    with pytest.raises(InputContractError, match="cannot be read as CSV"):
        read_raw(path)

    path.write_text("store_id,store_name,city,state,zip_code,region,opened_date\n")  # a header and nothing else
    with pytest.raises(InputContractError, match="no data rows"):
        read_raw(path)


def test_clean_transactions_routes_every_row_with_one_reason():
    raw = pd.DataFrame(
        [
            ["T1", "2026-05-01", "S1", "P1", "C1", 2, 10.0, "20.0"],  # good sale
            ["T1", "2026-05-01", "S1", "P1", "C1", 2, 10.0, "20.0"],  # exact copy of T1
            ["T2", "05/02/2026", "S1", "P1", None, 1, 10.0, "$10.00"],  # guest, US date, $ amount
            ["T3", "2026-05-03", "S1", "P1", "C1", -2, 10.0, "-20.0"],  # return
            ["T4", "2026-05-04", "S1", "P1", "C2", 3, 10.0, "27.0"],  # charged 3.00 under list
            ["T5", "2026-06-10", "S1", "P1", "C1", 1, 10.0, "10.0"],  # after the extract date
            ["T6", "2026-05-05", "S1", "P1", "C1", 0, 10.0, "0"],  # zero quantity
            ["T7", "2026-05-06", "S1", "P1", "C1", 1, 10.0, "10.0"],  # same ID as the next row
            ["T7", "2026-05-06", "S1", "P1", "C1", 1, 10.0, "12.0"],  # but a different amount
        ],
        columns=SALES_COLUMNS,
    )
    clean, excluded = clean_transactions(raw, EXTRACT_DATE)

    assert len(clean) + len(excluded) == len(raw)
    assert clean["transaction_id"].tolist() == ["T1", "T2", "T3", "T4"]
    # source_line is the CSV line: the header is line 1, so the first data row is line 2.
    assert list(zip(excluded["source_line"], excluded["reason"], strict=True)) == [
        (3, "exact_duplicate"),
        (7, "after_extract_date"),
        (8, "zero_quantity"),
        (9, "duplicate_transaction_id"),
        (10, "duplicate_transaction_id"),
    ]

    by_id = clean.set_index("transaction_id")
    assert by_id.loc["T2", "transaction_date"] == pd.Timestamp("2026-05-02")
    assert by_id.loc["T2", "total_amount"] == 10.0
    assert pd.isna(by_id.loc["T2", "customer_id"])
    assert bool(by_id.loc["T3", "is_return"]) and by_id.loc["T3", "total_amount"] == -20.0
    assert by_id.loc["T4", "discount_amount"] == 3.0
    assert by_id.loc["T1", "discount_amount"] == 0.0
    assert excluded.loc[excluded["reason"] == "after_extract_date", "total_amount"].tolist() == [10.0]


def test_a_sale_dated_on_the_extract_date_loads_and_the_next_day_does_not():
    raw = pd.DataFrame(
        [
            ["T1", "06/02/2026", "S1", "P1", "C1", 1, 10.0, "10.0"],  # Jun 2, the extract date itself
            ["T2", "03-06-2026", "S1", "P1", "C1", 1, 10.0, "10.0"],  # Jun 3, day first
        ],
        columns=SALES_COLUMNS,
    )
    clean, excluded = clean_transactions(raw, EXTRACT_DATE)

    assert clean["transaction_id"].tolist() == ["T1"]
    assert list(zip(excluded["record_id"], excluded["reason"], strict=True)) == [("T2", "after_extract_date")]


def test_clean_products_keeps_every_price_and_lists_the_one_charged_in_sales():
    raw = pd.DataFrame(
        {
            "product_id": ["P5", "P5", "P7", "P7", "P9"],
            "product_name": ["Five", "Five", "Seven", "Seven", "Nine"],
            "category": ["Office", "Office", None, None, "Apparel"],
            "unit_price": [150.11, 141.61, 20.0, 20.0, 0.0],
            "supplier_id": ["SUP5", "SUP5", "SUP2", "SUP2", "SUP2"],
        }
    )
    sales = pd.DataFrame({"product_id": ["P5", "P5", "P9"], "unit_price": [141.61, 141.61, 195.34]})
    clean, prices, excluded = clean_products(raw, sales)
    by_id = clean.set_index("product_id")

    assert by_id.loc["P5", "list_price"] == 141.61  # the price on the sales, not the first row
    assert "150.11" in by_id.loc["P5", "price_note"]
    assert by_id.loc["P7", "category"] == "Unknown"  # no category in the file
    assert pd.isna(by_id.loc["P9", "list_price"])  # a 0.00 catalog price is not a real price
    # Both P5 prices stay on file with how often each was charged; only the exact copy is excluded.
    p5 = prices[prices["product_id"] == "P5"]
    assert list(zip(p5["source_line"], p5["list_price"], p5["times_charged"], strict=True)) == [
        (2, 150.11, 0),
        (3, 141.61, 2),
    ]
    assert list(zip(excluded["record_id"], excluded["reason"], strict=True)) == [("P7", "exact_duplicate")]


def test_clean_stores_keeps_first_row_per_store_and_fills_region_from_state():
    raw = pd.DataFrame(
        {
            "store_id": ["S003", "S007", "S007", "S013"],
            "store_name": ["Greece Ridge Center", "Downtown Rochester", "Rochester Downtown", "Cascade Station"],
            "city": ["Greece", "Rochester", "Rochester", "Portland"],
            "state": ["NY", "NY", "NY", "OR"],
            "zip_code": ["0938", "14604", "14604", "97220"],
            "region": ["Northeast", "Northeast", "Northeast", None],
            "opened_date": ["2012-06-20", "2006-01-22", "2006-01-22", "2019-05-14"],
        }
    )
    clean, excluded = clean_stores(raw)
    by_id = clean.set_index("store_id")

    assert len(clean) == 3
    assert by_id.loc["S007", "store_name"] == "Downtown Rochester"
    assert (by_id.loc["S013", "region"], by_id.loc["S013", "region_source"]) == ("West", "filled from state")
    assert (by_id.loc["S003", "region"], by_id.loc["S003", "region_source"]) == ("Northeast", "file")
    assert by_id.loc["S003", "zip_code"] == "0938" and not by_id.loc["S003", "zip_is_valid"]
    assert excluded["reason"].tolist() == ["duplicate_store_id"]

    # The switch in config.py: with the fill off, Oregon stays Unknown.
    unfilled = clean_stores(raw, fill_region_from_state=False)[0].set_index("store_id")
    assert (unfilled.loc["S013", "region"], unfilled.loc["S013", "region_source"]) == ("Unknown", "none")
