"""ICBC (工商银行) debit card statement provider."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import pdf_layouts
from ..._tabular import (
    currency_code,
    first_masked_card_last4,
    join_description,
    to_decimal,
)
from ...base import BaseProvider
from .._icbc import (
    HISTORY_RANGE_RE,
    ROTATED_DIR,
    HistoryCell,
    history_cells,
    history_table,
    icbc_detail_layout,
    join_wrapped,
    read_icbc_detail,
)

_HISTORY_TITLE = "中国工商银行借记账户历史明细（电子版）"
_HISTORY_COLUMNS = {
    "交易日期": "date",
    "账号": "account",
    "储种": "deposit_type",
    "序号": "sub_account",
    "币种": "currency",
    "钞汇": "cash_remit",
    "摘要": "summary",
    "地区": "region",
    "收入/支出金额": "amount",
    "余额": "balance",
    "对方户名": "counterparty",
    "对方账号": "counter_account",
    "渠道": "channel",
}
# Cells naming the sub-account a row is on. The running balance is continuous
# within one sub-account only, so a file mixing them is not read.
_SUB_ACCOUNT_FIELDS = (
    "account",
    "sub_account",
    "currency",
    "cash_remit",
    "deposit_type",
)
_EMPTY_CELL = "（空）"

_CARD_RE = re.compile(r"^卡号\s*(\d{4,})$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_AMOUNT_RE = re.compile(r"^[+-]\d{1,3}(,\d{3})*\.\d{2}$")
_BALANCE_RE = re.compile(r"^\d{1,3}(,\d{3})*\.\d{2}$")
_TOTAL = r"(\d{1,3}(?:,\d{3})*\.\d{2})"
_FOOTER_RES = {
    "expense": re.compile(rf"^本页支出算术合计[:：]\s*{_TOTAL}$"),
    "income": re.compile(rf"^本页收入算术合计[:：]\s*{_TOTAL}$"),
    "count": re.compile(r"^本页交易笔数[:：]\s*(\d+)$"),
    "page": re.compile(r"^第\s*(\d+)\s*页$"),
    "pages": re.compile(r"^共\s*(\d+)\s*页$"),
    "ordered": re.compile(r"^下单时间[:：]\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})$"),
}

_Reject = Callable[[str], ValueError]


@register_provider
class ICBCDebitProvider(BaseProvider):
    """
    Two sources list one card's rows:
    - The online-banking 明细查询文件下载 (.csv, UTF-8 with BOM): 6 metadata
      lines, then 交易日期, 摘要, 交易详情, 交易场所, 交易国家或地区简称,
      钞/汇, 交易金额(收入), 交易金额(支出), 交易币种, 记账金额(收入),
      记账金额(支出), 记账币种, 余额, 对方户名, 对方账户, newest first, and a
      "人民币合计" trailer. It prints no range, so it covers the span of its
      rows. Online banking names the credit card download ``hisdetail<digits>``
      too, so the file is recognised by its header (钞/汇, no 记账日期); the
      credit layout belongs to icbc_credit.
    - The history PDF (借记账户历史明细（电子版）): a rotated table like
      icbc_credit's history export, oldest first, with 交易日期 and time, the
      signed 收入/支出金额, 余额, 对方户名, 对方账号 and 渠道, under the card
      number and the queried 起止日期. Every page prints its row count, its
      expense and income totals and its page number, which parse() checks
      along with the running balance.
    """

    provider_id = "icbc_debit"
    provider_name = "工商银行借记卡"
    supported_formats = [".csv", ".pdf"]
    content_keywords = [_HISTORY_TITLE]
    per_card_statement = True  # ICBC exports one statement per card
    # The PDF prints its range and checks its own totals; a download's span
    # only reaches its first and last rows.
    coverage_priority = ("history", "export")

    COLUMNS = {
        "date": "交易日期",
        "summary": "摘要",
        "detail": "交易详情",
        "location": "交易场所",
        "income": "记账金额(收入)",
        "expense": "记账金额(支出)",
        "balance": "余额",
        "counterparty": "对方户名",
        "counter_account": "对方账户",
    }

    def __init__(self) -> None:
        super().__init__()
        # The card suffix and range each history PDF printed; coverage() needs
        # them for a file whose rows were all dropped.
        self._histories: dict[Path, tuple[str, tuple[date, date]]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() == ".pdf":
            return super()._match_content(file_path)
        head = cls._read_file_header(file_path, cls.CONTENT_HEADER_CHARS)
        return icbc_detail_layout(head) == "debit"

    def parse(self, file_path: Path) -> list[Transaction]:
        if file_path.suffix.lower() == ".pdf":
            return self._parse_history(file_path)
        detail = read_icbc_detail(file_path, "debit", self.COLUMNS)
        cols = detail.columns
        card_last4 = first_masked_card_last4(detail.preamble)

        transactions = []
        for row_num, row in detail.rows:
            txn = self._parse_row(row, cols, row_num, card_last4, file_path)
            if txn:
                transactions.append(txn)

        # The export lists rows newest first and has no time column, so the
        # reversal is what keeps same-date rows in booking order for the
        # balance directive.
        transactions.reverse()
        self.assign_statement_periods(transactions)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the PDF's card over its printed range, a download's over its rows.

        Both are arbitrary-range exports, so the one losing an overlap keeps
        its rows outside the winner's span. A history PDF requires parse() to
        have read it on this instance.
        """
        if file_path.suffix.lower() != ".pdf":
            return self.cycle_coverages(
                transactions, source="export", clip=True, uncycled_span=True
            )
        if file_path not in self._histories:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        card, period = self._histories[file_path]
        return [Coverage(card, *period, rows=transactions, source="history", clip=True)]

    def _parse_row(
        self,
        row: list[str],
        cols: dict[str, int],
        row_num: int,
        card_last4: str | None,
        file_path: Path,
    ) -> Transaction | None:
        if len(row) <= max(cols["income"], cols["expense"]):
            return None

        def cell(field: str) -> str:
            col = cols[field]
            return row[col] if col < len(row) else ""

        try:
            tx_date = date.fromisoformat(cell("date"))
        except ValueError:
            return None

        amount = self._parse_amount(cell("expense"), cell("income"))
        if amount is None:
            return None

        summary = cell("summary")
        detail = cell("detail")
        location = cell("location")
        counterparty = cell("counterparty")
        counter_account = cell("counter_account")
        balance = cell("balance").replace(",", "")
        description = join_description(summary, detail, location)

        return Transaction(
            date=tx_date,
            amount=amount,
            currency="CNY",
            description=description,
            payee=counterparty or None,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata={
                "summary": summary,
                **({"detail": detail} if detail else {}),
                **({"location": location} if location else {}),
                **({"balance": balance} if balance else {}),
                **(
                    {"counterparty_account": counter_account} if counter_account else {}
                ),
            },
        )

    @staticmethod
    def _parse_amount(expense_str: str, income_str: str) -> Decimal | None:
        expense = to_decimal(expense_str)
        income = to_decimal(income_str)

        if expense is not None:
            return expense
        if income is not None:
            return -income
        return None

    def _parse_history(self, file_path: Path) -> list[Transaction]:
        """Read the history PDF's rows, oldest first, after checking every page.

        A 0.00 row, such as the account opening, yields no transaction, as
        in the download; the period is the printed range either way.
        """

        def reject(reason: str) -> ValueError:
            return ValueError(
                f"Unrecognised ICBC debit history PDF {file_path}: {reason}"
            )

        pages = [
            sorted(
                (cell for cell in history_cells(page) if cell.direction == ROTATED_DIR),
                key=lambda cell: cell.x0,
            )
            for page in pdf_layouts(file_path)
        ]
        if not pages:
            raise reject("no pages")
        headers = [
            _page_header(cells, number, reject)
            for number, cells in enumerate(pages, start=1)
        ]
        for number, header in enumerate(headers, start=1):
            if header != headers[0]:
                raise reject(f"page {number} prints another card or range")
        rows = [
            row
            for number, cells in enumerate(pages, start=1)
            for row in _history_page(cells, number, len(pages), reject)
        ]
        card, period = headers[0]
        card_last4 = card[-4:]
        _check_history(rows, period, reject)

        self._histories[file_path] = (card_last4, period)
        transactions = [
            self._history_transaction(row, card_last4, file_path, index)
            for index, row in enumerate(rows, start=1)
            if row.amount
        ]
        self.assign_statement_periods(transactions, period)
        return transactions

    def _history_transaction(
        self, row: _HistoryRow, card_last4: str, file_path: Path, index: int
    ) -> Transaction:
        return Transaction(
            date=row.date,
            time=row.time,
            amount=row.amount,
            currency=row.currency,
            description=join_description(row.summary),
            payee=row.counterparty or None,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=index,
            metadata={
                "summary": row.summary,
                "balance": str(row.balance),
                **(
                    {"counterparty_account": row.counter_account}
                    if row.counter_account
                    else {}
                ),
                **({"channel": row.channel} if row.channel else {}),
            },
        )


