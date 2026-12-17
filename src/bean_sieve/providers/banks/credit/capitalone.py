"""Capital One credit card (Discover it) monthly PDF statement provider."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import SECTION
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, pdf_cells
from ...base import BaseProvider

_CYCLE_HEADER_RE = re.compile(
    r"^OPEN TO CLOSE DATE: (\d{2}/\d{2}/\d{4}) - (\d{2}/\d{2}/\d{4})$"
)
_SUMMARY_CYCLE_RE = re.compile(r"^(\d{2}/\d{2}/\d{4}) - (\d{2}/\d{2}/\d{4})$")
_CARD_RE = re.compile(r"Card ending in (\d{4})$")
_SUMMARY_AMOUNT_RE = re.compile(r"^([+-])?\s*\$(\d{1,3}(?:,\d{3})*\.\d{2})$")
_ROW_AMOUNT_RE = re.compile(r"^(-\s*)?\$(\d{1,3}(?:,\d{3})*\.\d{2})$")
_ROW_DATE_RE = re.compile(r"^(\d{2})/(\d{2})$")
_SECTION_RE = re.compile(r"^.+? #(?P<card>\d{4}): (?P<title>.+)$")
_PAGE_FURNITURE = (
    "Discover it Card ending in",
    "CARDMEMBER SINCE",
    "OPEN TO CLOSE DATE:",
)

_PAYMENTS = "PAYMENTS AND CREDITS"
_PURCHASES = "PURCHASES"

_PREVIOUS = "Previous Balance"
_PAYMENTS_LABEL = "Payments and Credits"
_TRANSACTIONS = "Transactions"
_CASH_ADVANCES = "Cash Advances"
_FEES = "Fees Charged"
_INTEREST = "Interest Charged"
_NEW = "New Balance:"
_SUMMARY_LABELS = (
    _PREVIOUS,
    _PAYMENTS_LABEL,
    _TRANSACTIONS,
    _CASH_ADVANCES,
    _FEES,
    _INTEREST,
    _NEW,
)
_NO_ACTIVITY = "NO ACTIVITY FOR THIS BILLING PERIOD"
_TOTAL_FEES = "TOTAL FEES FOR THIS PERIOD"
_TOTAL_INTEREST = "TOTAL INTEREST FOR THIS PERIOD"

# The Account Summary is the page's left half; the Payment Information column
# starts at x 288 on the same lines.
_SUMMARY_RIGHT = 285.0
_SUMMARY_LABEL_RIGHT = 150.0
# The transaction table is the page's left part; the Rewards Summary column
# starts at x 414 with cells within a line's tolerance of the table's.
_TABLE_RIGHT = 410.0
_DATE_RIGHT = 70.0
_DESCRIPTION_RIGHT = 330.0
_HEADING_LEFT = 60.0
_HEADING_MIN_SIZE = 12.0


@dataclass(frozen=True)
class _Row:
    section: str
    card: str
    page: int
    month_day: tuple[int, int]
    description: str
    amount: Decimal


@register_provider
class CapitalOneCreditProvider(BaseProvider):
    """
    Capital One monthly statements of a Discover it card, as PDF.

    Rows print only a MM/DD trade date, resolved against the cycle's close; a
    row may be traded before the cycle that posts it. The statement is
    account-wide: each cardholder's rows sit under a "<NAME> #dddd: <TITLE>"
    heading. Only the PAYMENTS AND CREDITS and PURCHASES sections are known;
    fee, interest and cash-advance rows have never been seen, so a statement
    charging any of them is rejected rather than read partially.
    """

    provider_id = "capitalone_credit"
    provider_name = "Capital One 信用卡"
    supported_formats = [".pdf"]
    # Other Capital One products print other hosts; the file name is the user's.
    content_keywords = ["discover.capitalone.com"]

    def parse(self, file_path: Path) -> list[Transaction]:
        pages = pdf_cells(file_path)
        if not pages:
            raise _layout_error(file_path, "the PDF has no pages")
        cycle, card = _read_header(pages, file_path)
        summary = _read_summary(pages[0], file_path)
        rows, totals = _read_table(pages, file_path)
        _check_totals(summary, totals, rows, file_path)

        transactions = [
            self._build(row, index, cycle, file_path)
            for index, row in enumerate(rows, start=1)
        ]
        transactions.sort(key=lambda txn: txn.date)
        self.stamp_cycle(transactions, cycle)
        cards = dict.fromkeys((card, *(row.card for row in rows)))
        self._keep_coverages(file_path, (Coverage(c, *cycle) for c in cards))
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the printed cycle for the statement's card and each section's card.

        A statement without rows still covers its card, so it displaces a
        duplicate copy and bounds Extra.

        Requires parse() of file_path on this provider: reads the statement
        it kept.
        """
        return self._kept_coverages(file_path, transactions)

    def _build(
        self, row: _Row, index: int, cycle: tuple[date, date], file_path: Path
    ) -> Transaction:
        try:
            trans_date = self.resolve_month_day(*row.month_day, cycle[1])
        except ValueError as exc:
            raise ValueError(f"{file_path}: page {row.page}: {exc}") from exc
        return Transaction(
            date=trans_date,
            amount=row.amount,
            currency="USD",
            description=self.clean_text(row.description),
            card_last4=row.card,
            provider=self.provider_id,
            source_file=file_path,
            source_line=index,
            metadata={SECTION: row.section},
        )


