"""WeBank (微众银行) debit account transaction details provider."""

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
from ..._pdf import PdfCell, cell_lines, pdf_cells
from ..._tabular import join_description
from ...base import BaseProvider

_TITLE = "深圳前海微众银行客户交易明细表"
_ACCOUNT_LABEL = "账号/卡号："
_ACCOUNT_LABEL_EN = "Account/Card No.："
_CURRENCY_LABEL = "币种："
_CURRENCY_LABEL_EN = "Currency："
_START_LABEL = "起始日期："
_END_LABEL = "终止日期："
_START_LABEL_ISO = "Start Date(YYYY-MM-DD)："
_END_LABEL_ISO = "End Date(YYYY-MM-DD)："

# Column label, field and the left edge of its band; a band ends where the
# next one starts, the last one at _TABLE_RIGHT. The edges are the x of the
# rules drawn under the header: amounts and balances are right-aligned, so
# their cells start anywhere in the band.
_COLUMNS = (
    ("交易日期", "date", 35.2),
    ("对方户名", "counterparty", 80.0),
    ("对方账号", "counterparty_account", 138.1),
    ("对方行名", "counterparty_bank", 222.5),
    ("摘要", "summary", 280.5),
    ("备注", "remark", 338.5),
    ("交易卡号", "card", 383.4),
    ("交易金额", "amount", 430.8),
    ("账户余额", "balance", 496.8),
)
_TABLE_RIGHT = 562.7
_BANDS = tuple(
    (name, left, right)
    for (_, name, left), right in zip(
        _COLUMNS, [*(left for _, _, left in _COLUMNS[1:]), _TABLE_RIGHT], strict=True
    )
)
_LABELS = [label for label, _, _ in _COLUMNS]
_LABEL_OF = {name: label for label, name, _ in _COLUMNS}
# The English column labels fill the lines just below the Chinese ones.
_HEADER_DEPTH = 28.0
# Lines of one row lie at most 8pt apart, consecutive rows 12pt.
_ROW_GAP = 10.0
# A page break leaves these cells on the row's first part only.
_SINGLE_LINE = ("date", "summary", "amount", "balance")

_ACCOUNT_RE = re.compile(r"^\d{16,19}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ROW_DATE_RE = re.compile(r"^\d{8}$")
_AMOUNT_RE = re.compile(r"^-?\d+\.\d{2}$")
_BALANCE_RE = re.compile(r"^\d+\.\d{2}$")
_FOOTER_RE = re.compile(r"^第(\d+)页共(\d+)页$")

_Reject = Callable[[str], ValueError]


@dataclass(frozen=True)
class _Header:
    account: str
    start: date
    end: date


@dataclass
class _Row:
    page: int
    lines: dict[str, list[str]] = field(default_factory=dict)
    # The page holding the row's last printed lines.
    tail_page: int = 0

    def text(self, name: str) -> str:
        return "".join(self.lines.get(name, []))


@dataclass(frozen=True)
class _Checked:
    position: str
    date: date
    amount_text: str
    balance_text: str
    summary: str
    remark: str
    counterparty: str
    counterparty_account: str
    counterparty_bank: str


@register_provider
class WeBankDebitProvider(BaseProvider):
    """
    Provider for WeBank (微众银行) 客户交易明细表 PDF exports.

    File format:
    - Every page repeats the header: title, 账号/卡号 (full number), holder,
      币种, and the queried range in Chinese and ISO form (inclusive days)
    - Table columns 交易日期 (YYYYMMDD), 对方户名, 对方账号, 对方行名, 摘要,
      备注, 交易卡号, 交易金额 (``-`` = outflow), 账户余额, with no row rules:
      rows are told apart by the vertical gaps between their lines, and a row
      split by a page break continues, dateless, at the top of the next page
    - Rows newest first; each page ends with 第N页共M页

    The header also prints the holder's name; the parser reads only the
    labelled account, currency and range cells.
    """

    provider_id = "webank_debit"
    provider_name = "微众银行借记卡"
    supported_formats = [".pdf"]
    content_keywords = [_TITLE]
    per_card_statement = True  # Each export covers one account
    coverage_priority = ("export",)

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, Coverage] = {}

    def parse(self, file_path: Path) -> list[Transaction]:
        """Read the rows oldest first, after checking every page and row.

        A 0.00 row yields no transaction; the period is the printed range
        either way.
        """
        self._coverages.pop(file_path, None)

        def reject(reason: str) -> ValueError:
            return ValueError(
                f"Unrecognised WeBank 客户交易明细表 {file_path}: {reason}"
            )

        pages = pdf_cells(file_path)
        if not pages:
            raise reject("no pages")
        headers: list[_Header] = []
        rows: list[_Row] = []
        for number, cells in enumerate(pages, start=1):
            header, body = _read_page(cells, number, len(pages), reject)
            if headers and header != headers[0]:
                raise reject(f"page {number} prints another account, currency or range")
            headers.append(header)
            _assemble(body, number, rows, reject)

        header = headers[0]
        checked = _check_rows(rows, header, reject)
        card_last4 = header.account[-4:]
        transactions = [
            Transaction(
                date=row.date,
                # 交易金额 prints inflows unsigned; income is negative here.
                amount=-Decimal(row.amount_text),
                currency="CNY",
                description=join_description(row.summary, row.remark),
                payee=row.counterparty or None,
                card_last4=card_last4,
                provider=self.provider_id,
                source_file=file_path,
                source_line=index,
                metadata={
                    key: val
                    for key, val in (
                        ("summary", row.summary),
                        ("remark", row.remark),
                        ("balance", row.balance_text),
                        ("counterparty_account", row.counterparty_account),
                        ("counterparty_bank", row.counterparty_bank),
                    )
                    if val
                },
            )
            for index, row in enumerate(checked, start=1)
            if Decimal(row.amount_text)
        ]
        transactions.reverse()
        period = (header.start, header.end)
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = Coverage(
            card_last4, *period, source="export", clip=True
        )
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the printed range for the account, quiet ranges included.

        Requires parse() of file_path on this provider: reads the range it
        kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return [dataclasses.replace(self._coverages[file_path], rows=transactions)]


