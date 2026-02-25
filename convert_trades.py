#!/usr/bin/env python3
"""
convert_trades.py — Convert raw COINS trade CSVs to the parsed format.

All transformation rules are hard-coded. No AI/agentic logic is used.
Every unexpected input raises ValueError immediately — zero silent failures.

Usage:
  python convert_trades.py           # Generate COINS_Trades_Generated.csv
  python convert_trades.py --verify  # Generate + compare against reference CSV
"""

import csv
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE = Path(__file__).parent
SOURCE_DIR = BASE / "COINS_Trades_Orig_CSV_Data"
SOURCE_FILES = [
    SOURCE_DIR / "Copy of 2024 COINS Database - Order Record 2024.csv",
    SOURCE_DIR / "2025 COINS Database - Order Record 2025.csv",
    SOURCE_DIR / "2026 COINS Database - Order Record 2026.csv",
]
OUTPUT_FILE = BASE / "COINS_Trades_Generated.csv"
REFERENCE_FILE = BASE / "COINS_Trades(1.24.24-2.12.26)(CSV).csv"

# ---------------------------------------------------------------------------
# Domain constants
# ---------------------------------------------------------------------------
VALID_TICKERS = frozenset({
    "IAU", "SLV", "CPER", "CORN", "SOYB",
    "USO", "BNO", "UGA", "WEAT", "UNG", "VMFXX", "CANE",
})

VALID_ACTIONS = frozenset({"Open", "Close", "Close (Partial)"})

# Matches option contract symbols like SLV240315P00021000
_OPTION_TICKER_RE = re.compile(r"[A-Z]{2,5}\d{6}[PC]\d+")

# ---------------------------------------------------------------------------
# Hard-coded corrections
#
# DATE_CORRECTIONS
#   Key:   (ticker, action, date_rec_normalized, date_exec_as_in_source_normalized)
#   Value: correct date_exec string (M/D/YYYY)
#
# All six known date errors from the "next steps" audit file plus the
# CPER 4/30 vs 4/20 day-level error found during source-vs-target review.
# ---------------------------------------------------------------------------
DATE_CORRECTIONS: dict[tuple, str] = {
    ("IAU",  "Open",  "1/29/2025", "1/29/2024"): "1/29/2025",
    ("SLV",  "Open",  "1/29/2025", "1/29/2024"): "1/29/2025",
    ("IAU",  "Close", "1/30/2025", "1/30/2024"): "1/30/2025",
    ("SLV",  "Close", "1/30/2025", "1/30/2024"): "1/30/2025",
    ("CPER", "Close", "4/30/2025", "4/20/2025"): "4/30/2025",   # day-level error
    ("UNG",  "Close", "1/9/2026",  "1/9/2025") : "1/9/2026",
}

# PRICE_CORRECTIONS
#   Key:   (ticker, action, date_exec_after_date_correction)
#   Value: final formatted price string (already in $X.XX form)
#
# The SOYB 12/26/2024 close had "$21.04-$21.07" in the source — a price
# range, not a single value. The reference CSV resolved it to $21.05.
# ---------------------------------------------------------------------------
PRICE_CORRECTIONS: dict[tuple, str] = {
    ("SOYB", "Close", "12/26/2024"): "$21.05",
}

HEADER = [
    "Ticker", "Open/Close", "Order Type",
    "Date Recommended", "Date Executed", "Shares Placed", "Price Settled",
]

# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def is_option_leg(col0: str) -> bool:
    """
    Return True if the prefix column indicates this row is an actual option
    contract leg to be excluded from output.

    Excluded patterns (2024 source):
      - "Bought Puts (...)" — option purchase leg (contains "Put")
      - "SLV240315P00021000" — option close leg (matches contract ticker regex)

    NOT excluded:
      - "Delta Hedge" — this labels a regular ETF trade used as a delta hedge;
        the 110 SLV shares are real ETF shares, not an option contract, and the
        reference CSV includes this trade as a normal Open row.
    """
    if "Put" in col0 or "put" in col0:
        return True
    if _OPTION_TICKER_RE.search(col0):
        return True
    return False


def normalize_date(raw: str, source_ref: str) -> str:
    """
    Normalize date string to M/D/YYYY.
    Handles 2-digit years (e.g., "3/1/24" → "3/1/2024").
    Raises ValueError on unexpected format.
    """
    s = raw.strip()
    parts = s.split("/")
    if len(parts) != 3:
        raise ValueError(f"Date not in M/D/YYYY format: {raw!r} [{source_ref}]")
    month, day, year_str = parts
    if len(year_str) == 2:
        year_int = int(year_str)
        if 20 <= year_int <= 99:
            year_str = f"20{year_str}"
        else:
            raise ValueError(
                f"Ambiguous 2-digit year {year_str!r} in {raw!r} [{source_ref}]"
            )
    elif len(year_str) != 4:
        raise ValueError(f"Unexpected year length in {raw!r} [{source_ref}]")
    return f"{month}/{day}/{year_str}"


