"""The Bank of East Asia (China) (东亚银行（中国）) debit account PDF provider."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import (
    PdfCell,
    PdfRun,
    cell_lines,
    first_page_text,
    join_wrapped,
    pdf_cells,
    pdf_runs,
)
from ..._tabular import join_description
from ...base import BaseProvider

_EXPORT_TITLE = "东亚中国个人交易明细"
_STATEMENT_TITLE = "东亚中国个人账户综合月结单"

_Reject = Callable[[str], ValueError]


def _to_date(text: str) -> date | None:
    """Read ``YYYYMMDD`` or ``YYYY/MM/DD``; None for an impossible day."""
    digits = text.replace("/", "")
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return None


def _period(first: str, last: str) -> tuple[date, date] | None:
    start, end = _to_date(first), _to_date(last)
    if start is None or end is None or start > end:
        return None
    return start, end


def _amount(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _rejecter(layout: str, file_path: Path) -> _Reject:
    return lambda reason: ValueError(
        f"Unrecognised BEA China {layout} {file_path}: {reason}"
    )


# 个人交易明细 (export), read as pdf_cells.

_ACCOUNT_LABEL = "账号/卡号:"
_CURRENCY_LABEL = "查询币种:"
_RANGE_LABEL = "查询日期:"
_TYPE_LABEL = "交易类型:"
_AMOUNT_RANGE_LABEL = "金额范围:"
_UNFILTERED = "全部"
_NOTICE = "声明:"
_DOCUMENT_ID = "清单编号:"

_COLUMNS = (
    ("交易日期", "date"),
    ("交易类型", "type"),
    ("币种", "currency"),
    ("交易金额", "amount"),
    ("交易后余额", "balance"),
    ("摘要", "summary"),
    ("交易对手信息", "counterparty"),
)
_LABELS = [label for label, _ in _COLUMNS]
_LABEL_OF = {name: label for label, name in _COLUMNS}
# Body cells are centred under their column label.
_COLUMN_REACH = 35.0
# A wrapped cell is centred vertically on its row's date: three lines reach
# 12pt above and below it, and dates of consecutive rows lie 27pt apart.
_ROW_REACH = 13.0
_HEADER_DEPTH = 5.0
_SINGLE_LINE = ("currency", "amount", "balance")
_SAME_LINE = 2.0

_CARD_RE = re.compile(r"^\d{4}\*+(\d{4})$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_RANGE_RE = re.compile(r"^(\d{8})-(\d{8})$")
_ROW_DATE_RE = re.compile(r"^\d{8}$")
_SIGNED_RE = re.compile(r"^[+-]\d{1,3}(?:,\d{3})*\.\d{2}$")
_UNSIGNED_RE = re.compile(r"^\d{1,3}(?:,\d{3})*\.\d{2}$")
_EXPORT_FOOTER_RE = re.compile(r"^Page (\d+)/(\d+)$")


@dataclass
class _ExportRow:
    anchor: PdfCell
    cells: dict[str, list[PdfCell]] = field(default_factory=dict)

    def text(self, name: str) -> str:
        cells = sorted(self.cells.get(name, []), key=lambda c: (c.top, c.x0))
        return join_wrapped([cell.text for cell in cells])


@dataclass(frozen=True)
class _Parsed:
    date: date
    amount: Decimal
    balance: Decimal
    description: str
    payee: str | None
    summary: str


# 个人账户综合月结单 (statement), read as pdf_runs.

_SECTION_START = "账户交易记录"
_SECTION_END = "投资交易记录"
_ACCOUNT_PREFIX = "账号："
_CARD_PREFIX = "卡号："
_NO_ROWS = "该账户当月无交易记录"
_SUB_BLOCK = "人民币活期 CNY Current"
_STATEMENT_CURRENCY = "CNY"
_STATEMENT_LABELS = ["货币", "交易日期", "交易摘要", "存入", "支出", "结余"]
_STATEMENT_LABELS_EN = [
    "Currency",
    "Transaction Date",
    "Transaction Details",
    "Deposits",
    "Withdrawals",
    "Balance",
]
# Band name and its left edge by x0; amounts are right-aligned inside theirs.
_BANDS = (
    ("currency", 20.0),
    ("date", 80.0),
    ("summary", 180.0),
    ("deposit", 340.0),
    ("withdrawal", 420.0),
    ("balance", 500.0),
)
_BANDS_RIGHT = 590.0
_BAND_LABEL = dict(zip([name for name, _ in _BANDS], _STATEMENT_LABELS, strict=True))
# Runs of fonts with different ascenders share one baseline to within 0.1pt.
_BASELINE_TOLERANCE = 1.0

_PERIOD_RE = re.compile(
    r"^(?:.*Statement Date :)?\s*(\d{4}/\d{2}/\d{2}) - (\d{4}/\d{2}/\d{2})$"
)
_STATEMENT_CARD_RE = re.compile(r"^卡号：(\d{4,}\*+\d*(\d{4}))(?:\s|$)")
_SLASH_DATE_RE = re.compile(r"^\d{4}/\d{2}/\d{2}$")


@register_provider
class BEAChinaDebitProvider(BaseProvider):
    """
    Provider for The Bank of East Asia (China) debit account PDFs.

    File formats:
    - 个人交易明细: an export over a chosen range. Its header prints the masked
      card, 查询币种, the inclusive 查询日期 range and the 交易类型 / 金额范围
      filters; the table (交易日期, 交易类型, 币种, signed 交易金额, 交易后余额,
      摘要, 交易对手信息) lists rows newest first, every cell centred in its
      column and wrapped cells centred vertically on the row's date.
    - 个人账户综合月结单: a monthly statement printing its 结算周期 on the first
      page; the 账户交易记录 section holds one account block whose 人民币活期
      table (货币, 交易日期, 交易摘要, 存入, 支出, 结余) lists rows oldest first.
      Its fonts differ in ascender, so it is read by baseline.

    Both print the holder's name and address details; the parser reads only
    the masked card, currency, range or period and the table.
    """

    provider_id = "beacn_debit"
    provider_name = "东亚银行（中国）借记卡"
    supported_formats = [".pdf"]
    content_keywords = [_EXPORT_TITLE, _STATEMENT_TITLE]
    per_card_statement = True
    # A monthly statement holds every row of its month; an export's range is
    # the user's choice.
    coverage_priority = ("statement", "export")
    refund_by_description = True
    REFUND_DESCRIPTION_RE = re.compile(r"^冲正")

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, Coverage] = {}

    def parse(self, file_path: Path) -> list[Transaction]:
        """Read the rows oldest first, after checking the layout and balances."""
        self._coverages.pop(file_path, None)
        text = first_page_text(file_path)
        titles = [title for title in self.content_keywords if title in text]
        if len(titles) != 1:
            raise ValueError(
                f"Unrecognised BEA China PDF {file_path}: "
                "the first page carries neither or both titles"
            )
        if titles[0] == _EXPORT_TITLE:
            return self._parse_export(file_path)
        return self._parse_statement(file_path)

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the printed range or period for the card, quiet ones included.

        Requires parse() of file_path on this provider: reads the coverage it
        kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return [dataclasses.replace(self._coverages[file_path], rows=transactions)]

    def _parse_export(self, file_path: Path) -> list[Transaction]:
        reject = _rejecter("个人交易明细", file_path)
        pages = pdf_cells(file_path)
        _check_export_footers(pages, reject)
        first = pages[0]
        lines = cell_lines(first)

        def value(label: str) -> str:
            found = [cell for cell in first if cell.text.startswith(label)]
            if len(found) != 1:
                raise reject(f"page 1 has no single {label}")
            cell = found[0]
            rest = cell.text[len(label) :].strip()
            if rest:
                return rest
            line = next(line for line in lines if cell in line)
            index = line.index(cell)
            if index + 1 == len(line):
                raise reject(f"page 1 has no value after {label}")
            return line[index + 1].text

        card = _CARD_RE.match(value(_ACCOUNT_LABEL))
        if card is None:
            raise reject(f"page 1 has an unreadable {_ACCOUNT_LABEL}")
        currency = value(_CURRENCY_LABEL)
        if not _CURRENCY_RE.match(currency):
            raise reject(f"page 1 has an unreadable {_CURRENCY_LABEL}")
        printed_range = _RANGE_RE.match(value(_RANGE_LABEL))
        period = _period(*printed_range.groups()) if printed_range else None
        if period is None:
            raise reject(f"page 1 has an unreadable {_RANGE_LABEL}")
        if (
            value(_TYPE_LABEL) != _UNFILTERED
            or value(_AMOUNT_RANGE_LABEL) != _UNFILTERED
        ):
            raise reject("the export is filtered by transaction type or amount")

        header = next(
            (line for line in lines if [cell.text for cell in line] == _LABELS), None
        )
        if header is None:
            raise reject("page 1 has no column header")
        centres = [
            ((cell.x0 + cell.x1) / 2, name)
            for cell, (_, name) in zip(header, _COLUMNS, strict=True)
        ]
        body_end = _export_body_end(first)
        body = [
            cell
            for cell in first
            if header[0].top + _HEADER_DEPTH < cell.top < body_end
        ]
        _check_later_pages(pages, reject)

        rows = _export_rows(body, centres, reject)
        parsed = _check_export_rows(rows, currency, *period, reject)
        return self._transactions(
            file_path,
            parsed,
            currency,
            card.group(1),
            period,
            Coverage(card.group(1), *period, source="export", clip=True),
        )

    def _parse_statement(self, file_path: Path) -> list[Transaction]:
        reject = _rejecter("个人账户综合月结单", file_path)
        pages = [_baseline_lines(runs) for runs in pdf_runs(file_path)]
        periods = [
            match
            for line in pages[0]
            for run in line
            if (match := _PERIOD_RE.match(run.text.strip()))
        ]
        if len(periods) != 1:
            raise reject("page 1 has no single 结算周期")
        period = _period(*periods[0].groups())
        if period is None:
            raise reject("page 1 has an unreadable 结算周期")

        card_last4, table = _statement_section(pages, reject)
        rows = _check_statement_rows(table, *period, reject)
        return self._transactions(
            file_path,
            rows,
            _STATEMENT_CURRENCY,
            card_last4,
            period,
            Coverage(card_last4, *period, source="statement"),
        )

    def _transactions(
        self,
        file_path: Path,
        rows: list[_Parsed],
        currency: str,
        card_last4: str,
        period: tuple[date, date],
        coverage: Coverage,
    ) -> list[Transaction]:
        transactions = [
            Transaction(
                date=row.date,
                amount=row.amount,
                currency=currency,
                description=row.description,
                payee=row.payee,
                card_last4=card_last4,
                provider=self.provider_id,
                source_file=file_path,
                source_line=index,
                metadata={"balance": str(row.balance)}
                | ({"summary": row.summary} if row.summary else {}),
            )
            for index, row in enumerate(rows, start=1)
        ]
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = coverage
        return transactions


def _check_export_footers(pages: list[list[PdfCell]], reject: _Reject) -> None:
    if not pages:
        raise reject("no pages")
    for number, cells in enumerate(pages, start=1):
        footers = [m for cell in cells if (m := _EXPORT_FOOTER_RE.match(cell.text))]
        if len(footers) != 1:
            raise reject(f"page {number} has no single page number")
        if (int(footers[0].group(1)), int(footers[0].group(2))) != (
            number,
            len(pages),
        ):
            raise reject(f"page {number} is numbered as another page")


def _export_body_end(cells: list[PdfCell]) -> float:
    """Return the top of the notice, or of the page number when no notice follows."""
    notice = [cell.top for cell in cells if cell.text.startswith(_NOTICE)]
    if notice:
        return min(notice)
    return min(cell.top for cell in cells if _EXPORT_FOOTER_RE.match(cell.text))


def _check_later_pages(pages: list[list[PdfCell]], reject: _Reject) -> None:
    """Require every page after the first to hold no table rows.

    Everything from the notice on is fixed text; before it a later page holds
    only its document id and page number.
    """
    notice_seen = any(cell.text.startswith(_NOTICE) for cell in pages[0])
    for number, cells in enumerate(pages[1:], start=2):
        if notice_seen:
            return
        end = _export_body_end(cells)
        if any(
            cell.top < end
            and not cell.text.startswith(_DOCUMENT_ID)
            and not _EXPORT_FOOTER_RE.match(cell.text)
            for cell in cells
        ):
            raise reject(f"page {number} holds cells outside the first page's table")
        notice_seen = any(cell.text.startswith(_NOTICE) for cell in cells)


def _export_rows(
    body: list[PdfCell], centres: list[tuple[float, str]], reject: _Reject
) -> list[_ExportRow]:
    """Assign each body cell to its column and to the row of the nearest date."""
    placed: list[tuple[PdfCell, str]] = []
    for cell in body:
        middle = (cell.x0 + cell.x1) / 2
        distance, name = min((abs(middle - centre), name) for centre, name in centres)
        if distance > _COLUMN_REACH:
            raise reject(
                f"page 1 has a body cell outside every column at {cell.top:.1f}"
            )
        placed.append((cell, name))

    rows: list[_ExportRow] = []
    for cell, name in placed:
        if name == "date":
            if not _ROW_DATE_RE.match(cell.text):
                raise reject(f"page 1 has an unreadable 交易日期 at {cell.top:.1f}")
            rows.append(_ExportRow(cell))
    for cell, name in placed:
        if name == "date":
            continue
        nearest = min(rows, key=lambda r: abs(cell.top - r.anchor.top), default=None)
        if nearest is None or abs(cell.top - nearest.anchor.top) > _ROW_REACH:
            raise reject(f"page 1 has a cell at {cell.top:.1f} outside every row")
        nearest.cells.setdefault(name, []).append(cell)
    rows.sort(key=lambda row: row.anchor.top)
    return rows


def _check_export_rows(
    rows: list[_ExportRow], currency: str, start: date, end: date, reject: _Reject
) -> list[_Parsed]:
    """Check the rows as printed, newest first, and return them oldest first."""
    printed: list[tuple[str, _Parsed]] = []
    for index, row in enumerate(rows, start=1):
        position = f"row {index}"
        for name in _SINGLE_LINE:
            cells = row.cells.get(name, [])
            if len(cells) != 1 or abs(cells[0].top - row.anchor.top) > _SAME_LINE:
                raise reject(f"{position} has no single {_LABEL_OF[name]}")
        row_date = _to_date(row.anchor.text)
        if row_date is None:
            raise reject(f"{position} has an unreadable 交易日期")
        if not start <= row_date <= end:
            raise reject(f"{position} lies outside the printed range")
        if row.text("currency") != currency:
            raise reject(f"{position} prints another 币种 than the header")
        amount_text = row.text("amount")
        if not _SIGNED_RE.match(amount_text):
            raise reject(f"{position} has an unreadable 交易金额 {amount_text!r}")
        signed = _amount(amount_text)
        if not signed:
            raise reject(f"{position} moves 0.00")
        balance_text = row.text("balance")
        if not _UNSIGNED_RE.match(balance_text):
            raise reject(f"{position} has an unreadable 交易后余额 {balance_text!r}")
        kind = row.text("type")
        if not kind:
            raise reject(f"{position} has no 交易类型")
        summary = row.text("summary")
        if printed and printed[-1][1].date < row_date:
            raise reject(f"{position} is newer than the row above it")
        printed.append(
            (
                position,
                _Parsed(
                    date=row_date,
                    # Expenses are positive; the export signs inflows "+".
                    amount=-signed,
                    balance=_amount(balance_text),
                    description=join_description(kind, summary),
                    payee=row.text("counterparty") or None,
                    summary=summary,
                ),
            )
        )
    printed.reverse()
    for (_, older), (position, newer) in zip(printed, printed[1:], strict=False):
        if newer.balance != older.balance - newer.amount:
            raise reject(f"balance of {position} does not follow from the row below")
    return [row for _, row in printed]


def _baseline_lines(runs: list[PdfRun]) -> list[list[PdfRun]]:
    """Group a page's runs into printed lines by baseline, each read left to right."""
    lines: list[list[PdfRun]] = []
    for run in sorted(runs, key=lambda r: (r.baseline, r.x0)):
        if not lines or run.baseline - lines[-1][0].baseline > _BASELINE_TOLERANCE:
            lines.append([])
        lines[-1].append(run)
    return [sorted(line, key=lambda r: r.x0) for line in lines]