def _read_page(
    cells: list[PdfCell], number: int, page_count: int, reject: _Reject
) -> tuple[_Header, list[tuple[PdfCell, str]]]:
    """Check one page's header, column labels and footer; return its body cells.

    Body cells come with their column, top to bottom.
    """
    where = f"page {number}"
    lines = cell_lines(cells)
    if not any(cell.text == _TITLE for cell in cells):
        raise reject(f"{where} has no title")

    def label_cell(label: str) -> PdfCell:
        found = [cell for cell in cells if cell.text == label]
        if len(found) != 1:
            raise reject(f"{where} has no single {label}")
        return found[0]

    def value_after(label: str) -> str:
        cell = label_cell(label)
        line = next(line for line in lines if cell in line)
        index = line.index(cell)
        if index + 1 == len(line):
            raise reject(f"{where} has no value after {label}")
        return line[index + 1].text

    upper = label_cell(_ACCOUNT_LABEL).top
    lower = label_cell(_ACCOUNT_LABEL_EN).top
    between = [cell for cell in cells if upper < cell.top < lower]
    if len(between) != 1 or not _ACCOUNT_RE.match(between[0].text):
        raise reject(f"{where} has an unreadable {_ACCOUNT_LABEL}")
    account = between[0].text

    if (
        value_after(_CURRENCY_LABEL) != "人民币"
        or value_after(_CURRENCY_LABEL_EN) != "CNY"
    ):
        raise reject(f"{where} prints an unsupported currency")

    start = _iso_date(value_after(_START_LABEL_ISO))
    end = _iso_date(value_after(_END_LABEL_ISO))
    if (
        start is None
        or end is None
        or start > end
        or value_after(_START_LABEL) != _chinese_date(start)
        or value_after(_END_LABEL) != _chinese_date(end)
    ):
        raise reject(f"{where} has an unreadable range")

    label_line = next(
        (line for line in lines if [cell.text for cell in line] == _LABELS), None
    )
    if label_line is None or any(
        _column(cell.x0) != name
        for cell, (_, name, _) in zip(label_line, _COLUMNS, strict=True)
    ):
        raise reject(f"{where} has no column header")
    label_top = label_line[0].top

    footers = [
        (cell, match) for cell in cells if (match := _FOOTER_RE.match(cell.text))
    ]
    if len(footers) != 1 or footers[0][0].top <= label_top:
        raise reject(f"{where} has no single page number below the table")
    footer, match = footers[0]
    if (int(match.group(1)), int(match.group(2))) != (number, page_count):
        raise reject(f"{where} is numbered as another page")

    body: list[tuple[PdfCell, str]] = []
    for cell in cells:
        if not label_top + _HEADER_DEPTH < cell.top < footer.top:
            continue
        name = _column(cell.x0)
        if name is None:
            raise reject(f"{where} has a body cell outside every column")
        body.append((cell, name))
    return _Header(account, start, end), body


