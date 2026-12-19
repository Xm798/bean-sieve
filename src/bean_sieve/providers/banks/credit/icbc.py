"""Industrial and Commercial Bank of China (工商银行) credit card provider."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ....core.coverage import Coverage
from ....core.metadata_keys import (
    ORIGINAL_AMOUNT,
    ORIGINAL_CURRENCY,
)
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import join_wrapped, pdf_layouts
from ..._tabular import (
    currency_code,
    first_masked_card_last4,
    grouped_decimal,
    iso_currency,
)
from ...base import BaseProvider
from .._icbc import (
    HISTORY_RANGE_RE,
    history_cells,
    history_table,
    icbc_detail_layout,
    read_icbc_detail,
    rotated_cells,
)

logger = logging.getLogger(__name__)

_EXPORT_TITLE = "信用卡历史明细"

# Online banking's 明细查询文件下载, offered as CSV or as ^-separated text.
_DETAIL_FORMATS = (".csv", ".txt")
_DETAIL_COLUMNS = {
    "date": "交易日期",
    "post_date": "记账日期",
    "summary": "摘要",
    "place": "交易场所",
    "income": "交易金额(收入)",
    "expense": "交易金额(支出)",
    "currency": "交易币种",
    "booked_income": "记账金额(收入)",
    "booked_expense": "记账金额(支出)",
    "booked_currency": "记账币种",
    "balance": "余额",
    "counterparty_name": "对方户名",
    "counterparty_account": "对方账户",
}

_CARD_RE = re.compile(r"^\d{4}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_AMOUNT_RE = re.compile(r"^([\d,]+\.\d+)/([A-Z]{3})$")
_BALANCE_RE = re.compile(r"^(-?[\d,]+\.\d+)/([A-Z]{3})$")
_BOOKED_RE = re.compile(r"^([\d,]+\.\d+)/([A-Z]{3})\((存入|支出)\)$")
_SUMMARY_HEADER = ("卡号后四位", "上期余额", "本期收入", "本期支出", "本期余额")
_DETAIL_HEADER = ("卡号后四位", "交易日")
_CN_DATE = r"(\d{4})年(\d{1,2})月(\d{1,2})日"
_CYCLE_RE = re.compile(rf"账单周期\s*{_CN_DATE}\s*[—–-]+\s*{_CN_DATE}")

# Header labels of the export table; "收支" is printed as two stacked
# characters, so its column is found by "收".
_EXPORT_COLUMNS = {
    "入账日期": "date",
    "交易卡号": "card",
    "收": "direction",
    "交易币种": "currency",
    "交易金额": "amount",
    "入账币种": "booked_currency",
    "入账金额": "booked_amount",
    "账户余额": "balance",
    "对方户名": "counterparty_name",
    "对方账号": "counterparty_account",
    "摘要": "summary",
    "交易场所": "place",
}

# Table text of the reissue is 8pt; its watermark is 13pt.
_WATERMARK_SIZE = 10
_REFUND_TYPES = ("退货", "退款")
# Exports print a purchase reversal as summary "消费" with a negative amount.
_EXPORT_INFLOW_REFUND_SUMMARIES = (*_REFUND_TYPES, "消费")


@register_provider
class ICBCCreditProvider(BaseProvider):
    """
    Four sources carry the same rows:
    - The mailed statement (.eml, "ICBC Peony Card Bank Statement") and the
      reissued statement PDF (信用卡对账单（补）) print the same detail table:
      卡号后四位, 交易日, 记账日, 交易类型, 商户名称/城市, 交易金额/币种,
      记账金额/币种 with the direction in brackets ("10.00/RMB(支出)"), under a
      账单周期 line giving the cycle.
    - The online-banking history export PDF (信用卡历史明细) lists booked rows of
      an arbitrary range: 入账日期 with time, the full card number, 借/贷,
      currencies and amounts, balance, counterparty, 摘要 and 交易场所.
    - The online-banking 明细查询文件下载 (.csv, or .txt with ^-separated
      cells) lists one card's booked rows newest first: 交易日期, 记账日期,
      摘要, 交易场所, then income and expense columns for the transaction and
      the booked amount, 余额 and the counterparty. It prints no range, so
      its period is the span of its 记账日期. The debit card download of the
      same name has a 钞/汇 column instead of 记账日期 and is icbc_debit's.
    """

    provider_id = "icbc_credit"
    provider_name = "工商银行信用卡"
    supported_formats = [".pdf", ".eml", *_DETAIL_FORMATS]
    content_keywords = [
        "信用卡对账单（补）",
        "ICBC Peony Card Bank Statement",
        f"中国工商银行{_EXPORT_TITLE}",
    ]
    per_card_statement = True  # ICBC bills, and is repaid, per card
    coverage_priority = ("statement", "reissue", "export")

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() not in _DETAIL_FORMATS:
            return super()._match_content(file_path)
        head = cls._read_file_header(file_path, cls.CONTENT_HEADER_CHARS)
        return icbc_detail_layout(head) == "credit"

    def parse(self, file_path: Path) -> list[Transaction]:
        transactions, report = self._read(file_path)
        if report.period is None:
            if file_path.suffix.lower() in _DETAIL_FORMATS:
                label = "记账日期"
            else:
                label = "起止日期" if report.source == "export" else "账单周期"
            logger.warning("No %s in %s; it covers no period", label, file_path)
        # Cards come from the report, not the rows: a card's rows may all be
        # 0.00 or absent.
        period = report.period
        self._keep_coverages(
            file_path,
            []
            if period is None
            else [
                Coverage(
                    card,
                    *period,
                    source=report.source,
                    clip=report.source == "export",
                )
                for card in report.cards
            ],
        )
        # The period comes from every row's 记账日期 before zero-amount rows (such
        # as a waived annual fee) are dropped, so a dropped row's date stays inside it.
        transactions = [txn for txn in transactions if txn.amount]
        self.stamp_cycle(transactions, report.period)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover each card the file reports for the printed cycle, or the export's range.

        Requires parse() to have read the file on this instance: a card
        reports even when parse() returns none of its rows. The mailed
        statement outranks its reissue, and the export only fills days no
        statement speaks for.
        """
        return self._kept_coverages(file_path, transactions)

    def is_refund(self, tx: Transaction) -> bool:
        return tx.is_income and (
            tx.metadata.get("transaction_type") in _REFUND_TYPES
            or tx.metadata.get("summary") in _EXPORT_INFLOW_REFUND_SUMMARIES
        )

    def _read(self, file_path: Path) -> tuple[list[Transaction], _Report]:
        source = self._source(file_path)
        if file_path.suffix.lower() in _DETAIL_FORMATS:
            transactions, period = self._detail_transactions(file_path)
            summary_cards = []
        elif source == "export":
            pages = list(pdf_layouts(file_path))
            transactions, period = self._export_transactions(pages, file_path)
            summary_cards = []
        else:
            tokens = self._statement_tokens(file_path, source)
            transactions = self._statement_transactions(tokens, file_path)
            _check_summary(tokens, transactions, file_path)
            period = _statement_cycle(tokens)
            summary_cards = _balance_cards(tokens)
        cards = dict.fromkeys(
            [
                *summary_cards,
                *(txn.card_last4 for txn in transactions if txn.card_last4),
            ]
        )
        return transactions, _Report(source, period, list(cards))

    def _statement_tokens(self, file_path: Path, source: str) -> list[str]:
        if source == "statement":
            html = self.extract_html_from_eml(file_path)
            return list(self.parse_html(html).stripped_strings)
        return [
            line.text
            for page in pdf_layouts(file_path)
            for line in history_cells(page)
            # Drops the reissue's watermark, the print time repeated in large
            # type across the page.
            if line.size < _WATERMARK_SIZE
        ]

    @classmethod
    def _source(cls, file_path: Path) -> str:
        suffix = file_path.suffix.lower()
        if suffix in _DETAIL_FORMATS:
            return "export"
        if suffix == ".eml":
            return "statement"
        if _EXPORT_TITLE in cls._read_pdf_first_page(file_path):
            return "export"
        return "reissue"

    def _statement_transactions(
        self, tokens: list[str], file_path: Path
    ) -> list[Transaction]:
        """Read detail rows from the statement's text in reading order.

        A row is the card suffix and two dates, then the type, the
        merchant/city cell (wrapped over any number of lines, or empty) and the
        two amounts; the booked amount, which ends in its direction, closes it.
        """
        transactions: list[Transaction] = []
        i = 0
        while i < len(tokens):
            if not _starts_row(tokens, i):
                i += 1
                continue
            end = i + 3
            while end < len(tokens) and not (
                _BOOKED_RE.match(tokens[end]) or _starts_row(tokens, end)
            ):
                end += 1
            booked = _BOOKED_RE.match(tokens[end]) if end < len(tokens) else None
            # A row holds at least the card, two dates, the type and the
            # original amount before its booked amount.
            original = _AMOUNT_RE.match(tokens[end - 1]) if end - i >= 5 else None
            if not booked or not original:
                logger.warning("Skipping unreadable ICBC row: %s", tokens[i:end])
                i = end
                continue
            txn_type = tokens[i + 3]
            merchant = join_wrapped(tokens[i + 4 : end - 1])
            amount = Decimal(booked.group(1).replace(",", ""))
            currency = iso_currency(booked.group(2))
            metadata: dict[str, Any] = {"transaction_type": txn_type}
            if (original_currency := iso_currency(original.group(2))) != currency:
                metadata[ORIGINAL_AMOUNT] = Decimal(original.group(1).replace(",", ""))
                metadata[ORIGINAL_CURRENCY] = original_currency
            transactions.append(
                Transaction(
                    date=date.fromisoformat(tokens[i + 1]),
                    post_date=date.fromisoformat(tokens[i + 2]),
                    amount=-amount if booked.group(3) == "存入" else amount,
                    currency=currency,
                    description=f"{txn_type} {merchant}".strip(),
                    card_last4=tokens[i],
                    provider=self.provider_id,
                    source_file=file_path,
                    source_line=len(transactions) + 1,
                    metadata=metadata,
                )
            )
            i = end + 1
        return transactions

    def _export_transactions(
        self, pages: list[dict[str, Any]], file_path: Path
    ) -> tuple[list[Transaction], tuple[date, date] | None]:
        period = None
        transactions: list[Transaction] = []
        for page in pages:
            lines = rotated_cells(page)
            if period is None:
                text = " ".join(line.text for line in lines)
                if match := HISTORY_RANGE_RE.search(text):
                    period = (
                        date.fromisoformat(match.group(1)),
                        date.fromisoformat(match.group(2)),
                    )
            for cells in history_table(lines, _EXPORT_COLUMNS).rows:
                txn = self._export_transaction(cells, file_path, len(transactions) + 1)
                if txn is not None:
                    transactions.append(txn)
        return transactions, period

    def _export_transaction(
        self, cells: dict[str, list[str]], file_path: Path, index: int
    ) -> Transaction | None:
        def cell(name: str) -> str:
            return join_wrapped(cells.get(name, []))

        dates = cells.get("date", [])
        card = cell("card")
        currency = currency_code(cell("booked_currency"))
        amount = _decimal(cell("booked_amount"))
        direction = cell("direction")
        if (
            not dates
            or not _DATE_RE.match(dates[0])
            or len(card) < 4
            or currency is None
            or amount is None
            or direction not in ("借", "贷")
        ):
            logger.warning("Skipping unreadable ICBC export row: %s", cells)
            return None
        metadata: dict[str, Any] = {
            key: value
            for key in ("summary", "counterparty_name", "counterparty_account")
            if (value := cell(key))
        }
        if (balance := _decimal(cell("balance"))) is not None:
            metadata["balance"] = balance
        original_currency = currency_code(cell("currency"))
        original_amount = _decimal(cell("amount"))
        if (
            original_currency
            and original_currency != currency
            and original_amount is not None
        ):
            metadata[ORIGINAL_AMOUNT] = abs(original_amount)
            metadata[ORIGINAL_CURRENCY] = original_currency
        clock = dates[1] if len(dates) > 1 and _TIME_RE.match(dates[1]) else None
        return Transaction(
            date=date.fromisoformat(dates[0]),
            time=time.fromisoformat(clock) if clock else None,
            # A reversal of an earlier charge prints as 借 with a negative amount.
            amount=amount if direction == "借" else -amount,
            currency=currency,
            description=f"{cell('summary')} {cell('place')}".strip(),
            card_last4=card[-4:],
            provider=self.provider_id,
            source_file=file_path,
            source_line=index,
            metadata=metadata,
        )

    def _detail_transactions(
        self, file_path: Path
    ) -> tuple[list[Transaction], tuple[date, date] | None]:
        """Read the download's rows in booking order, with the span of their 记账日期.

        The span covers every row with a booked date, 0.00 rows included.
        """
        detail = read_icbc_detail(file_path, "credit", _DETAIL_COLUMNS)
        cols = detail.columns
        card = first_masked_card_last4(detail.preamble)

        transactions: list[Transaction] = []
        for row_num, row in detail.rows:
            # The blank line and the totals trailer carry no date.
            if not row or not _DATE_RE.match(row[0]):
                continue
            cells = {
                key: row[col] if col < len(row) else "" for key, col in cols.items()
            }
            txn = self._detail_transaction(cells, card, file_path, row_num)
            if txn is not None:
                transactions.append(txn)
        # The download lists the newest row first.
        transactions.reverse()
        booked = [txn.booked_date for txn in transactions]
        period = (min(booked), max(booked)) if booked else None
        return transactions, period

    def _detail_transaction(
        self,
        cells: dict[str, str],
        card: str | None,
        file_path: Path,
        row_num: int,
    ) -> Transaction | None:
        currency = currency_code(cells["booked_currency"])
        amount = _net(cells["booked_expense"], cells["booked_income"])
        if (
            not _DATE_RE.match(cells["date"])
            or not _DATE_RE.match(cells["post_date"])
            or currency is None
            or amount is None
        ):
            logger.warning("Skipping unreadable ICBC download row: %s", cells)
            return None
        metadata: dict[str, Any] = {
            key: value
            for key in ("summary", "counterparty_name", "counterparty_account")
            if (value := cells[key])
        }
        if (balance := _decimal(cells["balance"])) is not None:
            metadata["balance"] = balance
        original_currency = currency_code(cells["currency"])
        original_amount = _net(cells["expense"], cells["income"])
        if (
            original_currency
            and original_currency != currency
            and original_amount is not None
        ):
            metadata[ORIGINAL_AMOUNT] = abs(original_amount)
            metadata[ORIGINAL_CURRENCY] = original_currency
        return Transaction(
            date=date.fromisoformat(cells["date"]),
            post_date=date.fromisoformat(cells["post_date"]),
            # A reversal of an earlier charge prints a negative booked expense,
            # which the difference turns into an inflow like any refund.
            amount=amount,
            currency=currency,
            description=f"{cells['summary']} {cells['place']}".strip(),
            card_last4=card,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata=metadata,
        )