def _layout_error(file_path: Path, anchor: str) -> ValueError:
    return ValueError(
        f"{file_path}: not a Capital One (Discover it) card statement layout: {anchor}"
    )


def _us_date(text: str) -> date:
    return datetime.strptime(text, "%m/%d/%Y").date()


def _read_header(
    pages: list[list[PdfCell]], file_path: Path
) -> tuple[tuple[date, date], str]:
    first = pages[0]
    header = next(
        (m for cell in first if (m := _CYCLE_HEADER_RE.match(cell.text))), None
    )
    if header is None:
        raise _layout_error(file_path, "no OPEN TO CLOSE DATE header on page 1")
    card = next((m for cell in first if (m := _CARD_RE.search(cell.text))), None)
    if card is None:
        raise _layout_error(file_path, "no 'Card ending in' header on page 1")

    printed = header.group(1, 2)
    for page_num, cells in enumerate(pages, start=1):
        for cell in cells:
            if cell.text.startswith("OPEN TO CLOSE DATE:"):
                match = _CYCLE_HEADER_RE.match(cell.text)
                other = match.group(1, 2) if match else None
            elif page_num == 1 and cell.x0 < _SUMMARY_RIGHT:
                match = _SUMMARY_CYCLE_RE.match(cell.text)
                if match is None:
                    continue
                other = match.group(1, 2)
            else:
                continue
            if other != printed:
                raise ValueError(
                    f"{file_path}: page {page_num}: cycle {cell.text!r} disagrees "
                    f"with {' - '.join(printed)}"
                )

    cycle = (_us_date(printed[0]), _us_date(printed[1]))
    if cycle[0] > cycle[1]:
        raise ValueError(f"{file_path}: cycle starts after it ends: {header.group(0)}")
    return cycle, card.group(1)


def _parse_summary_amount(text: str) -> Decimal | None:
    match = _SUMMARY_AMOUNT_RE.match(text)
    if match is None:
        return None
    value = Decimal(match.group(2).replace(",", ""))
    return -value if match.group(1) == "-" else value


def _read_summary(cells: list[PdfCell], file_path: Path) -> dict[str, Decimal]:
    """Read the Account Summary amounts of the first page."""
    summary: dict[str, Decimal] = {}
    for line in cell_lines(c for c in cells if c.x0 < _SUMMARY_RIGHT):
        label = " ".join(c.text for c in line if c.x0 < _SUMMARY_LABEL_RIGHT)
        if label not in _SUMMARY_LABELS or label in summary:
            continue
        # The sign of "Payments and Credits" may print as a span of its own.
        value = " ".join(c.text for c in line if c.x0 >= _SUMMARY_LABEL_RIGHT)
        amount = _parse_summary_amount(value)
        if amount is None:
            raise _layout_error(file_path, f"unreadable {label} amount {value!r}")
        summary[label] = amount
    missing = [label for label in _SUMMARY_LABELS if label not in summary]
    if missing:
        raise _layout_error(file_path, f"Account Summary lacks {', '.join(missing)}")
    return summary


