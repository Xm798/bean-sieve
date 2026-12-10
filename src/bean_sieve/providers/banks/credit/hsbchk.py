"""HSBC Hong Kong credit card statement provider."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import IS_REFUND
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, pdf_cells
from ..._tabular import header_columns, read_csv_rows
from ...base import BaseProvider, ClosingStatement

logger = logging.getLogger(__name__)

# The export is always named TransactionHistory.csv and holds no card number;
# a "_<last4>" suffix the user appends names the card, also when a browser adds
# " (1)" to a repeated download.
CARD_LAST4_PATTERN = re.compile(r"_(\d{4})(?:\s*\(\d+\))?\.csv$", re.IGNORECASE)
DATE_PATTERN = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")

_PDF_MARKERS = ("Statement of HSBC", "Description of transaction")
_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "JAN",
            "FEB",
            "MAR",
            "APR",
            "MAY",
            "JUN",
            "JUL",
            "AUG",
            "SEP",
            "OCT",
            "NOV",
            "DEC",
        ),
        start=1,
    )
}
_MONTH_ALT = "|".join(_MONTHS)
_DAY_MONTH = re.compile(rf"(\d{{2}})({_MONTH_ALT})")
_AMOUNT = re.compile(r"([\d,]+\.\d{2})(CR)?")
_STATEMENT_DATE = re.compile(rf"(\d{{1,2}}) ?({_MONTH_ALT}) ?(\d{{4}})")
_SUB_ACCOUNT = re.compile(
    r"Account number (\d{4}) (\d{4}) (\d{4}) (\d{4}) (HKD|RMB) Sub-account "
    r"Statement balance (HKD|CNY)([\d,]+\.\d{2}) ?(CR)?"
)
_COLUMN_HEADER = re.compile(
    r"Post date Trans date Description of transaction Amount \((HKD|CNY)\)"
)
_CARD_HEADER = re.compile(r"\d{4} \d{4} \d{4} (\d{4}) .+")
_BALANCE = re.compile(r"(PREVIOUS|STATEMENT) BALANCE ([\d,]+\.\d{2}) ?(CR)?")
_SUMMARY_CREDIT = re.compile(r"CREDIT/PAYMENT : ([\d,]+\.\d{2}) ?CR")
_SUMMARY_DEBIT = re.compile(r"PURCHASES AND INSTALMENTS : ([\d,]+\.\d{2})")
_SUB_ACCOUNT_CURRENCY = {"HKD": "HKD", "RMB": "CNY"}

# Column offsets from a row's post-date cell. The table is set in a
# monospaced font, but continuation pages shift it left by about 2pt, so
# columns are placed relative to each row rather than to the page.
_POST_DATE_MAX_X0 = 100.0
_TRANS_DATE = (20.0, 50.0)
_MERCHANT_FROM = 50.0
_CITY_FROM = 185.0
_COUNTRY_FROM = 258.0
_AMOUNT_FROM = 330.0
_DESCRIPTION = 66.3
_X_TOLERANCE = 3.0
# The column header's "Post" sits this far left of the rows' post dates.
_HEADER_INSET = 4.8


@dataclass
class _PdfRow:
    post: tuple[int, int]
    trans: tuple[int, int]
    merchant: str
    place: str
    amount: Decimal
    credit: bool
    channel: str | None = None


@dataclass
class _SubAccount:
    """One sub-account block of the statement, possibly spanning pages."""

    key: str
    currency: str
    header_balances: list[Decimal] = field(default_factory=list)
    previous: list[Decimal] = field(default_factory=list)
    closing: list[Decimal] = field(default_factory=list)
    summary_credits: list[Decimal] = field(default_factory=list)
    summary_debits: list[Decimal] = field(default_factory=list)
    rows: list[_PdfRow] = field(default_factory=list)


@register_provider
class HSBCHKCreditProvider(BaseProvider):
    """
    HSBC Hong Kong credit card transaction history CSV and monthly PDF statement.

    CSV columns: Transaction date, Post date, Description, Billing amount,
    Billing currency, Transaction status, Merchant name, Country / region,
    Area / district, Credit / Debit. Dates are DD/MM/YYYY. DEBIT rows are
    negative and CREDIT rows positive, the opposite of the internal sign.
    With several cards, rename each download to TransactionHistory_<last4>.csv.

    The PDF statement prints one block per sub-account (a dual-currency card
    has an HKD and an RMB one, each with its own card number), keyed by that
    number's last four digits. Rows give post and trans dates as DDMON, the
    UnionPay merchant, city and country fields, and an unsigned amount that a
    trailing CR marks as a credit; a line under a row names the payment
    channel. Only the statement date is printed, so the cycle comes from
    stamp_closing_cycle. Every block is checked against its printed balances
    and transaction summary, which rejects row shapes not seen so far.
    """

    provider_id = "hsbchk_credit"
    provider_name = "汇丰香港信用卡"
    supported_formats = [".csv", ".pdf"]
    # Only a renamed file names its card; the CSV itself never does.
    unkeyed_rows_share_account = True
    # Credit and debit exports share the default filename, so detection reads
    # the header.
    content_keywords = [
        "Transaction date,Post date,Description,Billing amount",
    ]
    # Each card, and each sub-account of a dual-currency card, is billed and
    # repaid on its own.
    per_card_statement = True
    coverage_priority = ("statement", "export")
    refund_by_description = True
    REFUND_DESCRIPTION_RE = re.compile(r"^RETURN:")

    REQUIRED_COLUMNS = (
        "Transaction date",
        "Post date",
        "Description",
        "Billing amount",
        "Billing currency",
        "Merchant name",
        "Credit / Debit",
    )

    def __init__(self) -> None:
        super().__init__()
        self._statements: dict[Path, tuple[ClosingStatement, list[str]]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".pdf":
            return super()._match_content(file_path)
        try:
            text = cls._read_pdf_first_page(file_path)
        except Exception:
            return False
        return all(marker in text for marker in _PDF_MARKERS)

    def is_refund(self, tx: Transaction) -> bool:
        return super().is_refund(tx) or (
            tx.is_income and bool(tx.metadata.get(IS_REFUND))
        )

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover each PDF sub-account for its cycle, and each CSV card for its span.

        A sub-account without rows still covers its cycle. The CSV is an
        arbitrary-range export, so it only fills the days no statement speaks
        for. Its span is its rows' statement period, the trade-date span, so a
        CSV-only run bounds Extra exactly as its rows do.

        Requires parse() of a PDF file_path on this provider, and of every file
        of the run before the cycle is final: reads the statement it kept.
        """
        if file_path.suffix.lower() != ".pdf":
            by_card: dict[str, list[Transaction]] = {}
            for txn in transactions:
                by_card.setdefault(txn.card_last4 or "", []).append(txn)
            return [
                Coverage(card, *period, rows=rows, source="export", clip=True)
                for card, rows in by_card.items()
                if (period := rows[0].statement_period) is not None
            ]
        if file_path not in self._statements:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        statement, keys = self._statements[file_path]
        assert statement.cycle is not None
        # Every row posted after the previous statement closed, so a row
        # posted before an estimated cycle start moves the start back to it.
        start = min([statement.cycle[0], *(t.booked_date for t in statement.rows)])
        return [
            Coverage(
                key,
                start,
                statement.cycle[1],
                rows=[t for t in transactions if t.card_last4 == key],
            )
            for key in keys
        ]

    def parse(self, file_path: Path) -> list[Transaction]:
        if file_path.suffix.lower() == ".pdf":
            return self._parse_pdf(file_path)
        rows = read_csv_rows(file_path)
        if not rows:
            return []

        col_map = header_columns(rows[0], self.REQUIRED_COLUMNS)
        if col_map is None:
            raise ValueError(f"Cannot identify HSBC HK credit header in {file_path}")

        card_last4 = self._extract_card_last4(file_path)

        transactions: list[Transaction] = []
        for row_num, row in enumerate(rows[1:], start=2):
            txn = self._parse_row(row, row_num, col_map, card_last4, file_path)
            if txn:
                transactions.append(txn)

        self.assign_statement_periods(transactions)

        return transactions

    def _parse_pdf(self, file_path: Path) -> list[Transaction]:
        statement_date, blocks = _read_pdf(file_path)
        transactions: list[Transaction] = []
        line = 0
        for block in blocks:
            _check_block(block, file_path)
            for row in block.rows:
                line += 1
                txn = self._pdf_transaction(row, block, statement_date, file_path, line)
                if txn is not None:
                    transactions.append(txn)
        # Sub-accounts are printed one after the other, each oldest first.
        transactions.sort(key=lambda t: t.booked_date)
        keys = [block.key for block in blocks]
        record = self.stamp_closing_cycle(transactions, statement_date, cards=keys)
        self._statements[file_path] = (record, keys)
        return transactions

    def _pdf_transaction(
        self,
        row: _PdfRow,
        block: _SubAccount,
        statement_date: date,
        file_path: Path,
        line: int,
    ) -> Transaction | None:
        try:
            post_date = self.resolve_month_day(*row.post, statement_date)
            trans_date = self.resolve_month_day(*row.trans, statement_date)
        except ValueError as err:
            raise ValueError(
                f"{err} in {block.currency} row {line} of {file_path}"
            ) from err
        if trans_date > post_date:
            raise ValueError(
                f"Trans date {trans_date} after post date {post_date} in "
                f"{block.currency} row {line} of {file_path}"
            )
        if row.amount == 0:
            return None
        merchant = self.clean_text(row.merchant)
        metadata: dict[str, object] = {"direction": "CREDIT" if row.credit else "DEBIT"}
        if row.channel:
            metadata["channel"] = row.channel
        # A merchant credit prints like the purchase it reverses; a payment
        # names no city or country.
        if row.credit and row.place:
            metadata[IS_REFUND] = True
        return Transaction(
            date=trans_date,
            post_date=post_date,
            amount=-row.amount if row.credit else row.amount,
            currency=block.currency,
            description=self.clean_text(f"{merchant} {row.place}") or "Unknown",
            payee=merchant if row.place else None,
            card_last4=block.key,
            provider=self.provider_id,
            source_file=file_path,
            source_line=line,
            metadata=metadata,
        )

    @staticmethod
    def _extract_card_last4(file_path: Path) -> str | None:
        match = CARD_LAST4_PATTERN.search(file_path.name)
        return match.group(1) if match else None

    def _parse_row(
        self,
        row: list[str],
        row_num: int,
        col_map: dict[str, int],
        card_last4: str | None,
        file_path: Path,
    ) -> Transaction | None:
        def cell(key: str) -> str:
            idx = col_map.get(key)
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        trans_date_str = cell("transaction date")
        billing_amount = cell("billing amount")
        if not trans_date_str or not billing_amount:
            return None

        trans_date = self._parse_date(trans_date_str)
        if trans_date is None:
            return None
        post_date = self._parse_date(cell("post date"))

        amount = self._parse_amount(billing_amount)
        if amount is None or amount == 0:
            return None
        amount = -amount  # source: -expense / +credit → sieve: +expense / -income

        currency = cell("billing currency") or "HKD"
        description = self.clean_text(cell("description"))
        merchant = cell("merchant name") or None

        metadata: dict[str, str] = {}
        status = cell("transaction status")
        if status:
            metadata["transaction_status"] = status
        country = cell("country / region")
        if country:
            metadata["country"] = country
        district = cell("area / district")
        if district:
            metadata["district"] = district
        direction = cell("credit / debit")
        if direction:
            metadata["direction"] = direction

        return Transaction(
            date=trans_date,
            post_date=post_date,
            amount=amount,
            currency=currency,
            description=description or "Unknown",
            payee=merchant,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata=metadata,
        )

    @staticmethod
    def _parse_date(date_str: str) -> date | None:
        if not date_str:
            return None
        match = DATE_PATTERN.match(date_str.strip())
        if not match:
            return None
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None

    @staticmethod
    def _parse_amount(value: str) -> Decimal | None:
        cleaned = value.replace(",", "").replace("\t", "").strip()
        if not cleaned:
            return None
        try:
            return Decimal(cleaned)
        except InvalidOperation:
            return None


