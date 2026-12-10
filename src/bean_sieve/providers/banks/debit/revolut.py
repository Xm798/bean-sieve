"""Revolut (US) account statement PDF provider."""

from __future__ import annotations

import calendar
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import ORIGINAL_AMOUNT, ORIGINAL_CURRENCY
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, first_page_text, pdf_cells
from ..._tabular import ENGLISH_MONTH_NAMES, ENGLISH_MONTHS
from ...base import BaseProvider

logger = logging.getLogger(__name__)

# Only USD statements have been seen; another currency prints another symbol
# in place of "$", so its code is added once a sample confirms the layout.
_SUPPORTED_CURRENCIES = frozenset({"USD"})

_ISSUER = "Revolut Technologies Inc."
_TITLE_RE = re.compile(r"^([A-Z]{3}) Statement$")
_DETECTION_TITLE_RE = re.compile(r"^[A-Z]{3} Statement$", re.MULTILINE)
_MARKERS = (_ISSUER, "Balance summary", "Account transactions from ")

# Page furniture (title, issuer, footer) sits above and below these tops.
_BODY_TOP = 130.0
_FOOTER_TOP = 735.0
_PAGE_OF = re.compile(r"^Page\s+of$")

# Font sizes tell the kinds of line apart: the holder's name shares a
# heading's size and position, the detail lines carry amounts in the money
# columns, and only the size separates them from row amounts.
_TITLE_SIZE = 20.6
_HEADING_SIZE = 12.4
_FEE_SIZE = 10.5
_ROW_SIZE = 8.2
_DETAIL_SIZE = 4.5
_SIZE_TOLERANCE = 0.3
_HEADING_X0 = 39.7
_X_TOLERANCE = 2.0

_SUMMARY = "summary"
_TRANSACTIONS = "transactions"
_REVERTED = "reverted"
_FEES = "fees"
_FEES_PRIOR = "fees_prior"
_FEES_YTD = "fees_ytd"
_HEADINGS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (_SUMMARY, re.compile(r"^Balance summary$")),
    (_TRANSACTIONS, re.compile(r"^Account transactions from (.+) to (.+)$")),
    (_REVERTED, re.compile(r"^Reverted from (.+) to (.+)$")),
    (_FEES, re.compile(r"^Summary of fees from (.+) to (.+)$")),
    (_FEES_PRIOR, re.compile(r"^Summary of fees \(prior month\): [A-Z][a-z]+$")),
    (_FEES_YTD, re.compile(r"^Summary of fees · Year-to-Date$")),
)
# Printed order, and whether every statement carries the section.
_SECTION_ORDER: tuple[tuple[str, bool], ...] = (
    (_SUMMARY, True),
    (_TRANSACTIONS, True),
    (_REVERTED, False),
    (_FEES, True),
    (_FEES_PRIOR, False),
    (_FEES_YTD, False),
)

_SUMMARY_HEADER = (
    ["Closing"],
    ["Product", "Opening balance", "Money out", "Money in"],
    ["balance"],
)
_SUMMARY_NOTE = "Where your transactions are remitted"
_SUMMARY_DISCLAIMER = "The balance on your statement might differ"
_TABLE_HEADER = ["Date", "Description", "Money out", "Money in", "Balance"]
_REVERTED_HEADER = ["Start date", "Description", "Money out", "Money in"]
_FEES_LABEL = "Total fees paid (total package of services fees and total fees paid)"

# Rows that are themselves a fee and count towards the fee summary.
_FEE_ROWS = frozenset({"Standard Delivery Charge"})

_LONG_DATE_RE = re.compile(r"^([A-Z][a-z]+) (\d{1,2}), (\d{4})$")
_SHORT_DATE_RE = re.compile(r"^([A-Z][a-z]{2}) (\d{1,2}), (\d{4})$")
_GENERATED_RE = re.compile(r"^Generated on (.+)$")
_DIGITS = r"\d{1,3}(?:,\d{3})*\.\d{2}"
_AMOUNT_RE = re.compile(rf"^\$({_DIGITS})$")

