"""HSBC Hong Kong debit / savings account statement provider."""

from __future__ import annotations

import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, first_page_text, pdf_cells
from ..._tabular import ENGLISH_MONTHS, header_columns, read_csv_rows
from ...base import BaseProvider
from .._hk_deposit import (
    AMOUNT_RE,
    AmountColumns,
    Block,
    BlockReader,
    Column,
    block_coverages,
    split_line,
    statement_period,
    with_rows,
)

logger = logging.getLogger(__name__)

DATE_PATTERN = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
# Leading reference codes used by HSBC HK in the description column, e.g.
#   "HC11111111111111   07MAY"      → HC11111111111111
#   "NET- 2222222222222222"         → NET- 2222222222222222
ORDER_ID_PATTERN = re.compile(r"^([A-Z]{2,}-?\s*\d{8,})")

_BANK = "The Hongkong and Shanghai Banking Corporation Limited"
_PDF_MARKERS = ("Financial Overview", "Portfolio Summary", _BANK)
_SUMMARY_TITLE = "Portfolio Summary"
_HISTORY_TITLE = "Account Transaction History"
_HISTORY_END = "Total Relationship Balance"
_EXCHANGE_RATE = "Exchange Rate"
_OPENING = "B/F BALANCE"
_HKD_SAVINGS = "HKD Savings"
_FCY_SAVINGS = "Foreign Currency Savings"
# The Portfolio Summary names the Foreign Currency Savings product this way.
_FCY_SUMMARY = "FCY Savings"
_SUMMARY_PRODUCTS = {_HKD_SAVINGS: _HKD_SAVINGS, _FCY_SAVINGS: _FCY_SUMMARY}
_HISTORY_HEADERS = {
    _HKD_SAVINGS: ["Date", "Transaction Details", "Deposit", "Withdrawal", "Balance"],
    _FCY_SAVINGS: [
        "CCY",
        "Date",
        "Transaction Details",
        "Deposit",
        "Withdrawal",
        "Balance",
    ],
}
_HISTORY_AMOUNTS = {
    "Deposit": Column.DEPOSIT,
    "Withdrawal": Column.WITHDRAWAL,
    "Balance": Column.BALANCE,
}
_SUMMARY_HEADER = ("Account Number", "CCY", "Credit Limit", "Balance", "HKD Equivalent")
_DEPOSITS_GROUP = " - Deposits"
# The only customer tier seen; others may lay out their products differently.
_TIER = "HSBC Premier"

_HEADING_SIZE = 7.68
_SIZE_TOLERANCE = 0.25
# Cells of one column start within this many points of their header.
_X_TOLERANCE = 3.0

