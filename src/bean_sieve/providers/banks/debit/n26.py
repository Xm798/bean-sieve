"""N26 monthly bank statement provider (PDF, English layout)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import REFERENCE
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, first_page_text, pdf_cells
from ...base import BaseProvider

# N26 Bank's own BIC, printed after the holder's IBAN in every footer. A
# counterparty's statement at another bank may print it too, hence the title
# and table markers beside it.
_OWN_BIC = "NTSBDEB1XXX"
_ISSUED_ON = "Issued on"
_PRELIMINARY_TITLE = "Preliminary Statement"
_MARKERS = ("Booking Date", _ISSUED_ON, f"BIC: {_OWN_BIC}")
_TITLE_MARKERS = ("Bank Statement Nr. ", _PRELIMINARY_TITLE)

_FINAL_TITLE_RE = re.compile(r"^Bank Statement Nr\. (\d{2}/\d{4})$")
_OVERVIEW_TITLE = "Overview"
_CLOSING_TITLE = "Bank Statement"
_TABLE_HEADING = ["Description", "Booking Date", "Amount"]
_OVERVIEW_HEADING = ["Description"]
_CLOSING_HEADINGS = (
    "Remark",
    "Quarterly statement of account including balance notification",
)
_PREVIOUS = "Previous balance"
_OUTGOING = "Outgoing transactions"
_INCOMING = "Incoming transactions"
_NEW = "Your new balance"
_OVERVIEW_LABELS = [_PREVIOUS, _OUTGOING, _INCOMING, _NEW]

_TYPES = {"Income": "+", "Outgoing Transfers": "-"}

_PERIOD_RE = re.compile(r"^(\d{2}\.\d{2}\.\d{4}) until (\d{2}\.\d{2}\.\d{4})$")
_IBAN_LINE_RE = re.compile(
    r"^IBAN: ([A-Z]{2}\d{2}[A-Z0-9]{11,30}) • BIC: ([A-Z0-9]{8}(?:[A-Z0-9]{3})?)$"
)
_VALUE_DATE_RE = re.compile(r"^Value Date (\d{2}\.\d{2}\.\d{4})$")
_DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_AMOUNT_RE = re.compile(r"^([+-])(\d+),(\d{2})€$")
_GROUPED_AMOUNT_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+,\d{2}€$")
_ZERO_TOTAL = "0,00€"
_FOOTER_NUMBER_RE = re.compile(r"^Nr\. (\d{2}/\d{4})$")
_PAGE_NUMBER_RE = re.compile(r"^(\d+) / (\d+)$")

# The footer starts at top 762; the lowest body text sits far above it.
_FOOTER_TOP = 755.0
# Body columns by x0: description block, booking date, amount. A row's date
# and amount sit 1.95 pt below its counterparty line, just inside a line's
# tolerance, so the columns are grouped into lines apart.
_DATE_LEFT = 360.0
_AMOUNT_LEFT = 480.0
_PAIR_DISTANCE = 3.0
_ANCHOR_SIZE = 13.8
_DETAIL_SIZE = 11.4


@dataclass(frozen=True)
class _Row:
    counterparty: str
    kind: str
    iban: str
    bic: str
    reference: str | None
    booked: date
    value: date
    amount: Decimal


@dataclass(frozen=True)
class _Statement:
    suffix: str
    period: tuple[date, date]
    final: bool
    rows: list[_Row]


@dataclass(frozen=True)
class _Page:
    title: str
    period: str
    heading: list[str]
    body: list[PdfCell]


def _size_is(cell: PdfCell, size: float) -> bool:
    return abs(cell.size - size) < 0.1


class _Reader:
    """Reads one file; every layout error names the file and, if any, the page."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path

    def error(self, message: str, page: int | None = None) -> ValueError:
        where = f"page {page}: " if page is not None else ""
        return ValueError(f"{self.file_path}: {where}{message}")

    def day(self, text: str, page: int) -> date:
        try:
            return datetime.strptime(text, "%d.%m.%Y").date()
        except ValueError:
            raise self.error(f"unreadable date {text!r}", page) from None

    @staticmethod
    def amount(text: str, fail: Callable[[str], ValueError]) -> Decimal:
        # Quotes the cell only once a pattern has shown it to be an amount:
        # an unknown cell may hold a name or a reference.
        match = _AMOUNT_RE.match(text)
        if match is None:
            if _GROUPED_AMOUNT_RE.match(text):
                raise fail(
                    f"amount {text!r} has a thousands separator, "
                    "which is not supported yet"
                )
            raise fail("unreadable amount")
        sign, units, cents = match.groups()
        value = Decimal(f"{sign}{units}.{cents}")
        if value == 0:
            raise fail(f"signed zero amount {text!r}")
        return value

    def total(self, label: str, text: str) -> Decimal:
        if text == _ZERO_TOTAL:
            return Decimal(0)
        return self.amount(text, lambda message: self.error(f"{label}: {message}", 2))

    def read(self) -> _Statement:
        pages = pdf_cells(self.file_path)
        if not pages:
            raise self.error("the PDF has no pages")
        footers = [
            self.footer(cells, n, len(pages)) for n, cells in enumerate(pages, 1)
        ]
        bodies = [self.page(cells, n) for n, cells in enumerate(pages, 1)]

        first = bodies[0]
        title = _FINAL_TITLE_RE.match(first.title)
        if title is None and first.title != _PRELIMINARY_TITLE:
            raise self.error("not an N26 English bank statement", 1)
        if first.heading != _TABLE_HEADING:
            raise self.error("no Description | Booking Date | Amount table", 1)
        period = self.period(first.period)
        number = title.group(1) if title else None
        if number is not None and number != period[1].strftime("%m/%Y"):
            raise self.error(f"statement Nr. {number} is not the period's month", 1)

        suffix = footers[0][0][-4:]
        for n, (iban, issued, footer_number) in enumerate(footers, 1):
            if iban != footers[0][0]:
                raise self.error("the footer IBAN differs from page 1's", n)
            if issued != footers[0][1]:
                raise self.error("the footer issue date differs from page 1's", n)
            if footer_number != number:
                expected = f"Nr. {number}" if number else "no Nr."
                raise self.error(
                    f"footer prints {footer_number!r}, expected {expected}", n
                )
        for n, page in enumerate(bodies, 1):
            if page.period != first.period:
                raise self.error("the statement period differs from page 1's", n)

        rows = self.rows(first.body, period)
        if len(bodies) < 2:
            raise self.error("no overview page")
        overview_title = (
            f"{_OVERVIEW_TITLE} Nr. {number}" if number else _OVERVIEW_TITLE
        )
        overview = bodies[1]
        if overview.title == first.title and overview.heading == _TABLE_HEADING:
            raise self.error(
                "the transaction list runs onto a second page; "
                "multi-page transaction lists are not supported yet",
                2,
            )
        if overview.title != overview_title or overview.heading != _OVERVIEW_HEADING:
            raise self.error(f"expected the {overview_title!r} page", 2)
        self.check_totals(self.overview(overview.body), rows)

        if len(bodies) < 3:
            raise self.error("no closing Remark page")
        for n, page in enumerate(bodies[2:], 3):
            if page.title != _CLOSING_TITLE or len(page.heading) != 1:
                raise self.error("unknown page title", n)
            if page.heading[0] not in _CLOSING_HEADINGS:
                raise self.error("unknown section heading", n)
        return _Statement(suffix, period, number is not None, rows)

    def footer(
        self, cells: list[PdfCell], page: int, count: int
    ) -> tuple[str, date, str | None]:
        """The page's own IBAN, issue date and statement number.

        The holder's name and address share these lines; they are never read.
        """
        lines = cell_lines(c for c in cells if c.top >= _FOOTER_TOP)
        own = [
            m for line in lines if (m := _IBAN_LINE_RE.match(line[0].text)) is not None
        ]
        if len(own) != 1 or own[0].group(2) != _OWN_BIC:
            raise self.error(f"no IBAN line with BIC {_OWN_BIC} in the footer", page)
        numbers = [
            m.group(1)
            for line in lines
            for cell in line
            if (m := _FOOTER_NUMBER_RE.match(cell.text)) is not None
        ]
        if len(numbers) > 1:
            raise self.error("several statement numbers in the footer", page)
        pages = [
            m.groups()
            for line in lines
            for cell in line
            if (m := _PAGE_NUMBER_RE.match(cell.text)) is not None
        ]
        if pages != [(str(page), str(count))]:
            raise self.error(f"footer page number is not {page} / {count}", page)
        issued = next(
            (
                lines[i + 1][-1].text
                for i, line in enumerate(lines[:-1])
                if line[-1].text == _ISSUED_ON
            ),
            None,
        )
        if issued is None or not _DATE_RE.match(issued):
            raise self.error("no issue date under 'Issued on' in the footer", page)
        return own[0].group(1), self.day(issued, page), numbers[0] if numbers else None

    def page(self, cells: list[PdfCell], page: int) -> _Page:
        body = [c for c in cells if c.top < _FOOTER_TOP]
        if len(body) < 3:
            raise self.error("no title, period and heading", page)
        title, period, *rest = body
        heading, *lines = cell_lines(rest)
        return _Page(
            title.text,
            period.text,
            [c.text for c in heading],
            [c for line in lines for c in line],
        )

    def period(self, text: str) -> tuple[date, date]:
        match = _PERIOD_RE.match(text)
        if match is None:
            raise self.error("unreadable statement period", 1)
        start, end = (self.day(g, 1) for g in match.groups())
        if start > end or (start.year, start.month) != (end.year, end.month):
            raise self.error(f"period {text!r} is not within one month", 1)
        return start, end

    def rows(self, cells: list[PdfCell], period: tuple[date, date]) -> list[_Row]:
        left = cell_lines(c for c in cells if c.x0 < _DATE_LEFT)
        right = cell_lines(c for c in cells if c.x0 >= _DATE_LEFT)
        if any(len(line) != 1 for line in left):
            raise self.error("a description line holds several cells", 1)
        for line in left:
            if not (_size_is(line[0], _ANCHOR_SIZE) or _size_is(line[0], _DETAIL_SIZE)):
                raise self.error("a description line in an unknown font size", 1)

        anchors = [i for i, line in enumerate(left) if _size_is(line[0], _ANCHOR_SIZE)]
        if left and (not anchors or anchors[0] != 0):
            raise self.error("description lines above the first transaction", 1)
        if len(right) != len(anchors):
            raise self.error(
                f"{len(anchors)} transactions but {len(right)} date and amount lines", 1
            )

        rows: list[_Row] = []
        ends = [*anchors[1:], len(left)][: len(anchors)]
        for index, (amount_line, start, end) in enumerate(
            zip(right, anchors, ends, strict=True), 1
        ):
            block = [line[0] for line in left[start:end]]
            if abs(amount_line[0].top - block[0].top) > _PAIR_DISTANCE:
                raise self.error(
                    f"transaction {index} has no date and amount beside it", 1
                )
            rows.append(self.row(index, block, amount_line))

        # Rows booked on one day keep their printed order: whether N26 lists
        # them oldest first within a day is not known.
        for index, (before, row) in enumerate(zip(rows, rows[1:], strict=False), 2):
            if row.booked < before.booked:
                raise self.error(
                    f"transaction {index} is booked before the one above", 1
                )
        for index, row in enumerate(rows, 1):
            if not period[0] <= row.booked <= period[1]:
                raise self.error(f"transaction {index} is booked outside the period", 1)
        return rows

    def row(self, index: int, block: list[PdfCell], amount_line: list[PdfCell]) -> _Row:
        def fail(message: str) -> ValueError:
            return self.error(f"transaction {index}: {message}", 1)

        if (
            len(amount_line) != 2
            or not _DATE_LEFT <= amount_line[0].x0 < _AMOUNT_LEFT
            or amount_line[1].x0 < _AMOUNT_LEFT
        ):
            raise fail("expected one booking date and one amount")
        booked_text, amount_text = (c.text for c in amount_line)
        if not _DATE_RE.match(booked_text):
            raise fail("unreadable booking date")
        if len(block) < 4:
            raise fail(
                "expected type, IBAN and Value Date lines under the counterparty"
            )
        counterparty, kind, account, *references, value_line = block
        if kind.text not in _TYPES:
            raise fail(
                "transaction type is not one of "
                f"{', '.join(_TYPES)}; other kinds are not supported yet"
            )
        iban = _IBAN_LINE_RE.match(account.text)
        if iban is None:
            raise fail("no counterparty IBAN / BIC line")
        value = _VALUE_DATE_RE.match(value_line.text)
        if value is None:
            raise fail("no Value Date line")
        if len(references) > 1:
            raise fail("a reference over several lines is not supported yet")

        amount = self.amount(amount_text, fail)
        if ("+" if amount > 0 else "-") != _TYPES[kind.text]:
            raise fail(
                f"amount {amount_text!r} is signed against its type {kind.text!r}"
            )
        return _Row(
            counterparty=counterparty.text,
            kind=kind.text,
            iban=iban.group(1),
            bic=iban.group(2),
            reference=references[0].text if references else None,
            booked=self.day(booked_text, 1),
            value=self.day(value.group(1), 1),
            amount=amount,
        )

    def overview(self, cells: list[PdfCell]) -> dict[str, Decimal]:
        lines = cell_lines(cells)
        labels = [line[0].text for line in lines]
        if labels != _OVERVIEW_LABELS or any(len(line) != 2 for line in lines):
            raise self.error(
                f"expected the overview lines {', '.join(_OVERVIEW_LABELS)}", 2
            )
        return {
            label: self.total(label, line[1].text)
            for label, line in zip(labels, lines, strict=True)
        }

    def check_totals(self, totals: dict[str, Decimal], rows: list[_Row]) -> None:
        for label in (_PREVIOUS, _NEW):
            if totals[label] < 0:
                raise self.error(f"negative {label} is not supported yet", 2)
        outgoing = sum((r.amount for r in rows if r.amount < 0), Decimal(0))
        incoming = sum((r.amount for r in rows if r.amount > 0), Decimal(0))
        if totals[_OUTGOING] != outgoing:
            raise self.error(
                f"{_OUTGOING} {totals[_OUTGOING]}, the rows add up to {outgoing}", 2
            )
        if totals[_INCOMING] != incoming:
            raise self.error(
                f"{_INCOMING} {totals[_INCOMING]}, the rows add up to {incoming}", 2
            )
        closing = totals[_PREVIOUS] + incoming + outgoing
        if closing != totals[_NEW]:
            raise self.error(
                f"{_NEW} {totals[_NEW]}, the overview adds up to {closing}", 2
            )