_FROM = "FROM"
_TO = "TO"
_CARD = "CARD"
_NET = "NET"
_FX_FEE = "FX_FEE"
_RATE = "RATE"
_DETAIL_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (_FROM, re.compile(r"^From: (.+)$")),
    (_TO, re.compile(r"^To: (.+)$")),
    (_CARD, re.compile(r"^Card: \d{6}\*{6}(\d{4})$")),
    (_NET, re.compile(r"^Total without Fees$")),
    (
        _FX_FEE,
        re.compile(rf"^Standard Exchange Rate outside market hours: \$({_DIGITS})$"),
    ),
    (
        _RATE,
        re.compile(
            r"^Revolut Rate \$1\.00 = (\d+(?:\.\d+)?) ([A-Z]{3})"
            r" \(ECB rate\* \$1\.00 = \d+(?:\.\d+)? \2\)$"
        ),
    ),
)
# Detail kinds printed with an amount in the Money out column.
_AMOUNT_DETAILS = frozenset({_NET, _RATE})
_ORIGINAL_RE = re.compile(rf"^({_DIGITS}) ([A-Z]{{3}})$")

_OUT = "out"
_IN = "in"
# Detail sequences seen under a row, with the money column each comes with.
_ROW_SHAPES: dict[tuple[str, ...], frozenset[str]] = {
    (): frozenset({_OUT, _IN}),
    (_FROM,): frozenset({_IN}),
    (_CARD,): frozenset({_OUT}),
    (_NET, _TO, _CARD): frozenset({_OUT}),
    (_FX_FEE, _NET, _RATE, _TO, _CARD): frozenset({_OUT}),
}
_REVERTED_SHAPES: dict[tuple[str, ...], frozenset[str]] = {
    (_NET, _TO, _CARD): frozenset({_OUT}),
}
_TABLE_NAMES = {_TRANSACTIONS: "transaction", _REVERTED: "reverted"}


@dataclass
class _Section:
    kind: str
    match: re.Match[str]
    page: int
    lines: list[list[PdfCell]] = field(default_factory=list)


@dataclass(frozen=True)
class _Columns:
    date_x0: float
    description_x0: float
    out_x0: float
    in_x0: float
    balance_x1: float | None


@dataclass(frozen=True)
class _Detail:
    kind: str
    match: re.Match[str]
    amount: str | None


@dataclass
class _Row:
    page: int
    table: str
    index: int
    day: date
    description: str
    column: str
    amount: Decimal
    balance: Decimal | None
    details: list[_Detail] = field(default_factory=list)

    @property
    def where(self) -> str:
        return f"{self.table} row {self.index} ({self.day})"

    def detail(self, kind: str) -> _Detail | None:
        return next((d for d in self.details if d.kind == kind), None)

    @property
    def fee(self) -> Decimal | None:
        fx_fee = self.detail(_FX_FEE)
        return Decimal(fx_fee.match[1].replace(",", "")) if fx_fee else None


@dataclass(frozen=True)
class _Summary:
    opening: Decimal
    money_out: Decimal
    money_in: Decimal
    closing: Decimal


@dataclass
class _Statement:
    currency: str
    period: tuple[date, date]
    generated: date
    summary: _Summary
    rows: list[_Row]
    reverted: list[_Row]
    fees: Decimal


def _near(value: float, target: float) -> bool:
    return abs(value - target) <= _X_TOLERANCE


def _has_size(cell: PdfCell, size: float) -> bool:
    return abs(cell.size - size) <= _SIZE_TOLERANCE


def _sized(cells: list[PdfCell], size: float) -> bool:
    return all(_has_size(cell, size) for cell in cells)


def _texts(line: list[PdfCell]) -> list[str]:
    return [cell.text for cell in line]


# Error messages show a line's dates and amounts only: its other cells hold
# descriptions, counterparties, card numbers or the holder's details.
_SHOWN_RE = (_AMOUNT_RE, _ORIGINAL_RE, _SHORT_DATE_RE, _LONG_DATE_RE)


def _redact(text: str) -> str:
    return text if any(r.match(text) for r in _SHOWN_RE) else "<text>"


