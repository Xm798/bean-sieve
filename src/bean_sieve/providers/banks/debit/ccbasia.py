"""China Construction Bank (Asia) consolidated account statement provider."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from enum import Enum
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, pdf_cells
from ..._tabular import ENGLISH_MONTH_NAMES, ENGLISH_MONTHS
from ...base import BaseProvider
from .._hk_deposit import (
    X_TOLERANCE,
    AmountColumns,
    Block,
    BlockReader,
    Column,
    LineKind,
    at,
    block_coverages,
    line_at,
    right_of,
    split_line,
    statement_period,
)

_DETECTION_MARKERS = (
    "財務總結(港元等值)",
    "Financial Summary(HKD Equiv.)",
    "戶口結餘綜合概況",
)

_DATE_LABEL = "日期 Statement Date"
_SECTION_TITLE = "戶口進支記錄 Detailed Account Activities"
_HEADER_ZH = ["帳戶/交易日期", "詳情", "生效日", "存入", "支出", "結餘"]
_HEADER_EN = [
    "Account/Trans. Date",
    "Description",
    "Value Date",
    "Deposit",
    "Withdrawal",
    "Balance",
]
_AMOUNT_LABELS = {
    "Deposit": Column.DEPOSIT,
    "Withdrawal": Column.WITHDRAWAL,
    "Balance": Column.BALANCE,
}
_TIME_DEPOSIT_HEADER = "存款類別/號碼/保證利率"
_NOTICE_PREFIX = "如需要提供本行存款戶口號碼"
_OPENING = "BALANCE B/F"
_CLOSING = "ENDING BALANCE"
# Chinese product heading -> the English line printed below it.
_PRODUCTS = {
    "多種貨幣儲蓄戶口": "Multi-Currency Statement Savings Account",
    "月結單儲蓄戶口": "Statement Savings Account",
}

_DATE_X = 80.0
_DESCRIPTION_X = 177.0
# The Value Date column header starts at 290.5; description cells end well
# before it.
_VALUE_DATE_X = 260.0

_STATEMENT_DATE_RE = re.compile(r"^([A-Z][a-z]+) (\d{1,2}), (\d{4})$")
_ROW_DATE_RE = re.compile(r"^([A-Z][a-z]{2}) (\d{1,2}), (\d{2})$")
_BLOCK_RE = re.compile(r"^(\d{12}) - ([A-Z]{3})$")
# The transaction type closes every row: Chinese immediately followed by
# English (轉帳Fund Transfer).
_TYPE_RE = re.compile(r"^[一-鿿]+[A-Za-z][A-Za-z ]*$")
# A long English part of the type wraps by word onto one line below it
# (信用卡還款Credit Card, then Repayment).
_TYPE_WRAP_RE = re.compile(r"^[A-Za-z]+(?: [A-Za-z]+)*$")
# Lines of the description column end by x=278.0; the wrapped type seen
# would end at 288.6 on one line.
_WRAP_EDGE = 283.0
# A space is about this many em wide (Helvetica's 278 units).
_SPACE_EM = 0.278


def _normalised(cells: list[PdfCell]) -> list[PdfCell]:
    """The bank pads labels and dates with runs of spaces inside one cell."""
    return [replace(cell, text=" ".join(cell.text.split())) for cell in cells]


def _texts(line: list[PdfCell]) -> list[str]:
    return [cell.text for cell in line]


def _wraps(type_end: float, cells: list[PdfCell]) -> bool:
    """Whether the line holds the English words of the type ending at ``type_end``.

    It does when its first word would have run past the wrap edge on the
    type's own line.
    """
    if len(cells) != 1:
        return False
    cell = cells[0]
    if not (at(cell, _DESCRIPTION_X) and _TYPE_WRAP_RE.match(cell.text)):
        return False
    word = cell.text.split(" ")[0]
    # The cell's width shared out by characters stands in for the word's own.
    width = (cell.x1 - cell.x0) * len(word) / len(cell.text)
    return type_end + _SPACE_EM * cell.size + width > _WRAP_EDGE


class _State(Enum):
    BEFORE = "before"
    OPEN = "open"
    ENDED = "ended"


class _Reader:
    """Reads the activity table of one statement, page by page."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.table = BlockReader(
            file_path, opening_labels=[_OPENING], closing_labels=[_CLOSING]
        )
        self.statement_date: date | None = None
        self.state = _State.BEFORE
        self.page_number = 0
        self.columns: AmountColumns | None = None
        self.product: str | None = None
        self.product_has_block = True
        self.awaiting_english = False
        self.block: Block | None = None
        # Right edge of the previous line when it printed a row's type.
        self.type_end: float | None = None
        self.products: dict[str, str] = {}
        self.numbers: dict[str, str] = {}

    def error(self, message: str) -> ValueError:
        return self.table.error(message)

    def page(self, number: int, cells: list[PdfCell]) -> None:
        if not cells:
            return
        lines = cell_lines(_normalised(cells))
        self.read_date(number, lines)
        previous, self.page_number = self.page_number, number
        if self.state is _State.ENDED:
            self.reject_activity(lines)
            return
        title = next(
            (i for i, line in enumerate(lines) if _texts(line) == [_SECTION_TITLE]),
            None,
        )
        header = [] if title is None else lines[title + 1 : title + 3]
        repeats_header = [_texts(line) for line in header] == [_HEADER_ZH, _HEADER_EN]
        if self.state is _State.OPEN and not repeats_header:
            # The table ended with the previous page; this one only follows it.
            self.end_table(
                f"at the end of page {previous}: page {number} does not repeat"
                " its column header"
            )
            self.reject_activity(lines)
            return
        if title is None:
            return
        rest = lines[title + 3 :]
        end = next(
            (
                i
                for i, line in enumerate(rest)
                if line[0].text == _TIME_DEPOSIT_HEADER
                or line[0].text.startswith(_NOTICE_PREFIX)
            ),
            None,
        )
        body = rest if end is None else rest[:end]
        if not repeats_header:
            raise self.error(
                f"page {number}: {_SECTION_TITLE} is not followed by its column header"
            )
        self.columns = AmountColumns.from_header(header[1], _AMOUNT_LABELS)
        if self.columns is None:
            raise self.error(f"page {number}: unreadable column header")
        if self.state is _State.OPEN:
            self.resume(previous, body)
        self.state = _State.OPEN
        for line in body:
            self.line(line)
        if end is not None:
            self.end_table(f"on page {number}")
            self.reject_activity(rest[end:])

    def resume(self, previous: int, body: list[list[PdfCell]]) -> None:
        """Requires the page break to fall between two complete lines of the grammar.

        A break inside a block was seen only between two complete rows, the
        page going on with the next dated row and reprinting no heading. Lines
        of one row, or a product heading and its accounts, split by the break
        would have to be joined across pages in a layout never seen.
        """
        where = f"between page {previous} and page {self.page_number}"
        if self.awaiting_english or not self.product_has_block:
            raise self.error(
                f"activity table breaks {where} inside product {self.product!r}"
            )
        block = self.block
        if block is None or block.closing is not None:
            return
        if block.rows and not _TYPE_RE.match(block.rows[-1].descriptions[-1]):
            raise self.table.block_error(
                block,
                f"activity table breaks {where} inside row {len(block.rows)}"
                f" ({block.rows[-1].day})",
            )
        first = body[0][0] if body else None
        if first is not None and not (
            at(first, _DATE_X) and _ROW_DATE_RE.match(first.text)
        ):
            raise self.table.block_error(
                block,
                f"activity table breaks {where} inside a row",
                self.where(body[0]),
            )

    def end_table(self, where: str) -> None:
        """Requires every product and block to be complete where the table ends."""
        self.state = _State.ENDED
        if self.block is not None and self.block.closing is None:
            raise self.table.block_error(
                self.block, f"activity table ends before its {_CLOSING} row, {where}"
            )
        if self.awaiting_english or not self.product_has_block:
            raise self.error(
                f"activity table ends inside product {self.product!r}, {where}"
            )

    def reject_activity(self, lines: list[list[PdfCell]]) -> None:
        """Requires every line past the table's end to lie outside the activity table.

        Activity content there (a column header, a product or an account
        heading, a dated row) means the table goes on in a layout never seen:
        after an end marker, or on a page that does not repeat the column
        header. Time deposit lines start with their deposit number instead.
        """
        for line in lines:
            texts = _texts(line)
            if (
                texts in (_HEADER_ZH, _HEADER_EN)
                or (
                    len(texts) == 1
                    and (texts[0] in _PRODUCTS or _BLOCK_RE.match(texts[0]))
                )
                or (at(line[0], _DATE_X) and _ROW_DATE_RE.match(texts[0]))
            ):
                raise self.error(f"activity table continues on page {self.page_number}")

    def read_date(self, number: int, lines: list[list[PdfCell]]) -> None:
        found = right_of(lines, _DATE_LABEL)
        if len(found) != 1:
            raise self.error(f"page {number} prints no {_DATE_LABEL}")
        match = _STATEMENT_DATE_RE.match(found[0])
        month = ENGLISH_MONTH_NAMES.get(match[1]) if match else None
        if match is None or month is None:
            raise self.error(f"page {number}: unreadable statement date")
        try:
            day = date(int(match[3]), month, int(match[2]))
        except ValueError:
            raise self.error(f"page {number}: unreadable statement date") from None
        if self.statement_date is None:
            self.statement_date = day
        elif day != self.statement_date:
            raise self.error(
                f"page {number} statement date {day} differs from {self.statement_date}"
            )

    def where(self, line: list[PdfCell]) -> str:
        return line_at(self.page_number, line)

    def line(self, line: list[PdfCell]) -> None:
        texts = _texts(line)
        type_end, self.type_end = self.type_end, None
        if self.awaiting_english:
            assert self.product is not None
            expected = _PRODUCTS[self.product]
            if texts != [expected]:
                raise self.error(
                    f"{self.where(line)}: product heading {self.product!r} not"
                    f" followed by {expected!r}"
                )
            self.awaiting_english = False
            return
        first = line[0]
        if len(line) == 1 and first.text in _PRODUCTS:
            self.require_closed(first.text)
            if not self.product_has_block:
                raise self.error(f"product {self.product!r} lists no account")
            self.product = first.text
            self.product_has_block = False
            self.awaiting_english = True
            return
        if len(line) == 1 and (match := _BLOCK_RE.match(first.text)):
            self.enter(*match.groups())
            return
        if at(first, _DATE_X) and _ROW_DATE_RE.match(first.text):
            self.dated(line)
            return
        if at(first, _DESCRIPTION_X) and self.block is not None:
            self.continuation(line, type_end)
            return
        raise self.error(f"{self.where(line)}: unexpected line in the activity table")

    def require_closed(self, heading: str) -> None:
        if self.block is not None and self.block.closing is None:
            raise self.error(
                f"{heading!r} printed before the {_CLOSING} row of {self.block.name}"
            )

    def enter(self, number: str, currency: str) -> None:
        key = number[-4:]
        heading = f"{key} - {currency}"
        if self.product is None:
            raise self.error(f"account {heading!r} before any product heading")
        self.require_closed(heading)
        product = self.products.setdefault(number, self.product)
        if product != self.product:
            raise self.error(
                f"account {key} listed under {product!r} and {self.product!r}"
            )
        owner = self.numbers.setdefault(key, number)
        if owner != number:
            raise self.error(f"two account numbers share the suffix {key}")
        self.block = self.table.enter(key, currency)
        self.product_has_block = True

    def row_day(self, text: str) -> date:
        assert self.statement_date is not None
        match = _ROW_DATE_RE.match(text)
        month = ENGLISH_MONTHS.get(match[1]) if match else None
        if match is None or month is None:
            raise self.error(f"unreadable row date {text!r}")
        year = self.statement_date.year // 100 * 100 + int(match[3])
        if year > self.statement_date.year:
            year -= 100
        try:
            return date(year, month, int(match[2]))
        except ValueError:
            raise self.error(f"unreadable row date {text!r}") from None

    def description(self, cells: list[PdfCell], line: list[PdfCell]) -> str:
        for cell in cells:
            if cell.x0 >= _VALUE_DATE_X:
                raise self.error(f"{self.where(line)}: text in the Value Date column")
            if cell.x0 < _DESCRIPTION_X - X_TOLERANCE:
                raise self.error(
                    f"{self.where(line)}: unexpected line in the activity table"
                )
        return " ".join(cell.text for cell in cells)

    def dated(self, line: list[PdfCell]) -> None:
        assert self.columns is not None
        where = self.where(line)
        parts = split_line(line, self.columns, self.file_path, where=where)
        day = self.row_day(parts.text[0].text)
        block = self.block
        if block is None:
            raise self.error(f"{where}: row of {day} before any account heading")
        description = self.description(parts.text[1:], line)
        if not description:
            raise self.error(f"{where}: row of {day} has no description")
        kind = self.table.kind(description)
        if kind is LineKind.ROW and Column.BALANCE not in parts.amounts:
            raise self.table.block_error(
                block, f"row {len(block.rows) + 1} ({day}) prints no balance", where
            )
        self.table.add(block, day, description, parts.amounts, where=where)
        if kind is LineKind.ROW and _TYPE_RE.match(description):
            self.type_end = parts.text[-1].x1

    def continuation(self, line: list[PdfCell], type_end: float | None) -> None:
        assert self.columns is not None and self.block is not None
        where = self.where(line)
        parts = split_line(line, self.columns, self.file_path, where=where)
        text = self.description(parts.text, line)
        if type_end is not None and not parts.amounts and _wraps(type_end, parts.text):
            self.block.rows[-1].descriptions[-1] += f" {text}"
            return
        self.table.add(self.block, None, text, parts.amounts, where=where)
        if not parts.amounts and _TYPE_RE.match(text):
            self.type_end = parts.text[-1].x1


