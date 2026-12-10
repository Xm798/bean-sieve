"""MYBank (网商银行) debit account statement provider."""

from __future__ import annotations

import dataclasses
import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._tabular import (
    currency_code,
    header_columns,
    join_description,
    load_openpyxl_workbook,
    parse_stamp,
    sheet_head_contains,
)
from ...base import BaseProvider

_TITLE = "网商银行账户收支明细"
_RANGE_LABEL = "明细区间："
_CARD_LABEL = "卡号："
_CURRENCY_LABEL = "币种："
_HEADER = (
    "交易时间",
    "交易金额",
    "余额",
    "对方户名",
    "对方账号",
    "对方机构名称",
    "交易流水号",
    "交易名称",
)
_COL_TIME, _COL_AMOUNT, _COL_BALANCE, _COL_NAME = 0, 1, 2, 3
_COL_ACCOUNT, _COL_BANK, _COL_SERIAL, _COL_TX_NAME = 4, 5, 6, 7
_HEADER_SEARCH_ROWS = 15

_STAMP_FMT = "%Y-%m-%d %H:%M:%S"
_STAMP = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"
_RANGE_RE = re.compile(rf"({_STAMP})-({_STAMP})")
_CARD_RE = re.compile(r"\d{12,19}")
_AMOUNT_RE = re.compile(r"[+-]\d+\.\d{2}")
_BALANCE_RE = re.compile(r"\d+\.\d{2}")


class _Printed(NamedTuple):
    row_idx: int
    stamp: datetime
    amount: Decimal
    balance: Decimal


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _clear_right_of_table(row: list[object]) -> bool:
    return all(_is_blank(v) for v in row[len(_HEADER) :])


def _stripped(cells: list[object]) -> list[str]:
    return [v.strip() if isinstance(v, str) else "" for v in cells]


