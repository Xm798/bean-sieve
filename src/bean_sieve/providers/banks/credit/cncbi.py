"""China CITIC Bank International (中信银行（国际）) credit card statement provider."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage, with_rows
from ....core.metadata_keys import REFERENCE
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfWord, pdf_layouts, word_lines
from ..._tabular import ENGLISH_MONTHS_UPPER
from ...base import BaseProvider, ClosingStatement

_DETECTION_MARKERS = (
    "www.cncbinternational.com",
    "CREDIT CARD MONTHLY STATEMENT",
    "DUAL CURRENCY",
)

_DAY_RE = re.compile(r"^\d{1,2}$")
_YEAR_RE = re.compile(r"^\d{4}$")
_ROW_DATE_RE = re.compile(r"^(\d{2})/(\d{2})/(\d{2})$")
_AMOUNT_RE = re.compile(r"^(\d{1,3}(?:,\d{3})*\.\d{2})(CR)?$")
_ACCOUNT_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{4}$")
_COUNTRY_RE = re.compile(r"^[A-Z]{3}$")
_REFERENCE_RE = re.compile(r"^\d{12,}$")
_RATE_RE = re.compile(r"^\d+\.\d{2}%$")

# Section currencies in the order the dual-currency statement prints them.
_SECTIONS = (("HKD", "HKD"), ("RMB", "CNY"))

# Page geometry in points from the top-left; the body is fixed pitch.
_HEADER_BOTTOM = 400.0
_BODY_TOP = 405.0
_BODY_BOTTOM = 780.0
_STATEMENT_DATE_TOP = 215.0
_STATEMENT_DATE_X = (425.0, 445.0)
_SUMMARY_ACCOUNT_X = 126.7
_POST_DATE_X = 45.5
_TRANS_DATE_X = 96.1
_DESCRIPTION_X = 142.4
_DESCRIPTION_MIN_X = 139.0
# Merchant name and city fields end where the country column starts.
_MERCHANT_END_X = 328.0
_COUNTRY_X = 330.8
_REFERENCE_X = 351.2
_AMOUNT_MIN_X = 470.0
_TOLERANCE = 3.0

# Rounds the Statement Balance down to a whole number; the next statement's
# Previous Balance adds it back.
_ODD_DOLLARS = "ODD DOLLARS"

_FINANCE_CHARGE = ["***", "FINANCE", "CHARGE", "***"]
_LAST_ITEM = ["*-*-*-*-*-*-*", "LAST", "ITEM", "*-*-*-*-*-*-*"]
_CONTINUE = ["CONTINUE", "TO", "NEXT", "PAGE"]


@dataclass
class _Section:
    currency: str
    account: str
    rows: list[Transaction] = field(default_factory=list)
    # The rounding credit booked on the statement date, or the last business
    # day before it; part of the printed Payments/Credits, not a transaction.
    odd_dollars: Transaction | None = None
    rate_lines: int = 0
    in_rates: bool = False
    closed: bool = False

    @property
    def card(self) -> str:
        return self.account[-4:]


@register_provider
class CNCBICreditProvider(BaseProvider):
    """
    China CITIC Bank International dual-currency credit card PDF statement.

    One card bills an HKD and an RMB account in one statement; the body lists
    an ``HKD ACCOUNT NUMBER`` section, then an ``RMB ACCOUNT NUMBER`` one, each
    closed by a finance charge rate block and ``LAST ITEM``. Rows print Post
    Date and Trans Date as DD/MM/YY, a description (merchant rows add a country
    code and an 18-digit reference) and an amount, ``CR`` for credits. Only the
    closing Statement Date is printed, so the cycle starts after the previous
    statement of the run.
    """

    provider_id = "cncbi_credit"
    provider_name = "中信银行（国际）信用卡"
    supported_formats = [".pdf"]
    # Another card of the bank has a statement of its own.
    per_card_statement = True

    def __init__(self) -> None:
        super().__init__()
        self._statements: dict[Path, tuple[ClosingStatement, list[str]]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        # The bank's consolidated account statement shares the file-name token
        # and mentions credit cards on later pages, so all markers must be on
        # the first page.
        return cls._first_page_with(file_path, _DETECTION_MARKERS) is not None

    def parse(self, file_path: Path) -> list[Transaction]:
        pages = [word_lines(layout) for layout in pdf_layouts(file_path)]
        statement_pages = self._statement_pages(pages, file_path)
        header = statement_pages[0]
        closing = self._statement_date(header, file_path)
        summaries = self._summaries(header, file_path)

        sections = self._read_body(statement_pages, file_path)
        if [s.account for s in sections] != [account for account, _ in summaries]:
            raise ValueError(
                f"CNCBI statement {file_path}: body sections do not match the "
                "summary accounts"
            )
        for section, (_, summary) in zip(sections, summaries, strict=True):
            self._check_summary(section, summary, file_path)
            if section.odd_dollars and section.odd_dollars.booked_date > closing:
                raise ValueError(
                    f"CNCBI statement {file_path}: ODD DOLLARS in the "
                    f"{section.currency} section is posted after the statement date"
                )

        transactions = sorted(
            (txn for section in sections for txn in section.rows),
            key=lambda txn: txn.booked_date,
        )
        for index, txn in enumerate(transactions, start=1):
            if txn.booked_date > closing:
                raise ValueError(
                    f"CNCBI statement {file_path}: row posted {txn.booked_date} "
                    f"after the statement date {closing}"
                )
            txn.source_line = index
        cards = list(dict.fromkeys(section.card for section in sections))
        statement = self.stamp_closing_cycle(transactions, closing, cards=cards)
        self._statements[file_path] = (statement, cards)
        return transactions

    def coverage(
        self,
        file_path: Path,
        transactions: list[Transaction],
    ) -> list[Coverage]:
        """Cover each card for the cycle ending on the printed Statement Date.

        A section without rows still covers its cycle. A re-download of the
        same statement differs only in bytes, so both are one source kind and
        the earlier file on the command line wins.

        Requires parse() of file_path on this provider, and of every file of
        the run before the cycle is final: reads the statement it kept.
        """
        if file_path not in self._statements:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        statement, cards = self._statements[file_path]
        assert statement.cycle is not None
        return with_rows(
            [Coverage(card, *statement.cycle) for card in cards], transactions
        )

    @staticmethod
    def _statement_pages(
        pages: list[list[list[PdfWord]]], file_path: Path
    ) -> list[list[list[PdfWord]]]:
        """Return the pages numbered ``Page n OF m``; the terms pages after them have no marker."""
        markers = [_page_marker(page) for page in pages]
        first = markers[0] if markers else None
        if first is None:
            raise ValueError(f"CNCBI statement {file_path}: no page marker on page 1")
        count = first[1]
        expected = [(n, count) for n in range(1, count + 1)]
        if markers[:count] != expected or any(markers[count:]):
            raise ValueError(
                f"CNCBI statement {file_path}: statement pages are not numbered "
                f"1 to {count}"
            )
        return pages[:count]

    @staticmethod
    def _statement_date(header: list[list[PdfWord]], file_path: Path) -> date:
        # The optional Payment Due Date prints the same shape one row below,
        # so the row is pinned too, which leaves a statement without a
        # Statement Date unmatched rather than dated by its due date.
        for line in header:
            texts = [w.text for w in line]
            if (
                abs(line[0].top - _STATEMENT_DATE_TOP) <= _TOLERANCE
                and len(texts) == 3
                and _STATEMENT_DATE_X[0] <= line[0].x0 <= _STATEMENT_DATE_X[1]
                and _DAY_RE.match(texts[0])
                and texts[1] in ENGLISH_MONTHS_UPPER
                and _YEAR_RE.match(texts[2])
            ):
                try:
                    return date(
                        int(texts[2]), ENGLISH_MONTHS_UPPER[texts[1]], int(texts[0])
                    )
                except ValueError as exc:
                    raise ValueError(
                        f"CNCBI statement {file_path}: invalid statement date "
                        f"{' '.join(texts)}"
                    ) from exc
        raise ValueError(f"CNCBI statement {file_path}: no Statement Date found")

    @staticmethod
    def _summaries(
        header: list[list[PdfWord]], file_path: Path
    ) -> list[tuple[str, list[Decimal]]]:
        """Return (account, six summary amounts) per account, in print order.

        The amounts are Previous Balance, Payments/Credits, Purchases/Debits,
        Cash Advance, Finance Charges and Statement Balance, CR negative.
        """
        lines = [line for line in header if line[0].top < _HEADER_BOTTOM]
        summaries: list[tuple[str, list[Decimal]]] = []
        for index, line in enumerate(lines):
            account = _word_at(line, _SUMMARY_ACCOUNT_X, _ACCOUNT_RE)
            if account is None:
                continue
            amounts = next(
                (
                    following
                    for following in lines[index + 1 :]
                    if all(_AMOUNT_RE.match(w.text) for w in following)
                ),
                None,
            )
            if amounts is None or len(amounts) != 6:
                raise ValueError(
                    f"CNCBI statement {file_path}: no summary row for account "
                    f"{account.text}"
                )
            summaries.append(
                (account.text, [_amount(w.text, file_path) for w in amounts])
            )
        if len(summaries) != len(_SECTIONS):
            raise ValueError(
                f"CNCBI statement {file_path}: expected {len(_SECTIONS)} summary "
                f"rows, found {len(summaries)}"
            )
        return summaries

    def _read_body(
        self, pages: list[list[list[PdfWord]]], file_path: Path
    ) -> list[_Section]:
        sections: list[_Section] = []
        for page in pages:
            for line in page:
                if not _BODY_TOP <= line[0].top < _BODY_BOTTOM:
                    continue
                self._read_line(line, sections, file_path)
        if not sections or not sections[-1].closed:
            raise ValueError(
                f"CNCBI statement {file_path}: a section is not closed by LAST ITEM"
            )
        expected = [currency for _, currency in _SECTIONS]
        if [s.currency for s in sections] != expected:
            raise ValueError(
                f"CNCBI statement {file_path}: unsupported layout, sections "
                f"{[s.currency for s in sections]} instead of {expected}"
            )
        return sections

    def _read_line(
        self, line: list[PdfWord], sections: list[_Section], file_path: Path
    ) -> None:
        texts = [w.text for w in line]
        current = sections[-1] if sections else None
        header = _section_header(texts)

        if current is None or current.closed:
            if header is not None:
                sections.append(_Section(*header))
            elif _is_row_shaped(line):
                raise ValueError(
                    f"CNCBI statement {file_path}: transaction row outside a "
                    f"section: {' '.join(texts)}"
                )
            # Anything else between sections is promotional text.
            return

        if texts == _CONTINUE:
            return
        if current.in_rates:
            if texts == _LAST_ITEM and current.rate_lines == 3:
                current.closed = True
            elif _is_rate_line(texts, current.rate_lines):
                current.rate_lines += 1
            else:
                raise ValueError(
                    f"CNCBI statement {file_path}: unexpected line in the finance "
                    f"charge block: {' '.join(texts)}"
                )
            return
        if texts == _FINANCE_CHARGE:
            current.in_rates = True
            return
        txn = self._parse_row(line, current, file_path)
        if txn.description == _ODD_DOLLARS:
            if (
                current.odd_dollars is not None
                or txn.amount >= 0
                or txn.date != txn.post_date
                or txn.metadata
            ):
                raise ValueError(
                    f"CNCBI statement {file_path}: unexpected {_ODD_DOLLARS} line "
                    f"in the {current.currency} section: {' '.join(texts)}"
                )
            current.odd_dollars = txn
            return
        current.rows.append(txn)

    def _parse_row(
        self, line: list[PdfWord], section: _Section, file_path: Path
    ) -> Transaction:
        texts = [w.text for w in line]
        if not (
            len(line) >= 4
            and _is_row_shaped(line)
            and abs(line[2].x0 - _DESCRIPTION_X) <= _TOLERANCE
            and _AMOUNT_RE.match(texts[-1])
            and line[-1].x0 >= _AMOUNT_MIN_X
        ):
            raise ValueError(
                f"CNCBI statement {file_path}: unrecognised line in the "
                f"{section.currency} section: {' '.join(texts)}"
            )
        middle = line[2:-1]
        if any(w.x0 >= _AMOUNT_MIN_X for w in middle):
            raise ValueError(
                f"CNCBI statement {file_path}: unrecognised row: {' '.join(texts)}"
            )

        metadata: dict[str, str] = {}
        country = _word_at(middle, _COUNTRY_X, _COUNTRY_RE)
        reference = _word_at(middle, _REFERENCE_X, _REFERENCE_RE)
        if country and reference:
            description_words = [
                w for w in middle if _DESCRIPTION_MIN_X <= w.x0 < _MERCHANT_END_X
            ]
            if len(description_words) + 2 != len(middle):
                raise ValueError(
                    f"CNCBI statement {file_path}: unrecognised merchant row: "
                    f"{' '.join(texts)}"
                )
            metadata[REFERENCE] = reference.text
            metadata["country"] = country.text
        else:
            description_words = middle

        return Transaction(
            date=_row_date(texts[1], file_path),
            post_date=_row_date(texts[0], file_path),
            amount=_amount(texts[-1], file_path),
            currency=section.currency,
            description=" ".join(w.text for w in description_words),
            card_last4=section.card,
            provider=self.provider_id,
            source_file=file_path,
            metadata=metadata,
        )

    @staticmethod
    def _check_summary(
        section: _Section, summary: list[Decimal], file_path: Path
    ) -> None:
        previous, payments, purchases, cash, finance, balance = summary
        charges = purchases + cash + finance
        rounding = section.odd_dollars.amount if section.odd_dollars else Decimal(0)
        listed = sum((t.amount for t in section.rows), Decimal(0)) + rounding
        if previous - payments + charges != balance or listed != charges - payments:
            raise ValueError(
                f"CNCBI statement {file_path}: {section.currency} rows do not add "
                "up to the printed account summary"
            )


def _page_marker(page: list[list[PdfWord]]) -> tuple[int, int] | None:
    for line in page:
        if line[0].top >= _HEADER_BOTTOM:
            break
        texts = [w.text for w in line]
        if (
            len(texts) == 4
            and texts[0] == "Page"
            and texts[2] == "OF"
            and texts[1].isdigit()
            and texts[3].isdigit()
        ):
            return int(texts[1]), int(texts[3])
    return None


def _section_header(texts: list[str]) -> tuple[str, str] | None:
    if len(texts) != 4 or texts[1:3] != ["ACCOUNT", "NUMBER"]:
        return None
    if not _ACCOUNT_RE.match(texts[3]):
        return None
    currency = dict(_SECTIONS).get(texts[0])
    return (currency, texts[3]) if currency else None


def _is_row_shaped(line: list[PdfWord]) -> bool:
    return (
        len(line) >= 2
        and bool(_ROW_DATE_RE.match(line[0].text))
        and abs(line[0].x0 - _POST_DATE_X) <= _TOLERANCE
        and bool(_ROW_DATE_RE.match(line[1].text))
        and abs(line[1].x0 - _TRANS_DATE_X) <= _TOLERANCE
    )


def _is_rate_line(texts: list[str], seen: int) -> bool:
    """Match the rate block's ``seen``-th line: the column heading, then two rates."""
    if seen == 0:
        return texts == ["ANNUAL", "RATE", "APR"]
    if seen in (1, 2):
        label = ["RETAIL", "PURCHASE"] if seen == 1 else ["CASH", "ADVANCE"]
        return (
            len(texts) == 4
            and texts[:2] == label
            and all(_RATE_RE.match(t) for t in texts[2:])
        )
    return False


def _word_at(
    words: list[PdfWord], x: float, pattern: re.Pattern[str]
) -> PdfWord | None:
    return next(
        (w for w in words if abs(w.x0 - x) <= _TOLERANCE and pattern.match(w.text)),
        None,
    )


def _row_date(text: str, file_path: Path) -> date:
    if match := _ROW_DATE_RE.match(text):
        day, month, year = (int(g) for g in match.groups())
        try:
            return date(2000 + year, month, day)
        except ValueError:
            pass
    raise ValueError(f"CNCBI statement {file_path}: invalid date {text}")


def _amount(text: str, file_path: Path) -> Decimal:
    match = _AMOUNT_RE.match(text)
    if not match:
        raise ValueError(f"CNCBI statement {file_path}: invalid amount {text}")
    value = Decimal(match.group(1).replace(",", ""))
    return -value if match.group(2) else value
