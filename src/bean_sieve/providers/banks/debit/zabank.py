"""ZA Bank (众安银行) debit account statement provider."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import IS_REFUND
from ....core.types import ReconcileContext, Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, open_pdf, pdf_cells
from ..._tabular import ENGLISH_MONTHS
from ...base import BaseProvider
from .._hk_deposit import (
    AmountColumns,
    Block,
    BlockReader,
    Column,
    LineKind,
    Row,
    at,
    block_coverages,
    line_at,
    split_line,
    statement_period,
)

_TITLE = "综合月结单"
# Printed in the header block that ends every page's text, whatever the row
# count; the Chinese bank name is written with a Kangxi radical, so the
# ASCII forms are the ones to match.
_BANK = "ZA Bank Limited"
_SITE = "bank.za.group"
_PERIOD_RE = re.compile(
    _TITLE + r"\s*(\d{1,2}\s+\w{3}\s+\d{4})\s*-\s*(\d{1,2}\s+\w{3}\s+\d{4})"
)
_REFUND_RE = re.compile(r"消费冲正|refund", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_DETAIL_META_RE = re.compile(
    r"货币兑换|^sell\b|Exchange rate|汇率|Transaction number|交易编号|\*|\d",
    re.IGNORECASE,
)
_EXCLUDED_REFUND_RE = re.compile(
    r"\b(?:tax|fee)s?\b|\btransfer\b|转入|转出|退[税稅]|年[费費]|手[续續][费費]|服[务務][费費]|[费費]用",
    re.IGNORECASE,
)

_HEADER_END = "Statement Date"
_HISTORY_TITLE = "Transaction History 交易历史"
# The footer starts at the page margin (x≈40), left of the date column
# (x≈50) and of the details column (x≈116) where row text is printed.
_FOOTER_X_MAX = 45.0
_NOTICE_TITLE = "Important Notice 重要提示"
_OPENING = "Opening balance"
_HEADER = ("Date", "Transaction Details")
_HEADER_ZH = "日期"
_AMOUNT_LABELS = {
    "Deposit": Column.DEPOSIT,
    "Withdrawal": Column.WITHDRAWAL,
    "Balance": Column.BALANCE,
}
_DATE_RE = re.compile(r"^\d{1,2} [A-Z][a-z]{2} \d{4}$")
# A currency section's heading: "HKD Savings 港元活期储蓄", "CNY 人民币". A
# savings pot ("HKD Savings Pot 港元钱罐") has an English name of its own.
_SECTION_RE = re.compile(r"^([A-Z]{3})(?: Savings)? [^\x00-\x7f]+$")


def _plain(text: str) -> str:
    return " ".join(text.split())


class _Reader:
    """Reads the Transaction History of one statement, page by page.

    Each currency section is a table under its heading; a section broken by
    a page repeats only its column header on the next page.
    """

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.table = BlockReader(
            file_path, opening_labels=[_OPENING], closing_labels=[]
        )
        self.in_history = False
        self.ended = False
        self.columns: AmountColumns | None = None
        self.date_x = 0.0
        self.details_x = 0.0
        self.block: Block | None = None
        self.page_number = 0

    def error(self, message: str) -> ValueError:
        return self.table.error(message)

    def page(self, number: int, cells: list[PdfCell]) -> None:
        if self.ended:
            return
        self.page_number = number
        lines = cell_lines(cells)
        header_end = next(
            (
                i
                for i, line in enumerate(lines)
                if any(cell.text.startswith(_HEADER_END) for cell in line)
            ),
            None,
        )
        if header_end is None:
            raise self.error(f"page {number} has no {_HEADER_END} line")
        footer = next(
            (i for i, line in enumerate(lines) if self.is_footer(line)), len(lines)
        )
        # A table continued from the previous page resumes only after its
        # repeated column header.
        in_table = False
        previous: list[PdfCell] | None = None
        for line in lines[header_end + 1 : footer]:
            texts = [cell.text for cell in line]
            if not self.in_history:
                self.in_history = texts == [_HISTORY_TITLE]
                continue
            if texts == [_NOTICE_TITLE]:
                self.ended = True
                return
            if tuple(texts[:2]) == _HEADER:
                self.header(line, previous)
                in_table = True
            elif in_table and texts[0] == _HEADER_ZH:
                pass
            elif not (in_table and self.table_line(line)):
                in_table = False
                if _DATE_RE.match(texts[0]):
                    raise self.error(
                        f"{line_at(number, line)}: dated line outside a table"
                    )
            previous = line

    @staticmethod
    def is_footer(line: list[PdfCell]) -> bool:
        """Whether the line opens the page footer, printed left of the table.

        A transaction's counterparty may read "ZA Bank Limited" too, but it
        sits in the details column.
        """
        first = line[0]
        return first.text.startswith(_BANK) and first.x0 < _FOOTER_X_MAX

    def header(self, line: list[PdfCell], above: list[PdfCell] | None) -> None:
        where = line_at(self.page_number, line)
        self.columns = AmountColumns.from_header(line, _AMOUNT_LABELS)
        if self.columns is None:
            raise self.error(f"{where}: unreadable column header")
        self.date_x = line[0].x0
        self.details_x = line[1].x0
        if above is None:
            if self.block is None:
                raise self.error(f"{where}: column header without a section heading")
            return
        heading = above[0].text if len(above) == 1 else None
        match = _SECTION_RE.match(heading) if heading else None
        if match is None:
            raise self.error(
                f"{line_at(self.page_number, above)}: unsupported section"
                f" {heading!r}, only currency savings sections are read"
                " (a savings pot is not)"
                if heading
                else f"{where}: column header without a section heading"
            )
        currency = match[1]
        self.block = self.table.enter(currency, currency)

    def table_line(self, line: list[PdfCell]) -> bool:
        """Feed one line of the current table; False when the line is not one."""
        if self.block is None or self.columns is None:
            raise self.error("table line before any column header")
        where = line_at(self.page_number, line)
        first = line[0]
        if at(first, self.date_x) and _DATE_RE.match(first.text):
            parts = split_line(line, self.columns, self.file_path, where=where)
            day = ZABankProvider._parse_date(first.text)
            if day is None:
                raise self.error(f"{where}: unreadable date")
            description = _plain(" ".join(cell.text for cell in parts.text[1:]))
            if not description:
                raise self.error(f"{where}: row of {day} has no transaction details")
            block = self.block
            if (
                self.table.kind(description) is LineKind.ROW
                and Column.BALANCE not in parts.amounts
            ):
                raise self.table.block_error(
                    block, f"row {len(block.rows) + 1} ({day}) prints no balance", where
                )
            self.table.add(block, day, description, parts.amounts, where=where)
            return True
        if not at(first, self.details_x):
            return False
        parts = split_line(line, self.columns, self.file_path, where=where)
        self.table.add(
            self.block,
            None,
            _plain(" ".join(cell.text for cell in parts.text)),
            parts.amounts,
            where=where,
        )
        return True


def _read_blocks(file_path: Path) -> list[Block]:
    reader = _Reader(file_path)
    for number, cells in enumerate(pdf_cells(file_path, horizontal_only=True), start=1):
        reader.page(number, cells)
    if not reader.in_history:
        raise reader.error(f"no {_HISTORY_TITLE} section")
    if not reader.ended:
        raise reader.error(f"{_HISTORY_TITLE} section never ends")
    if not reader.table.blocks:
        raise reader.error(f"no currency section in {_HISTORY_TITLE}")
    return reader.table.blocks


@register_provider
class ZABankProvider(BaseProvider):
    """
    Provider for ZA Bank (众安银行) consolidated monthly PDF statements.

    File format:
    - Page header with the statement period ("01 Mar 2026 - 31 Mar 2026"),
      ending at the Statement Date line, on every page
    - Transaction History holds one table per currency section, under a
      heading such as "HKD Savings 港元活期储蓄" or "CNY 人民币"; a section
      broken by a page repeats only its column header
    - Table: Date | Transaction Details | Deposit | Withdrawal | Balance,
      amounts right-aligned, oldest first; each opens with an "Opening
      balance 上期结余" row dated the day before the period, prints the
      balance on every row and has no closing row
    - Detail lines (currency exchange rate and transaction number, the
      counterparty) sit below the dated line
    """

    provider_id = "zabank_debit"
    provider_name = "众安银行"
    supported_formats = [".pdf"]
    filename_keywords = ["zabank", "众安", "ZA Bank"]
    coverage_priority = ("statement",)

    def is_refund(self, tx: Transaction) -> bool:
        return tx.is_income and bool(tx.metadata.get(IS_REFUND))

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        """Match the title, the bank's legal name and its site in the header block.

        Another bank's statement names ZA Bank on a transfer row, so the name
        alone would claim it.
        """
        return cls._first_page_with(file_path, (_TITLE, _BANK, _SITE)) is not None

    def parse(self, file_path: Path) -> list[Transaction]:
        with open_pdf(file_path) as doc:
            printed = self._extract_statement_period(doc)
        if printed is None:
            raise ValueError(f"{file_path}: no statement period printed")
        blocks = _read_blocks(file_path)
        period = statement_period(blocks, printed[1], file_path)
        if period[0] != printed[0]:
            raise ValueError(
                f"{file_path}: opening balances date the period from {period[0]},"
                f" the statement prints {printed[0]}"
            )
        transactions: list[Transaction] = []
        for block in blocks:
            for row in block.rows:
                transactions.append(
                    self._transaction(file_path, block, row, len(transactions) + 1)
                )
        self.assign_statement_periods(transactions, period)
        self._keep_coverages(file_path, block_coverages(blocks, period))
        return transactions

    def _transaction(
        self, file_path: Path, block: Block, row: Row, source_line: int
    ) -> Transaction:
        description, *detail_lines = row.descriptions
        amount = row.amount
        order_id = self._extract_order_id(detail_lines)
        exchange_info = self._extract_exchange_info(detail_lines)
        counterparty = self._extract_counterparty(detail_lines)

        metadata: dict[str, object] = {}
        if amount < 0 and self._is_refund_type(description, detail_lines, counterparty):
            metadata[IS_REFUND] = True
        if exchange_info:
            metadata["exchange_info"] = exchange_info
        if counterparty:
            metadata["counterparty"] = counterparty
        metadata["balance"] = str(row.balance)

        return Transaction(
            date=row.day,
            amount=amount,
            currency=block.currency,
            description=description,
            payee=counterparty,
            order_id=order_id,
            card_last4=block.key,  # used as account mapping key
            provider=self.provider_id,
            source_file=file_path,
            source_line=source_line,
            metadata=metadata,
        )

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the statement period for each currency section, quiet ones included.

        Requires parse() of file_path on this provider: reads the sections it
        kept.
        """
        return self._kept_coverages(file_path, transactions)

    def pre_reconcile(
        self,
        transactions: list[Transaction],
        context: ReconcileContext,  # noqa: ARG002
    ) -> list[Transaction]:
        return self._merge_exchange_pairs(transactions)

    @staticmethod
    def _merge_exchange_pairs(
        transactions: list[Transaction],
    ) -> list[Transaction]:
        """Merge the two rows of each currency exchange into one priced entry.

        An exchange appears once per currency section, both rows sharing an
        order_id. The sell side (positive amount) is kept with the buy amount
        as its price, so the output uses @@.
        """
        exchange_by_id: dict[str, list[Transaction]] = {}
        result: list[Transaction] = []

        for txn in transactions:
            if txn.order_id and "exchange" in txn.description.lower():
                exchange_by_id.setdefault(txn.order_id, []).append(txn)
            else:
                result.append(txn)

        for _order_id, group in exchange_by_id.items():
            if len(group) != 2:
                result.extend(group)
                continue

            sell = next((t for t in group if t.amount > 0), None)
            buy = next((t for t in group if t.amount < 0), None)
            if not sell or not buy:
                result.extend(group)
                continue

            result.append(
                sell.model_copy(
                    update={
                        "price_amount": abs(buy.amount),
                        "price_currency": buy.currency,
                        "description": f"Currency Exchange ({sell.currency}→{buy.currency})",
                    }
                )
            )

        result.sort(key=lambda t: t.date)
        return result

    @staticmethod
    def _parse_date(date_str: str) -> date | None:
        match = re.match(r"(\d{1,2})\s+(\w{3})\s+(\d{4})", date_str)
        if not match:
            return None
        day = int(match.group(1))
        month = ENGLISH_MONTHS.get(match.group(2))
        year = int(match.group(3))
        if month is None:
            return None
        try:
            return date(year, month, day)
        except ValueError:
            return None

    @staticmethod
    def _extract_order_id(detail_lines: list[str]) -> str | None:
        """The number after "Transaction number" / "交易编号", past a colon or on the next line."""
        for i, line in enumerate(detail_lines):
            if "Transaction number" in line or "交易编号" in line:
                after_colon = line.split(":")[-1].strip() if ":" in line else ""
                if after_colon and after_colon[0].isdigit():
                    return after_colon
                if (
                    i + 1 < len(detail_lines)
                    and detail_lines[i + 1]
                    and detail_lines[i + 1][0].isdigit()
                ):
                    return detail_lines[i + 1]
        return None

    @staticmethod
    def _extract_exchange_info(detail_lines: list[str]) -> str | None:
        for line in detail_lines:
            if line.startswith("sell"):
                return line
        return None

    @staticmethod
    def _extract_counterparty(detail_lines: list[str]) -> str | None:
        """The first line starting with a capital or CJK letter that holds a masked "*" name.

        Exchange, reversal and digit-led lines are skipped.
        """
        for line in detail_lines:
            if any(
                kw in line
                for kw in [
                    "货币兑换",
                    "sell",
                    "Exchange rate",
                    "Transaction number",
                    "消费冲正",
                ]
            ):
                continue
            if line and line[0].isdigit():
                continue
            if re.match(r"^[A-Z\u4e00-\u9fff]", line) and "*" in line:
                return line
        return None

    @staticmethod
    def _is_refund_type(
        description: str, detail_lines: list[str], counterparty: str | None
    ) -> bool:
        """Match refund markers in the leading bilingual type lines only."""
        type_lines = [description]
        has_cjk = bool(_CJK_RE.search(description))
        for line in detail_lines:
            if has_cjk or line == counterparty or _DETAIL_META_RE.search(line):
                break
            type_lines.append(line)
            has_cjk = bool(_CJK_RE.search(line))
        type_text = " ".join(type_lines)
        return bool(_REFUND_RE.search(type_text)) and not _EXCLUDED_REFUND_RE.search(
            type_text
        )

    def _extract_statement_period(self, doc) -> tuple[date, date] | None:
        if doc.page_count < 1:
            return None
        if match := _PERIOD_RE.search(doc[0].get_text()):
            start = self._parse_date(match.group(1))
            end = self._parse_date(match.group(2))
            if start and end:
                return (start, end)
        return None