@dataclass(frozen=True)
class _Report:
    source: str
    period: tuple[date, date] | None
    cards: list[str]


def _decimal(text: str) -> Decimal | None:
    try:
        return grouped_decimal(text)
    except InvalidOperation:
        return None


def _net(expense: str, income: str) -> Decimal | None:
    """Expense minus income of a split amount pair, an empty cell counting as 0."""
    spent, received = _decimal(expense or "0"), _decimal(income or "0")
    if spent is None or received is None:
        return None
    return spent - received


def _statement_cycle(tokens: list[str]) -> tuple[date, date] | None:
    match = _CYCLE_RE.search(" ".join(tokens))
    if not match:
        return None
    y1, m1, d1, y2, m2, d2 = map(int, match.groups())
    return date(y1, m1, d1), date(y2, m2, d2)


def _balance_cards(tokens: list[str]) -> list[str]:
    """Cards of the balance summary, each a suffix followed by its balances.

    Only tokens before the first detail row are read: the summary precedes
    the detail table, where a wrapped merchant cell can end in a bare
    four-digit line followed by the row's amount.
    """
    head = next((i for i in range(len(tokens)) if _starts_row(tokens, i)), len(tokens))
    return [
        card
        for card, after in zip(tokens[:head], tokens[1 : head + 1])
        if _CARD_RE.match(card) and _BALANCE_RE.match(after)
    ]


