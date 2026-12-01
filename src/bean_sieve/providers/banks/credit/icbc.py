"""Industrial and Commercial Bank of China (工商银行) credit card provider."""

from __future__ import annotations

import logging
import re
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
from ..._pdf import pdf_layouts, span_runs
from ..._tabular import currency_code, first_masked_card_last4
from ...base import BaseProvider
from .._icbc import icbc_detail_layout, read_icbc_detail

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
_LETTER_RE = re.compile(r"[A-Za-z]")
_BALANCE_RE = re.compile(r"^-?[\d,]+\.\d+/[A-Z]{3}$")
_BOOKED_RE = re.compile(r"^([\d,]+\.\d+)/([A-Z]{3})\((存入|支出)\)$")
_CN_DATE = r"(\d{4})年(\d{1,2})月(\d{1,2})日"
_CYCLE_RE = re.compile(rf"账单周期\s*{_CN_DATE}\s*[—–-]+\s*{_CN_DATE}")
_EXPORT_RANGE_RE = re.compile(
    r"起止日期[:：]\s*(\d{4}-\d{2}-\d{2})\s*[—–-]+\s*(\d{4}-\d{2}-\d{2})"
)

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

# The export draws its table rotated a quarter turn: text runs up the page,
# a row is a band of x and a column a band of y.
_ROTATED_DIR = (0.0, -1.0)
# Rows of the export sit 18pt apart, which bounds a page's last row when the
# page has no second row to measure.
_ROW_PITCH = 18.0
# A wrapped cell's first line starts up to this far before its row's date.
_X_SLACK = 1.0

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

    def __init__(self) -> None:
        super().__init__()
        # What parse() read from each file beyond its rows; coverage() needs
        # it for cards whose rows are all 0.00 or that list no rows at all.
        self._reports: dict[Path, _Report] = {}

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
        self._reports[file_path] = report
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
        if file_path not in self._reports:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        report = self._reports[file_path]
        if report.period is None:
            return []
        return [
            Coverage(
                card,
                *report.period,
                rows=[txn for txn in transactions if txn.card_last4 == card],
                source=report.source,
                clip=report.source == "export",
            )
            for card in report.cards
        ]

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
            for line in _pdf_lines(page)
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
            merchant = _join_wrapped(tokens[i + 4 : end - 1])
            amount = Decimal(booked.group(1).replace(",", ""))
            currency = _iso_currency(booked.group(2))
            metadata: dict[str, Any] = {"transaction_type": txn_type}
            if (original_currency := _iso_currency(original.group(2))) != currency:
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
            lines = sorted(
                (line for line in _pdf_lines(page) if line.direction == _ROTATED_DIR),
                key=lambda line: line.x0,
            )
            if period is None:
                text = " ".join(line.text for line in lines)
                if match := _EXPORT_RANGE_RE.search(text):
                    period = (
                        date.fromisoformat(match.group(1)),
                        date.fromisoformat(match.group(2)),
                    )
            for cells in _export_table(lines):
                txn = self._export_transaction(cells, file_path, len(transactions) + 1)
                if txn is not None:
                    transactions.append(txn)
        return transactions, period

    def _export_transaction(
        self, cells: dict[str, list[str]], file_path: Path, index: int
    ) -> Transaction | None:
        def cell(name: str) -> str:
            return _join_wrapped(cells.get(name, []))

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


@dataclass(frozen=True)
class _Line:
    """A run of text on one baseline, as one table cell prints it."""

    text: str
    x0: float
    y_mid: float
    size: float
    direction: tuple[float, float]


def _decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _net(expense: str, income: str) -> Decimal | None:
    """Expense minus income of a split amount pair, an empty cell counting as 0."""
    spent, received = _decimal(expense or "0"), _decimal(income or "0")
    if spent is None or received is None:
        return None
    return spent - received


def _iso_currency(code: str) -> str:
    return "CNY" if code == "RMB" else code


def _statement_cycle(tokens: list[str]) -> tuple[date, date] | None:
    match = _CYCLE_RE.search(" ".join(tokens))
    if not match:
        return None
    y1, m1, d1, y2, m2, d2 = map(int, match.groups())
    return date(y1, m1, d1), date(y2, m2, d2)


def _join_wrapped(lines: list[str]) -> str:
    """Join the lines of a cell wrapped at its width.

    Chinese text and numbers wrap between any two characters, so their
    lines join directly; a break between two Latin letters is taken to fall
    on a space, which the printed lines drop.
    """
    text = ""
    for line in lines:
        if text and _LETTER_RE.match(text[-1]) and _LETTER_RE.match(line[0]):
            text += " "
        text += line
    return text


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


def _starts_row(tokens: list[str], i: int) -> bool:
    return (
        i + 2 < len(tokens)
        and _CARD_RE.match(tokens[i]) is not None
        and _DATE_RE.match(tokens[i + 1]) is not None
        and _DATE_RE.match(tokens[i + 2]) is not None
    )


def _pdf_lines(page: dict[str, Any]) -> list[_Line]:
    """Split the page's text lines into cells, in content order.

    PyMuPDF joins neighbouring cells on one baseline into a single line when
    they are written one after another, so a line is cut wherever its
    characters leave a gap wider than the font size.
    """
    lines: list[_Line] = []
    for block in page.get("blocks", []):
        for line in block.get("lines", []):
            dx, dy = line["dir"]
            direction = (round(dx, 3), round(dy, 3))
            for span in line["spans"]:
                lines.extend(
                    _cell(run, span["size"], direction)
                    for run in span_runs(span, (dx, dy))
                )
    return [line for line in lines if line.text]


def _cell(
    chars: list[dict[str, Any]], size: float, direction: tuple[float, float]
) -> _Line:
    text = "".join(char["c"] for char in chars).strip()
    x0 = min((char["bbox"][0] for char in chars), default=0.0)
    y0 = min((char["bbox"][1] for char in chars), default=0.0)
    y1 = max((char["bbox"][3] for char in chars), default=0.0)
    return _Line(text, x0, (y0 + y1) / 2, size, direction)


def _export_table(lines: list[_Line]) -> list[dict[str, list[str]]]:
    """Group a page's export lines into rows of named cells.

    Every row starts with its 入账日期, at the row's left edge; a wrapped cell
    spreads around that edge but stays short of the next row's. The last row
    on a page is bounded by the usual row pitch, which keeps the footer totals
    out of it.
    """
    headers = [line for line in lines if line.text in _EXPORT_COLUMNS]
    if "入账日期" not in {line.text for line in headers}:
        return []
    header_x = max(line.x0 for line in headers)

    def column(line: _Line) -> str:
        nearest = min(headers, key=lambda h: abs(h.y_mid - line.y_mid))
        return _EXPORT_COLUMNS[nearest.text]

    body = [(line, column(line)) for line in lines if line.x0 > header_x + _X_SLACK]
    starts = [
        line.x0 for line, col in body if col == "date" and _DATE_RE.match(line.text)
    ]
    if not starts:
        return []
    pitch = min((b - a for a, b in zip(starts, starts[1:])), default=_ROW_PITCH)
    bounds = [*starts[1:], starts[-1] + pitch]

    table: list[dict[str, list[str]]] = [{} for _ in starts]
    for line, col in body:
        for cells, start, stop in zip(table, starts, bounds, strict=True):
            if start - _X_SLACK <= line.x0 < stop - _X_SLACK:
                cells.setdefault(col, []).append(line.text)
                break
    return table
