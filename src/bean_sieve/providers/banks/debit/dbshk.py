"""DBS Bank (Hong Kong) consolidated statement provider (deposit accounts)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, pdf_cells, pdf_text
from ..._tabular import ENGLISH_MONTHS
from ...base import BaseProvider
from .._hk_deposit import (
    AmountColumns,
    Block,
    BlockReader,
    Column,
    LineKind,
    block_coverages,
    split_line,
    statement_period,
    with_rows,
)

_DETECTION_MARKERS = ("DBS Bank (Hong Kong) Limited", "Consolidated Statement Overview")

_OVERVIEW_TITLE = "綜合月結單概況 Consolidated Statement Overview"
_SECTION_TITLE = "戶口總覽及交易詳情 Summary & Transaction History"
_CASH = "現金 Cash"
_OTHERS = "其他 Others"
_SUBTITLE = "交易詳情 Transaction History"
_HEADER_ZH = "交易日期 交易詳情 貨幣 存入 支出 結餘"
_HEADER_EN = "Transaction Date Transaction CUR Deposits Withdrawal Balance"
_CONTINUED_FROM = "承接上頁 Continued from previous page"
_CONTINUED_INTO = "下頁待續 Continued into next page"
_FOOTER_PREFIX = "星展銀行"
_OPENING = "承上結餘 BALANCE BROUGHT FORWARD"
_CLOSING = "戶口結餘 CLOSING BALANCE"
_AMOUNT_LABELS = {
    "Deposits": Column.DEPOSIT,
    "Withdrawal": Column.WITHDRAWAL,
    "Balance": Column.BALANCE,
}
_HKD = "HKD"

_PAGE_RE = re.compile(r"^頁 Page: \d+/\d+$")
_COVER_DATE_RE = re.compile(r"^截至 As of (\d{2}-[A-Z]{3}-\d{4})$")
# get_text() may or may not put spaces between the words the bank writes as
# separate spans.
_HEADER_DATE_RE = re.compile(
    r"結單日期\s*Statement\s+as\s+of:\s*(\d{2}-[A-Z]{3}-\d{4})"
)
_ACCOUNT_RE = re.compile(
    r"^多種貨幣儲蓄戶口 Multi-Currency Savings Account Account Number: (\d{3}-\d{3}-\d{9})$"
)
_HKD_TOTAL_RE = re.compile(r"^港幣存款 HKD Deposits ([\d,]+\.\d{2})$")
_FCY_TOTAL_RE = re.compile(r"^外幣存款 FCY Deposits ([\d,]+\.\d{2})$")
_DATE_RE = re.compile(r"^(\d{2})-([A-Z]{3})-(\d{4})$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

# The notes column and the page-header titles start right of the table's
# right edge (599.6); their tops interleave with table lines.
_NOTES_X = 620.0
_TITLE_SIZE = 13.0
_PART_SIZE = 11.0
_ACCOUNT_SIZE = 10.0
_TABLE_SIZE = 7.0
_SIZE_TOLERANCE = 0.25
# Cells of one column start (or centre) within this many points of each other.
_X_TOLERANCE = 3.0
# The bank writes one span per word; words of one token touch.
_TOUCHING_GAP = 1.0


def _join(cells: Sequence[PdfCell]) -> str:
    parts: list[str] = []
    for i, cell in enumerate(cells):
        if i and cell.x0 - cells[i - 1].x1 >= _TOUCHING_GAP:
            parts.append(" ")
        parts.append(cell.text)
    return " ".join("".join(parts).split())


def _is_size(cell: PdfCell, size: float) -> bool:
    return abs(cell.size - size) <= _SIZE_TOLERANCE


def _day(text: str) -> date | None:
    match = _DATE_RE.match(text)
    month = ENGLISH_MONTHS.get(match[2].capitalize()) if match else None
    if match is None or month is None:
        return None
    try:
        return date(int(match[3]), month, int(match[1]))
    except ValueError:
        return None


def _cropped_lines(cells: list[PdfCell]) -> list[list[PdfCell]]:
    return cell_lines(c for c in cells if c.x0 < _NOTES_X)


class _Reader:
    """Reads the cash part of the Summary & Transaction History section, page by page."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.table = BlockReader(
            file_path, opening_labels=[_OPENING], closing_labels=[_CLOSING]
        )
        self.started = False
        self.ended = False
        self.numbers: dict[str, str] = {}
        self.key: str | None = None
        self.block: Block | None = None
        self.equivalents: dict[tuple[str, str], Decimal] = {}
        self.awaiting_equivalent = False
        self.anchor_x: float | None = None
        # Per page: the line expected next before the table starts.
        self.expect = ""
        # Whether the next column header is the first of a continuation page,
        # the only place 承接上頁 may follow it.
        self.continuing = False
        self.columns: AmountColumns | None = None
        self.cur_centre = 0.0
        self.date_x = 0.0
        self.page_done = False

    def error(self, message: str) -> ValueError:
        return self.table.error(message)

    def page(self, number: int, cells: list[PdfCell]) -> None:
        lines = _cropped_lines(cells)
        footer = next(
            (
                i
                for i, line in enumerate(lines)
                if line[0].text.startswith(_FOOTER_PREFIX)
            ),
            len(lines),
        )
        lines = lines[:footer]
        title = next(
            (
                i
                for i, line in enumerate(lines)
                if _join(line) == _SECTION_TITLE and _is_size(line[0], _TITLE_SIZE)
            ),
            None,
        )
        if title is None:
            if self.started:
                self.finish(f"page {number}")
            return
        if not any(_PAGE_RE.match(_join(line)) for line in lines[:title]):
            raise self.error(f"page {number}: no page number above the section title")
        first_page = not self.started
        self.started = True
        self.columns = None
        self.expect = "cash" if first_page else "heading"
        self.continuing = not first_page
        self.page_done = False
        for line in lines[title + 1 :]:
            self.line(number, line)
            if self.ended:
                return

    def finish(self, where: str) -> None:
        """Ends the section; requires every block complete."""
        if self.awaiting_equivalent:
            raise self.error(f"{where}: section ends before an HKD-equivalent line")
        if self.block is not None and self.block.closing is None:
            raise self.error(
                f"{where}: section ends inside the {self.block.currency} block"
            )
        self.ended = True

    def line(self, number: int, line: list[PdfCell]) -> None:
        text = _join(line)
        first = line[0]
        where = f"page {number} line at {first.top:.1f}"
        if self.page_done:
            raise self.error(f"{where}: line after the continued-into marker")
        if self.awaiting_equivalent:
            if self.expect != "table" or not _is_size(first, _TABLE_SIZE):
                raise self.error(f"{where}: HKD-equivalent line missing")
            self.table_line(where, line)
            return
        if _is_size(first, _PART_SIZE):
            if text == _OTHERS:
                self.finish(where)
            elif text != _CASH:
                raise self.error(f"{where}: unsupported section")
            elif self.expect != "cash":
                raise self.error(f"{where}: {_CASH} part out of place")
            else:
                self.expect = "heading"
            return
        if self.expect == "cash":
            raise self.error(f"{where}: no {_CASH} part before the accounts")
        if _is_size(first, _ACCOUNT_SIZE):
            self.heading(where, text)
            return
        if self.expect == "subtitle":
            if text != _SUBTITLE:
                raise self.error(
                    f"{where}: account heading not followed by {_SUBTITLE}"
                )
            self.expect = "header_zh"
            return
        if self.expect == "header_zh":
            if text != _HEADER_ZH:
                raise self.error(f"{where}: unreadable column header")
            self.expect = "header_en"
            return
        if self.expect == "header_en":
            self.header(where, line)
            return
        if self.columns is None:
            raise self.error(f"{where}: line before the column header")
        if self.expect == "continued_from":
            self.expect = "table"
            if text == _CONTINUED_FROM:
                return
        if text == _CONTINUED_INTO:
            self.page_done = True
            return
        self.table_line(where, line)

    def heading(self, where: str, text: str) -> None:
        if self.expect != "heading" and self.columns is None:
            raise self.error(f"{where}: unexpected account heading")
        match = _ACCOUNT_RE.match(text)
        if match is None:
            raise self.error(f"{where}: unsupported account")
        number = match[1]
        key = re.sub(r"\D", "", number)[-4:]
        owner = self.numbers.setdefault(key, number)
        if owner != number:
            raise self.error(f"two account numbers end in {key}")
        if key != self.key and self.block is not None and self.block.closing is None:
            raise self.error(f"{where}: account heading inside an open block")
        self.key = key
        self.columns = None
        self.expect = "subtitle"

    def header(self, where: str, line: list[PdfCell]) -> None:
        if _join(line) != _HEADER_EN:
            raise self.error(f"{where}: unreadable column header")
        self.columns = AmountColumns.from_header(line, _AMOUNT_LABELS)
        cur = [c for c in line if c.text == "CUR"]
        if self.columns is None or len(cur) != 1:
            raise self.error(f"{where}: unreadable column header")
        self.cur_centre = (cur[0].x0 + cur[0].x1) / 2
        self.date_x = line[0].x0
        self.expect = "continued_from" if self.continuing else "table"
        self.continuing = False

    def table_line(self, where: str, line: list[PdfCell]) -> None:
        assert self.columns is not None
        parts = split_line(line, self.columns, self.file_path)
        currencies = [
            c
            for c in parts.text
            if _CURRENCY_RE.match(c.text)
            and abs((c.x0 + c.x1) / 2 - self.cur_centre) <= _X_TOLERANCE
        ]
        if len(currencies) > 1:
            raise self.error(f"{where}: two currencies on one line")
        currency = currencies[0].text if currencies else None
        text = [c for c in parts.text if c not in currencies]
        day: date | None = None
        if (
            text
            and abs(text[0].x0 - self.date_x) <= _X_TOLERANCE
            and _DATE_RE.match(text[0].text)
        ):
            day = _day(text[0].text)
            if day is None:
                raise self.error(f"{where}: unreadable date")
            text = text[1:]
        if any(c.x0 >= self.cur_centre - _X_TOLERANCE for c in text):
            raise self.error(f"{where}: text in the currency column")

        if day is None and currency is not None:
            self.equivalent(where, currency, text, parts.amounts)
            return
        if self.awaiting_equivalent:
            raise self.error(f"{where}: HKD-equivalent line missing")
        if day is None:
            if (
                not text
                or self.anchor_x is None
                or abs(text[0].x0 - self.anchor_x) > _X_TOLERANCE
            ):
                raise self.error(f"{where}: unexpected line")
            # BlockReader's own errors would quote this line, which belongs to no row.
            if self.block is None:
                raise self.error(f"{where}: description line outside any block")
            if self.block.closing is not None:
                raise self.error(
                    f"{where}: description line after the {self.block.currency}"
                    " closing row"
                )
            if not self.block.rows:
                raise self.error(
                    f"{where}: description line before the first"
                    f" {self.block.currency} row"
                )
            self.table.add(self.block, None, _join(text), parts.amounts)
            return

        if currency is None:
            raise self.error(f"{where}: dated line without a currency")
        description = _join(text)
        kind = self.table.kind(description)
        if kind is LineKind.OPENING:
            if self.block is not None and self.block.closing is None:
                raise self.error(
                    f"{where}: brought-forward row before the {self.block.currency}"
                    " block closed"
                )
            assert self.key is not None
            self.block = self.table.enter(self.key, currency)
        elif self.block is None or self.block.closing is not None:
            raise self.error(f"{where}: row outside any block")
        elif currency != self.block.currency:
            raise self.error(
                f"{where}: {currency} row in the {self.block.currency} block"
            )
        if kind is LineKind.ROW:
            if Column.BALANCE not in parts.amounts:
                raise self.error(f"{where}: row prints no balance")
            self.anchor_x = text[0].x0 if text else None
        self.table.add(self.block, day, description, parts.amounts)
        if kind is LineKind.CLOSING and currency != _HKD:
            self.awaiting_equivalent = True

    def equivalent(
        self,
        where: str,
        currency: str,
        text: list[PdfCell],
        amounts: dict[Column, Decimal],
    ) -> None:
        if not self.awaiting_equivalent or self.block is None:
            raise self.error(f"{where}: misplaced HKD-equivalent line")
        if currency != _HKD or text or set(amounts) != {Column.BALANCE}:
            raise self.error(f"{where}: malformed HKD-equivalent line")
        self.equivalents[self.block.key, self.block.currency] = amounts[Column.BALANCE]
        self.awaiting_equivalent = False