@dataclass(frozen=True)
class _SummaryRow:
    card: str
    currency: str
    previous: Decimal
    income: Decimal
    expense: Decimal
    balance: Decimal


def _summary_rows(tokens: list[str], file_path: Path) -> list[_SummaryRow] | None:
    """Read the 本期交易汇总 table: per currency, each card's four balances.

    The table runs from its header to the detail table's header or first row;
    currency labels, 合计 lines and page furniture between its rows are
    skipped. Returns None when the statement prints no summary labels and
    raises ValueError when the labels are there but the table is not readable.
    """
    labels = _SUMMARY_HEADER[1:]
    if not any(label in tokens for label in labels):
        return None
    start = next(
        (
            i + len(_SUMMARY_HEADER)
            for i in range(len(tokens))
            if tuple(tokens[i : i + len(_SUMMARY_HEADER)]) == _SUMMARY_HEADER
        ),
        None,
    )
    if start is None:
        raise ValueError(f"{file_path.name}: unrecognised 本期交易汇总 header")
    rows: list[_SummaryRow] = []
    i = start
    while i < len(tokens) and not (
        _starts_row(tokens, i) or tuple(tokens[i : i + 2]) == _DETAIL_HEADER
    ):
        token = tokens[i]
        if token == "合计":
            i += 1 + len(labels)
        elif (
            _CARD_RE.match(token)
            and i + 1 < len(tokens)
            and _BALANCE_RE.match(tokens[i + 1])
        ):
            cells = [_BALANCE_RE.match(t) for t in tokens[i + 1 : i + 5]]
            if len(cells) < 4 or not all(cells):
                raise ValueError(f"{file_path.name}: unreadable 本期交易汇总 row")
            matches = [m for m in cells if m]
            currencies = {iso_currency(m.group(2)) for m in matches}
            if len(currencies) != 1:
                raise ValueError(f"{file_path.name}: 本期交易汇总 row mixes currencies")
            values = [grouped_decimal(m.group(1)) for m in matches]
            rows.append(_SummaryRow(token, currencies.pop(), *values))
            i += 5
        else:
            i += 1
    if not rows:
        raise ValueError(f"{file_path.name}: 本期交易汇总 has no readable rows")
    return rows