def _is_heading(line: list[PdfCell], text: str) -> bool:
    return (
        len(line) == 1
        and line[0].text == text
        and line[0].x0 < _HEADING_LEFT
        and line[0].size >= _HEADING_MIN_SIZE
    )


def _is_furniture(line: list[PdfCell]) -> bool:
    return line[0].text.startswith(_PAGE_FURNITURE)


def _read_table(
    pages: list[list[PdfCell]], file_path: Path
) -> tuple[list[_Row], dict[str, Decimal]]:
    """Return the transaction rows and the fee and interest totals.

    The table runs from the "Transactions" heading to "Fees and Interest
    Charged". A section ends at the next heading or the end of its page:
    rows continuing on a later page without a heading of their own are a
    layout this reader has not seen.
    """
    rows: list[_Row] = []
    totals: dict[str, Decimal] = {}
    started = False
    fees_started = False

    for page_num, cells in enumerate(pages, start=1):
        section: tuple[str, str] | None = None
        # Lines still expected before a section's rows: TRANS. then the column header.
        pending: list[list[str]] = []
        # Rows read under the current section, and whether it printed the
        # placeholder for a section without activity.
        section_rows = 0
        placeholder = False
        for line in cell_lines(c for c in cells if c.x0 < _TABLE_RIGHT):
            texts = [c.text for c in line]
            if fees_started:
                if texts[0] in (_TOTAL_FEES, _TOTAL_INTEREST):
                    amount = _parse_summary_amount(" ".join(texts[1:]))
                    if amount is None:
                        raise _layout_error(
                            file_path, f"unreadable {texts[0]} amount {texts[1:]!r}"
                        )
                    totals.setdefault(texts[0], amount)
                    if len(totals) == 2:
                        return rows, totals
                continue
            if not started:
                started = _is_heading(line, "Transactions")
                continue
            if _is_heading(line, "Fees and Interest Charged"):
                if pending:
                    raise _unfinished_section(file_path, page_num)
                fees_started = True
                continue
            if _is_furniture(line):
                continue

            heading = _SECTION_RE.match(texts[0]) if len(line) == 1 else None
            if heading:
                title = heading["title"]
                if title not in (_PAYMENTS, _PURCHASES):
                    raise ValueError(
                        f"{file_path}: page {page_num}: unsupported section {title!r}"
                    )
                if pending:
                    raise _unfinished_section(file_path, page_num)
                section = (title, heading["card"])
                pending = [["TRANS."], ["DATE", title, "AMOUNT"]]
                section_rows = 0
                placeholder = False
                continue

            if section is None:
                if line[0].x0 < _DATE_RIGHT and _ROW_DATE_RE.match(texts[0]):
                    raise ValueError(
                        f"{file_path}: page {page_num}: row {' '.join(texts)!r} "
                        "lies outside every section"
                    )
                continue
            if pending:
                if texts != pending[0]:
                    raise ValueError(
                        f"{file_path}: page {page_num}: expected "
                        f"{' '.join(pending[0])!r} under the {section[0]} heading, "
                        f"found {' '.join(texts)!r}"
                    )
                pending.pop(0)
                continue
            # An empty section prints the placeholder under its own column
            # header, or, when the other section has rows, in place of its
            # missing heading after those rows.
            if (
                texts == [_NO_ACTIVITY]
                and not placeholder
                and (section_rows == 0 or section[0] == _PAYMENTS)
            ):
                placeholder = True
                continue
            if placeholder:
                raise ValueError(
                    f"{file_path}: page {page_num}: unexpected line "
                    f"{' '.join(texts)!r} after the {section[0]} placeholder"
                )
            rows.append(_read_row(line, section, page_num, file_path))
            section_rows += 1

        if pending:
            raise _unfinished_section(file_path, page_num)

    if not started:
        raise _layout_error(file_path, "no Transactions heading")
    if not fees_started:
        raise _layout_error(file_path, "no Fees and Interest Charged heading")
    missing = [label for label in (_TOTAL_FEES, _TOTAL_INTEREST) if label not in totals]
    raise _layout_error(file_path, f"no {', '.join(missing)}")


