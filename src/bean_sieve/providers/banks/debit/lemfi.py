"""Lemfi wallet statement CSV provider."""

from __future__ import annotations

import csv
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._tabular import ENGLISH_MONTHS, read_csv_rows
from ...base import BaseProvider

# Only USD exports have been seen; another wallet's export may differ in number
# format or columns, so its code is added here once a sample confirms it.
_SUPPORTED_CURRENCIES = frozenset({"USD"})

_LEADING_COLUMNS = ("Date", "Description", "Details")
_MONEY_COLUMNS = ("Money out", "Money in", "Balance")
_MONEY_HEADER_RE = re.compile(r"(.+) \(([A-Z]{3})\)")
_DATE_RE = re.compile(r"([A-Z][a-z]{2}) (\d{2}), (\d{4}) (\d{2}):(\d{2})")
_AMOUNT_RE = re.compile(r"\d{1,3}(?:,\d{3})*\.\d{2}")


def _header_currencies(row: list[str]) -> tuple[str, ...] | None:
    """Return the codes of the three money columns, or None for another header."""
    if len(row) != 6 or tuple(row[:3]) != _LEADING_COLUMNS:
        return None
    codes: list[str] = []
    for cell, name in zip(row[3:], _MONEY_COLUMNS, strict=True):
        match = _MONEY_HEADER_RE.fullmatch(cell)
        if match is None or match.group(1) != name:
            return None
        codes.append(match.group(2))
    return tuple(codes)


@register_provider
class LemfiProvider(BaseProvider):
    """
    Provider for the CSV statement Lemfi exports for one currency wallet.

    File format:
    - UTF-8 with BOM, header ``Date,Description,Details,Money out (USD),
      Money in (USD),Balance (USD)``, one row per transaction, oldest first
    - Date as ``Jan 03, 2031 09:15``; amounts unsigned, the filled money
      column giving the direction; the balance after each row
    - No period, account number or transaction id is printed
    """

    provider_id = "lemfi"
    provider_name = "Lemfi"
    supported_formats = [".csv"]

    per_card_statement = True
    coverage_priority = ("export",)

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        """Accept the header of any wallet's export, so parse() can name the currency it rejects."""
        try:
            head = cls._read_file_header(file_path, cls.CONTENT_HEADER_CHARS)
            first_row = next(csv.reader(head.splitlines()[:1]), [])
        except (OSError, csv.Error):
            return False
        codes = _header_currencies(first_row)
        return codes is not None and len(set(codes)) == 1

    def parse(self, file_path: Path) -> list[Transaction]:
        rows = read_csv_rows(file_path, encodings=("utf-8",), strip_cells=False)
        codes = _header_currencies(rows[0]) if rows else None
        if codes is None:
            raise ValueError(f"{file_path}: not a Lemfi statement header")
        if len(set(codes)) != 1:
            raise ValueError(
                f"{file_path}: Lemfi money columns name different currencies "
                f"{', '.join(codes)}"
            )
        currency = codes[0]
        if currency not in _SUPPORTED_CURRENCIES:
            raise ValueError(
                f"{file_path}: Lemfi {currency} export not supported; "
                f"only {', '.join(sorted(_SUPPORTED_CURRENCIES))} exports have been seen"
            )

        transactions: list[Transaction] = []
        previous: tuple[datetime, Decimal] | None = None
        for line, row in enumerate(rows[1:], start=2):
            where = f"{file_path} row {line}"
            if len(row) != 6:
                raise ValueError(f"{where}: expected 6 cells, found {len(row)}")
            date_cell, description, _details, out_cell, in_cell, balance_cell = row

            stamp = _parse_stamp(date_cell, where)
            if not description:
                raise ValueError(f"{where}: empty Description")
            if bool(out_cell) == bool(in_cell):
                raise ValueError(
                    f"{where}: expected exactly one of Money out and Money in"
                )
            amount = _parse_amount(out_cell or in_cell, where)
            if amount == 0:
                raise ValueError(f"{where}: zero amount")
            if in_cell:
                amount = -amount
            balance = _parse_amount(balance_cell, where)

            if previous is not None:
                previous_stamp, previous_balance = previous
                if stamp < previous_stamp:
                    raise ValueError(f"{where}: dated before the row above it")
                if previous_balance - amount != balance:
                    raise ValueError(
                        f"{where}: balance {balance} does not follow from "
                        f"{previous_balance} and the row's amount"
                    )
            previous = (stamp, balance)

            transactions.append(
                Transaction(
                    date=stamp.date(),
                    time=stamp.time(),
                    amount=amount,
                    currency=currency,
                    description=description,
                    card_last4=currency,
                    provider=self.provider_id,
                    source_file=file_path,
                    source_line=line,
                    metadata={"balance": str(balance)},
                )
            )

        self.assign_statement_periods(transactions, by_booking=True)
        return transactions

    def coverage(
        self,
        file_path: Path,  # noqa: ARG002
        transactions: list[Transaction],
    ) -> list[Coverage]:
        """Cover the wallet over the span of its rows.

        The export prints no range, and a later export of the same wallet only
        adds the days no earlier file speaks for.
        """
        return self.cycle_coverages(
            transactions, source="export", clip=True, uncycled_span=True
        )


def _parse_stamp(cell: str, where: str) -> datetime:
    match = _DATE_RE.fullmatch(cell)
    month = ENGLISH_MONTHS.get(match.group(1)) if match else None
    if match is None or month is None:
        raise ValueError(f"{where}: unrecognised date {cell!r}")
    _, day, year, hour, minute = match.groups()
    try:
        return datetime(int(year), month, int(day), int(hour), int(minute))
    except ValueError as exc:
        raise ValueError(f"{where}: invalid date {cell!r}") from exc


def _parse_amount(cell: str, where: str) -> Decimal:
    if not _AMOUNT_RE.fullmatch(cell):
        raise ValueError(f"{where}: unrecognised amount {cell!r}")
    return Decimal(cell.replace(",", ""))