def _shape(line: list[PdfCell]) -> str:
    return "[" + ", ".join(f"{_redact(c.text)} @{c.size:.1f}pt" for c in line) + "]"


def _is_heading(line: list[PdfCell]) -> bool:
    return (
        len(line) == 1
        and _sized(line, _HEADING_SIZE)
        and _near(line[0].x0, _HEADING_X0)
    )


def _heading(text: str) -> tuple[str, re.Match[str]] | None:
    for kind, pattern in _HEADINGS:
        if match := pattern.match(text):
            return kind, match
    return None


def _date_parts(
    pattern: re.Pattern[str], months: dict[str, int], text: str
) -> tuple[int, int, int] | None:
    match = pattern.match(text)
    month = months.get(match[1]) if match else None
    if match is None or month is None:
        return None
    return int(match[3]), month, int(match[2])


def _calendar_date(text: str) -> date | None:
    parts = _date_parts(_SHORT_DATE_RE, ENGLISH_MONTHS, text) or _date_parts(
        _LONG_DATE_RE, ENGLISH_MONTH_NAMES, text
    )
    if parts is None:
        return None
    try:
        return date(*parts)
    except ValueError:
        return None


def _amount(text: str) -> Decimal | None:
    match = _AMOUNT_RE.match(text)
    return Decimal(match[1].replace(",", "")) if match else None


