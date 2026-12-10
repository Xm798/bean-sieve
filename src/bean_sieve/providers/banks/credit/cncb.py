"""China CITIC Bank (中信银行) credit card statement provider."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import xlrd

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfRun, pdf_runs
from ..._tabular import (
    amount_cell_str,
    currency_code,
    normalize_cell_str,
    sheet_head_contains,
)
from ...base import BaseProvider, ClosingStatement

logger = logging.getLogger(__name__)

_PDF_MARKERS = ("卡片账单金额明细", "记账货币/金额")
_SUMMARY_TITLE = "卡片账单金额明细】"
_DETAIL_TITLE = "本期账务明细】"
_NOTICE_TITLE = "温馨提示】"
_COLUMN_LABELS = ("交易日", "银行记账日", "卡号后四位", "交易描述", "交易货币/金额", "记账货币/金额")  # fmt: skip
_COLUMN_LABELS_EN = ("Trans Date", "Post Date", "Card Number", "Description", "Trx.Amt", "Setl.Amt")  # fmt: skip

_FOOTER_RE = re.compile(r"^第 (\d+) 页 共 (\d+) 页$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MASK_RE = re.compile(r"^\d{4}-\d{2}\*\*-\*{4}-(\d{3,4})$")
_AMOUNT_RE = re.compile(r"^-?\d+\.\d{2}$")
_ROW_DATE_RE = re.compile(r"^\d{8}$")
_ROW_CARD_RE = re.compile(r"^\d{4}$")
_CURRENCY_AMOUNT_RE = re.compile(r"^([A-Z]{3}) (-?\d+\.\d{2})$")

# Detail rows come in two geometries, so cells are told apart by pattern and
# by these bounds, which both satisfy.
_ROW_DATE_MAX_X = 30.0
_ROW_CARD_X = (150.0, 200.0)
_DESCRIPTION_X = (195.0, 375.0)
_AMOUNT_MIN_X = 375.0
_DATE_MIN_X = 500.0
_BODY_SIZE = 12.0
_HEADER_SIZE = 11.25
_HEADER_EN_SIZE = 9.0
# Runs of one printed line share a baseline; a description line centred on
# its row sits at least 1pt off the row's baseline.
_LINE_TOLERANCE = 0.6
# A description line farther than this from its row's baseline is a wrapped
# line above or below it.
_WRAP_OFFSET = 4.0


@dataclass(eq=False)
class _PdfRow:
    baseline: float
    trade: str
    post: str
    card: str
    currency: str
    amount: Decimal
    # (page within the statement, baseline, text) of each description line.
    lines: list[tuple[int, float, str]] = field(default_factory=list)


@dataclass(eq=False)
class _PdfSection:
    mask: str
    tail: str
    rows: list[_PdfRow] = field(default_factory=list)
    columns: bool = False
    columns_en: bool = False
    currency: bool = False
    holder: bool = False


def _same_size(run: PdfRun, size: float) -> bool:
    return abs(run.size - size) < 0.05


def _print_lines(runs: list[PdfRun]) -> list[list[PdfRun]]:
    """Group one page's runs into printed lines, each read left to right.

    Each font size is grouped on its own: a holder line sits 0.7pt below the
    smaller currency sub-heading.
    """
    by_size: dict[float, list[list[PdfRun]]] = {}
    for run in sorted(runs, key=lambda r: (r.baseline, r.x0)):
        lines = by_size.setdefault(round(run.size, 2), [])
        if not lines or run.baseline - lines[-1][0].baseline > _LINE_TOLERANCE:
            lines.append([])
        lines[-1].append(run)
    return sorted(
        (
            sorted(line, key=lambda r: r.x0)
            for lines in by_size.values()
            for line in lines
        ),
        key=lambda line: (line[0].baseline, line[0].x0),
    )


def _texts(line: list[PdfRun]) -> tuple[str, ...]:
    return tuple(run.text.strip() for run in line)


@register_provider
class CNCBCreditProvider(BaseProvider):
    """
    China CITIC Bank credit card statements: the XLS (BIFF8) export of one
    card's billed cycle, and the statement PDF.

    Downloaded from: https://e.creditcard.ecitic.com/citiccard/ebank-ocp/ebankpc/bill.html

    In the XLS a merged "本期账单明细(人民币)" title row precedes the header
    row. A PDF strings one or more complete monthly statements together, each
    restarting its page numbers: a summary row per card (卡片账单金额明细),
    then a section per card listing its rows (本期账务明细). Only the closing
    date is printed, so each statement's cycle starts after the previous
    statement of the run. Amounts are positive for expenses and negative for
    payments and refunds.
    """

    provider_id = "cncb_credit"
    provider_name = "中信银行信用卡"
    supported_formats = [".xls", ".pdf"]
    # Bank-wide names also appear on CITIC debit exports, so filenames match
    # only credit-specific keywords and any other name falls back to the
    # credit export's column layout.
    filename_keywords = ["中信信用卡", "已出账单明细"]
    per_card_statement = True  # CNCB sends separate statements per card
    # The 已出账单明细 export lists one billed cycle without printing it.
    uncycled_export_is_statement = True
    refund_by_description = True
    # A PDF prints its cycle and is checked against its totals; an XLS prints
    # no bounds and may span two cycles, so it only fills days no PDF covers.
    coverage_priority = ("statement", "export")

    COL_TRANS_DATE = 0
    COL_POST_DATE = 1
    COL_DESCRIPTION = 2
    COL_CARD_LAST4 = 3
    COL_TRANS_CURRENCY = 4
    COL_SETTLE_CURRENCY = 5
    COL_TRANS_AMOUNT = 6
    COL_SETTLE_AMOUNT = 7

    EXPECTED_HEADERS = (
        "交易日期",
        "入账日期",
        "交易描述",
        "卡末四位",
        "交易币种",
        "结算币种",
        "交易金额",
        "结算金额",
    )
    HEADER_KEYWORDS = EXPECTED_HEADERS[:2]

    def __init__(self) -> None:
        super().__init__()
        self._statements: dict[Path, list[ClosingStatement]] = {}

    @classmethod
    def _match_filename(cls, file_path: Path) -> bool:
        # The keywords name the XLS export; other banks' PDFs may carry them too.
        if file_path.suffix.lower() == ".pdf":
            return False
        return super()._match_filename(file_path)

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() == ".pdf":
            # The first page names no bank as text: the logo is an image.
            try:
                text = cls._read_pdf_first_page(file_path)
            except Exception:
                return False
            return all(marker in text for marker in _PDF_MARKERS)
        return sheet_head_contains(file_path, cls.EXPECTED_HEADERS, nrows=10)

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover each card of each PDF statement for its cycle, and each XLS card for its span.

        A PDF card's coverage starts no later than its earliest booked row.
        The XLS prints no bounds, so its coverage is the booked span its rows'
        statement period already holds, clipped to the days no PDF covers.

        Requires parse() of a PDF file_path on this provider, and of every file
        of the run before the cycles are final: reads the statements it kept.
        """
        if file_path.suffix.lower() != ".pdf":
            return self.cycle_coverages(
                transactions, source="export", clip=True, uncycled_span=True
            )
        if file_path not in self._statements:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        coverages = []
        for statement in self._statements[file_path]:
            assert statement.cycle is not None
            own = {id(txn) for txn in statement.rows}
            for card in sorted(statement.cards):
                rows = [
                    t for t in transactions if id(t) in own and t.card_last4 == card
                ]
                coverages.append(
                    Coverage(
                        card,
                        statement.coverage_start(rows),
                        statement.cycle[1],
                        rows=rows,
                    )
                )
        return coverages

    def parse(self, file_path: Path) -> list[Transaction]:
        if file_path.suffix.lower() == ".pdf":
            return self._parse_pdf(file_path)
        wb = xlrd.open_workbook(str(file_path))
        sheet = wb.sheet_by_index(0)

        header_row = self._find_header_row(sheet)
        if header_row is None:
            logger.warning("No header row found in %s", file_path)
            return []

        if sheet.ncols < 8:
            logger.warning(
                "Expected 8+ columns, found %d in %s", sheet.ncols, file_path
            )
            return []

        transactions: list[Transaction] = []
        for row_idx in range(header_row + 1, sheet.nrows):
            row = [sheet.cell_value(row_idx, col) for col in range(sheet.ncols)]
            txn = self._parse_row(row, row_idx, file_path, wb.datemode)
            if txn:
                transactions.append(txn)

        self.assign_statement_periods(transactions)

        return transactions

    def _find_header_row(self, sheet: xlrd.sheet.Sheet) -> int | None:
        for row_idx in range(min(10, sheet.nrows)):
            cell_value = str(sheet.cell_value(row_idx, 0))
            if any(kw in cell_value for kw in self.HEADER_KEYWORDS):
                return row_idx
        return None

    def _parse_row(
        self,
        row: list,
        row_idx: int,
        file_path: Path,
        datemode: int,
    ) -> Transaction | None:
        try:
            raw_date = row[self.COL_TRANS_DATE]
            date_str = normalize_cell_str(raw_date)
            if not date_str or not date_str[0].isdigit():
                return None

            trans_date = self._parse_date(raw_date, datemode)
            post_date = self._parse_date(row[self.COL_POST_DATE], datemode)
            description = str(row[self.COL_DESCRIPTION]).strip()
            card_last4 = normalize_cell_str(row[self.COL_CARD_LAST4])
            currency = self._map_currency(str(row[self.COL_SETTLE_CURRENCY]).strip())

            amount = self._parse_amount(row[self.COL_SETTLE_AMOUNT], currency)
            if amount is None:
                logger.warning("Invalid amount at row %d in %s", row_idx, file_path)
                return None

            return Transaction(
                date=trans_date,
                post_date=post_date,
                amount=amount,
                currency=currency,
                description=description,
                card_last4=card_last4,
                provider=self.provider_id,
                source_file=file_path,
                source_line=row_idx,
            )
        except (IndexError, ValueError) as e:
            logger.warning("Failed to parse row %d in %s: %s", row_idx, file_path, e)
            return None

    @staticmethod
    def _parse_date(value: object, datemode: int = 0) -> date:
        """Parse date from string 'YYYY-MM-DD' or Excel serial date number."""
        if isinstance(value, float):
            y, m, d, _, _, _ = xlrd.xldate_as_tuple(value, datemode)  # type: ignore[arg-type]
            return date(y, m, d)
        date_str = str(value).strip()
        parts = date_str.split("-")
        return date(int(parts[0]), int(parts[1]), int(parts[2]))

    def _parse_amount(self, value, currency: str) -> Decimal | None:
        try:
            return Decimal(amount_cell_str(value, currency).replace(",", ""))
        except (InvalidOperation, ValueError):
            return None

    @staticmethod
    def _map_currency(currency_str: str) -> str:
        return currency_code(currency_str) or currency_str

    def _parse_pdf(self, file_path: Path) -> list[Transaction]:
        pages = pdf_runs(file_path)
        transactions: list[Transaction] = []
        statements: list[ClosingStatement] = []
        previous: date | None = None
        for number, statement_pages in enumerate(
            self._statement_pages(pages, file_path), start=1
        ):
            where = f"CNCB statement {file_path}, statement {number}"
            closing = self._closing_date(statement_pages[0], where)
            if previous is not None and closing <= previous:
                raise ValueError(
                    f"{where}: closing date {closing} does not follow {previous}"
                )
            previous = closing
            sections = self._read_statement(statement_pages, where)
            rows: list[Transaction] = []
            for section in sections:
                for row in section.rows:
                    rows.append(
                        Transaction(
                            date=self._row_date(row.trade, where),
                            post_date=self._row_date(row.post, where),
                            amount=row.amount,
                            currency=row.currency,
                            description="".join(
                                text for *_, text in sorted(row.lines)
                            ).strip(),
                            card_last4=row.card,
                            provider=self.provider_id,
                            source_file=file_path,
                            source_line=len(transactions) + len(rows) + 1,
                        )
                    )
            for txn in rows:
                if txn.booked_date > closing:
                    raise ValueError(
                        f"{where}: row posted {txn.booked_date} after the "
                        f"closing date {closing}"
                    )
            cards = [t.card_last4 for t in rows if t.card_last4]
            statements.append(self.stamp_closing_cycle(rows, closing, cards=cards))
            transactions.extend(rows)
        self._statements[file_path] = statements
        return transactions

    @staticmethod
    def _statement_pages(
        pages: list[list[PdfRun]], file_path: Path
    ) -> list[list[list[PdfRun]]]:
        """Split the pages into statements, each numbered from 1 by its footer."""
        statements: list[list[list[PdfRun]]] = []
        expected: tuple[int, int] | None = None
        for index, runs in enumerate(pages, start=1):
            footers = [m for r in runs if (m := _FOOTER_RE.match(r.text.strip()))]
            if len(footers) != 1:
                raise ValueError(
                    f"CNCB statement {file_path}: page {index} has "
                    f"{len(footers)} page footers, expected one"
                )
            page_no, total = int(footers[0][1]), int(footers[0][2])
            first = any(r.text.strip() == "Statement Date" for r in runs)
            if (page_no == 1) != first or (page_no, total) != (expected or (1, total)):
                raise ValueError(
                    f"CNCB statement {file_path}: page {index} is numbered "
                    f"{page_no} of {total}, out of sequence"
                )
            body = [r for r in runs if not _FOOTER_RE.match(r.text.strip())]
            if page_no == 1:
                statements.append([])
            statements[-1].append(body)
            expected = (page_no + 1, total) if page_no < total else None
        if not statements or expected is not None:
            raise ValueError(f"CNCB statement {file_path}: no complete statement found")
        return statements

    @staticmethod
    def _closing_date(first_page: list[PdfRun], where: str) -> date:
        # Closing and due date are the only ISO dates, closing printed first.
        dates = [
            r
            for r in first_page
            if r.x0 > _DATE_MIN_X and _ISO_DATE_RE.match(r.text.strip())
        ]
        if len(dates) != 2:
            raise ValueError(
                f"{where}: expected closing and due date, found {len(dates)} dates"
            )
        return date.fromisoformat(min(dates, key=lambda r: r.baseline).text.strip())

    def _read_statement(
        self, pages: list[list[PdfRun]], where: str
    ) -> list[_PdfSection]:
        def title(text: str) -> tuple[int, float]:
            found = [
                (index, r.baseline)
                for index, runs in enumerate(pages)
                for r in runs
                if r.text.strip().endswith(text)
            ]
            if len(found) != 1:
                raise ValueError(
                    f"{where}: expected one 【{text} title, found {len(found)}"
                )
            return found[0]

        summary_at, detail_at, notice_at = (
            title(_SUMMARY_TITLE),
            title(_DETAIL_TITLE),
            title(_NOTICE_TITLE),
        )
        if not summary_at < detail_at < notice_at:
            raise ValueError(f"{where}: statement titles out of order")

        def between(
            index: int,
            runs: list[PdfRun],
            start: tuple[int, float],
            end: tuple[int, float],
        ) -> list[PdfRun]:
            # Strictly between the titles' baselines, which leaves out their 【.
            return [
                r
                for r in runs
                if start < (index, r.baseline - _LINE_TOLERANCE)
                and (index, r.baseline + _LINE_TOLERANCE) < end
            ]

        summaries = self._summaries(
            [
                line
                for index, runs in enumerate(pages)
                for line in _print_lines(between(index, runs, summary_at, detail_at))
            ],
            where,
        )
        sections = self._read_detail(
            [
                between(index, runs, detail_at, notice_at)
                for index, runs in enumerate(pages)
            ],
            where,
        )
        if sorted(s.mask for s in sections) != sorted(summaries):
            raise ValueError(
                f"{where}: card sections {sorted(s.mask for s in sections)} do not "
                f"match the summary cards {sorted(summaries)}"
            )
        for section in sections:
            if not section.rows:
                raise ValueError(f"{where}: card {section.mask} lists no rows")
            total = sum((row.amount for row in section.rows), Decimal(0))
            if total != summaries[section.mask]:
                raise ValueError(
                    f"{where}: card {section.mask} rows sum to {total}, the "
                    f"summary to {summaries[section.mask]}"
                )
        return sections

    @staticmethod
    def _summaries(lines: list[list[PdfRun]], where: str) -> dict[str, Decimal]:
        """Return each summary card's balance change: balance minus previous balance."""
        changes: dict[str, Decimal] = {}
        for line in lines:
            texts = _texts(line)
            if not texts[0][:1].isdigit():
                continue
            if (
                not _MASK_RE.match(texts[0])
                or len(texts) != 7
                or not all(_AMOUNT_RE.match(t) for t in texts[2:])
            ):
                raise ValueError(f"{where}: unrecognised summary row {texts}")
            if texts[1] != "CNY":
                raise ValueError(
                    f"{where}: card {texts[0]} is billed in {texts[1]}, only CNY "
                    "is supported"
                )
            if texts[0] in changes:
                raise ValueError(f"{where}: card {texts[0]} summarised twice")
            previous, payments, new, balance = (Decimal(t) for t in texts[2:6])
            if previous - payments + new != balance:
                raise ValueError(
                    f"{where}: card {texts[0]} summary does not add up: "
                    f"{previous} - {payments} + {new} != {balance}"
                )
            changes[texts[0]] = balance - previous
        if not changes:
            raise ValueError(f"{where}: no card summary rows found")
        return changes

    def _read_detail(self, pages: list[list[PdfRun]], where: str) -> list[_PdfSection]:
        sections: list[_PdfSection] = []
        last_row: _PdfRow | None = None
        for index, runs in enumerate(pages):
            page_rows: list[_PdfRow] = []
            descriptions: list[tuple[float, str]] = []
            for line in _print_lines(runs):
                section = sections[-1] if sections else None
                read = self._read_line(line, section, sections, where)
                if isinstance(read, _PdfRow):
                    page_rows.append(read)
                    fragments = [
                        r for r in line if _DESCRIPTION_X[0] <= r.x0 < _DESCRIPTION_X[1]
                    ]
                    if fragments:
                        descriptions.append(
                            (line[0].baseline, "".join(r.text for r in fragments))
                        )
                elif read is not None:
                    descriptions.append((line[0].baseline, read))
            self._assign_descriptions(index, page_rows, descriptions, last_row, where)
            if page_rows:
                last_row = page_rows[-1]
        for section in sections:
            for row in section.rows:
                if not row.lines:
                    raise ValueError(
                        f"{where}: row {row.trade} {row.amount} has no description"
                    )
        return sections

    def _read_line(
        self,
        line: list[PdfRun],
        section: _PdfSection | None,
        sections: list[_PdfSection],
        where: str,
    ) -> _PdfRow | str | None:
        """Read one printed detail line: a row, a description line or a heading.

        Returns the row, the description text, or None for a heading.
        """
        texts = _texts(line)
        first = line[0]
        if all(_same_size(r, _HEADER_SIZE) for r in line):
            if section is not None and texts == _COLUMN_LABELS:
                section.columns = True
                return None
            if section is not None and len(texts) == 2 and texts[1] == "交易":
                if texts[0] != "CNY":
                    raise ValueError(
                        f"{where}: card {section.mask} lists {texts[0]} "
                        "transactions, only CNY is supported"
                    )
                section.currency = True
                return None
        elif all(_same_size(r, _HEADER_EN_SIZE) for r in line):
            if section is not None and texts == _COLUMN_LABELS_EN:
                section.columns_en = True
                return None
        elif all(_same_size(r, _BODY_SIZE) for r in line):
            if first.x0 < _ROW_DATE_MAX_X and _ROW_DATE_RE.match(texts[0]):
                return self._read_row(line, section, where)
            if first.x0 < _ROW_DATE_MAX_X and texts[0] == "卡号":
                mask = _MASK_RE.match(texts[1]) if len(texts) == 2 else None
                if mask is None or any(s.mask == texts[1] for s in sections):
                    raise ValueError(f"{where}: unrecognised card heading {texts}")
                sections.append(_PdfSection(texts[1], mask[1]))
                return None
            if section is not None and texts[0].startswith("主卡："):
                section.holder = True
                return None
            if texts[0].startswith("附属卡"):
                raise ValueError(
                    f"{where}: supplementary card sections are not supported"
                )
            if all(_DESCRIPTION_X[0] <= r.x0 < _DESCRIPTION_X[1] for r in line):
                return "".join(r.text for r in line)
            if first.x0 < _ROW_DATE_MAX_X and not texts[0][:1].isdigit():
                # This column prints the cardholder's name, kept out of errors.
                raise ValueError(f"{where}: unrecognised card holder line")
        raise ValueError(f"{where}: unrecognised detail line {texts}")

    @staticmethod
    def _read_row(
        line: list[PdfRun], section: _PdfSection | None, where: str
    ) -> _PdfRow:
        cells = [r for r in line if not _DESCRIPTION_X[0] <= r.x0 < _DESCRIPTION_X[1]]
        texts = _texts(cells)
        amounts = [
            m
            for r in cells[3:]
            if r.x0 >= _AMOUNT_MIN_X
            and (m := _CURRENCY_AMOUNT_RE.match(r.text.strip()))
        ]
        if not (
            len(cells) == 5
            and _ROW_DATE_RE.match(texts[1])
            and _ROW_CARD_RE.match(texts[2])
            and _ROW_CARD_X[0] <= cells[2].x0 < _ROW_CARD_X[1]
            and len(amounts) == 2
        ):
            raise ValueError(f"{where}: unrecognised transaction row {texts}")
        if section is None or not (
            section.columns
            and section.columns_en
            and section.currency
            and section.holder
        ):
            raise ValueError(f"{where}: transaction row {texts} outside a card section")
        if not texts[2].endswith(section.tail):
            raise ValueError(f"{where}: row card {texts[2]} is not card {section.mask}")
        currency, amount = amounts[1][1], amounts[1][2]
        if currency != "CNY":
            raise ValueError(
                f"{where}: row {texts} settles in {currency}, only CNY is supported"
            )
        row = _PdfRow(
            line[0].baseline, texts[0], texts[1], texts[2], currency, Decimal(amount)
        )
        section.rows.append(row)
        return row

    @staticmethod
    def _assign_descriptions(
        page: int,
        rows: list[_PdfRow],
        descriptions: list[tuple[float, str]],
        last_row: _PdfRow | None,
        where: str,
    ) -> None:
        """Give each description line to the nearest row of its page.

        A description wrapped across a page break leaves its tail at the top
        of the next page, above that page's first row: the lines a first row
        holds above it beyond those below it belong to the previous page's
        last row.
        """

        def carry(lines: list[tuple[int, float, str]]) -> None:
            if last_row is None:
                raise ValueError(
                    f"{where}: description {[t for *_, t in lines]} continues no row"
                )
            last_row.lines.extend(lines)

        lines = [(page, baseline, text) for baseline, text in descriptions]
        if not rows:
            if lines:
                carry(lines)
            return
        for line in lines:
            min(rows, key=lambda r: abs(r.baseline - line[1])).lines.append(line)
        first = rows[0]
        above = sorted(x for x in first.lines if x[1] < first.baseline - _WRAP_OFFSET)
        below = [x for x in first.lines if x[1] > first.baseline + _WRAP_OFFSET]
        if len(above) > len(below):
            moved = above[: len(above) - len(below)]
            first.lines = [x for x in first.lines if x not in moved]
            carry(moved)

    @staticmethod
    def _row_date(text: str, where: str) -> date:
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:]))
        except ValueError as exc:
            raise ValueError(f"{where}: invalid row date {text}") from exc