@register_provider
class MYBankDebitProvider(BaseProvider):
    """
    Provider for MYBank (网商银行) 账户收支明细 XLSX exports.

    File format:
    - One sheet; every cell is text, amounts and dates included
    - Preamble: title 网商银行账户收支明细, print date, 明细区间
      (``YYYY-MM-DD HH:MM:SS-YYYY-MM-DD HH:MM:SS``), holder details,
      卡号 (full card number), 币种
    - Header: 交易时间, 交易金额 (signed, ``+`` = inflow), 余额, 对方户名,
      对方账号, 对方机构名称, 交易流水号, 交易名称
    - Rows newest first; an export of a quiet range has no rows

    The preamble also prints the holder's name and ID number; the parser reads
    only the range, card and currency cells.
    """

    provider_id = "mybank_debit"
    provider_name = "网商银行借记卡"
    supported_formats = [".xlsx"]
    per_card_statement = True  # Each export covers one account
    coverage_priority = ("export",)

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, Coverage] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        # Alipay and WeChat exports may name 网商银行 in a counterparty cell, so
        # the full title is required.
        return sheet_head_contains(file_path, (_TITLE, "明细区间"), nrows=10)

    def parse(self, file_path: Path) -> list[Transaction]:
        self._coverages.pop(file_path, None)
        sheet = load_openpyxl_workbook(file_path).worksheets[0]
        rows: list[list[object]] = [
            list(row) for row in sheet.iter_rows(values_only=True)
        ]

        if not rows or not isinstance(rows[0][0], str) or rows[0][0].strip() != _TITLE:
            raise ValueError(f"Missing title {_TITLE} in cell A1 of {file_path}")
        header_idx = self._find_header(rows, file_path)
        preamble = rows[:header_idx]

        range_text = self._labelled(preamble, _RANGE_LABEL, file_path)
        match = _RANGE_RE.fullmatch(range_text)
        start = parse_stamp(match.group(1), _STAMP_FMT) if match else None
        end = parse_stamp(match.group(2), _STAMP_FMT) if match else None
        if start is None or end is None or end <= start:
            raise ValueError(f"Unreadable {_RANGE_LABEL} range in {file_path}")
        # The printed end is the instant the range stops: consecutive exports
        # share it as one's end and the next one's start, so the last covered
        # day is the day before a midnight end.
        last_day = (end - timedelta(seconds=1)).date()

        card = self._labelled(preamble, _CARD_LABEL, file_path)
        if not _CARD_RE.fullmatch(card):
            raise ValueError(
                f"Unreadable card number after {_CARD_LABEL} in {file_path}"
            )
        card_last4 = card[-4:]
        currency = currency_code(self._labelled(preamble, _CURRENCY_LABEL, file_path))
        if currency is None:
            raise ValueError(
                f"Unsupported currency after {_CURRENCY_LABEL} in {file_path}"
            )

        transactions: list[Transaction] = []
        newer: _Printed | None = None
        serials: set[str] = set()
        for row_idx, row in enumerate(rows[header_idx + 1 :], header_idx + 2):
            if all(_is_blank(v) for v in row):
                continue
            cells = self._row_cells(row, row_idx, file_path)
            stamp = parse_stamp(cells[_COL_TIME], _STAMP_FMT)
            if stamp is None:
                raise ValueError(f"Unreadable 交易时间 in row {row_idx} of {file_path}")
            if not start <= stamp <= end:
                raise ValueError(
                    f"Row {row_idx} lies outside {_RANGE_LABEL} in {file_path}"
                )
            if not _AMOUNT_RE.fullmatch(cells[_COL_AMOUNT]):
                raise ValueError(f"Unreadable 交易金额 in row {row_idx} of {file_path}")
            if not _BALANCE_RE.fullmatch(cells[_COL_BALANCE]):
                raise ValueError(f"Unreadable 余额 in row {row_idx} of {file_path}")
            serial = cells[_COL_SERIAL]
            if not serial:
                raise ValueError(f"Empty 交易流水号 in row {row_idx} of {file_path}")
            if serial in serials:
                raise ValueError(
                    f"Duplicate 交易流水号 in row {row_idx} of {file_path}"
                )
            serials.add(serial)

            amount = Decimal(cells[_COL_AMOUNT])
            balance = Decimal(cells[_COL_BALANCE])
            if newer is not None:
                if newer.stamp < stamp:
                    raise ValueError(
                        f"Row {row_idx} is newer than the row above it in {file_path}"
                    )
                # The row above is the next booking, which also orders rows
                # sharing a stamp.
                if newer.balance != balance + newer.amount:
                    raise ValueError(
                        f"Balance of row {newer.row_idx} does not follow from row "
                        f"{row_idx} in {file_path}"
                    )
            newer = _Printed(row_idx, stamp, amount, balance)
            transactions.append(
                Transaction(
                    date=stamp.date(),
                    time=stamp.time(),
                    # 交易金额 signs inflows "+"; income is negative here.
                    amount=-amount,
                    currency=currency,
                    description=join_description(cells[_COL_TX_NAME]),
                    payee=cells[_COL_NAME] or None,
                    card_last4=card_last4,
                    order_id=serial,
                    provider=self.provider_id,
                    source_file=file_path,
                    source_line=row_idx,
                    metadata={
                        key: val
                        for key, val in (
                            ("balance", cells[_COL_BALANCE]),
                            ("counterparty_account", cells[_COL_ACCOUNT]),
                            ("counterparty_bank", cells[_COL_BANK]),
                        )
                        if val
                    },
                )
            )

        transactions.reverse()
        period = (start.date(), last_day)
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = Coverage(
            card_last4,
            *period,
            source="export",
            clip=True,
            start_at=start,
            end_at=end,
        )
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the printed 明细区间 for the account, quiet ranges included.

        The range's instants bound it, so two exports meeting during a day
        each keep their own rows of that day.

        Requires parse() of file_path on this provider: reads the range it
        kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return [dataclasses.replace(self._coverages[file_path], rows=transactions)]

    @staticmethod
    def _find_header(rows: list[list[object]], file_path: Path) -> int:
        for idx, row in enumerate(rows[:_HEADER_SEARCH_ROWS]):
            stripped = _stripped(row)
            if header_columns(stripped, _HEADER) is None:
                continue
            if tuple(stripped[: len(_HEADER)]) != _HEADER or not _clear_right_of_table(
                row
            ):
                raise ValueError(f"Unexpected header in row {idx + 1} of {file_path}")
            return idx
        raise ValueError(f"No transaction header in {file_path}")

    @staticmethod
    def _labelled(preamble: list[list[object]], label: str, file_path: Path) -> str:
        """The first non-empty text right of ``label`` in the preamble.

        A preamble row holds several label/value pairs, so the next label
        ends the search.
        """
        for row in preamble:
            for col, value in enumerate(row):
                if not isinstance(value, str) or value.strip() != label:
                    continue
                right = next((v for v in row[col + 1 :] if not _is_blank(v)), None)
                if not isinstance(right, str) or right.strip().endswith("："):
                    raise ValueError(f"No value after {label} in {file_path}")
                return right.strip()
        raise ValueError(f"Missing {label} in {file_path}")

    @staticmethod
    def _row_cells(row: list[object], row_idx: int, file_path: Path) -> list[str]:
        if not _clear_right_of_table(row):
            raise ValueError(
                f"Unexpected cell right of the table in row {row_idx} of {file_path}"
            )
        cells = (row + [None] * len(_HEADER))[: len(_HEADER)]
        if not all(v is None or isinstance(v, str) for v in cells):
            raise ValueError(f"Non-text cell in row {row_idx} of {file_path}")
        return _stripped(cells)