def _year(date_str: str) -> str:
    """Extract year from a normalized M/D/YYYY date string."""
    return date_str.split("/")[2]


def parse_shares(raw: str, source_ref: str) -> int:
    """
    Parse Shares Placed string to a signed integer.
    Strips whitespace, removes leading '+', removes comma thousands separators.
    Raises ValueError if the result is not a valid integer.
    """
    s = raw.strip().lstrip("+").replace(",", "")
    try:
        return int(s)
    except ValueError:
        raise ValueError(f"Cannot parse shares {raw!r} [{source_ref}]")


def format_shares(val: int) -> str:
    """
    Format integer as comma-separated string with sign.
    Examples:  -1210 → "-1,210"   1210 → "1,210"
               -498  → "-498"      498  → "498"
    No '+' sign on positive values (clean/consistent convention).
    """
    if val < 0:
        return f"-{abs(val):,}"
    return f"{val:,}"


def parse_price(raw: str, source_ref: str) -> str:
    """
    Parse Price Settled string to canonical $X.XX form.
    Rounds to 2 decimal places using ROUND_HALF_UP (financial standard).
    Raises ValueError on unexpected format.
    """
    s = raw.strip()
    if not s.startswith("$"):
        raise ValueError(f"Price missing '$' prefix: {raw!r} [{source_ref}]")
    amount_str = s[1:].replace(",", "")
    # Reject range values (e.g., "$21.04-$21.07") — must be in PRICE_CORRECTIONS
    if "-" in amount_str and not amount_str.startswith("-"):
        raise ValueError(
            f"Price is a range: {raw!r} [{source_ref}] — "
            f"add to PRICE_CORRECTIONS or handle explicitly"
        )
    try:
        d = Decimal(amount_str).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception as exc:
        raise ValueError(f"Cannot parse price {raw!r} [{source_ref}]: {exc}")
    return f"${d}"


# ---------------------------------------------------------------------------
# Core file processor
# ---------------------------------------------------------------------------

def process_file(path: Path) -> list[dict]:
    """
    Read one source CSV and return a list of clean row dicts.

    Column layout (0-indexed):
      0  prefix/marker  (ignored for data; used for option-leg detection)
      1  Ticker
      2  Open/Close
      3  Order Type
      4  Date Recommended
      5  Date Executed
      6  Shares Placed
      7  Price Settled
      8+ extra columns — excluded

    Raises ValueError immediately on any unexpected data.
    """
    rows: list[dict] = []

    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        for lineno, raw_row in enumerate(reader, start=1):
            src = f"{path.name}:L{lineno}"

            # Need at least 8 columns to read through Price Settled
            if len(raw_row) < 8:
                continue

            col0   = raw_row[0].strip()
            ticker = raw_row[1].strip()
            action = raw_row[2].strip()
            order  = raw_row[3].strip()
            d_rec  = raw_row[4].strip()
            d_exec = raw_row[5].strip()
            shares = raw_row[6].strip()
            price  = raw_row[7].strip()

            # ----------------------------------------------------------------
            # Filter 1: ticker must be a known ETF
            # (skips header rows, blank rows, quarter markers, aggregate rows)
            # ----------------------------------------------------------------
            if ticker not in VALID_TICKERS:
                continue

            # ----------------------------------------------------------------
            # Filter 2: action must be Open, Close, or Close (Partial)
            # (excludes REBAL rows and the 12/3/2025 bulk-liquidation rows
            #  that have blank Open/Close fields)
            # ----------------------------------------------------------------
            if action not in VALID_ACTIONS:
                continue

            # ----------------------------------------------------------------
            # Filter 3: option legs (delta-hedge and put/call contract rows)
            # ----------------------------------------------------------------
            if is_option_leg(col0):
                continue

            # ----------------------------------------------------------------
            # Filter 4: dates must be present
            # ----------------------------------------------------------------
            if not d_rec or not d_exec:
                raise ValueError(f"Missing date in valid trade row [{src}]")

            # ----------------------------------------------------------------
            # Filter 5: price must be present and not a spreadsheet error
            # Rows with blank or #REF! price are intentionally excluded
            # (e.g., SOYB/CANE opens entered before price was confirmed).
            # ----------------------------------------------------------------
            if not price or price == "#REF!":
                continue

            # ----------------------------------------------------------------
            # Normalize dates (handles 2-digit years like "3/1/24")
            # ----------------------------------------------------------------
            d_rec  = normalize_date(d_rec,  src)
            d_exec = normalize_date(d_exec, src)

            # ----------------------------------------------------------------
            # Apply hard-coded date corrections
            # ----------------------------------------------------------------
            corr_key = (ticker, action, d_rec, d_exec)
            if corr_key in DATE_CORRECTIONS:
                d_exec = DATE_CORRECTIONS[corr_key]
            elif _year(d_rec) != _year(d_exec):
                # Unexpected year mismatch not listed in DATE_CORRECTIONS
                raise ValueError(
                    f"Unexpected year mismatch: DateRec={d_rec} DateExec={d_exec} "
                    f"for {ticker}/{action} [{src}] — add to DATE_CORRECTIONS"
                )

            # ----------------------------------------------------------------
            # Apply hard-coded price corrections
            # (MUST be checked before parse_price, which rejects range values)
            # ----------------------------------------------------------------
            price_key = (ticker, action, d_exec)
            if price_key in PRICE_CORRECTIONS:
                formatted_price = PRICE_CORRECTIONS[price_key]
            else:
                formatted_price = parse_price(price, src)

            # ----------------------------------------------------------------
            # Parse and format shares
            # ----------------------------------------------------------------
            shares_int       = parse_shares(shares, src)
            formatted_shares = format_shares(shares_int)

            rows.append({
                "Ticker":           ticker,
                "Open/Close":       action,
                "Order Type":       order,
                "Date Recommended": d_rec,
                "Date Executed":    d_exec,
                "Shares Placed":    formatted_shares,
                "Price Settled":    formatted_price,
            })

    return rows


