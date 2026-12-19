"""Shared parsing helpers for tabular (CSV/XLS) bank statement providers."""

from __future__ import annotations

import codecs
import csv
import io
import re
import shutil
import tempfile
import warnings
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import xlrd
from openpyxl import load_workbook


def to_decimal(value: object) -> Decimal | None:
    """Convert a split-amount cell to Decimal.

    Returns None for an empty, "-", zero or unparsable cell: on a split
    debit/credit layout each of them means the amount is in the other column.
    """
    cleaned = str(value).replace(",", "").strip()
    if not cleaned or cleaned == "-":
        return None
    try:
        d = Decimal(cleaned)
        return d if d != 0 else None
    except InvalidOperation:
        return None


def grouped_decimal(text: str) -> Decimal:
    """Read an amount printed with "," thousands separators.

    Every comma is dropped without checking the grouping, so callers match
    the shape first; InvalidOperation when the rest is no number.
    """
    return Decimal(text.replace(",", ""))


def parse_stamp(value: str, fmt: str) -> datetime | None:
    """Parse a date or time cell with ``fmt``; None when it does not fit."""
    try:
        return datetime.strptime(value, fmt)
    except ValueError:
        return None


_DATE_LIKE_RE = re.compile(r"^\d{4}(?:[-/.年]|\d{4}(?:\D|$))")


def looks_like_date(value: str) -> bool:
    """Whether a leading cell begins with a year-first date prefix."""
    return bool(_DATE_LIKE_RE.match(value.strip()))


def normalize_cell_str(value: object) -> str:
    """Convert an xlrd cell value to text.

    xlrd hands back a float for every numeric cell, so an integral float is
    rendered without its ".0" tail to keep card suffixes and other digit strings
    comparable.
    """
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value).strip()


# Currencies without minor units; every other currency prints two decimals.
_WHOLE_UNIT_CURRENCIES = frozenset({"JPY", "KRW"})


def amount_cell_str(value: object, currency: str = "CNY") -> str:
    """Convert an amount or balance cell to text, numeric cells in minor units.

    Workbooks store a numeric cell as a binary float, which renders as "7000"
    or "0.30000000000000004" rather than the "7000.00" the bank prints. Text
    cells pass through ``normalize_cell_str`` unchanged.
    """
    if isinstance(value, int | float | Decimal) and not isinstance(value, bool):
        unit = Decimal(1) if currency in _WHOLE_UNIT_CURRENCIES else Decimal("0.01")
        # Banks round half up; Decimal's default half-even turns 1.005 into 1.00.
        return str(Decimal(str(value)).quantize(unit, rounding=ROUND_HALF_UP))
    return normalize_cell_str(value)


def row_cells(
    row: Sequence[object],
    columns: Mapping[str, int],
    fields: Iterable[str],
    numeric_fields: Collection[str],
    currency: str = "CNY",
) -> dict[str, str]:
    """Read a workbook row as text keyed by field, "" for fields without a column."""
    cells = dict.fromkeys(fields, "")
    for field, col in columns.items():
        value = row[col]
        cells[field] = (
            amount_cell_str(value, currency)
            if field in numeric_fields
            else normalize_cell_str(value)
        )
    return cells


# utf-8-sig precedes utf-8, which decodes a BOM into a leading U+FEFF.
CJK_ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "gbk")


def with_bom_encoding(path: Path, encodings: Sequence[str]) -> tuple[str, ...]:
    """Prepend the encoding a byte-order mark names to ``encodings``.

    A BOM names the encoding outright; some banks export UTF-16, which no CJK
    fallback decodes, and a CJK codec can misread UTF-16 bytes without error.
    """
    with open(path, "rb") as f:
        head = f.read(len(codecs.BOM_UTF8))
    if head.startswith(codecs.BOM_UTF8):
        return ("utf-8-sig", *encodings)
    # The utf-16 codec reads the byte order from the BOM and strips it.
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return ("utf-16", *encodings)
    return tuple(encodings)


def read_text_lines(path: Path, encodings: Sequence[str] = CJK_ENCODINGS) -> list[str]:
    """Read a text statement, trying a BOM's encoding and then each of ``encodings``."""
    for encoding in with_bom_encoding(path, encodings):
        try:
            with open(path, encoding=encoding) as f:
                return f.readlines()
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise ValueError(f"Cannot decode {path}")


def find_header_line(
    lines: Sequence[str], keywords: Sequence[str], limit: int | None = None
) -> int | None:
    """Return the index of the first line containing every keyword."""
    for i, line in enumerate(lines[:limit]):
        if all(kw in line for kw in keywords):
            return i
    return None


def find_csv_header_line(lines: Sequence[str], first_cell: str) -> int | None:
    """Return the index of the first multi-column CSV row whose first cell is ``first_cell``."""
    for i, line in enumerate(lines):
        if first_cell not in line:
            continue
        row = next(csv.reader([line.lstrip("\ufeff")]), [])
        if len(row) > 1 and row[0].strip() == first_cell:
            return i
    return None


CJK_HK_ENCODINGS: tuple[str, ...] = CJK_ENCODINGS + ("big5",)