def _statement_date(file_path: Path, cover: list[PdfCell]) -> date:
    found = [
        match[1]
        for line in cell_lines(cover)
        if (match := _COVER_DATE_RE.match(_join(line)))
    ]
    if len(found) != 1:
        raise ValueError(f"{file_path}: expected one 截至 As of date on the cover")
    statement_date = _day(found[0])
    if statement_date is None:
        raise ValueError(f"{file_path}: unreadable statement date {found[0]!r}")
    printed = _HEADER_DATE_RE.findall(pdf_text(file_path))
    if not printed:
        raise ValueError(f"{file_path}: no 結單日期 Statement as of date")
    if any(_day(text) != statement_date for text in printed):
        raise ValueError(
            f"{file_path}: page headers disagree with the cover's statement date"
        )
    return statement_date


def _check_overview(
    file_path: Path,
    pages: list[list[PdfCell]],
    blocks: Sequence[Block],
    equivalents: dict[tuple[str, str], Decimal],
) -> None:
    overview: list[list[str]] = []
    for page in pages:
        texts = [_join(line) for line in _cropped_lines(page)]
        if _OVERVIEW_TITLE in texts:
            overview.append(texts)
    if len(overview) != 1:
        raise ValueError(f"{file_path}: expected one {_OVERVIEW_TITLE} page")
    texts = overview[0]

    def total(pattern: re.Pattern[str], label: str) -> Decimal:
        found = [m[1] for t in texts if (m := pattern.match(t))]
        if len(found) != 1:
            raise ValueError(f"{file_path}: expected one {label} total in the overview")
        return Decimal(found[0].replace(",", ""))

    hkd = total(_HKD_TOTAL_RE, "HKD Deposits")
    fcy = total(_FCY_TOTAL_RE, "FCY Deposits")
    hkd_sum = sum(
        (b.closing[1] for b in blocks if b.currency == _HKD and b.closing),
        Decimal(0),
    )
    if hkd != hkd_sum:
        raise ValueError(
            f"{file_path}: overview HKD Deposits {hkd}, the HKD blocks close at {hkd_sum}"
        )
    fcy_sum = sum(equivalents.values(), Decimal(0))
    # Each currency's HKD equivalent is rounded on its own.
    tolerance = Decimal("0.01") * sum(1 for v in equivalents.values() if v)
    if abs(fcy - fcy_sum) > tolerance:
        raise ValueError(
            f"{file_path}: overview FCY Deposits {fcy}, the foreign-currency"
            f" blocks are worth HKD {fcy_sum}"
        )


