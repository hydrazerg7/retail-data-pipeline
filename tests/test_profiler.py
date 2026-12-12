"""Tests for profiler.profile."""

from datetime import date

import pandas as pd

from profiler import profile

LAYOUTS = {"9999-99-99": "%Y-%m-%d", "99/99/9999": "%m/%d/%Y", "99-99-9999": "%d-%m-%Y"}


def test_counts_nulls_duplicates_and_numeric_stats():
    df = pd.DataFrame(
        {
            "id": ["A1", "A2", "A2", None],
            "qty": [2, -1, -1, 0],
            "price": [10.0, None, None, 4.5],
        }
    )
    result = profile(df, "sample", as_of=date(2026, 6, 2))

    assert (result["row_count"], result["column_count"]) == (4, 3)
    assert result["duplicate_row_count"] == 1  # the two A2 rows are identical
    assert result["columns"]["id"]["null_count"] == 1
    assert result["columns"]["id"]["null_pct"] == 25.0
    qty = result["columns"]["qty"]
    assert (qty["min"], qty["max"], qty["mean"]) == (-1, 2, 0.0)
    assert (qty["zero_count"], qty["negative_count"]) == (1, 2)
    price = result["columns"]["price"]
    assert (price["null_pct"], price["mean"]) == (50.0, 7.25)  # nulls are left out of the mean


def test_empty_dataframe_does_not_divide_by_zero():
    df = pd.DataFrame({"amount": pd.Series(dtype="float64"), "name": pd.Series(dtype="object")})
    result = profile(df, "empty")

    assert result["row_count"] == 0
    assert result["duplicate_row_count"] == 0
    assert result["columns"]["amount"]["null_pct"] == 0.0
    assert result["columns"]["amount"]["min"] is None
    assert result["columns"]["name"]["min_length"] is None
    assert profile(pd.DataFrame(), "no columns")["column_count"] == 0


def test_all_null_column_is_100_pct_null_with_no_stats():
    df = pd.DataFrame({"x": [1, 2, 3], "empty": [None, None, None]})
    col = profile(df, "nulls")["columns"]["empty"]

    assert (col["null_count"], col["null_pct"], col["distinct_count"]) == (3, 100.0, 0)
    assert col["value_patterns"] == {}
    assert "as_dates" not in col and "as_numbers" not in col


def test_text_dates_report_shapes_and_parse_only_the_layouts_given():
    df = pd.DataFrame({"sold_on": ["2026-05-30", "04/12/2026", "01-04-2026", "25-04-2026", "2026-06-18", None]})

    # On its own the profiler assumes no day and month order: it parses ISO dates only and
    # counts which of the other dates only one order can read.
    alone = profile(df, "dates")["columns"]["sold_on"]["as_dates"]
    assert alone["shapes"] == {"9999-99-99": 2, "99/99/9999": 1, "99-99-9999": 2}
    assert alone["day_month_order"]["99-99-9999"] == {
        "month_first_only": 0,
        "day_first_only": 1,
        "either_way": 1,
        "neither": 0,
    }
    assert (alone["unparsed"], alone["min_date"]) == (3, "2026-05-30")

    # With layouts, 01-04-2026 reads day first (April 1), and future counts use both reference dates.
    col = profile(df, "dates", as_of=date(2026, 6, 2), date_layouts=LAYOUTS)["columns"]["sold_on"]["as_dates"]
    assert (col["unparsed"], col["min_date"], col["max_date"]) == (0, "2026-04-01", "2026-06-18")
    assert (col["future_count_vs_as_of"], col["future_count_vs_today"]) == (1, 0)  # today: any day after Jun 18, 2026
    # A date on as_of itself is not in the future.
    on_the_day = profile(df, "dates", as_of=date(2026, 6, 18), date_layouts=LAYOUTS)["columns"]["sold_on"]
    assert on_the_day["as_dates"]["future_count_vs_as_of"] == 0


def test_value_patterns_expose_text_amounts_and_short_zips():
    df = pd.DataFrame(
        {
            "total_amount": ["615.85", "$615.85", "-152.96", "0"],
            "zip_code": ["14564", "0938", "97220", "10941"],
        }
    )
    cols = profile(df, "patterns")["columns"]

    assert cols["total_amount"]["value_patterns"] == {"9.9": 1, "$9.9": 1, "-9.9": 1, "9": 1}
    # Text amounts still get number stats once "$" is removed. Zip codes have no "$", so they stay text.
    amounts = cols["total_amount"]["as_numbers"]
    assert (amounts["min"], amounts["max"], amounts["zero_count"], amounts["negative_count"]) == (-152.96, 615.85, 1, 1)
    assert amounts["values_with_dollar_or_comma"] == 1
    assert (cols["zip_code"]["min_length"], cols["zip_code"]["max_length"]) == (4, 5)
    assert "as_numbers" not in cols["zip_code"]