def _read_pdf(file_path: Path) -> tuple[date, list[_SubAccount]]:
    """Return the statement date and the sub-account blocks in printing order.

    A page belongs to the sub-account its header names; a page without one
    (the information page after each first page) is skipped.
    """
    dates: set[date] = set()
    blocks: list[_SubAccount] = []
    for page in map(cell_lines, pdf_cells(file_path)):
        texts = [_joined(line) for line in page]
        dates.update(_statement_dates(page, texts, file_path))
        header = next(
            (
                i
                for i, text in enumerate(texts)
                if text.startswith("Account number ") and "Sub-account" in text
            ),
            None,
        )
        if header is None:
            continue
        match = _SUB_ACCOUNT.fullmatch(texts[header])
        if not match:
            raise ValueError(
                f"Unrecognised sub-account header {texts[header]!r} in {file_path}"
            )
        key, currency = match[4], _SUB_ACCOUNT_CURRENCY[match[5]]
        if match[6] != currency:
            raise ValueError(
                f"Sub-account {key} of {file_path} prints its balance in {match[6]}"
            )
        if not blocks or blocks[-1].key != key:
            if any(block.key == key for block in blocks):
                raise ValueError(f"Sub-account {key} printed twice in {file_path}")
            blocks.append(_SubAccount(key, currency))
        block = blocks[-1]
        block.header_balances.append(_signed(match[7], match[8]))

        columns = next(
            (i for i in range(header + 1, len(page)) if texts[i].startswith("Post")),
            None,
        )
        missing = f"No column header under sub-account {key} in {file_path}"
        if columns is None:
            raise ValueError(missing)
        column_match = _COLUMN_HEADER.fullmatch(texts[columns])
        if column_match is None:
            raise ValueError(missing)
        if column_match[1] != currency:
            raise ValueError(
                f"Column header of sub-account {key} in {file_path} names "
                f"{column_match[1]}"
            )
        description_x = page[columns][0].x0 + _HEADER_INSET + _DESCRIPTION
        _read_table(page[columns + 1 :], block, description_x, file_path)

    if not blocks:
        raise ValueError(f"No sub-account found in {file_path}")
    if not dates:
        raise ValueError(f"No statement date in {file_path}")
    if len(dates) > 1:
        raise ValueError(f"Conflicting statement dates {sorted(dates)} in {file_path}")
    return dates.pop(), blocks