class _Reader:
    """Reads one statement file; every layout error names the file."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path

    def error(self, message: str, page: int | None = None) -> ValueError:
        where = f"{self.file_path}: page {page}" if page else str(self.file_path)
        return ValueError(f"{where}: {message}")

    def long_date(self, text: str) -> date:
        parts = _date_parts(_LONG_DATE_RE, ENGLISH_MONTH_NAMES, text)
        if parts is None:
            raise self.error(f"unreadable date {text!r}")
        try:
            return date(*parts)
        except ValueError:
            raise self.error(f"invalid date {text!r}") from None

    def short_date(self, text: str, page: int) -> date | None:
        parts = _date_parts(_SHORT_DATE_RE, ENGLISH_MONTHS, text)
        if parts is None:
            return None
        try:
            return date(*parts)
        except ValueError:
            raise self.error(f"invalid date {text!r}", page) from None

    def money(self, cell: PdfCell, what: str, page: int) -> Decimal:
        value = _amount(cell.text)
        if value is None:
            raise self.error(f"unreadable {what} {_redact(cell.text)}", page)
        return value

    def read(self) -> _Statement:
        pages = pdf_cells(self.file_path)
        if not pages:
            raise self.error("no pages")
        currency: str | None = None
        generated: date | None = None
        sections: list[_Section] = []
        for number, cells in enumerate(pages, start=1):
            title = self.title(
                [c for c in cells if c.top < _BODY_TOP and c.size > _HEADING_SIZE],
                number,
            )
            if currency is None:
                generated = self.generated(
                    [c for c in cells if c.top < _BODY_TOP], number
                )
                currency = title
                if currency not in _SUPPORTED_CURRENCIES:
                    raise self.error(
                        f"Revolut {currency} statement not supported; only "
                        f"{', '.join(sorted(_SUPPORTED_CURRENCIES))} statements "
                        "have been seen"
                    )
            elif title != currency:
                raise self.error(
                    f"title {title} Statement differs from page 1's", number
                )
            self.page_number(
                [c for c in cells if c.top >= _FOOTER_TOP], number, len(pages)
            )
            lines = cell_lines(c for c in cells if _BODY_TOP <= c.top < _FOOTER_TOP)
            self.split_sections(lines, number, sections)
        assert currency is not None and generated is not None
        return self.statement(currency, generated, sections)

    def title(self, cells: list[PdfCell], page: int) -> str:
        titles = [
            match[1]
            for cell in cells
            if _has_size(cell, _TITLE_SIZE) and (match := _TITLE_RE.match(cell.text))
        ]
        if len(titles) != 1:
            raise self.error("no '<currency> Statement' title", page)
        return titles[0]

    def generated(self, cells: list[PdfCell], page: int) -> date:
        matches = [m for cell in cells if (m := _GENERATED_RE.match(cell.text))]
        if not matches:
            raise self.error("no 'Generated on <date>' line above the body", page)
        if len(matches) > 1:
            raise self.error("several 'Generated on' lines above the body", page)
        day = _calendar_date(matches[0][1])
        if day is None:
            raise self.error("unreadable date on the 'Generated on' line", page)
        return day

    def page_number(self, cells: list[PdfCell], page: int, total: int) -> None:
        for line in cell_lines(cells):
            texts = _texts(line)
            for i, text in enumerate(texts):
                if _PAGE_OF.match(text):
                    if texts[i + 1 :] != [str(page), str(total)]:
                        raise self.error(
                            f"footer page number {texts[i + 1 :]} is not"
                            f" {page} of {total}",
                            page,
                        )
                    return
        raise self.error("no page number in the footer", page)

    def split_sections(
        self, lines: list[list[PdfCell]], page: int, sections: list[_Section]
    ) -> None:
        if page == 1:
            # Skips the holder block: name, address and account numbers.
            start = next(
                (
                    i
                    for i, line in enumerate(lines)
                    if _is_heading(line) and _texts(line) == ["Balance summary"]
                ),
                None,
            )
            if start is None:
                raise self.error("no Balance summary heading", page)
            lines = lines[start:]
        elif lines and not _is_heading(lines[0]):
            raise self.error(
                "a table continues from the previous page (layout not seen)", page
            )
        for line in lines:
            if not _is_heading(line):
                sections[-1].lines.append(line)
                continue
            found = _heading(line[0].text)
            if found is None:
                raise self.error(
                    f"unknown section heading at top {line[0].top:.1f}", page
                )
            sections.append(_Section(found[0], found[1], page))

    def statement(
        self, currency: str, generated: date, sections: list[_Section]
    ) -> _Statement:
        by_kind = self.check_order(sections)

        table = by_kind[_TRANSACTIONS]
        period = self.period(table)
        if period[0] > period[1]:
            raise self.error(f"statement range ends before it starts: {table.match[0]}")
        if generated < period[0]:
            raise self.error(
                f"generated on {generated}, before the statement range starts"
                f" on {period[0]}"
            )
        for kind in (_REVERTED, _FEES):
            if kind in by_kind and self.period(by_kind[kind]) != period:
                raise self.error(
                    f"{by_kind[kind].match[0]!r} differs from {table.match[0]!r}"
                )

        rows = self.table(table, currency, _TABLE_HEADER, _ROW_SHAPES)
        if not rows:
            raise self.error(
                "no transactions in the table (layout not seen)", table.page
            )
        reverted = (
            self.table(by_kind[_REVERTED], currency, _REVERTED_HEADER, _REVERTED_SHAPES)
            if _REVERTED in by_kind
            else []
        )
        for kind in (_FEES_PRIOR, _FEES_YTD):
            if kind in by_kind:
                self.fee_total(by_kind[kind])
        return _Statement(
            currency=currency,
            period=period,
            generated=generated,
            summary=self.summary(by_kind[_SUMMARY]),
            rows=rows,
            reverted=reverted,
            fees=self.fee_total(by_kind[_FEES]),
        )

    def check_order(self, sections: list[_Section]) -> dict[str, _Section]:
        kinds = [section.kind for section in sections]
        remaining = iter(kinds)
        position = next(remaining, None)
        for kind, required in _SECTION_ORDER:
            if position == kind:
                position = next(remaining, None)
            elif required:
                break
        else:
            if position is None:
                return {section.kind: section for section in sections}
        raise self.error(f"sections out of the seen layout: {kinds}")

    def period(self, section: _Section) -> tuple[date, date]:
        return self.long_date(section.match[1]), self.long_date(section.match[2])

    def summary(self, section: _Section) -> _Summary:
        page = section.page
        lines = section.lines
        if (
            len(lines) != 7
            or tuple(_texts(line) for line in lines[:3]) != _SUMMARY_HEADER
            or _texts(lines[4]) != [_SUMMARY_NOTE]
            or len(lines[6]) != 1
            or not lines[6][0].text.startswith(_SUMMARY_DISCLAIMER)
        ):
            raise self.error(
                f"balance summary out of the seen layout: "
                f"{[_shape(line) for line in lines]}",
                page,
            )
        header = lines[1]
        positions = (header[1].x0, header[2].x0, header[3].x0)
        balance_x1 = lines[2][0].x1

        def amounts(line: list[PdfCell], label: str) -> tuple[Decimal, ...]:
            if (
                len(line) != 5
                or line[0].text != label
                or not all(_near(cell.x0, x0) for cell, x0 in zip(line[1:4], positions))
                or not _near(line[4].x1, balance_x1)
            ):
                raise self.error(
                    f"balance summary {label} line out of the seen layout:"
                    f" {_shape(line)}",
                    page,
                )
            return tuple(self.money(cell, f"{label} amount", page) for cell in line[1:])

        account = amounts(lines[3], "Account")
        total = amounts(lines[5], "Total")
        if account != total:
            raise self.error(
                f"balance summary Total {total} differs from Account {account}", page
            )
        summary = _Summary(*account)
        if summary.opening - summary.money_out + summary.money_in != summary.closing:
            raise self.error(
                f"balance summary does not add up: opening {summary.opening},"
                f" money out {summary.money_out}, money in {summary.money_in},"
                f" closing {summary.closing}",
                page,
            )
        return summary

    def table(
        self,
        section: _Section,
        currency: str,
        header_texts: list[str],
        shapes: dict[tuple[str, ...], frozenset[str]],
    ) -> list[_Row]:
        page = section.page
        lines = section.lines
        if (
            not lines
            or _texts(lines[0]) != header_texts
            or not _sized(lines[0], _ROW_SIZE)
        ):
            raise self.error(
                f"{section.match[0]!r}: no column header {header_texts}", page
            )
        header = lines[0]
        columns = _Columns(
            date_x0=header[0].x0,
            description_x0=header[1].x0,
            out_x0=header[2].x0,
            in_x0=header[3].x0,
            balance_x1=header[4].x1 if len(header) == 5 else None,
        )
        table = _TABLE_NAMES[section.kind]
        rows: list[_Row] = []
        for number, line in enumerate(lines[1:], start=1):
            where = f"{table} table line {number}"
            if _sized(line, _DETAIL_SIZE):
                if not rows:
                    raise self.error(
                        f"{where}: detail line before the first row: {_shape(line)}",
                        page,
                    )
                row = rows[-1]
                row.details.append(self.detail(line, columns, row, page))
            elif _sized(line, _ROW_SIZE):
                rows.append(self.row(line, columns, page, where, table, len(rows) + 1))
            else:
                raise self.error(f"{where}: unexpected line {_shape(line)}", page)
        for row in rows:
            self.check_row(row, currency, shapes)
        return rows

    def row(
        self,
        line: list[PdfCell],
        columns: _Columns,
        page: int,
        where: str,
        table: str,
        index: int,
    ) -> _Row:
        shape = _shape(line)
        day = (
            self.short_date(line[0].text, page)
            if _near(line[0].x0, columns.date_x0)
            else None
        )
        if day is None:
            raise self.error(
                f"{where}: line without a date (a wrapped description?): {shape}", page
            )
        expected = 3 if columns.balance_x1 is None else 4
        if len(line) != expected or not _near(line[1].x0, columns.description_x0):
            raise self.error(f"{where}: row out of the seen layout: {shape}", page)
        money = line[2]
        if _near(money.x0, columns.out_x0):
            column = _OUT
        elif _near(money.x0, columns.in_x0):
            column = _IN
        else:
            raise self.error(f"{where}: amount in no money column: {shape}", page)
        amount = self.money(money, f"amount on {where}", page)
        if amount == 0:
            raise self.error(f"{where}: zero amount: {shape}", page)
        balance = None
        if columns.balance_x1 is not None:
            if not _near(line[3].x1, columns.balance_x1):
                raise self.error(f"{where}: balance off its column: {shape}", page)
            balance = self.money(line[3], f"balance on {where}", page)
        return _Row(page, table, index, day, line[1].text, column, amount, balance)

    def detail(
        self, line: list[PdfCell], columns: _Columns, row: _Row, page: int
    ) -> _Detail:
        where = f"{row.where}, detail line {len(row.details) + 1}"
        if not _near(line[0].x0, columns.description_x0) or len(line) > 2:
            raise self.error(f"{where}: unexpected detail line {_shape(line)}", page)
        amount = None
        if len(line) == 2:
            if not _near(line[1].x0, columns.out_x0):
                raise self.error(
                    f"{where}: unexpected detail line {_shape(line)}", page
                )
            amount = line[1].text
        for kind, pattern in _DETAIL_KINDS:
            if match := pattern.match(line[0].text):
                if (amount is not None) != (kind in _AMOUNT_DETAILS):
                    raise self.error(
                        f"{where}: {kind} detail line {_shape(line)}"
                        f" {'with' if amount is not None else 'without'} an amount",
                        page,
                    )
                return _Detail(kind, match, amount)
        raise self.error(f"{where}: unexpected details (an unseen kind)", page)

    def check_row(
        self,
        row: _Row,
        currency: str,
        shapes: dict[tuple[str, ...], frozenset[str]],
    ) -> None:
        kinds = tuple(detail.kind for detail in row.details)
        if row.column not in shapes.get(kinds, frozenset()):
            raise self.error(
                f"{row.where}: unexpected details {list(kinds)} with money {row.column}",
                row.page,
            )
        net = row.detail(_NET)
        if net is not None:
            assert net.amount is not None
            value = _amount(net.amount)
            expected = row.amount - (row.fee or 0)
            if value != expected:
                raise self.error(
                    f"{row.where}: Total without Fees {net.amount} is not {expected}",
                    row.page,
                )
        rate = row.detail(_RATE)
        if rate is not None:
            assert rate.amount is not None
            original = _ORIGINAL_RE.match(rate.amount)
            if original is None or original[2] != rate.match[2]:
                raise self.error(
                    f"{row.where}: original amount {rate.amount!r} is not in"
                    f" {rate.match[2]}",
                    row.page,
                )
            if original[2] == currency:
                raise self.error(
                    f"{row.where}: exchange rate into the statement currency", row.page
                )

    def fee_total(self, section: _Section) -> Decimal:
        lines = section.lines
        if (
            len(lines) != 1
            or len(lines[0]) != 2
            or lines[0][0].text != _FEES_LABEL
            or not _sized(lines[0], _FEE_SIZE)
        ):
            raise self.error(
                f"{section.match[0]!r} out of the seen layout:"
                f" {[_shape(line) for line in lines]}",
                section.page,
            )
        return self.money(lines[0][1], "fee total", section.page)

    def check(self, statement: _Statement) -> None:
        start, end = statement.period
        summary = statement.summary
        balance = summary.opening
        previous: date | None = None
        for row in statement.rows:
            if not start <= row.day <= end:
                raise self.error(
                    f"{row.where} outside the statement range {start} to {end}",
                    row.page,
                )
            if previous is not None and row.day < previous:
                raise self.error(f"{row.where} dated before the row above it", row.page)
            previous = row.day
            balance += row.amount if row.column == _IN else -row.amount
            if balance != row.balance:
                raise self.error(
                    f"{row.where}: printed balance {row.balance}, the rows add up to"
                    f" {balance}",
                    row.page,
                )
        if balance != summary.closing:
            raise self.error(
                f"closing balance {summary.closing}, the rows add up to {balance}"
            )
        for column, printed in ((_OUT, summary.money_out), (_IN, summary.money_in)):
            total = sum(
                (row.amount for row in statement.rows if row.column == column),
                Decimal(0),
            )
            if total != printed:
                raise self.error(
                    f"money {column} rows total {total}, the balance summary"
                    f" prints {printed}"
                )
        fees = sum((row.fee or Decimal(0) for row in statement.rows), Decimal(0)) + sum(
            (row.amount for row in statement.rows if row.description in _FEE_ROWS),
            Decimal(0),
        )
        if fees != statement.fees:
            raise self.error(
                f"fees in the rows total {fees}, the fee summary prints"
                f" {statement.fees} (a fee kind not seen)"
            )


def _read_statement(file_path: Path) -> _Statement:
    reader = _Reader(file_path)
    statement = reader.read()
    reader.check(statement)
    if statement.reverted:
        logger.debug(
            "%s: %d reverted card authorisations left out",
            file_path,
            len(statement.reverted),
        )
    return statement


def _is_whole_month(start: date, end: date) -> bool:
    last_day = calendar.monthrange(start.year, start.month)[1]
    return start.day == 1 and end == start.replace(day=last_day)


@register_provider
class RevolutProvider(BaseProvider):
    """
    Provider for the Revolut (US) account statement PDF of one currency.

    File format:
    - Title ``USD Statement`` above ``Generated on <Mon D, YYYY>``; a
      Balance summary (opening, money out, money in, closing), then
      ``Account transactions from <start> to <end>`` listing completed
      transactions oldest first: Date | Description | Money out | Money in |
      Balance, amounts ``$``-prefixed and unsigned
    - Small detail lines under a row: ``From:``, ``To:``, ``Card:``, ``Total
      without Fees`` with the amount net of fees, the exchange fee and the
      Revolut rate with the original amount of a foreign-currency payment
    - An optional Reverted table (authorisations that never completed, not
      part of the balance), then fee summaries for the range, the prior month
      and the year to date
    """

    provider_id = "revolut"
    provider_name = "Revolut"
    supported_formats = [".pdf"]

    per_card_statement = True
    coverage_priority = ("statement", "export")

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, Coverage] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        """Accept any currency's statement, so parse() can name the currency it rejects."""
        try:
            text = first_page_text(file_path)
        except Exception:
            return False
        return all(marker in text for marker in _MARKERS) and bool(
            _DETECTION_TITLE_RE.search(text)
        )

    def parse(self, file_path: Path) -> list[Transaction]:
        statement = _read_statement(file_path)
        currency = statement.currency
        transactions: list[Transaction] = []
        for row in statement.rows:
            metadata: dict[str, str] = {"balance": str(row.balance)}
            counterparty = row.detail(_TO) or row.detail(_FROM)
            if counterparty is not None:
                metadata["counterparty"] = counterparty.match[1]
            card = row.detail(_CARD)
            if card is not None:
                metadata["card"] = card.match[1]
            rate = row.detail(_RATE)
            if rate is not None:
                assert rate.amount is not None
                original_amount, original_currency = rate.amount.split(" ")
                metadata[ORIGINAL_AMOUNT] = original_amount.replace(",", "")
                metadata[ORIGINAL_CURRENCY] = original_currency
                metadata["exchange_rate"] = rate.match[1]
            transactions.append(
                Transaction(
                    date=row.day,
                    amount=row.amount if row.column == _OUT else -row.amount,
                    currency=currency,
                    description=row.description,
                    card_last4=currency,
                    fee=row.fee,
                    provider=self.provider_id,
                    source_file=file_path,
                    source_line=len(transactions) + 1,
                    metadata=metadata,
                )
            )

        start, end = statement.period
        self.assign_statement_periods(transactions, statement.period)
        # A whole calendar month generated after it ended is the monthly
        # statement. Any other range was chosen in the app, and one generated
        # by its last day may still lack that day's later rows, so either only
        # fills days no monthly statement covers.
        complete = _is_whole_month(start, end) and statement.generated > end
        self._coverages[file_path] = Coverage(
            currency,
            start,
            end,
            source="statement" if complete else "export",
            clip=not complete,
        )
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the printed range for the statement's currency.

        Requires parse() of file_path on this provider: reads the range it kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        kept = self._coverages[file_path]
        return [
            replace(
                kept, rows=[t for t in transactions if t.card_last4 == kept.account]
            )
        ]
