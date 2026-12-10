"""SoFi Bank (US) Checking and Savings monthly statement provider."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import first_page_text, pdf_page_lines
from ...base import BaseProvider

logger = logging.getLogger(__name__)

# The footer alone also sits on other SoFi Bank documents; the statement and
# table titles pin it to the monthly account statement.
_FOOTER_PREFIX = "SoFi Checking and Savings accounts are offered through"
_MARKERS = (
    f"{_FOOTER_PREFIX} SoFi Bank",
    "Monthly Statement Period",
    "Transaction Details",
)
_HEADER_LABELS = ["Primary Account Holder", "Address", "Account Number"]
_TABLE_HEADER = ["DATE", "TYPE", "DESCRIPTION", "AMOUNT", "BALANCE"]
_CONTACT = ["Contact Information"]
_LEGAL = ["Important Information"]
_INTEREST_TYPE = "Interest Earned"

_DATE = r"[A-Z][a-z]{2} \d{1,2}, \d{4}"
_PERIOD_RE = re.compile(rf"^({_DATE}) - ({_DATE})$")
_DATE_RE = re.compile(rf"^{_DATE}$")
_TITLE_RE = re.compile(r"^(Checking|Savings) Account - (\d{4})$")
_ACCOUNT_NUMBER_RE = re.compile(r"^\d{4,}$")
_AMOUNT_RE = re.compile(r"^(-?)\$(\d{1,3}(?:,\d{3})*\.\d{2})$")
_ID_RE = re.compile(r"^Transaction ID: (\d+-\d+)$")


def _amount(text: str) -> Decimal | None:
    match = _AMOUNT_RE.match(text)
    if not match:
        return None
    sign, digits = match.groups()
    return Decimal(sign + digits.replace(",", ""))


@dataclass
class _Row:
    day: date
    kind: str
    description: str
    amount: Decimal
    balance: Decimal
    transaction_id: str


@dataclass
class _Block:
    """One account's statement: its header, summary and rows."""

    title: list[str]
    suffix: str
    period: tuple[date, date]
    opening: Decimal
    closing: Decimal
    interest: Decimal
    rows: list[_Row] = field(default_factory=list)