def _line_text(line: list[PdfRun]) -> str:
    return " ".join(" ".join(run.text.split()) for run in line)


def _statement_section(
    pages: list[list[list[PdfRun]]], reject: _Reject
) -> tuple[str, list[list[PdfRun]]]:
    """Find the 账户交易记录 section and return its card and table lines.

    The table lines are those below the column header; an account without
    transactions has none.
    """
    starts = [
        (number, index)
        for number, lines in enumerate(pages, start=1)
        for index, line in enumerate(lines)
        if line[0].text.strip() == _SECTION_START
    ]
    if len(starts) != 1:
        raise reject(f"no single {_SECTION_START} section")
    number, first = starts[0]
    lines = pages[number - 1]
    where = f"page {number}"
    last = next(
        (
            index
            for index in range(first + 1, len(lines))
            if lines[index][0].text.strip() == _SECTION_END
        ),
        None,
    )
    if last is None:
        raise reject(f"the {_SECTION_START} section does not end on {where}")
    section = lines[first + 1 : last]

    accounts = [
        i for i, line in enumerate(section) if line[0].text.startswith(_ACCOUNT_PREFIX)
    ]
    cards = [
        i for i, line in enumerate(section) if line[0].text.startswith(_CARD_PREFIX)
    ]
    if len(accounts) != 1 or len(cards) != 1 or cards[0] != accounts[0] + 1:
        raise reject(f"{where} does not hold exactly one account block")
    card = _STATEMENT_CARD_RE.match(section[cards[0]][0].text)
    if card is None:
        raise reject(f"{where} has an unreadable {_CARD_PREFIX}")

    rest = section[cards[0] + 1 :]
    if [_line_text(line) for line in rest] == [_NO_ROWS]:
        return card.group(2), []
    if (
        len(rest) < 3
        or _line_text(rest[0]) != _SUB_BLOCK
        or [run.text.strip() for run in rest[1]] != _STATEMENT_LABELS
        or [run.text.strip() for run in rest[2]] != _STATEMENT_LABELS_EN
    ):
        raise reject(f"{where} holds an unsupported block in {_SECTION_START}")
    return card.group(2), rest[3:]