def _statement_dates(
    page: list[list[PdfCell]], texts: list[str], file_path: Path
) -> list[date]:
    """Read the date under each ``Statement Date`` label on the page.

    The address block shares the date's line, so only cells from the label's
    column on count; the due date printed near the payment slip has no label.
    """
    found = []
    for i, text in enumerate(texts):
        if not text.endswith("Statement Date"):
            continue
        label_x = next(c.x0 for c in reversed(page[i]) if "Statement" in c.text)
        value = (
            " ".join(c.text for c in page[i + 1] if c.x0 >= label_x - _X_TOLERANCE)
            if i + 1 < len(page)
            else ""
        )
        match = _STATEMENT_DATE.fullmatch(value)
        if not match:
            raise ValueError(f"Unreadable statement date {value!r} in {file_path}")
        try:
            found.append(date(int(match[3]), _MONTHS[match[2]], int(match[1])))
        except ValueError as err:
            raise ValueError(
                f"Invalid statement date {value!r} in {file_path}"
            ) from err
    return found


def _read_table(
    lines: list[list[PdfCell]],
    block: _SubAccount,
    description_x: float,
    file_path: Path,
) -> None:
    previous_row: tuple[_PdfRow, float] | None = None
    for line in lines:
        text = _joined(line)
        first_x0, first = line[0].x0, line[0].text
        if first_x0 < _POST_DATE_MAX_X0 and _DAY_MONTH.match(first):
            if block.closing:
                raise ValueError(
                    f"Row after the {block.currency} statement balance in {file_path}"
                )
            row = _parse_row(line, file_path)
            block.rows.append(row)
            previous_row = (row, first_x0)
            continue

        if previous_row is not None:
            row, post_x0 = previous_row
            previous_row = None
            if (
                abs(first_x0 - post_x0 - _DESCRIPTION) <= _X_TOLERANCE
                and all(c.x0 < post_x0 + _AMOUNT_FROM for c in line)
                and not _CARD_HEADER.fullmatch(text)
            ):
                row.channel = text
                continue

        if abs(first_x0 - description_x) <= _X_TOLERANCE and (
            card := _CARD_HEADER.fullmatch(text)
        ):
            if card[1] != block.key:
                raise ValueError(
                    f"Card {card[1]} listed under sub-account {block.key} in "
                    f"{file_path}"
                )
        elif balance := _BALANCE.fullmatch(text):
            target = block.previous if balance[1] == "PREVIOUS" else block.closing
            target.append(_signed(balance[2], balance[3]))
        elif summary := _SUMMARY_CREDIT.fullmatch(text):
            block.summary_credits.append(_decimal(summary[1]))
        elif summary := _SUMMARY_DEBIT.fullmatch(text):
            block.summary_debits.append(_decimal(summary[1]))