def read_csv_rows(
    path: Path,
    *,
    encodings: Sequence[str] = CJK_HK_ENCODINGS,
    strip_cells: bool = True,
) -> list[list[str]]:
    """Read CSV rows, dropping rows whose every cell is blank.

    ``strip_cells`` also trims each cell, which banks that pad exports with tabs
    need before the header row can be matched.
    """
    for encoding in with_bom_encoding(path, encodings):
        try:
            with open(path, encoding=encoding, newline="") as f:
                return [
                    [c.strip() for c in row] if strip_cells else row
                    for row in csv.reader(f)
                    if any(c.strip() for c in row)
                ]
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise ValueError(f"Cannot decode {path}")


MASKED_CARD_LAST4: re.Pattern[str] = re.compile(r"\d{4}\*+(\d{4})")


def masked_card_last4(text: str) -> str | None:
    """Extract the trailing 4 digits of a masked card number such as 6222****1234."""
    match = MASKED_CARD_LAST4.search(text)
    return match.group(1) if match else None


def first_masked_card_last4(lines: Iterable[str]) -> str | None:
    for line in lines:
        last4 = masked_card_last4(line)
        if last4:
            return last4
    return None


# Full English month names, matched case-sensitively; strptime's %B follows
# the process locale.
ENGLISH_MONTH_NAMES: dict[str, int] = {
    "January": 1,
    "February": 2,
    "March": 3,
    "April": 4,
    "May": 5,
    "June": 6,
    "July": 7,
    "August": 8,
    "September": 9,
    "October": 10,
    "November": 11,
    "December": 12,
}

# English month abbreviations ("Jan"), matched case-sensitively; strptime's %b
# follows the process locale.
ENGLISH_MONTHS: dict[str, int] = {
    name[:3]: month for name, month in ENGLISH_MONTH_NAMES.items()
}

ENGLISH_MONTHS_UPPER: dict[str, int] = {
    abbr.upper(): month for abbr, month in ENGLISH_MONTHS.items()
}


# Chinese currency names as statements print them. A provider adds its own
# spellings (e.g. 人民币元) on top of this table.
CURRENCY_CODES: dict[str, str] = {
    "人民币": "CNY",
    "美元": "USD",
    "港币": "HKD",
    "澳门元": "MOP",
    "新台币": "TWD",
    "欧元": "EUR",
    "英镑": "GBP",
    "日元": "JPY",
    "韩元": "KRW",
    "新加坡元": "SGD",
    "澳大利亚元": "AUD",
    "澳元": "AUD",
    "加拿大元": "CAD",
    "瑞士法郎": "CHF",
    "新西兰元": "NZD",
    "泰铢": "THB",
}


def currency_code(name: str | None) -> str | None:
    return CURRENCY_CODES.get(name or "")


# Currency signs printed before an amount.
CURRENCY_SYMBOLS: dict[str, str] = {"¥": "CNY", "￥": "CNY", "$": "USD", "＄": "USD"}


def iso_currency(code: str) -> str:
    """The ISO code of a three-letter code, reading the bank-printed "RMB" as CNY."""
    return "CNY" if code == "RMB" else code


def join_description(*parts: str) -> str:
    """Join the non-empty description fragments; "Unknown" when none is present."""
    present = [p for p in parts if p]
    return " | ".join(present) if present else "Unknown"


def load_openpyxl_workbook(path: Path):
    """Load a workbook, tolerating banks that name an xlsx export ".xls".

    openpyxl refuses the .xls suffix outright, so such a file is copied to a
    temporary .xlsx before loading.
    """
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="Workbook contains no default style",
            category=UserWarning,
        )
        if path.suffix.lower() == ".xls":
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
                    tmp_path = tmp.name
                    shutil.copy(path, tmp_path)
                return load_workbook(tmp_path)
            finally:
                if tmp_path:
                    Path(tmp_path).unlink(missing_ok=True)
        return load_workbook(path)


def _read_sheet_head(path: Path, nrows: int) -> list[list[str]]:
    data = path.read_bytes()
    # Banks ship OOXML under an .xls name, so the zip signature picks the reader.
    if data.startswith(b"PK"):
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="Workbook contains no default style",
                category=UserWarning,
            )
            wb = load_workbook(io.BytesIO(data), read_only=True)
        try:
            sheet = wb.worksheets[0]
            # Read-only mode trusts the declared dimension, which some exports
            # understate, cutting rows down to their first cell.
            sheet.reset_dimensions()
            rows = sheet.iter_rows(max_row=nrows, values_only=True)
            return [["" if v is None else str(v).strip() for v in row] for row in rows]
        finally:
            wb.close()
    sheet = xlrd.open_workbook(file_contents=data).sheet_by_index(0)
    return [
        [normalize_cell_str(v) for v in sheet.row_values(r)]
        for r in range(min(nrows, sheet.nrows))
    ]


def header_columns(
    header_row: Sequence[str], required: Iterable[str]
) -> dict[str, int] | None:
    """Map each header cell to its index, or None unless every required column is present.

    Keys are stripped and lowercased, so callers look columns up in lowercase
    whatever case the export spells its header in.
    """
    columns = {cell.strip().lower(): idx for idx, cell in enumerate(header_row)}
    if not all(name.lower() in columns for name in required):
        return None
    return columns


def sheet_head_contains(path: Path, keywords: Iterable[str], nrows: int) -> bool:
    """Return whether every keyword is a substring of some cell in the first rows.

    Reads the first sheet of a BIFF or OOXML workbook regardless of its suffix,
    so renamed exports are recognised by content; an unreadable file is False.
    """
    try:
        cells = [cell for row in _read_sheet_head(path, nrows) for cell in row if cell]
    except Exception:
        return False
    return all(any(kw in cell for cell in cells) for kw in keywords)
