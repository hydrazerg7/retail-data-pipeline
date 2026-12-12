"""Data profiling: a quality summary for any DataFrame.

profile() carries no rules about this client's data. For dates stored as text it reports the
shapes it finds and how many values only one day and month order can read; the caller passes
the layouts to parse them with.
"""

from __future__ import annotations

import re
from datetime import date

import pandas as pd
from pandas.api import types

SHARE = 0.8  # text is also profiled as numbers or as dates when at least 80% of its values qualify
TOP_PATTERNS = 5
ISO_ONLY = {"9999-99-99": "%Y-%m-%d"}  # the one layout with no day or month question
DATE_LIKE = r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4}"


def profile(df: pd.DataFrame, name: str, as_of: date | None = None, date_layouts: dict[str, str] | None = None) -> dict:
    """Return a JSON-ready quality summary of df.

    Future dates are counted against today, as the spec asks, and against as_of (the pipeline
    passes the extract date, config.EXTRACT_DATE). date_layouts maps a date shape such as
    "99/99/9999" to a strptime format. Without it only ISO dates are parsed.
    """
    refs = {"today": date.today(), "as_of": as_of or date.today()}
    layouts = date_layouts or ISO_ONLY
    rows = len(df)
    return {
        "name": name,
        "row_count": rows,
        "column_count": df.shape[1],
        "duplicate_row_count": int(df.duplicated().sum()) if rows and df.shape[1] else 0,
        "future_dates_counted_against": {k: v.isoformat() for k, v in refs.items()},
        "columns": {str(col): _profile_column(df[col], rows, refs, layouts) for col in df.columns},
    }


def _profile_column(s: pd.Series, rows: int, refs: dict, layouts: dict) -> dict:
    nulls = int(s.isna().sum())
    info = {
        "dtype": str(s.dtype),
        "null_count": nulls,
        "null_pct": round(100 * nulls / rows, 2) if rows else 0.0,
        "distinct_count": int(s.nunique()),
    }
    values = s.dropna()
    if types.is_bool_dtype(s):
        return info
    if types.is_numeric_dtype(s):
        info.update(_numeric_stats(values))
    elif types.is_datetime64_any_dtype(s):
        info.update(_date_stats(values, refs))
    else:
        text = values.astype(str).str.strip()
        lengths = text.str.len()
        info["min_length"] = int(lengths.min()) if len(text) else None
        info["max_length"] = int(lengths.max()) if len(text) else None
        info["value_patterns"] = {k: int(v) for k, v in text.map(_shape).value_counts().head(TOP_PATTERNS).items()}
        if len(text):
            info.update(_text_as_numbers(text))
            info.update(_text_as_dates(text, refs, layouts))
    return info


def _numeric_stats(values: pd.Series) -> dict:
    if values.empty:
        return {"min": None, "max": None, "mean": None, "zero_count": 0, "negative_count": 0}
    return {
        "min": _native(values.min()),
        "max": _native(values.max()),
        "mean": round(float(values.mean()), 4),
        "zero_count": int((values == 0).sum()),
        "negative_count": int((values < 0).sum()),
    }


def _text_as_numbers(text: pd.Series) -> dict:
    """Number stats for text that is numeric once $ signs and commas are removed, like "$1,185.40"."""
    symbols = text.str.contains(r"[$,]")
    numbers = pd.to_numeric(text.str.replace(r"[$,]", "", regex=True), errors="coerce")
    if not symbols.any() or numbers.notna().mean() < SHARE:
        return {}
    return {
        "as_numbers": {
            **_numeric_stats(numbers.dropna()),
            "values_with_dollar_or_comma": int(symbols.sum()),
            "not_numbers": int(numbers.isna().sum()),
        }
    }


def _text_as_dates(text: pd.Series, refs: dict, layouts: dict) -> dict:
    """Date stats for text that mostly looks like dates. Only the shapes in `layouts` are parsed."""
    looks = text.str.fullmatch(DATE_LIKE)
    if looks.mean() < SHARE:
        return {}
    shapes = text.str.replace(r"\d", "9", regex=True)
    parsed = pd.Series(pd.NaT, index=text.index, dtype="datetime64[ns]")
    for shape, fmt in layouts.items():
        match = shapes == shape
        if match.any():
            parsed[match] = pd.to_datetime(text[match], format=fmt, errors="coerce")
    return {
        "as_dates": {
            "shapes": {k: int(v) for k, v in shapes[looks].value_counts().items()},
            "day_month_order": _day_month_order(text[looks], shapes[looks]),
            "unparsed": int(parsed.isna().sum()),
            **_date_stats(parsed.dropna(), refs),
        }
    }


def _day_month_order(text: pd.Series, shapes: pd.Series) -> dict:
    """For dates written 99?99?9999: how many only month first can read, only day first, or either."""
    out = {}
    for shape in sorted(shapes[shapes.str.fullmatch(r"99\D99\D9999")].unique()):
        first = text[shapes == shape].str[:2].astype(int)
        second = text[shapes == shape].str[3:5].astype(int)
        out[shape] = {
            "month_first_only": int(((first <= 12) & (second > 12)).sum()),
            "day_first_only": int(((first > 12) & (second <= 12)).sum()),
            "either_way": int(((first <= 12) & (second <= 12)).sum()),
            "neither": int(((first > 12) & (second > 12)).sum()),
        }
    return out


def _date_stats(dates: pd.Series, refs: dict) -> dict:
    if dates.empty:
        return {"min_date": None, "max_date": None, "future_count_vs_today": 0, "future_count_vs_as_of": 0}
    day = dates.dt.normalize()
    return {
        "min_date": dates.min().date().isoformat(),
        "max_date": dates.max().date().isoformat(),
        "future_count_vs_today": int((day > pd.Timestamp(refs["today"])).sum()),
        "future_count_vs_as_of": int((day > pd.Timestamp(refs["as_of"])).sum()),
    }


def _native(x):
    """numpy scalar -> plain Python number, so json can write it."""
    return x.item() if hasattr(x, "item") else x


def _shape(value: str) -> str:
    """Reduce a value to its shape: digit runs become 9, letter runs become A. "$615.85" -> "$9.9"."""
    return re.sub(r"[A-Za-z]+", "A", re.sub(r"\d+", "9", value))
