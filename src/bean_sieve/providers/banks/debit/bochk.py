"""Bank of China (Hong Kong) consolidated monthly statement (綜合月結單) provider."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, first_page_text, is_size, pdf_cells
from ...base import BaseProvider
from .._hk_deposit import (
    AmountColumns,
    Block,
    BlockReader,
    Column,
    LineKind,
    block_coverages,
    line_at,
    split_line,
    statement_period,
    with_rows,
)

_TITLE = "綜合月結單"
_SITE = "www.bochk.com"

_DATE_LABEL = "月結單日期"
_PAGE_LABEL = "頁數"
_FOOTER_PREFIX = "地址："
_SECTION_TITLE = "賬戶交易詳情"
_SECTION_END_PREFIX = "以中銀卡"
_NOTICES_TITLE = "重要事項"
_CATEGORY = "存款"
_SUBCATEGORY = "儲蓄賬戶"
_HKD_ACCOUNT = "港元儲蓄"
_FOREIGN_ACCOUNT = "外幣儲蓄"
_OPENING = "承前結餘"
_CLOSING = "今期結餘"
_HEADER = ["日期", "交易摘要", "存入", "提取", "原幣結餘"]
_AMOUNT_LABELS = {
    "存入": Column.DEPOSIT,
    "提取": Column.WITHDRAWAL,
    "原幣結餘": Column.BALANCE,
}

_CATEGORY_SIZE = 13.0
_SUBCATEGORY_SIZE = 11.5
_HEADING_SIZE = 10.5
# Cells of one column start within this many points of each other.
_X_TOLERANCE = 3.0

_DATE_RE = re.compile(r"^\d{4}/\d{2}/\d{2}$")
_HEADING_RE = re.compile(r"^(\S+) \((\d{3}-\d{3}-\d-\d{6}-\d)\)$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
# A debit-card row's detail opens with the card trade date; a rebate's opens
# with "REBATE MCI:" and is credited on its row date.
_MCI_RE = re.compile(r"^MCI:(\d{4}/\d{2}/\d{2})/ ?")


def _ymd(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%Y/%m/%d").date()
    except ValueError:
        return None


class _Reader:
    """Reads the transaction section of one statement, page by page."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.table = BlockReader(
            file_path, opening_labels=[_OPENING], closing_labels=[_CLOSING]
        )
        self.statement_date: date | None = None
        self.in_section = False
        self.ended = False
        self.account: tuple[str, str] | None = None
        self.owners: dict[str, str] = {}
        self.columns: AmountColumns | None = None
        self.description_x = 0.0
        self.block: Block | None = None
        self.prev_kind = ""
        self.page_number = 0

    def error(self, message: str) -> ValueError:
        return self.table.error(message)

    def day(self, text: str) -> date:
        if (day := _ymd(text)) is None:
            raise self.error(f"unreadable date {text!r}")
        return day

    def page(self, number: int, cells: list[PdfCell]) -> None:
        self.page_number = number
        lines = cell_lines(cells)
        header_end = next(
            (
                i
                for i, line in enumerate(lines)
                if any(cell.text == _PAGE_LABEL for cell in line)
            ),
            None,
        )
        if header_end is None:
            raise self.error(f"page {number} has no {_PAGE_LABEL} line")
        self.read_date(number, lines[: header_end + 1])
        footer = next(
            (
                i
                for i, line in enumerate(lines)
                if line[0].text.startswith(_FOOTER_PREFIX)
            ),
            len(lines),
        )
        for line in lines[header_end + 1 : footer]:
            if self.ended:
                return
            if not self.in_section:
                self.in_section = [c.text for c in line] == [_SECTION_TITLE]
                continue
            self.line(line)

    def read_date(self, number: int, header: list[list[PdfCell]]) -> None:
        found = [
            line[i + 1].text
            for line in header
            for i, cell in enumerate(line[:-1])
            if cell.text == _DATE_LABEL
        ]
        if len(found) != 1 or not _DATE_RE.match(found[0]):
            raise self.error(f"page {number} prints no {_DATE_LABEL}")
        day = self.day(found[0])
        if self.statement_date is None:
            self.statement_date = day
        elif day != self.statement_date:
            raise self.error(
                f"page {number} {_DATE_LABEL} {day} differs from {self.statement_date}"
            )

    def line(self, line: list[PdfCell]) -> None:
        texts = [cell.text for cell in line]
        first = line[0]
        if first.text.startswith(_SECTION_END_PREFIX) or texts == [_NOTICES_TITLE]:
            self.ended = True
            return
        if len(line) == 1 and is_size(first, _CATEGORY_SIZE):
            if first.text != _CATEGORY:
                raise self.error(
                    f"{line_at(self.page_number, line)}: unsupported section,"
                    f" only {_CATEGORY} is read"
                )
            return
        if len(line) == 1 and is_size(first, _SUBCATEGORY_SIZE):
            if first.text != _SUBCATEGORY:
                raise self.error(
                    f"{line_at(self.page_number, line)}: unsupported section,"
                    f" only {_SUBCATEGORY} is read"
                )
            return
        if len(line) == 1 and is_size(first, _HEADING_SIZE):
            self.heading(line_at(self.page_number, line), first.text)
            return
        if texts == _HEADER:
            self.header(line)
            return
        if (
            len(line) == 1
            and _CURRENCY_RE.match(first.text)
            and abs(first.x0 - self.description_x) <= _X_TOLERANCE
            and self.prev_kind in ("header", "closing")
            and not self.resumed_hkd()
        ):
            self.currency(first.text)
            return
        self.table_line(line)

    def resumed_hkd(self) -> bool:
        """Whether the HKD block already holds rows.

        A three-letter line after its repeated column header is then a detail
        line (``ATM``) carried over a page break: 港元儲蓄 prints no currency
        line.
        """
        return (
            self.account is not None
            and self.account[0] == _HKD_ACCOUNT
            and self.block is not None
            and bool(self.block.rows)
        )

    def heading(self, where: str, text: str) -> None:
        match = _HEADING_RE.match(text)
        if match is None:
            raise self.error(f"{where}: unrecognised account heading")
        name, number = match.groups()
        if name not in (_HKD_ACCOUNT, _FOREIGN_ACCOUNT):
            raise self.error(f"{where}: unsupported account {name!r}")
        self.account = (name, number)
        self.columns = None
        self.block = None
        self.prev_kind = "heading"

    def header(self, line: list[PdfCell]) -> None:
        if self.account is None or self.prev_kind != "heading":
            raise self.error("column header outside an account heading")
        self.columns = AmountColumns.from_header(line, _AMOUNT_LABELS)
        if self.columns is None:
            raise self.error(
                f"{line_at(self.page_number, line)}: unreadable column header"
            )
        self.description_x = line[1].x0
        if self.account[0] == _HKD_ACCOUNT:
            self.open("HKD", self.account[1])
        self.prev_kind = "header"

    def currency(self, code: str) -> None:
        if self.account is None or self.account[0] != _FOREIGN_ACCOUNT:
            raise self.error(f"currency line {code!r} outside {_FOREIGN_ACCOUNT}")
        self.open(code, self.account[1])
        self.prev_kind = "currency"

    def open(self, code: str, number: str) -> None:
        owner = self.owners.setdefault(code, number)
        if owner != number:
            raise self.error(f"{code} printed under two account numbers")
        self.block = self.table.enter(code, code)

    def table_line(self, line: list[PdfCell]) -> None:
        where = line_at(self.page_number, line)
        if self.block is None or self.columns is None:
            raise self.error(f"{where}: unexpected line")
        block = self.block
        parts = split_line(line, self.columns, self.file_path, where=where)
        text = parts.text
        if text and _DATE_RE.match(text[0].text):
            day = self.day(text[0].text)
            description = " ".join(cell.text for cell in text[1:])
            if not description:
                raise self.error(f"{where}: row of {day} has no transaction type")
            kind = self.table.kind(description)
            if kind is LineKind.ROW and Column.BALANCE not in parts.amounts:
                raise self.table.block_error(
                    block, f"row {len(block.rows) + 1} ({day}) prints no balance", where
                )
            self.table.add(block, day, description, parts.amounts, where=where)
            self.prev_kind = kind.value
            return
        if not text or any(
            cell.x0 < self.description_x - _X_TOLERANCE for cell in text
        ):
            raise self.error(f"{where}: unexpected line")
        self.table.add(
            block,
            None,
            " ".join(cell.text for cell in text),
            parts.amounts,
            where=where,
        )
        self.prev_kind = "continuation"