def _unfinished_section(file_path: Path, page_num: int) -> ValueError:
    return ValueError(
        f"{file_path}: page {page_num}: section ends before its column header"
    )


def _read_row(
    line: list[PdfCell], section: tuple[str, str], page_num: int, file_path: Path
) -> _Row:
    title, card = section
    text = " ".join(c.text for c in line)
    unexpected = ValueError(
        f"{file_path}: page {page_num}: unexpected line {text!r} in the {title} section"
    )
    if len(line) != 3:
        raise unexpected
    date_cell, description, amount_cell = line
    date_match = _ROW_DATE_RE.match(date_cell.text)
    amount_match = _ROW_AMOUNT_RE.match(amount_cell.text)
    if (
        date_match is None
        or amount_match is None
        or not date_cell.x0 < _DATE_RIGHT <= description.x0
        or not description.x0 < _DESCRIPTION_RIGHT <= amount_cell.x0
    ):
        raise unexpected
    negative = amount_match.group(1) is not None
    # Payments and credits print "- $X", purchases "$X": the printed sign is the
    # internal one, and a row signed against its section is an unseen shape.
    if negative != (title == _PAYMENTS):
        raise ValueError(
            f"{file_path}: page {page_num}: amount {amount_cell.text!r} has the "
            f"wrong sign for the {title} section"
        )
    value = Decimal(amount_match.group(2).replace(",", ""))
    return _Row(
        title,
        card,
        page_num,
        (int(date_match.group(1)), int(date_match.group(2))),
        description.text,
        -value if negative else value,
    )


def _check_totals(
    summary: dict[str, Decimal],
    totals: dict[str, Decimal],
    rows: list[_Row],
    file_path: Path,
) -> None:
    for label, amount in (
        (_CASH_ADVANCES, summary[_CASH_ADVANCES]),
        (_FEES, summary[_FEES]),
        (_INTEREST, summary[_INTEREST]),
        (_TOTAL_FEES, totals[_TOTAL_FEES]),
        (_TOTAL_INTEREST, totals[_TOTAL_INTEREST]),
    ):
        if amount != 0:
            raise ValueError(
                f"{file_path}: non-zero {label}; "
                "fee/interest/cash-advance rows are not supported"
            )

    # The sign of "Payments and Credits" prints inconsistently; it is a magnitude.
    credits = abs(summary[_PAYMENTS_LABEL])
    payments = sum((r.amount for r in rows if r.section == _PAYMENTS), Decimal(0))
    purchases = sum((r.amount for r in rows if r.section == _PURCHASES), Decimal(0))
    if payments != -credits:
        raise ValueError(
            f"{file_path}: {_PAYMENTS} rows total {payments}, "
            f"the summary prints {credits}"
        )
    if purchases != summary[_TRANSACTIONS]:
        raise ValueError(
            f"{file_path}: {_PURCHASES} rows total {purchases}, "
            f"the summary prints {summary[_TRANSACTIONS]}"
        )
    expected = (
        summary[_PREVIOUS]
        - credits
        + summary[_TRANSACTIONS]
        + summary[_CASH_ADVANCES]
        + summary[_FEES]
        + summary[_INTEREST]
    )
    if expected != summary[_NEW]:
        raise ValueError(
            f"{file_path}: New Balance {summary[_NEW]} does not equal the summary's "
            f"activity on the Previous Balance ({expected})"
        )
