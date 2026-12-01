"""China Merchants Bank (招商银行) debit card statement provider."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ....core.types import Transaction
from ... import register_provider
from ..._pdf import first_page_text, pdf_layouts, span_runs
from ..._tabular import (
    find_header_line,
    first_masked_card_last4,
    join_description,
    read_text_lines,
    to_decimal,
)
from ...base import BaseProvider


@register_provider
class CMBDebitProvider(BaseProvider):
    """
    Provider for China Merchants Bank (招商银行) debit card statements.

    CSV (招商银行交易记录, from the desktop client):
    - Encoding: UTF-8 with BOM
    - Header: 7 lines (title, export time, account, currency, date range, filter, blank)
    - Column header at line 8: 交易日期, 交易时间, 收入, 支出, 余额, 交易类型, 交易备注
    - Values have leading tabs within quoted fields
    - Footer: blank line + 2 summary lines starting with "# 收入合计" / "# 支出合计"

    PDF (招商银行交易流水, from the app or online banking):
    - First page prints the period ("YYYY-MM-DD -- YYYY-MM-DD") and the full
      account number
    - Every page repeats the table header: 记账日期, 货币, 交易金额 (signed,
      outflows negative), 联机余额, 交易摘要, 对手信息 ("name account")
    - 交易摘要 and 对手信息 wrap onto lines centred on the row's date
    """

    provider_id = "cmb_debit"
    provider_name = "招商银行借记卡"
    supported_formats = [".csv", ".pdf"]
    filename_keywords = ["CMB_"]
    content_keywords = ["招商银行交易记录", "招商银行交易流水"]
    per_card_statement = True  # CMB exports one statement per card

    COL_DATE = 0  # 交易日期
    COL_TIME = 1  # 交易时间
    COL_INCOME = 2  # 收入
    COL_EXPENSE = 3  # 支出
    COL_BALANCE = 4  # 余额
    COL_TYPE = 5  # 交易类型
    COL_REMARK = 6  # 交易备注

    def is_refund(self, tx: Transaction) -> bool:
        # Both CSV (交易类型) and PDF (交易摘要) store the bank's type in metadata["type"];
        # CSV descriptions also append 交易备注, where user-written "退款" remarks can appear.
        tx_type = tx.metadata.get("type")
        return tx.is_income and isinstance(tx_type, str) and tx_type.endswith("退款")

    def parse(self, file_path: Path) -> list[Transaction]:
        if file_path.suffix.lower() == ".pdf":
            return self._parse_pdf(file_path)
        return self._parse_csv(file_path)

    def _parse_csv(self, file_path: Path) -> list[Transaction]:
        lines = read_text_lines(file_path)
        card_last4 = first_masked_card_last4(lines[:6])
        header_idx = find_header_line(lines, ("交易日期", "交易时间"))
        if header_idx is None:
            raise ValueError(f"Cannot find header row in {file_path}")

        transactions = []
        data_lines = lines[header_idx:]
        reader = csv.reader(data_lines)
        next(reader)

        for row_num, row in enumerate(reader, header_idx + 2):
            stripped = [c.strip() for c in row]
            txn = self._parse_row(stripped, row_num, card_last4, file_path)
            if txn:
                transactions.append(txn)

        # The export lists rows newest first; reversing restores booking order
        # for same-day refund tie-breaking and same-moment balance selection.
        transactions.reverse()
        self.assign_statement_periods(transactions)
        return transactions

    def _parse_row(
        self,
        row: list[str],
        row_num: int,
        card_last4: str | None,
        file_path: Path,
    ) -> Transaction | None:
        if len(row) < 7:
            return None

        date_str = row[self.COL_DATE]
        if not date_str or date_str.startswith("#"):
            return None

        try:
            tx_date = date(int(date_str[:4]), int(date_str[4:6]), int(date_str[6:8]))
        except (ValueError, IndexError):
            return None

        tx_time = None
        time_str = row[self.COL_TIME]
        if time_str:
            try:
                parts = time_str.split(":")
                tx_time = time(int(parts[0]), int(parts[1]), int(parts[2]))
            except (ValueError, IndexError):
                pass

        amount = self._parse_amount(row)
        if amount is None:
            return None

        tx_type = row[self.COL_TYPE]
        remark = row[self.COL_REMARK]
        description = join_description(tx_type, remark)

        return Transaction(
            date=tx_date,
            time=tx_time,
            amount=amount,
            currency="CNY",
            description=description,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata={"type": tx_type}
            | ({"balance": row[self.COL_BALANCE]} if row[self.COL_BALANCE] else {})
            | ({"remark": remark} if remark else {}),
        )

    def _parse_amount(self, row: list[str]) -> Decimal | None:
        expense = to_decimal(row[self.COL_EXPENSE])
        income = to_decimal(row[self.COL_INCOME])

        if expense is not None:
            return expense
        if income is not None:
            return -income
        return None

    def _parse_pdf(self, file_path: Path) -> list[Transaction]:
        header = first_page_text(file_path)
        period = _PDF_PERIOD.search(header)
        if not period:
            raise ValueError(f"Cannot find the statement period in {file_path}")
        cycle = (date.fromisoformat(period[1]), date.fromisoformat(period[2]))
        account = _PDF_ACCOUNT.search(header)
        card_last4 = account[1][-4:] if account else None

        transactions = [
            self._pdf_transaction(row, page_num, card_last4, file_path)
            for page_num, layout in enumerate(pdf_layouts(file_path), 1)
            for row in _pdf_page_rows(layout, page_num, file_path)
        ]
        self.assign_statement_periods(transactions, cycle)
        return transactions

    def _pdf_transaction(
        self,
        row: list[str],
        page_num: int,
        card_last4: str | None,
        file_path: Path,
    ) -> Transaction:
        date_str, currency, amount_str, balance_str, tx_type, counterparty = row
        try:
            amount = Decimal(amount_str.replace(",", ""))
            balance = Decimal(balance_str.replace(",", ""))
        except InvalidOperation:
            raise ValueError(
                f"Malformed amount on page {page_num} of {file_path}"
            ) from None
        name, counterparty_account = _split_counterparty(counterparty)
        metadata = {
            "type": tx_type,
            "balance": str(balance),
            "counterparty_account": counterparty_account,
        }
        return Transaction(
            date=date.fromisoformat(date_str),
            # The statement signs outflows negative; expenses are positive here.
            amount=-amount,
            currency=currency or "CNY",
            description=tx_type or "Unknown",
            payee=name or None,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=page_num,
            metadata={key: val for key, val in metadata.items() if val},
        )


_PDF_COLUMNS = ("记账日期", "货币", "交易金额", "联机余额", "交易摘要", "对手信息")
# The English line of the table header; 交易金额 wraps into "Transaction" over "Amount".
_PDF_LABELS = (
    "Date",
    "Currency",
    "Transaction",
    "Amount",
    "Balance",
    "Transaction Type",
    "Counter Party",
)
_PDF_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PDF_PERIOD = re.compile(r"(\d{4}-\d{2}-\d{2})\s*--\s*(\d{4}-\d{2}-\d{2})")
_PDF_ACCOUNT = re.compile(r"账号：\s*(\d+)")
# Wrapped cells are centred on their row, so a cell belongs to the row whose
# date is nearest; one farther than this many font sizes (the page number) to
# every date belongs to none.
_PDF_ROW_REACH = 2.5


@dataclass(frozen=True)
class _PdfCell:
    x: float
    center: float
    size: float
    # Unstripped: a wrapped cell ends a line with the space it broke at.
    text: str

    @property
    def label(self) -> str:
        return self.text.strip()


def _pdf_page_rows(
    layout: dict[str, Any], page_num: int, file_path: Path
) -> list[list[str]]:
    """Return the page's table rows as [date, currency, amount, balance, type, counterparty]."""
    cells = [
        _PdfCell(
            run[0]["bbox"][0],
            (span["bbox"][1] + span["bbox"][3]) / 2,
            span["size"],
            "".join(char["c"] for char in run),
        )
        for block in layout["blocks"]
        for line in block.get("lines", [])
        for span in line["spans"]
        for run in span_runs(span)
        if run
    ]
    labels = {cell.label: cell for cell in cells}
    if not all(label in labels for label in (*_PDF_COLUMNS, *_PDF_LABELS)):
        if any(_PDF_DATE.fullmatch(cell.label) for cell in cells):
            raise ValueError(
                f"Cannot find the table header on page {page_num} of {file_path}"
            )
        return []

    # A cell may start a hair left of its header label.
    starts = [labels[label].x - 1 for label in _PDF_COLUMNS]
    header_end = max(labels[label].center for label in _PDF_LABELS)
    body = [cell for cell in cells if cell.center > header_end]
    anchors = [
        cell for cell in body if cell.x < starts[1] and _PDF_DATE.fullmatch(cell.label)
    ]
    if not anchors:
        return []

    # The date column holds only the anchors; columns[i] gathers column i + 1.
    parts = [[[] for _ in starts[1:]] for _ in anchors]
    for cell in body:
        column = max(
            (i for i, start in enumerate(starts) if cell.x >= start), default=0
        )
        if column == 0:
            continue
        index, anchor = min(
            enumerate(anchors), key=lambda pair: abs(pair[1].center - cell.center)
        )
        if abs(anchor.center - cell.center) <= _PDF_ROW_REACH * cell.size:
            parts[index][column - 1].append(cell.text)

    rows = [
        [anchor.label, *(" ".join("".join(lines).split()) for lines in columns)]
        for anchor, columns in zip(anchors, parts, strict=True)
    ]
    return rows


def _split_counterparty(counterparty: str) -> tuple[str, str]:
    """Split "name account" into (name, account); the account is the last token with a digit."""
    name, _, last = counterparty.rpartition(" ")
    if any(ch.isdigit() for ch in last):
        return name, last
    return counterparty, ""