@dataclass(frozen=True)
class _HistoryRow:
    page: int
    date: date
    time: time
    # Positive for an outflow, like Transaction.amount.
    amount: Decimal
    balance: Decimal
    currency: str
    summary: str
    counterparty: str
    counter_account: str
    channel: str
    sub_account: tuple[str, ...]


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _page_header(
    cells: list[HistoryCell], number: int, reject: _Reject
) -> tuple[str, tuple[date, date]]:
    """The card number and printed range above the page's table."""
    texts = [cell.text for cell in cells]
    if _HISTORY_TITLE not in texts:
        raise reject(f"page {number} has no title")
    cards = {m.group(1) for text in texts if (m := _CARD_RE.match(text))}
    if len(cards) != 1:
        raise reject(f"page {number} has no single 卡号")
    ranges = {m.groups() for text in texts if (m := HISTORY_RANGE_RE.search(text))}
    if len(ranges) != 1:
        raise reject(f"page {number} has no single 起止日期")
    [(start, end)] = ranges
    return cards.pop(), (date.fromisoformat(start), date.fromisoformat(end))


def _history_page(
    cells: list[HistoryCell], number: int, page_count: int, reject: _Reject
) -> list[_HistoryRow]:
    """Read a page's rows and check them against the page's footer."""
    table = history_table(cells, _HISTORY_COLUMNS)
    labels = sorted(cell.text for cell in table.headers)
    if labels != sorted(_HISTORY_COLUMNS):
        raise reject(f"page {number} header row is {labels}")
    header_xs = [cell.x0 for cell in table.headers]
    if max(header_xs) - min(header_xs) > 1:
        raise reject(f"page {number} header labels are not in one row")

    footer: dict[str, str] = {}
    for cell in table.unplaced:
        found = [
            (key, match)
            for key, pattern in _FOOTER_RES.items()
            if (match := pattern.match(cell.text))
        ]
        if not found or found[0][0] in footer:
            raise reject(f"page {number} has unexpected text {cell.text!r}")
        key, match = found[0]
        footer[key] = match.group(1)
    if missing := [key for key in _FOOTER_RES if key not in footer]:
        raise reject(f"page {number} footer lacks {missing}")

    rows = [
        _history_row(fields, number, i, reject)
        for i, fields in enumerate(table.rows, start=1)
    ]
    expense = sum((row.amount for row in rows if row.amount > 0), Decimal(0))
    income = sum((-row.amount for row in rows if row.amount < 0), Decimal(0))
    checks = [
        ("本页交易笔数", int(footer["count"]), len(rows)),
        ("本页支出算术合计", _decimal(footer["expense"]), expense),
        ("本页收入算术合计", _decimal(footer["income"]), income),
        ("第 N 页", int(footer["page"]), number),
        ("共 M 页", int(footer["pages"]), page_count),
    ]
    for label, printed, actual in checks:
        if printed != actual:
            raise reject(f"page {number} {label} is {printed}, expected {actual}")
    return rows