def _parse_row(line: list[PdfCell], file_path: Path) -> _PdfRow:
    def invalid() -> ValueError:
        return ValueError(f"Unrecognised row {_joined(line)!r} in {file_path}")

    post_x0, post_text = line[0].x0, line[0].text
    post = _DAY_MONTH.fullmatch(post_text)
    if not post or len(line) < 2:
        raise invalid()
    trans_x0, trans_text = line[1].x0, line[1].text
    trans = _DAY_MONTH.fullmatch(trans_text)
    if not trans or not _TRANS_DATE[0] <= trans_x0 - post_x0 < _TRANS_DATE[1]:
        raise invalid()

    merchant: list[str] = []
    city: list[str] = []
    country: list[str] = []
    amounts: list[Decimal] = []
    credits = 0
    for cell in line[2:]:
        text = cell.text
        offset = cell.x0 - post_x0
        if offset >= _AMOUNT_FROM:
            if text == "CR":
                credits += 1
            elif amount := _AMOUNT.fullmatch(text):
                amounts.append(_decimal(amount[1]))
                credits += bool(amount[2])
            else:
                raise invalid()
        elif offset >= _COUNTRY_FROM:
            country.append(text)
        elif offset >= _CITY_FROM:
            city.append(text)
        elif offset >= _MERCHANT_FROM:
            merchant.append(text)
        else:
            raise invalid()
    if len(amounts) != 1 or credits > 1:
        raise invalid()
    return _PdfRow(
        post=(_MONTHS[post[2]], int(post[1])),
        trans=(_MONTHS[trans[2]], int(trans[1])),
        merchant=" ".join(merchant),
        place=" ".join(city + country),
        amount=amounts[0],
        credit=bool(credits),
    )