class _Reader:
    """Reads one file's pages; every layout error names the file."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path

    def error(self, message: str) -> ValueError:
        return ValueError(f"{self.file_path}: {message}")

    def day(self, text: str) -> date:
        try:
            return datetime.strptime(text, "%b %d, %Y").date()
        except ValueError:
            raise self.error(f"unreadable date {text!r}") from None

    def amount(self, text: str, what: str) -> Decimal:
        value = _amount(text)
        if value is None:
            raise self.error(f"unreadable {what} {text!r}")
        return value

    def value_after(self, lines: list[list[str]], label: str) -> list[str]:
        """The value line printed under the label line holding ``label``."""
        for i, line in enumerate(lines[:-1]):
            if label in line:
                return lines[i + 1]
        raise self.error(f"no {label!r} in the account summary")

    def first_page(self, lines: list[list[str]]) -> _Block:
        if len(lines) < 2 or not lines[1]:
            raise self.error("no account number under the statement header")
        number = lines[1][-1]
        if not _ACCOUNT_NUMBER_RE.match(number):
            raise self.error(f"unreadable account number {number!r}")

        titles = [i for i, line in enumerate(lines) if _is_title(line)]
        header = [i for i, line in enumerate(lines) if line == _TABLE_HEADER]
        if len(header) != 1:
            raise self.error("expected one transaction table header per account")
        if len(titles) != 2 or titles[1] != header[0] - 1:
            raise self.error("account title outside the summary and table")
        title = lines[titles[0]]
        if lines[titles[1]] != title:
            raise self.error(f"table title {lines[titles[1]]} differs from {title}")
        suffix = title[0][-4:]
        if number[-4:] != suffix:
            raise self.error(f"{title[0]!r} differs from account number ending")

        periods = [
            match
            for line in lines[: titles[0]]
            if line and (match := _PERIOD_RE.match(line[-1]))
        ]
        if len(periods) != 1:
            raise self.error("no statement period in the header")
        start, end = (self.day(g) for g in periods[0].groups())
        if start > end:
            raise self.error(f"statement period ends before it starts: {periods[0][0]}")

        summary = lines[titles[0] : titles[1]]
        current = self.value_after(summary, "Current Balance")
        beginning = self.value_after(summary, "Beginning Balance")
        if len(current) < 2 or not beginning:
            raise self.error("account summary values missing")
        block = _Block(
            title=title,
            suffix=suffix,
            period=(start, end),
            opening=self.amount(beginning[0], "beginning balance"),
            closing=self.amount(current[0], "current balance"),
            interest=self.amount(current[1], "monthly interest paid"),
        )

        table = lines[header[0] + 1 :]
        if _CONTACT not in table:
            raise self.error("transaction table not closed by Contact Information")
        block.rows.extend(self.rows(table[: table.index(_CONTACT)]))
        return block

    def continuation(self, lines: list[list[str]], block: _Block) -> None:
        if not lines[-1] or not lines[-1][0].startswith(_FOOTER_PREFIX):
            raise self.error(f"continuation page of {block.title[0]!r} has no footer")
        block.rows.extend(self.rows(lines[1:-1]))

    def rows(self, lines: list[list[str]]) -> list[_Row]:
        """Rows of one table region: each a 5-cell line, then its id line."""
        rows: list[_Row] = []
        for i in range(0, len(lines), 2):
            line = lines[i]
            id_line = lines[i + 1] if i + 1 < len(lines) else []
            id_match = _ID_RE.match(id_line[0]) if len(id_line) == 1 else None
            if not _is_row(line):
                raise self.error(f"unexpected line in transaction table: {line}")
            if id_match is None:
                raise self.error(f"no Transaction ID line under {line}")
            rows.append(
                _Row(
                    day=self.day(line[0]),
                    kind=line[1],
                    description=line[2],
                    amount=self.amount(line[3], "amount"),
                    balance=self.amount(line[4], "balance"),
                    transaction_id=id_match.group(1),
                )
            )
        return rows


def _is_title(line: list[str]) -> bool:
    return len(line) == 1 and bool(_TITLE_RE.match(line[0]))


def _is_row(line: list[str]) -> bool:
    return len(line) == len(_TABLE_HEADER) and bool(_DATE_RE.match(line[0]))


def _read_blocks(file_path: Path) -> list[_Block]:
    """Split the file into its checked account statements, rows oldest first.

    Each account's statement keeps its own header and page numbering: page 1
    holds the summary and the start of the table, pages opening with the
    account title continue the table, and the legal page closes the account.
    """
    reader = _Reader(file_path)
    blocks: list[_Block] = []
    current: _Block | None = None
    for page, lines in enumerate(pdf_page_lines(file_path), start=1):
        first = lines[0] if lines else []
        if first == _HEADER_LABELS:
            current = reader.first_page(lines)
            blocks.append(current)
        elif current is not None and first == current.title:
            reader.continuation(lines, current)
        elif blocks and first == _LEGAL:
            current = None
        elif current is None and blocks and not any(map(_is_row, lines)):
            continue  # the legal text running onto another page
        else:
            raise reader.error(f"page {page} fits no account statement: {first}")
    if not blocks:
        raise reader.error("no account statement header")
    for block in blocks:
        block.rows.reverse()
    _check(reader, blocks)
    return blocks


def _check(reader: _Reader, blocks: list[_Block]) -> None:
    kinds = [block.title[0].split()[0] for block in blocks]
    suffixes = [block.suffix for block in blocks]
    if len(set(kinds)) != len(kinds) or len(set(suffixes)) != len(suffixes):
        raise reader.error(f"an account is printed twice: {kinds} {suffixes}")
    if len({block.period for block in blocks}) != 1:
        raise reader.error("accounts print different statement periods")

    for block in blocks:
        start, end = block.period
        balance = block.opening
        for row in block.rows:
            if not start <= row.day <= end:
                raise reader.error(
                    f"{row.transaction_id} on {row.day} outside the statement period"
                )
            balance += row.amount
            if balance != row.balance:
                raise reader.error(
                    f"{block.title[0]}: balance after {row.transaction_id} is"
                    f" {row.balance}, the rows add up to {balance}"
                )
        if balance != block.closing:
            raise reader.error(
                f"{block.title[0]}: current balance {block.closing},"
                f" the rows add up to {balance}"
            )
        interest = sum(
            (row.amount for row in block.rows if row.kind == _INTEREST_TYPE),
            Decimal(0),
        )
        if interest != block.interest:
            # The summary may fold in adjustments from earlier periods.
            logger.warning(
                "%s: %s interest rows total %s, monthly interest paid is %s",
                reader.file_path,
                block.title[0],
                interest,
                block.interest,
            )


@register_provider
class SoFiDebitProvider(BaseProvider):
    """
    Provider for SoFi Bank (US) monthly Checking and Savings statements (PDF).

    File format:
    - One statement per account joined into one file, Checking then Savings,
      each with its own header (Account Number, Monthly Statement Period
      ``Mar 1, 2030 - Mar 31, 2030``), summary (Current Balance, Monthly
      Interest Paid, Beginning Balance), table and page numbering, closed by
      an Important Information page
    - Table: DATE | TYPE | DESCRIPTION | AMOUNT | BALANCE, newest first; each
      row is followed by a ``Transaction ID: <a>-<b>`` line. AMOUNT is ``$``
      prefixed, ``-`` for money out; BALANCE is the running balance per row
    - A table running past page 1 continues on pages opening with the
      account title, without the column header
    """

    provider_id = "sofi_debit"
    provider_name = "SoFi 银行"
    supported_formats = [".pdf"]
    per_card_statement = True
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
        return all(marker in text for marker in _MARKERS)

    def parse(self, file_path: Path) -> list[Transaction]:
        blocks = _read_blocks(file_path)
        transactions: list[Transaction] = []
        for block in blocks:
            for row in block.rows:
                transactions.append(
                    Transaction(
                        date=row.day,
                        # Printed with "-" for money out; expenses are positive here.
                        amount=-row.amount,
                        currency="USD",
                        description=row.description,
                        card_last4=block.suffix,
                        # Interest ids of the two accounts can coincide.
                        order_id=f"{block.suffix}:{row.transaction_id}",
                        provider=self.provider_id,
                        source_file=file_path,
                        source_line=len(transactions) + 1,
                        metadata={
                            "transaction_type": row.kind,
                            "transaction_id": row.transaction_id,
                            "balance": str(row.balance),
                        },
                    )
                )
        period = blocks[0].period
        self.assign_statement_periods(transactions, period)
        self._coverages[file_path] = [
            Coverage(block.suffix, *period, source="statement") for block in blocks
        ]
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the statement period for each account, quiet accounts included.

        Requires parse() of file_path on this provider: reads the accounts it
        kept.
        """
        if file_path not in self._coverages:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        return [
            replace(
                kept, rows=[t for t in transactions if t.card_last4 == kept.account]
            )
            for kept in self._coverages[file_path]
        ]
