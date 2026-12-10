"""ICBC (Asia) integrated account statement (综合理财户口) provider."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, first_page_text, pdf_cells
from ...base import BaseProvider
from .._hk_deposit import (
    AmountColumns,
    Block,
    BlockReader,
    Column,
    LineKind,
    LineParts,
    block_coverages,
    split_line,
    statement_period,
    with_rows,
)

_BANK_NAME = "中國工商銀行（亞洲）有限公司"
_SUMMARY_TITLE = "户口摘要"
_DATE_LABEL = "结单日期"

_FORM_TITLE = "更改地址通知书"
_FORM_MARKERS = (["存户核对收支项目对账表"], ["各种交易代码："])

_SECTION_TITLE = "户口进支"
_PRODUCT = "综合理财户口"
_HEADER = ["日期", "摘要", "货币", "支出", "存入", "结余", "注"]
_AMOUNT_LABELS = {
    "支出": Column.WITHDRAWAL,
    "存入": Column.DEPOSIT,
    "结余": Column.BALANCE,
}
_CURRENCY_LABEL = "货币"
_TOTALS = "进支摘要"
_SECTION_END = "备注："

_OPENING_LABELS = ("承上结余", "新開戶")
_CLOSING = "户口结余"
_SUB_ACCOUNTS = {
    "港元往來": "HKD",
    "港元儲蓄": "HKD",
    "美元往來": "USD",
    "人民幣往來": "CNY",
    "人民幣儲蓄": "CNY",
}

_HEADING_X = 59.5
_DESCRIPTION_X = 114.0
# Cells of one column start within this many points of each other.
_X_TOLERANCE = 3.0
# Every sample is two statement pages; a longer statement has not been seen.
_MAX_PAGES = 2

_STATEMENT_HEADER_RE = re.compile(
    r"^客户号码 .* 结单日期 (\d{4}/\d{2}/\d{2}) 页数 (\d+) of (\d+)$"
)
_ACCOUNT_RE = re.compile(r"^綜合賬戶\s+账户号码：(\d{3}-\d{3}-\d{5}-\d)$")
_DATE_RE = re.compile(r"^\d{4}/\d{2}/\d{2}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_REFERENCE_RE = re.compile(r"^\((FRN\w+)\)$")


class _State(Enum):
    BEFORE = "before"
    PRODUCT = "product"
    HEADER = "header"
    ACCOUNT = "account"
    BLOCKS = "blocks"
    TOTALS = "totals"
    ENDED = "ended"


def _texts(line: list[PdfCell]) -> list[str]:
    return [cell.text for cell in line]


def _near(cell: PdfCell, x: float) -> bool:
    return abs(cell.x0 - x) <= _X_TOLERANCE


def _name(block: Block) -> str:
    """The sub-account heading, which unlike the key carries no account digits."""
    return block.key.partition("-")[2]


class _Reader:
    """Reads the 户口进支 section of one statement, page by page."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.table = BlockReader(
            file_path, opening_labels=_OPENING_LABELS, closing_labels=[_CLOSING]
        )
        self.statement_date: date | None = None
        self.page_total: int | None = None
        self.statement_pages = 0
        self.state = _State.BEFORE
        self.columns: AmountColumns | None = None
        self.currency_x = 0.0
        self.last4 = ""
        self.block: Block | None = None
        self.prev_kind = ""
        self.opening_label: str | None = None
        self.page_number = 0

    def error(self, message: str) -> ValueError:
        return self.table.error(message)

    def day(self, text: str) -> date:
        try:
            return datetime.strptime(text, "%Y/%m/%d").date()
        except ValueError:
            raise self.error(f"page {self.page_number}: unreadable date") from None

    def split(
        self, line: list[PdfCell], columns: AmountColumns, message: str
    ) -> LineParts:
        """``split_line``, raising ``message`` in place of its error, which quotes the line."""
        try:
            return split_line(line, columns, self.file_path)
        except ValueError:
            raise self.error(f"page {self.page_number}: {message}") from None

    def page(self, number: int, cells: list[PdfCell]) -> None:
        self.page_number = number
        if not cells:
            return
        lines = cell_lines(cells)
        if _texts(lines[0]) == [_FORM_TITLE] and all(
            marker in map(_texts, lines) for marker in _FORM_MARKERS
        ):
            return
        headers = [
            (i, match)
            for i, line in enumerate(lines)
            if (match := _STATEMENT_HEADER_RE.search(" ".join(_texts(line))))
        ]
        if len(headers) != 1:
            raise self.error(f"page {number}: unrecognised page")
        index, match = headers[0]
        self.header_line(match)
        body = lines[index + 1 :]
        if self.state not in (_State.BEFORE, _State.ENDED):
            body = self.resume(body)
        for line in body:
            if self.state is _State.ENDED:
                return
            if self.state is _State.BEFORE:
                if _texts(line) == [_SECTION_TITLE]:
                    self.state = _State.PRODUCT
                continue
            self.line(line)

    def header_line(self, match: re.Match[str]) -> None:
        statement_date = self.day(match[1])
        printed, total = int(match[2]), int(match[3])
        self.statement_pages += 1
        if self.statement_date is None:
            self.statement_date = statement_date
            self.page_total = total
        elif statement_date != self.statement_date:
            raise self.error(
                f"page {self.page_number}: {_DATE_LABEL} {statement_date}"
                f" differs from {self.statement_date}"
            )
        elif total != self.page_total:
            raise self.error(
                f"page {self.page_number}: page total {total} differs from"
                f" {self.page_total}"
            )
        if printed != self.statement_pages:
            raise self.error(
                f"page {self.page_number}: statement page {printed} printed"
                f" where page {self.statement_pages} was expected"
            )
        if total > _MAX_PAGES:
            raise self.error(
                f"statement of {total} pages: longer than {_MAX_PAGES} pages has"
                " not been seen"
            )

    def resume(self, body: list[list[PdfCell]]) -> list[list[PdfCell]]:
        """Skip the column header a continuation page repeats above its table."""
        if self.state is not _State.BLOCKS or self.block is None:
            raise self.error(
                f"page {self.page_number}: {_SECTION_TITLE} breaks across pages"
                " at a place not seen"
            )
        if not body or _texts(body[0]) != _HEADER:
            raise self.error(
                f"page {self.page_number}: continuation page does not start with"
                " the column header"
            )
        self.set_columns(body[0])
        self.prev_kind = "header"
        return body[1:]

    def set_columns(self, line: list[PdfCell]) -> None:
        columns = AmountColumns.from_header(line, _AMOUNT_LABELS)
        if columns is None:
            raise self.error(f"page {self.page_number}: unreadable column header")
        self.columns = columns
        self.currency_x = next(c.x0 for c in line if c.text == _CURRENCY_LABEL)

    def line(self, line: list[PdfCell]) -> None:
        texts = _texts(line)
        if self.state is _State.PRODUCT:
            if texts != [_PRODUCT]:
                raise self.error(
                    f"page {self.page_number}: unsupported product"
                    if len(line) == 1
                    else f"page {self.page_number}: no product heading"
                )
            self.state = _State.HEADER
        elif self.state is _State.HEADER:
            if texts != _HEADER:
                raise self.error(f"page {self.page_number}: column header missing")
            self.set_columns(line)
            self.state = _State.ACCOUNT
        elif self.state is _State.ACCOUNT:
            match = _ACCOUNT_RE.match("".join(texts))
            if match is None:
                raise self.error(f"page {self.page_number}: account line missing")
            self.last4 = re.sub(r"\D", "", match[1])[-4:]
            self.state = _State.BLOCKS
        elif self.state is _State.TOTALS:
            if texts != [_SECTION_END]:
                raise self.error(
                    f"page {self.page_number}: {_TOTALS} not followed by {_SECTION_END}"
                )
            self.state = _State.ENDED
        elif texts == [_SECTION_END]:
            self.end()
        elif texts == _HEADER:
            raise self.error(f"page {self.page_number}: column header repeated")
        elif _ACCOUNT_RE.match("".join(texts)):
            raise self.error(f"page {self.page_number}: second integrated account")
        elif texts and texts[0] == _TOTALS:
            self.totals_line(line)
        elif len(line) == 1 and _near(line[0], _HEADING_X):
            self.heading(line[0].text)
        else:
            self.table_line(line)

    def heading(self, name: str) -> None:
        if self.block is not None and self.block.closing is None:
            raise self.error(
                f"page {self.page_number}: sub-account heading before the"
                f" {_CLOSING} row of {_name(self.block)}"
            )
        currency = _SUB_ACCOUNTS.get(name)
        if currency is None:
            raise self.error(f"page {self.page_number}: unsupported sub-account")
        key = f"{self.last4}-{name}"
        if any(block.key == key for block in self.table.blocks):
            raise self.error(f"page {self.page_number}: {name} printed twice")
        self.block = self.table.enter(key, currency)
        self.prev_kind = "heading"

    def table_line(self, line: list[PdfCell]) -> None:
        block, columns = self.block, self.columns
        if block is None or block.closing is not None or columns is None:
            raise self.error(
                f"page {self.page_number}: unexpected line outside a sub-account"
            )
        parts = self.split(
            line,
            columns,
            f"{_name(block)}: a cell right of the description is not an amount"
            " of 支出 / 存入 / 结余, or a column prints two amounts (注 markers and"
            " signed balances have not been seen)",
        )
        text = parts.text
        if text and _DATE_RE.match(text[0].text):
            self.dated_line(block, text, parts.amounts)
            return
        if (
            len(text) == 1
            and not parts.amounts
            and _near(text[0], _DESCRIPTION_X)
            and (match := _REFERENCE_RE.match(text[0].text))
        ):
            if self.prev_kind != LineKind.ROW.value:
                raise self.error(
                    f"page {self.page_number}: {_name(block)}: reference line not"
                    " directly below a transaction row"
                )
            self.table.add(block, None, match[1], {})
            self.prev_kind = "reference"
            return
        raise self.error(f"page {self.page_number}: {_name(block)}: unexpected line")

    def dated_line(
        self, block: Block, text: list[PdfCell], amounts: dict[Column, Decimal]
    ) -> None:
        day = self.day(text[0].text)
        currency = text[-1]
        if (
            len(text) < 3
            or not _CURRENCY_RE.match(currency.text)
            or not _near(currency, self.currency_x)
        ):
            raise self.error(
                f"page {self.page_number}: {_name(block)}: line of {day} needs a"
                " description and a currency"
            )
        if currency.text != block.currency:
            raise self.error(
                f"page {self.page_number}: {_name(block)}: line of {day} in"
                f" {currency.text}, the sub-account is {block.currency}"
            )
        description = " ".join(cell.text for cell in text[1:-1])
        kind = self.table.kind(description)
        if kind is LineKind.OPENING:
            if description not in _OPENING_LABELS:
                raise self.error(
                    f"page {self.page_number}: {_name(block)}: unrecognised"
                    " brought-forward row"
                )
            if self.opening_label not in (None, description):
                raise self.error(
                    f"{_name(block)}: brought-forward rows read both"
                    f" {self.opening_label} and {description}"
                )
            self.opening_label = description
        else:
            if block.opening is None:
                raise self.error(
                    f"{_name(block)}: no brought-forward row ({' / '.join(_OPENING_LABELS)})"
                )
            if kind is LineKind.CLOSING:
                if description != _CLOSING:
                    raise self.error(
                        f"page {self.page_number}: {_name(block)}: unrecognised"
                        " closing row"
                    )
                if day != self.statement_date:
                    raise self.error(
                        f"{_name(block)}: {_CLOSING} dated {day}, the statement"
                        f" {self.statement_date}"
                    )
            else:
                if Column.WITHDRAWAL in amounts:
                    raise self.error(
                        f"{_name(block)}: row of {day} is a withdrawal; withdrawal"
                        " rows have not been seen in this statement"
                    )
                if Column.DEPOSIT not in amounts:
                    raise self.error(f"{_name(block)}: row of {day} prints no deposit")
                if Column.BALANCE not in amounts:
                    raise self.error(f"{_name(block)}: row of {day} prints no balance")
        self.table.add(block, day, description, amounts)
        self.prev_kind = kind.value

    def totals_line(self, line: list[PdfCell]) -> None:
        if self.columns is None:
            raise self.error(f"page {self.page_number}: {_TOTALS} before the table")
        parts = self.split(line, self.columns, f"unreadable {_TOTALS} amounts")
        if _texts(parts.text) != [_TOTALS] or set(parts.amounts) != {
            Column.WITHDRAWAL,
            Column.DEPOSIT,
        }:
            raise self.error(
                f"page {self.page_number}: {_TOTALS} must print a withdrawal and"
                " a deposit total and nothing else"
            )
        if self.prev_kind != LineKind.CLOSING.value:
            raise self.error(
                f"page {self.page_number}: {_TOTALS} not directly after the last"
                f" {_CLOSING} row"
            )
        rows = [row for block in self.table.blocks for row in block.rows]
        if not rows:
            raise self.error(f"{_TOTALS} printed on a statement without rows")
        withdrawals = sum((r.amount for r in rows if r.amount > 0), Decimal(0))
        deposits = sum((-r.amount for r in rows if r.amount < 0), Decimal(0))
        printed = (parts.amounts[Column.WITHDRAWAL], parts.amounts[Column.DEPOSIT])
        if printed != (withdrawals, deposits):
            raise self.error(
                f"{_TOTALS} prints withdrawals {printed[0]} and deposits"
                f" {printed[1]}, the rows add up to {withdrawals} and {deposits}"
            )
        self.state = _State.TOTALS

    def end(self) -> None:
        if self.block is None or self.block.closing is None:
            raise self.error(
                f"page {self.page_number}: {_SECTION_END} before the last"
                f" {_CLOSING} row"
            )
        if any(block.rows for block in self.table.blocks):
            raise self.error(f"no {_TOTALS} line on a statement with rows")
        self.state = _State.ENDED