# ---------------------------------------------------------------------------
# Output writer
# ---------------------------------------------------------------------------

def write_output(rows: list[dict], out_path: Path) -> None:
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEADER)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} rows -> {out_path.name}")


# ---------------------------------------------------------------------------
# Verification: compare generated output against the reference CSV
# ---------------------------------------------------------------------------

def verify_against_reference(rows: list[dict], ref_path: Path) -> bool:
    """
    Compare generated rows against the manually-created reference CSV
    field by field. Prints a diff table for every discrepancy.

    Comparison rules:
      Shares Placed — normalize by stripping commas and '+' before comparing.
                      Sign (negative/positive) IS checked.
      Price Settled — compare as Decimal values (ignores trailing zeros).
      All other fields — exact string match after strip().

    Returns True if identical, False if any differences found.
    """
    with open(ref_path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        ref_rows = [
            {k.strip(): v.strip() for k, v in r.items()}
            for r in reader
            if any(v.strip() for v in r.values())   # skip fully-blank rows
        ]

    ok = True
    max_len = max(len(rows), len(ref_rows))

    for i in range(max_len):
        if i >= len(rows):
            print(f"  ROW {i+1}: MISSING from generated — reference: {ref_rows[i]}")
            ok = False
            continue
        if i >= len(ref_rows):
            print(f"  ROW {i+1}: EXTRA in generated — {rows[i]}")
            ok = False
            continue

        gen = rows[i]
        ref = ref_rows[i]

        for field in HEADER:
            g = gen.get(field, "").strip()
            r = ref.get(field, "").strip()

            if field == "Shares Placed":
                g_norm = g.replace(",", "").replace("+", "")
                r_norm = r.replace(",", "").replace("+", "")
                if g_norm != r_norm:
                    print(f"  ROW {i+1} [{field}]: generated={g!r}  reference={r!r}")
                    ok = False

            elif field == "Price Settled":
                try:
                    g_val = Decimal(g.lstrip("$"))
                    r_val = Decimal(r.lstrip("$"))
                    if g_val != r_val:
                        print(f"  ROW {i+1} [{field}]: generated={g!r}  reference={r!r}")
                        ok = False
                except Exception:
                    if g != r:
                        print(f"  ROW {i+1} [{field}]: generated={g!r}  reference={r!r}")
                        ok = False

            else:
                if g != r:
                    print(f"  ROW {i+1} [{field}]: generated={g!r}  reference={r!r}")
                    ok = False

    if ok:
        print(f"  PASS: {len(rows)} rows match reference exactly.")
    else:
        print(f"\n  FAIL: Differences found above -- review and reconcile manually.")
    return ok


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    verify = "--verify" in sys.argv

    print("=== COINS Trade CSV Converter ===\n")

    all_rows: list[dict] = []
    for path in SOURCE_FILES:
        if not path.exists():
            raise FileNotFoundError(f"Source file not found: {path}")
        file_rows = process_file(path)
        print(f"  {path.name}: {len(file_rows)} trade rows")
        all_rows.extend(file_rows)

    print(f"\n  Total: {len(all_rows)} rows\n")
    write_output(all_rows, OUTPUT_FILE)

    if verify:
        print(f"\n=== Verification vs. {REFERENCE_FILE.name} ===\n")
        if not REFERENCE_FILE.exists():
            print(f"  Reference file not found: {REFERENCE_FILE}")
            sys.exit(1)
        ok = verify_against_reference(all_rows, REFERENCE_FILE)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
