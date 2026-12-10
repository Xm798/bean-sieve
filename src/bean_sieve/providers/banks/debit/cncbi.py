"""China CITIC Bank International (中信银行国际) debit account statement provider."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, first_page_text, pdf_cells, pdf_text
from ..._tabular import ENGLISH_MONTHS, read_csv_rows, to_decimal
from ...base import BaseProvider
from .._hk_deposit import (
    AmountColumns,
    Block,
    BlockReader,
    Column,
    LineKind,
    block_coverages,
    split_line,
    statement_period,
    with_rows,
)

# Stripped, lowercased header text per column, in Simplified Chinese,
# Traditional Chinese and English.
HEADER_TOKENS: dict[str, set[str]] = {
    "post_date": {"过账日", "過賬日", "post date"},
    "trans_date": {"交易日", "trans.date", "trans date"},
    "description": {"账项资料", "賬項資料", "description"},
    "debit": {"支出", "debit"},
    "credit": {"收入", "credit"},
    "balance": {"结余", "結餘", "balance"},
}

# Balance carry-forward rows, skipped. Entries are lowercase: they are
# matched against description.lower().
BALANCE_MARKERS: tuple[str, ...] = (
    "承上结余",
    "承上結餘",
    "转承结余",
    "轉承結餘",
    "balance brought forward",
    "balance carried forward",
    "b/f balance",
    "c/f balance",
)

# FPS (转数快) references: FI or FO, two more capitals, then 16 or more
# digits (FICT…, FOCB…).
ORDER_ID_PATTERN = re.compile(r"\b(F[IO][A-Z]{2}\d{16,})\b")
DATE_PATTERN = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


# The consolidated statement's first page names neither the bank nor its site,
# so the site is looked for on any page.
_PDF_TITLE = "CONSOLIDATED STATEMENT"
_PDF_SUMMARY = "Your Portfolio Summary"
_PDF_SITE = "www.cncbinternational.com"

_DATE_LABEL = "Statement and"
_PAGE_LABEL = "Page Number"
_ACTIVITIES = "Account Activities"
_DEPOSITS = "Deposits"
# Titles that may follow the deposit accounts; they list no transactions.
_AFTER_DEPOSITS = ("Credit Cards", "Relationship Balance")
_END = "***** END OF STATEMENT *****"
_PRODUCT = "Multi-currencies Statement Savings Account"
_OPENING = "B/F BALANCE"
_CLOSING = "C/F BALANCE"
_SUMMARY = "Transaction Summary"
_HEADER = ["Date", "Transaction Details", "Withdrawal", "Deposit", "Balance"]
_AMOUNT_LABELS = {
    "Withdrawal": Column.WITHDRAWAL,
    "Deposit": Column.DEPOSIT,
    "Balance": Column.BALANCE,
}

_TITLE_SIZE = 10.0
_HEADING_SIZE = 8.0
_SIZE_TOLERANCE = 0.25
# Left of this sit only the OMR / barcode marks some statements print in the
# margin, between body lines too; from this top down only the footer.
_MARGIN_X = 30.0
_FOOTER_TOP = 770.0

_STATEMENT_DATE_RE = re.compile(r"^(\d{1,2}) ([A-Z][a-z]{2}), (\d{4})$")
_PAGE_RE = re.compile(r"^(\d+) of (\d+)$")
_ROW_DATE_RE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_ACCOUNT_RE = re.compile(r"Account No: (\d{3}-\d-\d{8})\b")
_CURRENCY_RE = re.compile(r"CCY : ([A-Z]{3})\b")
# A debit-card row's last detail line ends with the card trade date.
_TRAN_DATE_RE = re.compile(r"\s*TRAN DATE (\S+)$")


def _is_size(cell: PdfCell, size: float) -> bool:
    return abs(cell.size - size) <= _SIZE_TOLERANCE


def _dmy(text: str) -> date | None:
    match = _ROW_DATE_RE.match(text)
    if match is None:
        return None
    try:
        return date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return None


def _statement_day(text: str) -> date | None:
    match = _STATEMENT_DATE_RE.match(text)
    if match is None or match[2] not in ENGLISH_MONTHS:
        return None
    try:
        return date(int(match[3]), ENGLISH_MONTHS[match[2]], int(match[1]))
    except ValueError:
        return None


def _right_of(lines: list[list[PdfCell]], label: str) -> list[str]:
    return [
        line[i + 1].text
        for line in lines
        for i, cell in enumerate(line[:-1])
        if cell.text == label
    ]


class _Reader:
    """Reads the deposit accounts of one consolidated statement, page by page.

    Chinese text is printed in custom-encoded fonts by some producers, so only
    English anchors are read and each block's columns come from its own
    English header line.
    """

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.table = BlockReader(
            file_path, opening_labels=[_OPENING], closing_labels=[_CLOSING]
        )
        self.statement_date: date | None = None
        self.pages: int | None = None
        self.phase = "before"
        self.expect: str | None = None
        self.numbers: dict[str, tuple[str, str]] = {}
        self.account: tuple[str, str] | None = None
        self.block: Block | None = None
        self.columns: AmountColumns | None = None
        self.split = 0.0
        self.date_x1 = 0.0
        self.summarized: set[str] = set()
        self.type_lines: dict[tuple[str, int], int] = {}
        self.page_start = False
        self.page_number = 0

    def error(self, message: str) -> ValueError:
        return self.table.error(message)

    def unexpected(self, line: list[PdfCell]) -> ValueError:
        # Names the line by position: its text may hold account numbers and names.
        return self.error(
            f"unexpected line on page {self.page_number} at y {line[0].top:.0f}"
        )

    def page(self, number: int, cells: list[PdfCell]) -> None:
        if self.pages is not None and number > self.pages:
            return
        self.page_number = number
        lines = cell_lines(
            cell for cell in cells if cell.x0 >= _MARGIN_X and cell.top < _FOOTER_TOP
        )
        header_end = next(
            (
                i
                for i, line in enumerate(lines)
                if any(cell.text == _PAGE_LABEL for cell in line)
            ),
            None,
        )
        if header_end is None:
            raise self.error(f"page {number} has no {_PAGE_LABEL}")
        self.read_header(number, lines[: header_end + 1])
        self.page_start = True
        for line in lines[header_end + 1 :]:
            self.line(line)
            self.page_start = False
            if self.phase == "ended":
                return

    def read_header(self, number: int, header: list[list[PdfCell]]) -> None:
        dates = _right_of(header, _DATE_LABEL)
        day = _statement_day(dates[0]) if len(dates) == 1 else None
        if day is None:
            raise self.error(f"page {number} prints no statement date")
        if self.statement_date is None:
            self.statement_date = day
        elif day != self.statement_date:
            raise self.error(
                f"page {number} statement date {day} differs from {self.statement_date}"
            )
        pages = _right_of(header, _PAGE_LABEL)
        match = _PAGE_RE.match(pages[0]) if len(pages) == 1 else None
        if (
            match is None
            or int(match[1]) != number
            or self.pages not in (None, int(match[2]))
        ):
            raise self.error(f"page {number} is numbered {pages}")
        self.pages = int(match[2])

    def line(self, line: list[PdfCell]) -> None:
        texts = [cell.text for cell in line]
        if self.phase == "ended":
            return
        if self.phase == "before":
            if self.is_title(line) and texts[-1] == _ACTIVITIES:
                self.phase = "category"
            return
        if self.phase == "category":
            if not (self.is_title(line) and texts[-1] == _DEPOSITS):
                raise self.error(
                    f"{_ACTIVITIES} lists another category, not {_DEPOSITS}"
                )
            self.phase = "deposits"
            return

        if self.expect == "product":
            if len(line) != 1 or not _is_size(line[0], _HEADING_SIZE):
                raise self.unexpected(line)
            if texts[0] != _PRODUCT:
                raise self.error(f"unsupported product {texts[0]!r}")
            self.expect = "account"
            return
        if self.expect == "account":
            self.account_line(line)
            self.expect = "chinese header"
            return
        if self.expect == "chinese header":
            self.expect = "header"
            return
        if self.expect == "header":
            self.header(line)
            self.expect = None
            return

        if self.block is None or self.block.key in self.summarized:
            if _END in texts or self.is_title(line):
                self.end(texts)
                return
            if len(line) == 1 and _is_size(line[0], _HEADING_SIZE):
                self.expect = "product"
                return
            raise self.unexpected(line)
        # A block broken by a page may repeat its account line and column
        # headers at the top of the next page.
        if (
            self.page_start
            and self.block.closing is None
            and _ACCOUNT_RE.search(" ".join(texts))
        ):
            self.account_line(line, resume=True)
            self.expect = "chinese header"
            return
        self.table_line(line)

    @staticmethod
    def is_title(line: list[PdfCell]) -> bool:
        return all(_is_size(cell, _TITLE_SIZE) for cell in line)

    def end(self, texts: list[str]) -> None:
        if _END not in texts and texts[-1] not in _AFTER_DEPOSITS:
            raise self.error(f"unsupported category {texts[-1]!r}")
        if self.block is None:
            raise self.error(f"no account under {_DEPOSITS}")
        self.phase = "ended"

    def account_line(self, line: list[PdfCell], *, resume: bool = False) -> None:
        joined = " ".join(cell.text for cell in line)
        number = _ACCOUNT_RE.search(joined)
        currency = _CURRENCY_RE.search(joined)
        if number is None or currency is None:
            raise self.error(f"unreadable account line on page {self.page_number}")
        key = re.sub(r"\D", "", number[1])[-4:]
        if resume and self.block is not None and key != self.block.key:
            raise self.error(
                f"account {key} begins before block {self.block.key} closes"
            )
        # Rows and coverages are keyed by the account alone, so each key holds
        # one account number in one currency.
        known, known_currency = self.numbers.setdefault(key, (number[1], currency[1]))
        if known != number[1]:
            raise self.error(f"two account numbers share the key {key}")
        if known_currency != currency[1]:
            raise self.error(
                f"block {key!r} printed in {known_currency} and {currency[1]}"
            )
        self.block = self.table.enter(key, currency[1])

    def header(self, line: list[PdfCell]) -> None:
        texts = [cell.text for cell in line]
        columns = AmountColumns.from_header(line, _AMOUNT_LABELS)
        if texts != _HEADER or columns is None:
            raise self.error(f"unreadable column header on page {self.page_number}")
        self.columns = columns
        details = line[1]
        self.split = (details.x0 + details.x1) / 2
        self.date_x1 = line[0].x1

    def table_line(self, line: list[PdfCell]) -> None:
        block, columns = self.block, self.columns
        if block is None or columns is None:
            raise self.unexpected(line)
        parts = split_line(line, columns, self.file_path)
        text = parts.text
        if any(cell.text == _SUMMARY for cell in text):
            self.summary(block, parts.amounts)
            return
        if text and text[0].x0 < self.date_x1 and _ROW_DATE_RE.match(text[0].text):
            self.dated_line(block, text, parts.amounts)
            return
        if not text or text[0].x0 < self.date_x1:
            raise self.unexpected(line)
        description = " ".join(cell.text for cell in text)
        self.table.add(block, None, description, parts.amounts)
        if text[0].x0 >= self.split:
            row = (block.key, len(block.rows) - 1)
            if self.type_lines[row] != len(block.rows[-1].descriptions) - 1:
                raise self.error(
                    f"{block.key}: transaction type line after a detail line"
                    f" on page {self.page_number}"
                )
            self.type_lines[row] += 1

    def dated_line(
        self, block: Block, text: list[PdfCell], amounts: dict[Column, Decimal]
    ) -> None:
        day = _dmy(text[0].text)
        if day is None:
            raise self.error(f"unreadable date {text[0].text!r}")
        description = " ".join(cell.text for cell in text[1:] if cell.x0 >= self.split)
        if not description:
            raise self.error(f"row of {day} has no transaction type")
        kind = self.table.kind(description)
        if block.opening is None and kind is not LineKind.OPENING:
            raise self.error(f"{block.key} has no {_OPENING} row")
        if kind is LineKind.ROW and Column.BALANCE not in amounts:
            raise self.error(f"row of {day} prints no balance")
        self.table.add(block, day, description, amounts)
        if kind is LineKind.ROW:
            self.type_lines[(block.key, len(block.rows) - 1)] = 1

    def summary(self, block: Block, amounts: dict[Column, Decimal]) -> None:
        if block.closing is None:
            raise self.error(f"{block.key}: {_SUMMARY} before the {_CLOSING} row")
        if set(amounts) != {Column.WITHDRAWAL, Column.DEPOSIT}:
            raise self.error(f"{block.key}: {_SUMMARY} needs both totals")
        withdrawn = sum((r.amount for r in block.rows if r.amount > 0), Decimal(0))
        deposited = sum((-r.amount for r in block.rows if r.amount < 0), Decimal(0))
        if (amounts[Column.WITHDRAWAL], amounts[Column.DEPOSIT]) != (
            withdrawn,
            deposited,
        ):
            raise self.error(
                f"{block.key}: {_SUMMARY} prints {amounts[Column.WITHDRAWAL]} /"
                f" {amounts[Column.DEPOSIT]}, the rows add up to {withdrawn} /"
                f" {deposited}"
            )
        self.summarized.add(block.key)


def _read_blocks(
    file_path: Path,
) -> tuple[list[Block], dict[tuple[str, int], int], date]:
    reader = _Reader(file_path)
    for number, cells in enumerate(pdf_cells(file_path), start=1):
        reader.page(number, cells)
    if reader.statement_date is None:
        raise reader.error("no pages")
    if reader.phase == "before":
        raise reader.error(f"no {_ACTIVITIES} section")
    if reader.phase != "ended":
        raise reader.error(f"the {_DEPOSITS} part never ends")
    for block in reader.table.blocks:
        if block.closing is None:
            raise reader.error(f"{block.key} has no {_CLOSING} row")
        if block.closing[0] != reader.statement_date:
            raise reader.error(
                f"{block.key} {_CLOSING} dated {block.closing[0]},"
                f" the statement {reader.statement_date}"
            )
        if block.key not in reader.summarized:
            raise reader.error(f"{block.key} has no {_SUMMARY}")
    return reader.table.blocks, reader.type_lines, reader.statement_date


@register_provider
class CNCBIDebitProvider(BaseProvider):
    """
    Provider for CITIC Bank International (中信银行国际) Hong Kong debit
    accounts: the CSV exported from online banking and the monthly
    CONSOLIDATED STATEMENT (PDF).

    Source: https://ibanking.cncbinternational.com/

    CSV format:
    - One of three header variants (Simplified / Traditional Chinese / English):
        过账日,交易日,账项资料,支出,收入,结余
        過賬日,交易日,賬項資料,支出,收入,結餘
        Post Date,Trans.Date,Description,Debit,Credit,Balance
    - Date format: DD/MM/YYYY
    - Amount: Debit (支出) is expense (positive), Credit (收入) is income (negative)
    - "承上结余" / "转承结余" rows are balance carry-forwards and are skipped
    - Currency: always HKD; rows carry no account key

    PDF format:
    - Page header with the statement date (``D Mon, YYYY``) and ``n of m``
    - Account Activities / Deposits lists one block per account number, each
      in one currency: product heading, account line (``Account No:``,
      ``CCY :``), a Chinese and an English column header (Date | Transaction
      Details | Withdrawal | Deposit | Balance), a B/F BALANCE row dated the
      period's first day, rows oldest first with wrapped type and detail
      lines, a C/F BALANCE row on the statement date and a Transaction
      Summary of both columns
    - Rows are keyed by the account number's last four digits; Chinese text
      is dropped, as some producers print it in custom-encoded fonts
    """

    provider_id = "cncbi_debit"
    provider_name = "中信银行（国际）"
    supported_formats = [".csv", ".pdf"]
    unkeyed_rows_share_account = True
    coverage_priority = ("statement",)
    filename_keywords = ["CNCBI", "cncbi"]
    content_keywords = [
        "过账日,交易日,账项资料",
        "過賬日,交易日,賬項資料",
        "Post Date,Trans.Date,Description",
    ]

    def __init__(self) -> None:
        super().__init__()
        self._coverages: dict[Path, list[Coverage]] = {}

    @classmethod
    def _match_filename(cls, file_path: Path) -> bool:
        # The bank's credit card statements share the file-name token, so a
        # PDF is recognised by its content only.
        if file_path.suffix.lower() == ".pdf":
            return False
        return super()._match_filename(file_path)

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".pdf":
            return super()._match_content(file_path)
        try:
            first = first_page_text(file_path)
            return (
                _PDF_TITLE in first
                and _PDF_SUMMARY in first
                and _PDF_SITE in pdf_text(file_path)
            )
        except Exception:
            return False

    def parse(self, file_path: Path) -> list[Transaction]:
        if file_path.suffix.lower() == ".pdf":
            return self._parse_pdf(file_path)
        rows = read_csv_rows(file_path, strip_cells=False)
        if not rows:
            return []

        col_map = self._find_columns(rows[0])
        if col_map is None:
            raise ValueError(f"Cannot identify CNCBI header in {file_path}")

        transactions: list[Transaction] = []
        for row_num, row in enumerate(rows[1:], start=2):
            txn = self._parse_row(row, row_num, col_map, file_path)
            if txn:
                transactions.append(txn)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover a PDF's period for each account block, quiet ones included.

        A CSV covers nothing. Requires parse() of a PDF on this provider:
        reads the blocks it kept.
        """
        if file_path.suffix.lower() != ".pdf":
            return []
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return with_rows(self._coverages[file_path], transactions)

    def _parse_pdf(self, file_path: Path) -> list[Transaction]:
        blocks, type_lines, statement_date = _read_blocks(file_path)
        period = statement_period(
            blocks, statement_date, file_path, opening_in_period=True
        )
        transactions: list[Transaction] = []
        for block in blocks:
            for index, row in enumerate(block.rows):
                split = type_lines[(block.key, index)]
                kind = " ".join(row.descriptions[:split])
                details, trade_day = self._card_details(
                    row.descriptions[split:], row.day, file_path
                )
                detail = " ".join(details)
                order_id = self._extract_order_id(detail)
                transactions.append(
                    Transaction(
                        date=trade_day or row.day,
                        post_date=row.day,
                        amount=row.amount,
                        currency=block.currency,
                        description=" ".join([kind, *details]),
                        payee=self._extract_payee(detail, order_id),
                        order_id=order_id,
                        card_last4=block.key,
                        provider=self.provider_id,
                        source_file=file_path,
                        metadata={
                            "transaction_type": kind,
                            "balance": str(row.balance),
                        },
                    )
                )
        transactions.sort(key=lambda txn: txn.booked_date)
        for line, txn in enumerate(transactions, start=1):
            txn.source_line = line
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = block_coverages(blocks, period)
        return transactions

    @staticmethod
    def _card_details(
        lines: list[str], row_day: date, file_path: Path
    ) -> tuple[list[str], date | None]:
        """The detail lines without the card trade date, and that date."""
        details: list[str] = []
        trade_days: list[date] = []
        for line in lines:
            if match := _TRAN_DATE_RE.search(line):
                trade_day = _dmy(match[1])
                if trade_day is None:
                    raise ValueError(
                        f"{file_path}: unreadable card date on the row of {row_day}"
                    )
                if trade_day > row_day:
                    raise ValueError(
                        f"{file_path}: card date {trade_day} after the row date"
                        f" {row_day}"
                    )
                trade_days.append(trade_day)
                line = line[: match.start()]
            if line.strip():
                details.append(line.strip())
        if len(trade_days) > 1:
            raise ValueError(f"{file_path}: several card dates on the row of {row_day}")
        return details, trade_days[0] if trade_days else None

    @staticmethod
    def _find_columns(header_row: list[str]) -> dict[str, int] | None:
        normalized = [c.strip().lower() for c in header_row]
        col_map: dict[str, int] = {}
        for purpose, tokens in HEADER_TOKENS.items():
            for idx, cell in enumerate(normalized):
                if cell in tokens:
                    col_map[purpose] = idx
                    break
        required = {"trans_date", "description", "debit", "credit"}
        if not required.issubset(col_map):
            return None
        return col_map

    def _parse_row(
        self,
        row: list[str],
        row_num: int,
        col_map: dict[str, int],
        file_path: Path,
    ) -> Transaction | None:
        def cell(key: str) -> str:
            idx = col_map.get(key)
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        date_str = cell("trans_date")
        description = cell("description")
        if not date_str or not description:
            return None

        desc_lower = description.lower()
        if any(marker in desc_lower for marker in BALANCE_MARKERS):
            return None

        tx_date = self._parse_date(date_str)
        if tx_date is None:
            return None

        amount = self._parse_amount(cell("debit"), cell("credit"))
        if amount is None:
            return None

        post_date_str = cell("post_date")
        post_date = self._parse_date(post_date_str) if post_date_str else None

        order_id = self._extract_order_id(description)
        payee = self._extract_payee(description, order_id)

        metadata: dict[str, str] = {}
        balance = cell("balance")
        if balance:
            metadata["balance"] = balance

        return Transaction(
            date=tx_date,
            post_date=post_date,
            amount=amount,
            currency="HKD",
            description=description,
            payee=payee,
            order_id=order_id,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata=metadata,
        )

    @staticmethod
    def _parse_date(date_str: str) -> date | None:
        match = DATE_PATTERN.match(date_str)
        if not match:
            return None
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None

    @staticmethod
    def _parse_amount(debit_str: str, credit_str: str) -> Decimal | None:
        debit = to_decimal(debit_str)
        if debit is not None:
            return debit
        credit = to_decimal(credit_str)
        if credit is not None:
            return -credit
        return None

    @staticmethod
    def _extract_order_id(description: str) -> str | None:
        match = ORDER_ID_PATTERN.search(description)
        return match.group(1) if match else None

    @staticmethod
    def _extract_payee(description: str, order_id: str | None) -> str | None:
        """For FPS entries, the text after the reference code is the counterparty."""
        if not order_id:
            return None
        tail = description.split(order_id, 1)[-1].strip()
        tail = tail.lstrip("-").strip()
        return tail or None
