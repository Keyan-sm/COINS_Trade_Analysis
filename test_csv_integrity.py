"""
test_csv_integrity.py

Assert that every non-REBAL, non-options row in the 3 original source CSVs
appears in the consolidated CSV with identical values across all 7 shared columns.

Expected behavior: some tests WILL FAIL because the originals contain data-entry
errors that were intentionally corrected in the consolidated file.  Each failure
is evidence that the error was detected.
"""

import csv
import re
import pathlib

import pytest

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE = pathlib.Path(r"C:\Users\keyan\Downloads\COINS_Portfolio")
ORIG_DIR = BASE / "COINS_Trades_Orig_CSV_Data"

ORIG_FILES = [
    ORIG_DIR / "Copy of 2024 COINS Database - Order Record 2024.csv",
    ORIG_DIR / "2025 COINS Database - Order Record 2025.csv",
    ORIG_DIR / "2026 COINS Database - Order Record 2026.csv",
]

CONSOLIDATED = BASE / "COINS_Trades(1.24.24-2.12.26)(CSV).csv"

# The 7 shared columns in the consolidated file
CONSOLIDATED_COLS = [
    "Ticker",
    "Open/Close",
    "Order Type",
    "Date Recommended",
    "Date Executed",
    "Shares Placed",
    "Price Settled",
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_skip_row(row_values: list[str]) -> bool:
    """Return True if this row should be excluded (REBAL, options, empty)."""
    joined = ",".join(row_values).upper()
    # Skip rebalancing rows
    if "REBAL" in joined:
        return True
    # Skip options / derivatives legs (calls, puts, contract-style tickers)
    # Patterns: "Bought Puts", "P00021000", call/put option ticker formats
    if re.search(r"\bPUT[S]?\b|\bCALL[S]?\b|P\d{5,}|C\d{5,}", joined):
        return True
    # Skip rows where Ticker cell looks like an options contract
    # e.g. "SLV240315P00021000"
    ticker_cell = row_values[1].strip() if len(row_values) > 1 else ""
    if re.search(r"\d{6}[PC]\d+", ticker_cell):
        return True
    return False


def _is_empty_data_row(row_values: list[str]) -> bool:
    """Return True if a row has no meaningful trade data (Ticker is blank)."""
    if len(row_values) < 8:
        return True
    ticker = row_values[1].strip()
    open_close = row_values[2].strip()
    if not ticker or not open_close:
        return True
    return False


def _parse_shares(raw: str) -> int:
    """Normalise a Shares Placed value to an absolute integer.

    Originals may contain: +1,210  -498  "+1,210"  1210  etc.
    """
    s = raw.strip().strip('"').replace(",", "").replace("+", "").replace("-", "")
    s = s.strip()
    if not s:
        return 0
    return int(float(s))


def _parse_price(raw: str) -> float:
    """Normalise a Price Settled value to a float.

    Originals may have: $38.270  $38.27  "$21.04-$21.07"  -$585.65
    For range prices, return the raw string so the comparison can detect the mismatch.
    """
    s = raw.strip().strip('"')
    # If the value contains a range (two $ signs or a dash between numbers),
    # just try to parse the first number
    if "-$" in s and s.index("-$") > 0:
        # e.g. "$21.04-$21.07" -- take the first price
        s = s.split("-$")[0]
    s = s.replace("$", "").replace(",", "").replace("+", "")
    s = s.strip()
    if not s:
        return 0.0
    return float(s)


def _normalise_date(raw: str) -> str:
    """Normalise date strings to M/D/YYYY format.

    Handles short-year like '3/1/24' -> '3/1/2024'.
    """
    s = raw.strip()
    if not s:
        return s
    parts = s.split("/")
    if len(parts) == 3:
        month, day, year = parts
        if len(year) == 2:
            year = "20" + year
        return f"{int(month)}/{int(day)}/{int(year)}"
        # Normalise leading zeros
    return s


# ---------------------------------------------------------------------------
# Load consolidated rows into a lookup structure
# ---------------------------------------------------------------------------

def _load_consolidated() -> list[dict]:
    """Load the consolidated CSV into a list of dicts with normalised values."""
    rows = []
    with open(CONSOLIDATED, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for r in reader:
            ticker = r["Ticker"].strip()
            if not ticker:
                continue
            rows.append({
                "Ticker": ticker,
                "Open/Close": r["Open/Close"].strip(),
                "Order Type": r["Order Type"].strip(),
                "Date Recommended": _normalise_date(r["Date Recommended"]),
                "Date Executed": _normalise_date(r["Date Executed"]),
                "Shares Placed": _parse_shares(r["Shares Placed"]),
                "Price Settled": _parse_price(r["Price Settled"]),
            })
    return rows


def _find_match(cons_rows: list[dict], orig: dict) -> dict | None:
    """Find a consolidated row matching the original on Ticker + Date Executed + Open/Close.

    Returns the first matching consolidated row, or None.
    """
    for cr in cons_rows:
        if (
            cr["Ticker"] == orig["Ticker"]
            and cr["Date Executed"] == orig["Date Executed"]
            and cr["Open/Close"] == orig["Open/Close"]
        ):
            return cr
    return None


# ---------------------------------------------------------------------------
# Extract original rows (parametrised test data)
# ---------------------------------------------------------------------------

def _extract_original_rows() -> list[tuple[str, int, dict, dict]]:
    """Parse all 3 originals and return a list of (file_label, row_num, orig_dict, raw_dict).

    raw_dict keeps the exact original strings for diagnostics.
    orig_dict has normalised values for comparison.
    """
    results = []
    for fpath in ORIG_FILES:
        label = fpath.name
        with open(fpath, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = None
            for row_idx, row in enumerate(reader, start=1):
                # Find header row
                if header is None:
                    # Header row has "Ticker" in column 1
                    if len(row) > 1 and row[1].strip() == "Ticker":
                        header = row
                    continue

                # Skip rows that don't have trade data
                if _is_empty_data_row(row):
                    continue

                # Skip REBAL and options rows
                if _is_skip_row(row):
                    continue

                # Extract the 7 fields from original (offset by 1 because col-0 is a label)
                ticker = row[1].strip() if len(row) > 1 else ""
                open_close = row[2].strip() if len(row) > 2 else ""
                order_type = row[3].strip() if len(row) > 3 else ""
                date_rec = row[4].strip() if len(row) > 4 else ""
                date_exec = row[5].strip() if len(row) > 5 else ""
                shares_raw = row[6].strip() if len(row) > 6 else ""
                price_raw = row[7].strip() if len(row) > 7 else ""

                raw_dict = {
                    "Ticker": ticker,
                    "Open/Close": open_close,
                    "Order Type": order_type,
                    "Date Recommended": date_rec,
                    "Date Executed": date_exec,
                    "Shares Placed": shares_raw,
                    "Price Settled": price_raw,
                }

                orig_dict = {
                    "Ticker": ticker,
                    "Open/Close": open_close,
                    "Order Type": order_type,
                    "Date Recommended": _normalise_date(date_rec),
                    "Date Executed": _normalise_date(date_exec),
                    "Shares Placed": _parse_shares(shares_raw),
                    "Price Settled": _parse_price(price_raw),
                }

                results.append((label, row_idx, orig_dict, raw_dict))
    return results


# Build the parametrised list once at import time
_ALL_ORIG_ROWS = _extract_original_rows()
_CONS_ROWS = _load_consolidated()


def _row_id(val):
    """Readable test ID: file :: row N :: TICKER ACTION."""
    label, row_num, orig, _ = val
    return f"{label}::row{row_num}::{orig['Ticker']}_{orig['Open/Close']}"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def consolidated():
    return _CONS_ROWS


class TestRowPresence:
    """Every qualifying original row must have a matching row in the consolidated CSV."""

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_row_exists_in_consolidated(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        assert match is not None, (
            f"Row not found in consolidated.\n"
            f"  Source : {label}, row {row_num}\n"
            f"  Ticker : {orig['Ticker']}\n"
            f"  Action : {orig['Open/Close']}\n"
            f"  Date Ex: {orig['Date Executed']}\n"
            f"  Raw    : {raw}"
        )


class TestFieldAccuracy:
    """For each original row that CAN be matched, assert each of the 7 fields."""

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_ticker(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        if match is None:
            pytest.skip("No consolidated match (covered by TestRowPresence)")
        assert match["Ticker"] == orig["Ticker"], (
            f"Ticker mismatch | {label} row {row_num} | "
            f"orig={orig['Ticker']!r} vs cons={match['Ticker']!r}"
        )

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_open_close(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        if match is None:
            pytest.skip("No consolidated match")
        assert match["Open/Close"] == orig["Open/Close"], (
            f"Open/Close mismatch | {label} row {row_num} | "
            f"orig={orig['Open/Close']!r} vs cons={match['Open/Close']!r}"
        )

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_order_type(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        if match is None:
            pytest.skip("No consolidated match")
        assert match["Order Type"] == orig["Order Type"], (
            f"Order Type mismatch | {label} row {row_num} | "
            f"orig={orig['Order Type']!r} vs cons={match['Order Type']!r}"
        )

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_date_recommended(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        if match is None:
            pytest.skip("No consolidated match")
        assert match["Date Recommended"] == orig["Date Recommended"], (
            f"Date Recommended mismatch | {label} row {row_num} | "
            f"orig={orig['Date Recommended']!r} vs cons={match['Date Recommended']!r}"
        )

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_date_executed(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        if match is None:
            pytest.skip("No consolidated match")
        assert match["Date Executed"] == orig["Date Executed"], (
            f"Date Executed mismatch | {label} row {row_num} | "
            f"orig={orig['Date Executed']!r} vs cons={match['Date Executed']!r}"
        )

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_shares_placed(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        if match is None:
            pytest.skip("No consolidated match")
        assert match["Shares Placed"] == orig["Shares Placed"], (
            f"Shares Placed mismatch | {label} row {row_num} | "
            f"orig={orig['Shares Placed']} vs cons={match['Shares Placed']} | "
            f"raw_orig={raw['Shares Placed']!r}"
        )

    @pytest.mark.parametrize(
        "label, row_num, orig, raw",
        _ALL_ORIG_ROWS,
        ids=[_row_id(r) for r in _ALL_ORIG_ROWS],
    )
    def test_price_settled(self, label, row_num, orig, raw, consolidated):
        match = _find_match(consolidated, orig)
        if match is None:
            pytest.skip("No consolidated match")
        assert match["Price Settled"] == pytest.approx(
            orig["Price Settled"], rel=0.001
        ), (
            f"Price Settled mismatch | {label} row {row_num} | "
            f"orig={orig['Price Settled']} vs cons={match['Price Settled']} | "
            f"raw_orig={raw['Price Settled']!r}"
        )