def _history_row(
    fields: dict[str, list[str]], page: int, index: int, reject: _Reject
) -> _HistoryRow:
    def cell(name: str) -> str:
        text = join_wrapped(fields.get(name, []))
        return "" if text == _EMPTY_CELL else text

    def fail(reason: str) -> ValueError:
        return reject(f"page {page} row {index} {reason}")

    stamp = fields.get("date", [])
    if len(stamp) != 2 or not _DATE_RE.match(stamp[0]) or not _TIME_RE.match(stamp[1]):
        raise fail(f"has no date and time: {stamp}")
    amount = cell("amount")
    if not _AMOUNT_RE.match(amount):
        raise fail(f"has no signed amount: {amount!r}")
    balance = cell("balance")
    if not _BALANCE_RE.match(balance):
        raise fail(f"has no balance: {balance!r}")
    currency = currency_code(cell("currency"))
    if currency is None:
        raise fail(f"has an unknown currency: {cell('currency')!r}")
    return _HistoryRow(
        page=page,
        date=date.fromisoformat(stamp[0]),
        time=time.fromisoformat(stamp[1]),
        # The bank signs income "+"; Transaction.amount counts income negative.
        amount=-_decimal(amount),
        balance=_decimal(balance),
        currency=currency,
        summary=cell("summary"),
        counterparty=cell("counterparty"),
        counter_account=cell("counter_account"),
        channel=cell("channel"),
        sub_account=tuple(cell(name) for name in _SUB_ACCOUNT_FIELDS),
    )


def _check_history(
    rows: list[_HistoryRow], period: tuple[date, date], reject: _Reject
) -> None:
    """Check rows across pages: in range, in order, on one sub-account, balance carried.

    The first row's prior balance is not printed, so the balance check starts
    from the second row.
    """
    start, end = period
    for previous, row in zip([None, *rows], rows):
        where = f"page {row.page} row dated {row.date}"
        if not start <= row.date <= end:
            raise reject(f"{where} lies outside {start} — {end}")
        if previous is None:
            continue
        if row.sub_account != previous.sub_account:
            raise reject(f"{where} is on another sub-account: {row.sub_account}")
        if (row.date, row.time) < (previous.date, previous.time):
            raise reject(f"{where} precedes the row before it")
        if previous.balance - row.amount != row.balance:
            raise reject(
                f"{where} balance {row.balance} does not follow "
                f"{previous.balance} by {-row.amount}"
            )