def _check_statement_rows(
    table: list[list[PdfRun]], start: date, end: date, reject: _Reject
) -> list[_Parsed]:
    parsed: list[_Parsed] = []
    previous_balance: Decimal | None = None
    for index, line in enumerate(table, start=1):
        position = f"row {index}"
        cells: dict[str, list[str]] = {}
        for run in line:
            band = next(
                (
                    name
                    for (name, left), (_, right) in zip(
                        _BANDS, [*_BANDS[1:], ("", _BANDS_RIGHT)], strict=True
                    )
                    if left <= run.x0 < right
                ),
                None,
            )
            if band is None:
                raise reject(f"{position} has text outside every column")
            cells.setdefault(band, []).append(run.text.strip())
        if len(cells.get("date", [])) != 1 or not _SLASH_DATE_RE.match(
            cells["date"][0]
        ):
            raise reject(f"{position} has no single 交易日期")
        for name, _ in _BANDS:
            if len(cells.get(name, [])) != 1:
                raise reject(f"{position} has no single {_BAND_LABEL[name]}")
        text = {name: values[0] for name, values in cells.items()}
        row_date = _to_date(text["date"])
        if row_date is None:
            raise reject(f"{position} has an unreadable 交易日期")
        if not start <= row_date <= end:
            raise reject(f"{position} lies outside the 结算周期")
        if parsed and row_date < parsed[-1].date:
            raise reject(f"{position} is older than the row above it")
        if text["currency"] != _STATEMENT_CURRENCY:
            raise reject(f"{position} prints another 货币 than its block")
        for name in ("deposit", "withdrawal", "balance"):
            if not _UNSIGNED_RE.match(text[name]):
                raise reject(
                    f"{position} has an unreadable {_BAND_LABEL[name]} {text[name]!r}"
                )
        deposit = _amount(text["deposit"])
        withdrawal = _amount(text["withdrawal"])
        if bool(deposit) == bool(withdrawal):
            raise reject(f"{position} needs exactly one of 存入 and 支出")
        balance = _amount(text["balance"])
        if previous_balance is not None and balance != (
            previous_balance + deposit - withdrawal
        ):
            raise reject(f"balance of {position} does not follow from the row above")
        previous_balance = balance
        parsed.append(
            _Parsed(
                date=row_date,
                amount=withdrawal - deposit,
                balance=balance,
                description=text["summary"],
                payee=None,
                summary="",
            )
        )
    return parsed
