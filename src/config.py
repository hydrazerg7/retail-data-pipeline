"""Pipeline settings. Every path, date, rule and threshold the pipeline uses is set here."""

from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
OUTPUT_DIR = ROOT / "output"

# The day the client pulled this extract. "Future" means after this date, not after
# whatever day someone runs the pipeline. See README, "Reference date".
EXTRACT_DATE = date(2026, 6, 2)

Q1_WINDOW_DAYS = 30  # Q1 looks at the last 30 days of data, both ends included
RETURN_RATE_FLAG = 0.10  # Q3 flags stores whose return rate is above 10%

# Read these as text so IDs and zip codes keep their leading zeros ("0938" must not become 938).
TEXT_COLUMNS = ["transaction_id", "store_id", "product_id", "customer_id", "supplier_id", "zip_code"]

# The columns each source file must have, in any order. A missing, renamed or extra column, or a file
# that is not readable CSV or has no data rows, stops the run before anything is written (exit code 2)
# and says why, instead of a KeyError deep in the cleaning or a new column nobody looked at.
EXPECTED_COLUMNS = {
    "transactions.csv": [
        "transaction_id",
        "transaction_date",
        "store_id",
        "product_id",
        "customer_id",
        "quantity",
        "unit_price",
        "total_amount",
    ],
    "stores.csv": ["store_id", "store_name", "city", "state", "zip_code", "region", "opened_date"],
    "products.csv": ["product_id", "product_name", "category", "unit_price", "supplier_id"],
}

# One format per date shape (each digit written as 9). In this extract slashes are month first
# and dashes are day first; the profile's day_month_order counts show why.
DATE_LAYOUTS = {
    "9999-99-99": "%Y-%m-%d",
    "99/99/9999": "%m/%d/%Y",
    "99-99-9999": "%d-%m-%Y",
}

# A store with no region in stores.csv gets the US Census region of its state, and
# dim_store.region_source says so. Set to False to leave those stores in region "Unknown".
FILL_REGION_FROM_STATE = True
CENSUS_REGIONS = {
    "Northeast": "CT ME MA NH RI VT NJ NY PA",
    "Midwest": "IL IN MI OH WI IA KS MN MO NE ND SD",
    "South": "DE DC FL GA MD NC SC VA WV AL KY MS TN AR LA OK TX",
    "West": "AZ CO ID MT NV NM UT WY AK CA HI OR WA",
}
STATE_REGION = {state: region for region, states in CENSUS_REGIONS.items() for state in states.split()}