def _check_block(block: _SubAccount, file_path: Path) -> None:
    """Hold the rows to the balances and totals the block prints.

    A row shape the reader does not recognise (an instalment, a fee, a foreign
    currency line) changes no row total but does change the balance, so it
    fails here instead of going missing.
    """
    name = f"{block.currency} sub-account {block.key} of {file_path}"
    if len(block.previous) != 1 or len(block.closing) != 1:
        raise ValueError(
            f"Expected one previous and one statement balance in {name}, found "
            f"{len(block.previous)} and {len(block.closing)}"
        )
    debits = sum((r.amount for r in block.rows if not r.credit), Decimal(0))
    credits = sum((r.amount for r in block.rows if r.credit), Decimal(0))
    closing = block.closing[0]
    if block.previous[0] + debits - credits != closing:
        raise ValueError(
            f"Rows of {name} do not add up: {block.previous[0]} + {debits} - "
            f"{credits} != {closing}"
        )
    if any(balance != closing for balance in block.header_balances):
        raise ValueError(f"Header balance of {name} differs from {closing}")
    if any(total != credits for total in block.summary_credits):
        raise ValueError(f"CREDIT/PAYMENT total of {name} differs from {credits}")
    if any(total != debits for total in block.summary_debits):
        raise ValueError(
            f"PURCHASES AND INSTALMENTS total of {name} differs from {debits}"
        )


def _joined(line: list[PdfCell]) -> str:
    return " ".join(" ".join(cell.text for cell in line).split())


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _signed(amount: str, credit: str | None) -> Decimal:
    value = _decimal(amount)
    return -value if credit else value