def _read_blocks(file_path: Path) -> tuple[list[Block], date]:
    reader = _Reader(file_path)
    for number, cells in enumerate(pdf_cells(file_path), start=1):
        reader.page(number, cells)
    if reader.statement_date is None:
        raise reader.error("no pages")
    if not reader.in_section:
        raise reader.error(f"no {_SECTION_TITLE} section")
    if not reader.ended:
        raise reader.error(f"{_SECTION_TITLE} section never ends")
    blocks = reader.table.blocks
    if not blocks:
        raise reader.error(f"no account in the {_SECTION_TITLE} section")
    for block in blocks:
        if block.closing is None:
            raise reader.error(f"{block.name} has no {_CLOSING} row")
        if block.closing[0] != reader.statement_date:
            raise reader.error(
                f"{block.name} {_CLOSING} dated {block.closing[0]},"
                f" the statement {reader.statement_date}"
            )
    return blocks, reader.statement_date


@register_provider
class BOCHKDebitProvider(BaseProvider):
    """
    Provider for Bank of China (Hong Kong) consolidated monthly statements (PDF).

    File format:
    - Page header with 月結單日期 (statement date, ``YYYY/MM/DD``) on every page
    - 賬戶交易詳情 lists 存款 / 儲蓄賬戶 accounts: 港元儲蓄 (HKD) as one table,
      外幣儲蓄 as one table per currency line
    - Table: 日期 | 交易摘要 | 存入 | 提取 | 原幣結餘, oldest first; each
      table opens with a 承前結餘 row (absent for a currency first used in
      the period) and closes with a 今期結餘 row. Detail lines sit below the
      dated line; amounts are right-aligned
    - A table broken by a page repeats its heading, column header and
      currency line on the next page
    - No printed period: it runs from the day after the 承前結餘 date (the
      previous statement date) to the statement date
    """

    provider_id = "bochk_debit"
    provider_name = "中银香港"
    supported_formats = [".pdf"]
    coverage_priority = ("statement",)

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, list[Coverage]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        try:
            text = first_page_text(file_path)
        except Exception:
            return False
        return _TITLE in text and _SITE in text

    def parse(self, file_path: Path) -> list[Transaction]:
        blocks, statement_date = _read_blocks(file_path)
        period = statement_period(blocks, statement_date, file_path)
        transactions: list[Transaction] = []
        for block in blocks:
            for index, row in enumerate(block.rows, start=1):
                kind, *details = row.descriptions
                detail = " ".join(details)
                trade_day: date | None = None
                if match := _MCI_RE.match(detail):
                    place = f"{file_path}: {block.name}: row {index} ({row.day})"
                    trade_day = _ymd(match[1])
                    if trade_day is None:
                        raise ValueError(f"{place}: unreadable card date {match[1]}")
                    if trade_day > row.day:
                        raise ValueError(
                            f"{place}: card date {trade_day} after the row date"
                        )
                    detail = detail[match.end() :]
                transactions.append(
                    Transaction(
                        date=trade_day or row.day,
                        post_date=row.day if trade_day else None,
                        amount=row.amount,
                        currency=block.currency,
                        description=detail or kind,
                        card_last4=block.key,
                        provider=self.provider_id,
                        source_file=file_path,
                        source_line=len(transactions) + 1,
                        metadata={
                            "transaction_type": kind,
                            "balance": str(row.balance),
                        },
                    )
                )
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = block_coverages(blocks, period)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the statement period for each currency, quiet ones included.

        Requires parse() of file_path on this provider: reads the blocks it
        kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return with_rows(self._coverages[file_path], transactions)