def _read_blocks(file_path: Path) -> tuple[list[Block], date]:
    reader = _Reader(file_path)
    for number, cells in enumerate(pdf_cells(file_path, horizontal_only=True), start=1):
        reader.page(number, cells)
    if reader.statement_date is None:
        raise reader.error("no statement page")
    if reader.statement_pages != reader.page_total:
        raise reader.error(
            f"{reader.statement_pages} statement pages, the header prints"
            f" {reader.page_total}"
        )
    if reader.state is _State.BEFORE:
        raise reader.error(f"no {_SECTION_TITLE} section")
    if reader.state is not _State.ENDED:
        raise reader.error(f"{_SECTION_TITLE} section never ends with {_SECTION_END}")
    return reader.table.blocks, reader.statement_date


@register_provider
class ICBCAsiaDebitProvider(BaseProvider):
    """
    Provider for ICBC (Asia) integrated account (综合理财户口) statements (PDF).

    File format:
    - Statement pages print 客户号码 / 结单日期 (``YYYY/MM/DD``) / 页数 n of m;
      an inserted bank form page and a blank page are skipped
    - 户口进支 holds one 综合理财户口 table: 日期 | 摘要 | 货币 | 支出 | 存入 |
      结余 | 注, then 綜合賬戶 with its account number, then one block per
      sub-account heading (港元往來, 港元儲蓄, 美元往來, 人民幣往來, 人民幣儲蓄)
    - Each block opens with 承上结余 (or 新開戶 on the first statement) and
      closes with 户口结余 on the statement date; an FPS row's FRN sits on the
      line below it; amounts are right-aligned
    - 进支摘要 after the last block prints the withdrawal and deposit totals
    - No printed period: it runs from the brought-forward date to the
      statement date
    """

    provider_id = "icbcasia_debit"
    provider_name = "工银亚洲"
    supported_formats = [".pdf"]
    coverage_priority = ("statement",)

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, list[Coverage]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        try:
            text = first_page_text(file_path)
        except Exception:
            return False
        return all(
            marker in text for marker in (_BANK_NAME, _SUMMARY_TITLE, _DATE_LABEL)
        )

    def parse(self, file_path: Path) -> list[Transaction]:
        blocks, statement_date = _read_blocks(file_path)
        period = statement_period(
            blocks, statement_date, file_path, opening_in_period=True
        )
        transactions: list[Transaction] = []
        for block in blocks:
            for row in block.rows:
                description, *reference = row.descriptions
                metadata = {"balance": str(row.balance)}
                if reference:
                    metadata["reference"] = reference[0]
                transactions.append(
                    Transaction(
                        date=row.day,
                        amount=row.amount,
                        currency=block.currency,
                        description=description,
                        card_last4=block.key,
                        provider=self.provider_id,
                        source_file=file_path,
                        source_line=len(transactions) + 1,
                        metadata=metadata,
                    )
                )
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = block_coverages(blocks, period)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the statement period for each sub-account, quiet ones included.

        Requires parse() of file_path on this provider: reads the blocks it
        kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return with_rows(self._coverages[file_path], transactions)