def _read_blocks(file_path: Path) -> tuple[list[Block], date]:
    reader = _Reader(file_path)
    for number, cells in enumerate(pdf_cells(file_path), start=1):
        reader.page(number, cells)
    if reader.statement_date is None:
        raise reader.error("no text page")
    if reader.state is _State.OPEN:
        reader.end_table(f"at the end of page {reader.page_number}, the last page")
    if reader.state is _State.BEFORE:
        raise reader.error(f"no {_SECTION_TITLE} section")
    blocks = reader.table.blocks
    if not blocks:
        raise reader.error(f"no account in the {_SECTION_TITLE} section")
    for block in blocks:
        # statement_period lets a block without B/F share the others' date;
        # every block of these statements prints one.
        if block.opening is None:
            raise reader.error(f"{block.name} has no {_OPENING} row")
        assert block.closing is not None
        if block.closing[0] != reader.statement_date:
            raise reader.error(
                f"{block.name} {_CLOSING} dated {block.closing[0]},"
                f" the statement {reader.statement_date}"
            )
    return blocks, reader.statement_date


@register_provider
class CCBAsiaDebitProvider(BaseProvider):
    """
    Provider for China Construction Bank (Asia) consolidated account statements (PDF).

    File format:
    - Page header with 日期 Statement Date (``Month DD, YYYY``) on every text
      page; a trailing page without any text is skipped
    - Page 1 is the financial and account summary, not parsed
    - 戶口進支記錄 Detailed Account Activities: a bilingual column header,
      then per product (多種貨幣儲蓄戶口 / 月結單儲蓄戶口) one block per
      ``<account number> - <currency>`` heading; the same account number may
      head several currency blocks
    - Each block opens with 上次結餘 BALANCE B/F, dated the previous statement
      date, and closes with 結餘 ENDING BALANCE, dated the statement date. A
      row prints its narrative on the dated line and the lines below, and its
      bilingual transaction type last, a long English part wrapped onto
      further lines
    - A page the table runs onto repeats the section title and both column
      header lines, then goes on with the interrupted block's next dated row
      without reprinting its headings
    - The time deposit table and the closing notice follow the activities;
      a later page may repeat the section title over them
    - No printed period: it runs from the day after the B/F date to the
      statement date
    """

    provider_id = "ccbasia_debit"
    provider_name = "建银亚洲"
    supported_formats = [".pdf"]
    coverage_priority = ("statement",)

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        return cls._first_page_with(file_path, _DETECTION_MARKERS) is not None

    def parse(self, file_path: Path) -> list[Transaction]:
        blocks, statement_date = _read_blocks(file_path)
        period = statement_period(blocks, statement_date, file_path)
        transactions: list[Transaction] = []
        for block in blocks:
            for index, row in enumerate(block.rows, start=1):
                *narrative, kind = row.descriptions
                if not _TYPE_RE.match(kind):
                    raise ValueError(
                        f"{file_path}: {block.name}: row {index} ({row.day})"
                        " ends without a transaction type"
                    )
                transactions.append(
                    Transaction(
                        date=row.day,
                        amount=row.amount,
                        currency=block.currency,
                        description=" ".join(narrative) or kind,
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
        self._keep_coverages(file_path, block_coverages(blocks, period))
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the statement period for each account, quiet ones included.

        Requires parse() of file_path on this provider: reads the blocks it
        kept.
        """
        return self._kept_coverages(file_path, transactions)
