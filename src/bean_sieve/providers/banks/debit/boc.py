"""Bank of China (中国银行) debit card statement provider."""

from __future__ import annotations

import csv
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, join_wrapped, pdf_cells
from ..._tabular import (
    currency_code,
    find_header_line,
    join_description,
    read_text_lines,
    to_decimal,
)
from ...base import BaseProvider

logger = logging.getLogger(__name__)

_CSV_KEYWORD = "业务摘要"
_PDF_TITLE = "中国银行交易流水明细清单"
# Column label and field of the PDF's table, in printed order.
_PDF_COLUMNS = {
    "记账日期": "date",
    "记账时间": "time",
    "币别": "currency",
    "金额": "amount",
    "余额": "balance",
    "交易名称": "summary",
    "渠道": "channel",
    "网点名称": "branch",
    "附言": "remarks",
    "对方账户名": "counterparty",
    "对方卡号/账号": "counterparty_account",
    "对方开户行": "counterparty_bank",
}
_PDF_FIELDS = tuple(_PDF_COLUMNS.values())
_NUMBER = r"\d{1,3}(?:,\d{3})*\.\d{2}"
# Searched in the page's header lines joined by spaces: the PDF cuts them into
# cells at uneven places and mixes half- and full-width colons.
_PDF_HEADER_RES = {
    "range": re.compile(
        r"交易区间[:：]\s*(\d{4}-\d{2}-\d{2})\s*至\s*(\d{4}-\d{2}-\d{2})"
    ),
    "pages": re.compile(r"页数[:：]\s*(\d+)\s*/\s*(\d+)"),
    "card": re.compile(r"借记卡号[:：]\s*(\d+)"),
    "debit": re.compile(rf"借方发生数[:：]\s*({_NUMBER})"),
    "credit": re.compile(rf"贷方发生数[:：]\s*({_NUMBER})"),
    "count": re.compile(r"行数[:：]\s*(\d+)"),
    "account": re.compile(r"(?:^|\s)账号[:：]\s*(\d+)"),
    "direction_filter": re.compile(r"按收支筛选[:：]\s*(\S+)"),
    "currency_filter": re.compile(r"按币种筛选[:：]\s*(\S+)"),
    "printed": re.compile(r"打印时间[:：]\s*(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})"),
}
# Header fields every page prints alike.
_PDF_SHARED_FIELDS = ("range", "card", "account", "printed")
_PDF_FOOTER_RE = re.compile(r"第\s*(\d+)\s*页\s*/\s*共\s*(\d+)\s*页")
_PDF_NOTICE = "温馨提示"
_PDF_END_RE = re.compile(r"^-+END-+$")
# The PDF fills an empty cell with dashes; the CSV prints a single "-".
_PLACEHOLDER_RE = re.compile(r"^-+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_AMOUNT_RE = re.compile(rf"^-?{_NUMBER}$")
_BALANCE_RE = re.compile(rf"^{_NUMBER}$")
# A wrapped cell's later lines start at or right of its first line, give or take.
_WRAP_SLACK = 1.0
# The CSV keeps the first and last four characters of a counterparty account.
_MASK_KEEP = 4

_Reject = Callable[[str], ValueError]


@register_provider
class BOCDebitProvider(BaseProvider):
    """
    Two sources list one card's rows, newest first, without a card number on
    the rows:
    - The online-banking download (https://ebsnew.boc.cn/boc15/login.html),
      UTF-16 LE with a BOM, tab-separated: 交易日期 (date only), 业务摘要,
      对方账户名称, 对方账户账号 (masked), 币种, 钞/汇, 收入金额, 支出金额,
      余额, 交易渠道, 网点名称, 附言, in any currency. It prints no range, so
      it covers the span of its rows.
    - The 交易流水明细清单 PDF: the queried 交易区间 and per-page totals above
      a table of 记账日期, 记账时间, 币别, signed 金额, 余额, 交易名称, 渠道,
      网点名称, 附言, 对方账户名, 对方卡号/账号 (unmasked), 对方开户行, with
      dashes in every empty cell. parse() checks the totals, page numbers and
      running balance, and maps each row onto the download's cells, so a row
      both sources list yields the same transaction.
    """

    provider_id = "boc_debit"
    provider_name = "中国银行借记卡"
    supported_formats = [".csv", ".pdf"]
    filename_keywords = ["中国银行"]
    content_keywords = [_CSV_KEYWORD, _PDF_TITLE]
    per_card_statement = True  # BOC exports one statement per card
    unkeyed_rows_share_account = True
    # The PDF prints its range and checks its own totals; a download's span
    # only reaches its first and last rows.
    coverage_priority = ("history", "export")

    COLUMN_NAMES: dict[str, str] = {
        "tx_date": "交易日期",
        "summary": "业务摘要",
        "counterparty": "对方账户名称",
        "counterparty_account": "对方账户账号",
        "currency": "币种",
        "cash_remit": "钞/汇",
        "income": "收入金额",
        "expense": "支出金额",
        "balance": "余额",
        "channel": "交易渠道",
        "remarks": "附言",
    }
    HEADER_KEYWORDS = ("业务摘要", "收入金额", "支出金额")

    # BOC spells the yuan out in full.
    CURRENCY_ALIASES: dict[str, str] = {"人民币元": "CNY"}

    def __init__(self) -> None:
        super().__init__()
        # The range each PDF printed; coverage() needs it for a file whose
        # rows were all dropped.
        self._histories: dict[Path, tuple[date, date]] = {}

    @classmethod
    def _match_filename(cls, file_path: Path) -> bool:
        # The bank's name in a file name also fits boc_credit's statement, so
        # this provider recognises its PDF by the title only.
        if file_path.suffix.lower() == ".pdf":
            return False
        return super()._match_filename(file_path)

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        # 业务摘要 is a generic column label, so a PDF must carry the title.
        try:
            if file_path.suffix.lower() == ".pdf":
                return _PDF_TITLE in cls._read_pdf_first_page(file_path)
            head = cls._read_file_header(file_path, cls.CONTENT_HEADER_CHARS)
            return _CSV_KEYWORD in head
        except Exception:
            return False

    def parse(self, file_path: Path) -> list[Transaction]:
        if file_path.suffix.lower() == ".pdf":
            return self._parse_pdf(file_path)
        lines = read_text_lines(file_path)
        header_idx = find_header_line(lines, self.HEADER_KEYWORDS, 10)
        if header_idx is None:
            logger.warning("Cannot find header row in %s", file_path)
            return []

        reader = csv.reader(lines[header_idx:], delimiter="\t")
        header = [c.strip() for c in next(reader)]
        columns = self._locate_columns(header)
        if columns is None:
            logger.warning("Unrecognised header columns in %s", file_path)
            return []

        transactions: list[Transaction] = []
        for row_num, row in enumerate(reader, header_idx + 2):
            stripped = [c.strip() for c in row]
            if len(stripped) < len(header):
                continue
            fields = {key: stripped[i] for key, i in columns.items()}
            txn = self._parse_row(fields, row_num, file_path)
            if txn:
                transactions.append(txn)

        # The download lists rows newest first and has no time column, so the
        # reversal is what keeps same-date rows in booking order for the
        # balance directive.
        transactions.reverse()
        self.assign_statement_periods(transactions)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the PDF's printed range, a download's span of rows.

        Rows carry no card, so both are keyed "" and compete with each other.
        Both are arbitrary-range exports, so the one losing an overlap keeps
        its rows outside the winner's span. A PDF requires parse() to have
        read it on this instance.
        """
        if file_path.suffix.lower() != ".pdf":
            return self.cycle_coverages(
                transactions, source="export", clip=True, uncycled_span=True
            )
        if file_path not in self._histories:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        period = self._histories[file_path]
        return [Coverage("", *period, rows=transactions, source="history", clip=True)]

    def _locate_columns(self, header: list[str]) -> dict[str, int] | None:
        """Map each field to its column index; None when a column is missing."""
        if not all(name in header for name in self.COLUMN_NAMES.values()):
            return None
        return {key: header.index(name) for key, name in self.COLUMN_NAMES.items()}

    def _parse_row(
        self,
        row: dict[str, str],
        row_num: int,
        file_path: Path,
    ) -> Transaction | None:
        tx_date = self._parse_date(row["tx_date"])
        if tx_date is None:
            return None
        return self._build_transaction(tx_date, row, row_num, file_path)

    def _build_transaction(
        self,
        tx_date: date,
        row: dict[str, str],
        row_num: int,
        file_path: Path,
    ) -> Transaction | None:
        name = row["currency"]
        currency = self.CURRENCY_ALIASES.get(name) or currency_code(name) or name

        amount = self._parse_amount(row)
        if amount is None:
            return None

        summary = row["summary"]
        counterparty = row["counterparty"]
        description = self._build_description(summary, row["remarks"])

        metadata: dict[str, str] = {"summary": summary}
        for key in ("counterparty_account", "balance", "cash_remit", "channel"):
            if row[key]:
                metadata[key] = row[key]

        return Transaction(
            date=tx_date,
            amount=amount,
            currency=currency,
            description=description,
            payee=counterparty or None,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata=metadata,
        )

    @staticmethod
    def _parse_date(value: str) -> date | None:
        """Parse 'YYYY/MM/DD'."""
        try:
            year, month, day = value.split("/")
            return date(int(year), int(month), int(day))
        except ValueError:
            return None

    def _parse_amount(self, row: dict[str, str]) -> Decimal | None:
        expense = to_decimal(row["expense"])
        income = to_decimal(row["income"])

        if expense is not None and income is not None:
            logger.warning(
                "Row has both expense (%s) and income (%s), using expense",
                expense,
                income,
            )

        if expense is not None:
            return expense
        if income is not None:
            return -income
        return None

    @staticmethod
    def _build_description(summary: str, remarks: str) -> str:
        if remarks.startswith("--"):
            remarks = remarks[2:]
        return join_description(summary, remarks)

    def _parse_pdf(self, file_path: Path) -> list[Transaction]:
        """Read the PDF's rows, oldest first, after checking every page.

        A zero-amount row yields no transaction, as in the download, but
        counts towards the page totals and the running balance.
        """

        def reject(reason: str) -> ValueError:
            return ValueError(f"Unrecognised BOC debit PDF {file_path}: {reason}")

        pages = pdf_cells(file_path)
        if not pages:
            raise reject("no pages")
        headers: list[dict[str, tuple[str, ...]]] = []
        rows: list[_PdfRow] = []
        for number, cells in enumerate(pages, start=1):
            header, page_rows = _pdf_page(cells, number, len(pages), reject)
            for key in _PDF_SHARED_FIELDS:
                if headers and header[key] != headers[0][key]:
                    raise reject(f"page {number} prints another {key}")
            headers.append(header)
            rows += page_rows
        try:
            start, end = (date.fromisoformat(d) for d in headers[0]["range"])
        except ValueError as err:
            raise reject(
                f"page 1 prints an invalid range {headers[0]['range']}"
            ) from err
        _check_pdf_rows(rows, (start, end), reject)

        self._histories[file_path] = (start, end)
        transactions = [
            txn
            for index, row in enumerate(rows, start=1)
            if (
                txn := self._build_transaction(
                    row.date, row.csv_cells(), index, file_path
                )
            )
        ]
        transactions.reverse()
        self.assign_statement_periods(transactions, (start, end))
        return transactions


@dataclass(frozen=True)
class _PdfRow:
    page: int
    date: date
    time: time
    # Signed as printed: negative for an outflow.
    amount: Decimal
    balance: Decimal
    cells: dict[str, str]

    def csv_cells(self) -> dict[str, str]:
        """The cells the download prints for this row.

        The download prints "-" for an empty cell and for the 渠道 the PDF
        calls 其他, and masks the counterparty account.
        """
        cells = {
            field: "-" if _PLACEHOLDER_RE.match(text) else text
            for field, text in self.cells.items()
        }
        account = cells["counterparty_account"]
        if len(account) > 2 * _MASK_KEEP:
            hidden = "*" * (len(account) - 2 * _MASK_KEEP)
            account = account[:_MASK_KEEP] + hidden + account[-_MASK_KEEP:]
        amount = cells["amount"]
        outflow = amount.startswith("-")
        return {
            "summary": cells["summary"],
            "counterparty": cells["counterparty"],
            "counterparty_account": account,
            "currency": cells["currency"],
            "cash_remit": "-",
            "income": "" if outflow else amount,
            "expense": amount[1:] if outflow else "",
            "balance": cells["balance"],
            "channel": "-" if cells["channel"] == "其他" else cells["channel"],
            "remarks": cells["remarks"],
        }


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _pdf_page(
    cells: list[PdfCell], number: int, page_count: int, reject: _Reject
) -> tuple[dict[str, tuple[str, ...]], list[_PdfRow]]:
    """Read a page's header and rows, and check them against its totals."""

    def fail(reason: str) -> ValueError:
        return reject(f"page {number} {reason}")

    lines = cell_lines(cells)
    if not lines or [cell.text for cell in lines[0]] != [_PDF_TITLE]:
        raise fail("has no title line")
    labels = [
        i
        for i, line in enumerate(lines)
        if [cell.text for cell in line] == list(_PDF_COLUMNS)
    ]
    if len(labels) != 1:
        raise fail(f"has {len(labels)} column label lines")
    [label] = labels
    ends = [
        i
        for i, line in enumerate(lines)
        if i > label and len(line) == 1 and _PDF_END_RE.match(line[0].text)
    ]
    if len(ends) != 1:
        raise fail(f"has {len(ends)} END lines")
    [end] = ends

    header_text = " ".join(cell.text for line in lines[1:label] for cell in line)
    header: dict[str, tuple[str, ...]] = {}
    for key, pattern in _PDF_HEADER_RES.items():
        match = pattern.search(header_text)
        if match is None:
            raise fail(f"header lacks {key}")
        header[key] = match.groups()
    for key in ("direction_filter", "currency_filter"):
        if header[key] != ("全部",):
            raise fail(f"is filtered: {key} {header[key][0]}")
    if header["pages"] != (str(number), str(page_count)):
        raise fail(f"header prints page {'/'.join(header['pages'])}")

    footers = []
    for line in lines[end + 1 :]:
        text = " ".join(cell.text for cell in line)
        if match := _PDF_FOOTER_RE.fullmatch(text):
            footers.append(match.groups())
        elif not text.startswith(_PDF_NOTICE):
            raise fail(f"has unexpected text after END at y={line[0].top:.1f}")
    if footers != [(str(number), str(page_count))]:
        raise fail(f"footer prints pages {footers}")

    rows = _pdf_rows(lines[label + 1 : end], number, fail)
    debit = sum((-row.amount for row in rows if row.amount < 0), Decimal(0))
    credit = sum((row.amount for row in rows if row.amount > 0), Decimal(0))
    checks = [
        ("行数", int(header["count"][0]), len(rows)),
        ("借方发生数", _decimal(header["debit"][0]), debit),
        ("贷方发生数", _decimal(header["credit"][0]), credit),
    ]
    for name, printed, actual in checks:
        if printed != actual:
            raise fail(f"{name} is {printed}, rows give {actual}")
    return header, rows


def _pdf_rows(lines: list[list[PdfCell]], page: int, fail: _Reject) -> list[_PdfRow]:
    """Assemble the table body's lines into rows.

    A line starting with a date opens a row; any other line continues the
    row above, each cell joining the column whose first line starts nearest
    to its left.
    """
    anchors: list[list[PdfCell]] = []
    parts: list[dict[str, list[str]]] = []
    for line in lines:
        if _DATE_RE.match(line[0].text):
            if len(line) != len(_PDF_FIELDS):
                raise fail(f"row {line[0].text} has {len(line)} cells")
            anchors.append(line)
            parts.append({f: [cell.text] for f, cell in zip(_PDF_FIELDS, line)})
            continue
        if not anchors:
            raise fail(f"has text before its first row at y={line[0].top:.1f}")
        for cell in line:
            columns = [
                field
                for field, first in zip(_PDF_FIELDS, anchors[-1])
                if first.x0 <= cell.x0 + _WRAP_SLACK
            ]
            if not columns:
                raise fail(f"has text left of its row at y={cell.top:.1f}")
            parts[-1][columns[-1]].append(cell.text)
    return [
        _pdf_row({f: join_wrapped(texts) for f, texts in fields.items()}, page, fail)
        for fields in parts
    ]


def _pdf_row(cells: dict[str, str], page: int, fail: _Reject) -> _PdfRow:
    where = f"row {cells['date']} {cells['time']}"
    checks = [
        ("date", _DATE_RE),
        ("time", _TIME_RE),
        ("amount", _AMOUNT_RE),
        ("balance", _BALANCE_RE),
    ]
    for field, pattern in checks:
        if not pattern.match(cells[field]):
            raise fail(f"{where} has a malformed {field}: {cells[field]!r}")
    # The download names the cash/remit kind of a foreign-currency row, which
    # the PDF lacks, and only 人民币 rows were ever seen in the PDF.
    if cells["currency"] != "人民币":
        raise fail(f"{where} is in {cells['currency']}")
    try:
        row_date = date.fromisoformat(cells["date"])
        row_time = time.fromisoformat(cells["time"])
    except ValueError as err:
        raise fail(f"{where} has an invalid date or time") from err
    return _PdfRow(
        page=page,
        date=row_date,
        time=row_time,
        amount=_decimal(cells["amount"]),
        balance=_decimal(cells["balance"]),
        cells=cells,
    )


def _check_pdf_rows(
    rows: list[_PdfRow], period: tuple[date, date], reject: _Reject
) -> None:
    """Check printed rows across pages: in range, newest first, balance carried.

    The oldest row's prior balance is not printed, so it is checked only as
    the base of the row above it.
    """
    start, end = period
    for row, older in zip(rows, [*rows[1:], None]):
        where = f"page {row.page} row {row.date} {row.time}"
        if not start <= row.date <= end:
            raise reject(f"{where} lies outside {start} — {end}")
        if older and (row.date, row.time) < (older.date, older.time):
            raise reject(f"{where} is older than the row printed after it")
    for row, older in zip(rows, rows[1:]):
        if older.balance + row.amount != row.balance:
            raise reject(
                f"page {row.page} row {row.date} {row.time} balance {row.balance} "
                f"does not follow {older.balance} by {row.amount}"
            )