def _read(file_path: Path) -> tuple[list[Block], date]:
    pages = pdf_cells(file_path)
    if not pages:
        raise ValueError(f"{file_path}: no pages")
    statement_date = _statement_date(file_path, pages[0])
    reader = _Reader(file_path)
    for number, cells in enumerate(pages[1:], start=2):
        reader.page(number, cells)
        if reader.ended:
            break
    if not reader.started:
        raise reader.error(f"no {_SECTION_TITLE} section")
    if not reader.ended:
        raise reader.error(f"{_SECTION_TITLE} section never ends")
    blocks = reader.table.blocks
    if not blocks:
        raise reader.error(f"no account in the {_SECTION_TITLE} section")
    for block in blocks:
        if block.closing and block.closing[0] != statement_date:
            raise reader.error(
                f"closing date {block.closing[0]} differs from the statement date"
                f" {statement_date}; such a statement has not been seen"
            )
    _check_overview(file_path, pages, blocks, reader.equivalents)
    return blocks, statement_date


@register_provider
class DBSHKDebitProvider(BaseProvider):
    """
    Provider for DBS Bank (Hong Kong) consolidated statements (PDF), deposit accounts.

    File format:
    - Landscape pages; a notes column right of the table (x0 >= 620) is
      dropped before cells are grouped into lines
    - The cover prints the statement date (截至 As of ``DD-MON-YYYY``); page
      headers repeat it as 結單日期 Statement as of
    - Page 2 is the 綜合月結單概況 Consolidated Statement Overview, whose
      HKD Deposits / FCY Deposits totals are checked against the blocks
    - 戶口總覽及交易詳情 Summary & Transaction History, part 現金 Cash, lists
      each 多種貨幣儲蓄戶口 Multi-Currency Savings Account as one block per
      currency (printed on every dated line), each opening with 承上結餘
      BALANCE BROUGHT FORWARD and closing with 戶口結餘 CLOSING BALANCE; a
      foreign currency's closing row is followed by its HKD-equivalent line.
      Detail lines sit below the dated line
    - The 其他 Others part ends the section; the wealth-management pages after
      it are not read
    - Every word is its own span: touching spans form one word
    - No printed period: it runs from the B/F date (the period's first day)
      to the closing date
    """

    provider_id = "dbshk_debit"
    provider_name = "星展香港"
    supported_formats = [".pdf"]
    coverage_priority = ("statement",)

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, list[Coverage]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        # The cover names no bank (its logo is an image), so page 2 is read.
        try:
            import fitz

            with fitz.open(file_path) as doc:
                if doc.page_count < 2:
                    return False
                text = str(doc[1].get_text())
        except Exception:
            return False
        return all(marker in text for marker in _DETECTION_MARKERS)

    def parse(self, file_path: Path) -> list[Transaction]:
        blocks, closing = _read(file_path)
        period = statement_period(blocks, closing, file_path, opening_in_period=True)
        transactions: list[Transaction] = []
        for block in blocks:
            for row in block.rows:
                transactions.append(
                    Transaction(
                        date=row.day,
                        amount=row.amount,
                        currency=block.currency,
                        description=" ".join(row.descriptions),
                        card_last4=block.key,
                        provider=self.provider_id,
                        source_file=file_path,
                        source_line=len(transactions) + 1,
                        metadata={"balance": str(row.balance)},
                    )
                )
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = block_coverages(blocks, period)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the statement period for each account, quiet currencies included.

        Requires parse() of file_path on this provider: reads the blocks it
        kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return with_rows(self._coverages[file_path], transactions)