def _check_summary(
    tokens: list[str], transactions: list[Transaction], file_path: Path
) -> None:
    """Verify the parsed rows against the printed 本期交易汇总.

    Each card's balances roll forward (上期余额 + 本期收入 - 本期支出 = 本期余额),
    and per currency the booked inflows and outflows of all detail rows sum to
    the summary's 本期收入 and 本期支出. Detail rows may carry another card's
    suffix than the summary's (a linked card on the same account), so the
    row sums are compared per currency.
    """
    rows = _summary_rows(tokens, file_path)
    if rows is None:
        logger.warning(
            "%s: icbc_credit found no 本期交易汇总; the rows are not checked",
            file_path,
        )
        return
    for row in rows:
        if row.previous + row.income - row.expense != row.balance:
            raise ValueError(
                f"{file_path.name}: card {row.card} {row.currency}: "
                "上期余额 + 本期收入 - 本期支出 differs from 本期余额"
            )
    currencies = dict.fromkeys(row.currency for row in rows)
    income: defaultdict[str, Decimal] = defaultdict(Decimal)
    expense: defaultdict[str, Decimal] = defaultdict(Decimal)
    for txn in transactions:
        if txn.currency not in currencies:
            raise ValueError(
                f"{file_path.name}: {txn.currency} rows have no 本期交易汇总 section"
            )
        if txn.amount < 0:
            income[txn.currency] -= txn.amount
        elif txn.amount > 0:
            expense[txn.currency] += txn.amount
    for currency in currencies:
        cards = [row for row in rows if row.currency == currency]
        label = ", ".join(row.card for row in cards)
        if income[currency] != sum((row.income for row in cards), Decimal(0)):
            raise ValueError(
                f"{file_path.name}: card {label} {currency}: "
                "parsed income rows differ from 本期收入"
            )
        if expense[currency] != sum((row.expense for row in cards), Decimal(0)):
            raise ValueError(
                f"{file_path.name}: card {label} {currency}: "
                "parsed expense rows differ from 本期支出"
            )


def _starts_row(tokens: list[str], i: int) -> bool:
    return (
        i + 2 < len(tokens)
        and _CARD_RE.match(tokens[i]) is not None
        and _DATE_RE.match(tokens[i + 1]) is not None
        and _DATE_RE.match(tokens[i + 2]) is not None
    )