_FULL_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ),
        start=1,
    )
}
_STATEMENT_DATE_RE = re.compile(rf"^(\d{{1,2}}) ({'|'.join(_FULL_MONTHS)}) (\d{{4}})$")
_ROW_DATE_RE = re.compile(rf"^(\d{{1,2}}) ({'|'.join(ENGLISH_MONTHS)})$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_RATE_RE = re.compile(r"^\d+\.\d{6}$")


def _is_heading(cell: PdfCell) -> bool:
    return abs(cell.size - _HEADING_SIZE) <= _SIZE_TOLERANCE


def _texts(line: list[PdfCell]) -> list[str]:
    return [cell.text for cell in line]


def _amount(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


class _Reader:
    """Reads one integrated account statement, page by page.

    The Portfolio Summary's Deposits group gives each savings currency's
    closing balance; the Account Transaction History holds the tables.
    Errors locate a line by page and position rather than quote it: summary
    lines print the account number and descriptions may print a card number.
    """

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.table = BlockReader(
            file_path,
            opening_labels=[_OPENING],
            closing_labels=[],
            description_above=True,
        )
        self.statement_date: date | None = None
        self.page_number = 0
        self.state = "before"
        self.summary_header: dict[str, float] | None = None
        self.summary_columns: AmountColumns | None = None
        self.group: str | None = None
        self.deposits_seen = False
        self.product: str | None = None
        self.summary: dict[tuple[str, str], Decimal] = {}
        self.products: set[str] = set()
        self.history_product: str | None = None
        self.columns: AmountColumns | None = None
        self.header_x: dict[str, float] = {}
        self.expect_header = False
        self.block: Block | None = None
        # Each block's product as the Portfolio Summary names it.
        self.block_products: dict[str, str] = {}

    def error(self, message: str) -> ValueError:
        return self.table.error(message)

    def where(self, line: list[PdfCell]) -> str:
        return f"page {self.page_number}, line at y={line[0].top:.1f}"

    def page(self, number: int, cells: list[PdfCell]) -> None:
        self.page_number = number
        lines = cell_lines(cells)
        header_end = next(
            (
                i
                for i, line in enumerate(lines)
                if len(line) == 1 and _STATEMENT_DATE_RE.match(line[0].text)
            ),
            None,
        )
        if header_end is None:
            raise self.error(f"page {number} prints no statement date")
        self.read_date(number, lines[header_end][0].text)
        footer = next(
            (
                i
                for i, line in enumerate(lines)
                if i > header_end and line[0].text == _BANK
            ),
            None,
        )
        if footer is None:
            raise self.error(f"page {number} has no footer")
        # A table never runs on past a page break: a later page starts afresh
        # with a product heading.
        self.columns = None
        self.block = None
        body = lines[header_end + 1 : footer]
        i = 0
        while i < len(body):
            line = body[i]
            if _texts(line) == [_EXCHANGE_RATE]:
                self.exchange_rates(line, body[i + 1] if i + 1 < len(body) else None)
                i += 2
                continue
            self.line(line)
            i += 1

    def read_date(self, number: int, text: str) -> None:
        match = _STATEMENT_DATE_RE.match(text)
        assert match is not None
        day = date(int(match[3]), _FULL_MONTHS[match[2]], int(match[1]))
        if self.statement_date is None:
            self.statement_date = day
        elif day != self.statement_date:
            raise self.error(
                f"page {number} statement date {day} differs from {self.statement_date}"
            )

    def exchange_rates(
        self, heading: list[PdfCell], line: list[PdfCell] | None
    ) -> None:
        texts = _texts(line) if line else []
        if (
            not texts
            or len(texts) % 2
            or not all(
                _CURRENCY_RE.match(code) and _RATE_RE.match(rate)
                for code, rate in zip(texts[::2], texts[1::2], strict=True)
            )
        ):
            raise self.error(
                f"unrecognised line after {_EXCHANGE_RATE} at {self.where(heading)}"
            )

    def line(self, line: list[PdfCell]) -> None:
        texts = _texts(line)
        if self.state == "before":
            if texts and texts[-1] == _HISTORY_TITLE:
                raise self.error(f"{_HISTORY_TITLE} before the {_SUMMARY_TITLE}")
            if texts == [_SUMMARY_TITLE]:
                self.state = "summary"
        elif self.state == "summary":
            if texts and texts[-1] == _HISTORY_TITLE:
                if texts != [_TIER, _HISTORY_TITLE]:
                    raise self.error(f"unsupported tier in {' '.join(texts)!r}")
                self.state = "history"
            else:
                self.summary_line(line)
        elif self.state == "history":
            if texts and texts[-1] == _HISTORY_TITLE:
                raise self.error(f"{_HISTORY_TITLE} printed twice")
            if texts == [_HISTORY_END]:
                self.state = "done"
            else:
                self.history_line(line)

    def summary_line(self, line: list[PdfCell]) -> None:
        texts = _texts(line)
        if all(label in texts for label in _SUMMARY_HEADER):
            self.summary_header = {cell.text: cell.x0 for cell in line}
            self.summary_columns = AmountColumns.from_header(
                line, {"Balance": Column.BALANCE}
            )
            return
        if texts and texts[0] == "(DR=Debit":
            return
        if all(_is_heading(cell) for cell in line):
            group = " ".join(texts)
            if group.endswith(_DEPOSITS_GROUP):
                if group != _TIER + _DEPOSITS_GROUP:
                    raise self.error(f"unsupported tier in {group!r}")
                if self.deposits_seen:
                    raise self.error(f"two Deposits groups in the {_SUMMARY_TITLE}")
                self.deposits_seen = True
                self.group = "deposits"
            else:
                self.group = "other"
            self.product = None
            return
        if self.group == "deposits":
            self.deposits_line(line)

    def deposits_line(self, line: list[PdfCell]) -> None:
        header, columns = self.summary_header, self.summary_columns
        if header is None or columns is None:
            raise self.error(f"{_SUMMARY_TITLE} has no column header")
        account_x = header["Account Number"]
        currency_x = header["CCY"]
        equivalent_x = header["HKD Equivalent"]
        product: list[str] = []
        currency: str | None = None
        balance: Decimal | None = None
        for cell in line:
            if cell.text == "DR":
                raise self.error(
                    f"overdrawn balance in the {_SUMMARY_TITLE} at {self.where(line)}"
                )
            if columns.column(cell) is Column.BALANCE and balance is None:
                balance = _amount(cell.text)
            elif AMOUNT_RE.fullmatch(cell.text) and cell.x1 > equivalent_x:
                continue
            elif (
                _CURRENCY_RE.match(cell.text)
                and abs(cell.x0 - currency_x) <= _X_TOLERANCE
                and currency is None
            ):
                currency = cell.text
            elif cell.x0 < account_x - _X_TOLERANCE:
                product.append(cell.text)
            elif cell.x0 < currency_x - _X_TOLERANCE:
                continue  # the account number
            else:
                raise self.error(
                    f"unrecognised {_SUMMARY_TITLE} line at {self.where(line)}"
                )
        name = " ".join(product)
        if name == "Total" and currency is None and balance is None:
            self.group = "ended"
            return
        if name:
            if name not in (_HKD_SAVINGS, _FCY_SUMMARY):
                raise self.error(f"unsupported deposit product {name!r}")
            self.product = name
        if self.product is None or currency is None or balance is None:
            raise self.error(
                f"unrecognised {_SUMMARY_TITLE} line at {self.where(line)}"
            )
        key = (self.product, currency)
        if key in self.summary:
            raise self.error(f"{self.product} {currency} listed twice")
        self.summary[key] = balance

    def history_line(self, line: list[PdfCell]) -> None:
        texts = _texts(line)
        if self.expect_header:
            self.header(line)
            return
        if len(line) == 1 and _is_heading(line[0]):
            self.heading(texts[0])
            return
        if self.columns is None:
            if self.history_product is not None:
                raise self.error(
                    f"{self.history_product} table continues across a page"
                    f" break at {self.where(line)}"
                )
            raise self.error(f"unexpected line at {self.where(line)}")
        self.table_line(line)

    def heading(self, product: str) -> None:
        if product not in _HISTORY_HEADERS:
            raise self.error(f"unsupported product {product!r}")
        if product in self.products:
            raise self.error(f"{product} printed twice")
        self.products.add(product)
        self.history_product = product
        self.columns = None
        self.block = None
        self.expect_header = True

    def header(self, line: list[PdfCell]) -> None:
        assert self.history_product is not None
        if _texts(line) != _HISTORY_HEADERS[self.history_product]:
            raise self.error(
                f"unrecognised column header under {self.history_product}"
                f" at {self.where(line)}"
            )
        self.columns = AmountColumns.from_header(line, _HISTORY_AMOUNTS)
        assert self.columns is not None
        self.header_x = {cell.text: cell.x0 for cell in line}
        self.expect_header = False
        if self.history_product == _HKD_SAVINGS:
            self.open("HKD")

    def open(self, code: str) -> None:
        assert self.history_product is not None
        if code in self.block_products:
            raise self.error(f"{code} printed twice")
        self.block_products[code] = _SUMMARY_PRODUCTS[self.history_product]
        self.block = self.table.enter(code, code)

    def table_line(self, line: list[PdfCell]) -> None:
        assert self.columns is not None and self.statement_date is not None
        parts = split_line(line, self.columns, self.file_path)
        text = list(parts.text)
        currency: str | None = None
        if (
            "CCY" in self.header_x
            and text
            and _CURRENCY_RE.match(text[0].text)
            and abs(text[0].x0 - self.header_x["CCY"]) <= _X_TOLERANCE
        ):
            currency = text.pop(0).text
        day: date | None = None
        if (
            text
            and (match := _ROW_DATE_RE.match(text[0].text))
            and abs(text[0].x0 - self.header_x["Date"]) <= _X_TOLERANCE
        ):
            text.pop(0)
            try:
                day = BaseProvider.resolve_month_day(
                    ENGLISH_MONTHS[match[2]], int(match[1]), self.statement_date
                )
            except ValueError as err:
                raise self.error(f"{err} at {self.where(line)}") from err
        description_x = self.header_x["Transaction Details"] - _X_TOLERANCE
        if any(cell.x0 < description_x for cell in text):
            raise self.error(f"unexpected line at {self.where(line)}")
        if currency is not None:
            if day is None:
                raise self.error(f"currency {currency} on an undated line")
            self.open(currency)
        if self.block is None:
            raise self.error(f"line before any currency at {self.where(line)}")
        if any(
            parts.amounts.get(column) == 0
            for column in (Column.DEPOSIT, Column.WITHDRAWAL)
        ):
            raise self.error(f"zero amount at {self.where(line)}")
        self.table.add(
            self.block,
            day,
            " ".join(cell.text for cell in text),
            parts.amounts,
        )


def _check_balance_marks(block: Block, file_path: Path) -> None:
    """Hold each row to the bank's rule: a balance on a day's last row, only there."""
    for i, row in enumerate(block.rows):
        last_of_day = i + 1 == len(block.rows) or block.rows[i + 1].day != row.day
        if row.printed_balance is not None and not last_of_day:
            raise ValueError(
                f"{file_path}: {block.key}: row {i + 1} ({row.day})"
                " prints a balance but is not the day's last row"
            )
        if row.printed_balance is None and last_of_day:
            raise ValueError(
                f"{file_path}: {block.key}: row {i + 1} ({row.day})"
                " is the day's last row but prints no balance"
            )


def _read_pdf(file_path: Path) -> tuple[list[Block], date]:
    reader = _Reader(file_path)
    for number, cells in enumerate(pdf_cells(file_path), start=1):
        reader.page(number, cells)
    if reader.statement_date is None:
        raise reader.error("no pages")
    if reader.state == "before":
        raise reader.error(f"no {_SUMMARY_TITLE}")
    if reader.state == "summary":
        raise reader.error(f"no {_HISTORY_TITLE} section")
    if reader.state == "history":
        raise reader.error(f"{_HISTORY_TITLE} section never ends")
    if reader.history_product is not None and reader.expect_header:
        raise reader.error(f"{reader.history_product} has no column header")
    reader.table.finish()
    blocks = reader.table.blocks
    if not blocks:
        raise reader.error(f"no account in the {_HISTORY_TITLE} section")
    printed = {(reader.block_products[b.key], b.key): b for b in blocks}
    if set(printed) != set(reader.summary):
        raise reader.error(
            f"{_SUMMARY_TITLE} lists {sorted(reader.summary)},"
            f" the history {sorted(printed)}"
        )
    for key, block in printed.items():
        _check_balance_marks(block, file_path)
        if reader.summary[key] != block.balance:
            raise reader.error(
                f"{block.key}: {_SUMMARY_TITLE} balance {reader.summary[key]},"
                f" the rows add up to {block.balance}"
            )
    return blocks, reader.statement_date


@register_provider
class HSBCHKDebitProvider(BaseProvider):
    """
    HSBC Hong Kong savings account transaction history CSV and monthly
    integrated account statement PDF.

    CSV format:
    - 6 columns: Date, Description, Billing amount, Billing currency,
      Balance, Balance currency
    - Date format: DD/MM/YYYY
    - Amount sign in source: positive = inflow (credit / deposit),
      negative = outflow (debit / withdrawal)

    The PDF's Account Transaction History prints an HKD Savings table and a
    Foreign Currency Savings table with one block per currency, each keyed by
    its currency code. A row's description lines sit above the line carrying
    its amounts, only a day's first line prints the date (D Mon, no year) and
    only a day's last row prints the balance. Blocks open with a B/F BALANCE
    row dated the previous statement date, except on an account's first
    statement, and print no closing row: the Portfolio Summary's Deposits
    balances close them instead.
    """

    provider_id = "hsbchk_debit"
    provider_name = "汇丰香港储蓄账户"
    supported_formats = [".csv", ".pdf"]
    unkeyed_rows_share_account = True
    # Distinguishes from hsbchk_credit by the presence of the Balance column.
    content_keywords = ["Date,Description,Billing amount,Billing currency,Balance"]
    coverage_priority = ("statement",)

    REQUIRED_COLUMNS = (
        "Date",
        "Description",
        "Billing amount",
        "Billing currency",
        "Balance",
        "Balance currency",
    )

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, list[Coverage]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".pdf":
            return super()._match_content(file_path)
        try:
            text = first_page_text(file_path)
        except Exception:
            return False
        return all(marker in text for marker in _PDF_MARKERS)

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the PDF's statement period for each printed currency, quiet ones included.

        The CSV reports none, so a CSV keeps every row. Requires parse() of a
        PDF file_path on this provider: reads the blocks it kept.
        """
        if file_path.suffix.lower() != ".pdf":
            return []
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return with_rows(self._coverages[file_path], transactions)

    def parse(self, file_path: Path) -> list[Transaction]:
        if file_path.suffix.lower() == ".pdf":
            return self._parse_pdf(file_path)
        rows = read_csv_rows(file_path)
        if not rows:
            return []

        col_map = header_columns(rows[0], self.REQUIRED_COLUMNS)
        if col_map is None:
            raise ValueError(f"Cannot identify HSBC HK debit header in {file_path}")

        transactions: list[Transaction] = []
        for row_num, row in enumerate(rows[1:], start=2):
            txn = self._parse_row(row, row_num, col_map, file_path)
            if txn:
                transactions.append(txn)
        return transactions

    def _parse_pdf(self, file_path: Path) -> list[Transaction]:
        blocks, statement_date = _read_pdf(file_path)
        period = statement_period(
            blocks, statement_date, file_path, start_without_opening=True
        )
        transactions: list[Transaction] = []
        for block in blocks:
            for row in block.rows:
                order_id = next(
                    filter(None, map(self._extract_order_id, row.descriptions)),
                    None,
                )
                transactions.append(
                    Transaction(
                        date=row.day,
                        amount=row.amount,
                        currency=block.currency,
                        description=self.clean_text(" ".join(row.descriptions)),
                        order_id=order_id,
                        card_last4=block.key,
                        provider=self.provider_id,
                        source_file=file_path,
                        source_line=len(transactions) + 1,
                        metadata={"balance": f"{row.balance:,.2f}"},
                    )
                )
        # Blocks are printed one after the other, each oldest first.
        transactions.sort(key=lambda t: t.date)
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = block_coverages(blocks, period)
        return transactions

    def _parse_row(
        self,
        row: list[str],
        row_num: int,
        col_map: dict[str, int],
        file_path: Path,
    ) -> Transaction | None:
        def cell(key: str) -> str:
            idx = col_map.get(key)
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        date_str = cell("date")
        billing_amount = cell("billing amount")
        if not date_str or not billing_amount:
            return None

        tx_date = self._parse_date(date_str)
        if tx_date is None:
            return None

        amount = self._parse_amount(billing_amount)
        if amount is None or amount == 0:
            return None
        amount = -amount  # source: +inflow / -outflow → sieve: +expense / -income

        currency = cell("billing currency") or "HKD"
        description = self.clean_text(cell("description"))
        order_id = self._extract_order_id(description)

        metadata: dict[str, str] = {}
        balance = cell("balance")
        if balance:
            metadata["balance"] = balance
        balance_currency = cell("balance currency")
        if balance_currency and balance_currency != currency:
            metadata["balance_currency"] = balance_currency

        return Transaction(
            date=tx_date,
            amount=amount,
            currency=currency,
            description=description or "Unknown",
            order_id=order_id,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata=metadata,
        )

    @staticmethod
    def _parse_date(date_str: str) -> date | None:
        match = DATE_PATTERN.match(date_str.strip())
        if not match:
            return None
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None

    @staticmethod
    def _parse_amount(value: str) -> Decimal | None:
        cleaned = value.replace(",", "").replace("\t", "").strip()
        if not cleaned:
            return None
        try:
            return Decimal(cleaned)
        except InvalidOperation:
            return None

    @staticmethod
    def _extract_order_id(description: str) -> str | None:
        match = ORDER_ID_PATTERN.match(description)
        return match.group(1).strip() if match else None