@register_provider
class N26Provider(BaseProvider):
    """
    N26 monthly bank statements (PDF), as the English layout prints them.

    A final statement ("Bank Statement Nr. MM/YYYY") covers a calendar month,
    a preliminary one ("Preliminary Statement") the month up to its issue day.
    Page 1 lists the transfers, page 2 the overview (previous balance,
    outgoing and incoming totals, new balance), then Remark pages. Only
    SEPA transfers of type Income and Outgoing Transfers have been seen; any
    other block or page is rejected rather than read partially.
    """

    provider_id = "n26"
    provider_name = "N26"
    supported_formats = [".pdf"]
    per_card_statement = True
    coverage_priority = ("statement", "preliminary")

    def __init__(self) -> None:
        super().__init__()
        self._statements: dict[Path, _Statement] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        # The text runs footer first and the title last, often past the
        # leading characters content_keywords would search.
        try:
            text = first_page_text(file_path)
        except Exception:
            return False
        return all(m in text for m in _MARKERS) and any(
            m in text for m in _TITLE_MARKERS
        )

    def parse(self, file_path: Path) -> list[Transaction]:
        statement = _Reader(file_path).read()
        transactions = [
            Transaction(
                date=row.value,
                post_date=row.booked if row.booked != row.value else None,
                # Printed with "-" for money out; expenses are positive here.
                amount=-row.amount,
                currency="EUR",
                payee=row.counterparty,
                description=row.reference or row.kind,
                card_last4=statement.suffix,
                provider=self.provider_id,
                source_file=file_path,
                source_line=index,
                metadata={
                    "transaction_type": row.kind,
                    "counterparty_account": row.iban,
                    "counterparty_bic": row.bic,
                    **({REFERENCE: row.reference} if row.reference else {}),
                },
            )
            for index, row in enumerate(statement.rows, 1)
        ]
        self.assign_statement_periods(transactions, statement.period)
        self._statements[file_path] = statement
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the printed period, also for a statement without rows.

        A preliminary statement clips: a final of its month displaces it, and
        of two preliminaries of one month the earlier-listed one stays whole
        while the other keeps only its rows booked outside the first's range.

        Requires parse() of file_path on this provider: reads the statement
        it kept.
        """
        if file_path not in self._statements:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        statement = self._statements[file_path]
        return [
            Coverage(
                statement.suffix,
                *statement.period,
                rows=[t for t in transactions if t.card_last4 == statement.suffix],
                source="statement" if statement.final else "preliminary",
                clip=not statement.final,
            )
        ]