def _assemble(
    body: list[tuple[PdfCell, str]], number: int, rows: list[_Row], reject: _Reject
) -> None:
    """Cut one page's body into bands at wide vertical gaps and append its rows.

    A band without a date opening a later page is the rest of the previous
    page's last row, split by the page break.
    """
    bands: list[list[tuple[PdfCell, str]]] = []
    last_top: float | None = None
    for cell, name in sorted(body, key=lambda item: (item[0].top, item[0].x0)):
        if last_top is None or cell.top - last_top > _ROW_GAP:
            bands.append([])
        bands[-1].append((cell, name))
        last_top = cell.top

    for index, band in enumerate(bands):
        dates = sum(name == "date" for _, name in band)
        if dates > 1:
            raise reject(f"page {number} has a band of rows with {dates} dates")
        if dates == 1:
            row = _Row(page=number)
            rows.append(row)
        elif (
            index == 0
            and rows
            and rows[-1].tail_page == number - 1
            and not any(name in _SINGLE_LINE for _, name in band)
        ):
            row = rows[-1]
        else:
            raise reject(f"page {number} has a band of cells without a date")
        for cell, name in band:
            row.lines.setdefault(name, []).append(cell.text)
        row.tail_page = number


def _check_rows(rows: list[_Row], header: _Header, reject: _Reject) -> list[_Checked]:
    checked: list[_Checked] = []
    for index, row in enumerate(rows, start=1):
        position = f"row {index} (page {row.page})"

        printed = _single(row, "date", _ROW_DATE_RE, position, reject)
        try:
            row_date = date(int(printed[:4]), int(printed[4:6]), int(printed[6:]))
        except ValueError:
            raise reject(f"{position} has an unreadable 交易日期") from None
        amount_text = _single(row, "amount", _AMOUNT_RE, position, reject)
        balance_text = _single(row, "balance", _BALANCE_RE, position, reject)
        summary = row.text("summary")
        if not summary:
            raise reject(f"{position} has no 摘要")
        card = row.text("card")
        if card and card != header.account:
            raise reject(f"{position} names another 交易卡号 than the header")
        if not header.start <= row_date <= header.end:
            raise reject(f"{position} lies outside the printed range")
        if checked:
            newer = checked[-1]
            if newer.date < row_date:
                raise reject(f"{position} is newer than the row above it")
            # The row above is the next booking, which also orders rows of
            # one date.
            if Decimal(newer.balance_text) != Decimal(balance_text) + Decimal(
                newer.amount_text
            ):
                raise reject(
                    f"balance of {newer.position} does not follow from {position}"
                )
        checked.append(
            _Checked(
                position=position,
                date=row_date,
                amount_text=amount_text,
                balance_text=balance_text,
                summary=summary,
                remark=row.text("remark"),
                counterparty=row.text("counterparty"),
                counterparty_account=row.text("counterparty_account"),
                counterparty_bank=row.text("counterparty_bank"),
            )
        )
    return checked


def _single(
    row: _Row, name: str, pattern: re.Pattern[str], position: str, reject: _Reject
) -> str:
    lines = row.lines.get(name, [])
    if len(lines) != 1 or not pattern.match(lines[0]):
        raise reject(f"{position} has an unreadable {_LABEL_OF[name]}")
    return lines[0]


def _column(x0: float) -> str | None:
    return next((name for name, left, right in _BANDS if left <= x0 < right), None)


def _iso_date(text: str) -> date | None:
    if not _ISO_DATE_RE.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _chinese_date(day: date) -> str:
    return f"{day.year}年{day.month:02d}月{day.day:02d}日"
