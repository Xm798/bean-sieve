"""Bank of China (中国银行) credit card statement provider."""

from __future__ import annotations

import calendar
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, pdf_cells
from ..._tabular import grouped_decimal, iso_currency
from ...base import BaseProvider

logger = logging.getLogger(__name__)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LAST4_RE = re.compile(r"^\d{4}$")
_AMOUNT_RE = re.compile(r"^[\d,]+\.\d{2}$")

_CARD_HEADER_RE = re.compile(r"\(卡号[：:]\s*(\d+)\)")
# Some statements embed fonts that map their Chinese glyphs wrongly, so
# headings and markers are recognised by their English part.
_SUMMARY_HEADER = "Previous Balance"
_SUMMARY_ACCOUNT_RE = re.compile(r"/(RMB|[A-Z]{3})$")
# A balance carries 欠款/DEBT or 存款/CRED, unless it is zero.
_SUMMARY_AMOUNT_RE = re.compile(r"^(?:\S*/(DEBT|CRED)\s*)?([\d,]+\.\d{2})$")
_DETAIL_HEADING = "Transaction Detailed List"
_FCY_HEADING_RE = re.compile(r"\(([A-Z]{3})\)")

# A table's first row starts at least this far below the top of its 'Expenditure' line.
_HEADER_DEPTH = 30
# A wrapped description's lines lie within this distance of their row's date.
_ROW_REACH = 20
# The 支出 column ends right of this x, 存入 left of it.
_EXPENSE_RIGHT_OF = 500


@dataclass(frozen=True)
class _Summary:
    """A card's account summary in one currency, balances owed positive."""

    previous: Decimal
    purchases: Decimal
    payments: Decimal
    new_balance: Decimal


def _summary_amount(text: str) -> Decimal | None:
    match = _SUMMARY_AMOUNT_RE.match(text)
    if match is None:
        return None
    value = grouped_decimal(match[2])
    return -value if match[1] == "CRED" else value


@register_provider
class BOCCreditProvider(BaseProvider):
    """
    Bank of China PDF statements, possibly several cards merged (合并账单).

    Transaction table columns: 交易日, 银行记账日, 卡号后四位, 交易描述, 存入, 支出.
    Each card prints its account summary per currency, then a detail table per
    currency (人民币交易明细, then (USD)外币交易明细); the rows are checked
    against the summary. A statement without one logs a warning and is not
    checked.
    """

    provider_id = "boc_credit"
    provider_name = "中国银行信用卡"
    supported_formats = [".pdf"]
    # The bank's name in a file name also fits boc_debit's history PDF, so a
    # statement is recognised by its printed title only.
    content_keywords = ["中国银行信用卡账单"]
    per_card_statement = True  # Each card is repaid separately (按卡管理).
    refund_by_description = True

    def parse(self, file_path: Path) -> list[Transaction]:
        pages = pdf_cells(file_path)
        transactions: list[Transaction] = []
        cards: set[str] = set()
        summaries: dict[tuple[str, str], _Summary] = {}
        has_summary = False
        card: str | None = None
        currency = "CNY"
        mode: Literal["table", "summary"] | None = None
        label_column = (0.0, 0.0)
        for page in pages:
            table: list[tuple[tuple[str, str], list[PdfCell]]] = []
            body_start = 0.0
            for line in cell_lines(page):
                text = "".join(c.text for c in line)
                card_match = _CARD_HEADER_RE.search(text)
                if card_match:
                    # A card without transactions still prints its section header.
                    card = last4 = card_match[1][-4:]
                    cards.add(last4)
                    currency = "CNY"
                    mode = None
                elif _SUMMARY_HEADER in text:
                    mode = "summary"
                    has_summary = True
                    label_column = (line[0].x0, line[0].x1)
                elif _DETAIL_HEADING in text:
                    fcy = _FCY_HEADING_RE.search(text)
                    currency = iso_currency(fcy[1]) if fcy else "CNY"
                    mode = None
                elif any(c.text == "Expenditure" for c in line):
                    mode = "table"
                    body_start = line[0].top + _HEADER_DEPTH
                elif any(
                    "Loyalty Plan" in c.text or "积分奖励计划" in c.text for c in line
                ):
                    mode = None
                elif mode == "table" and card and line[0].top >= body_start:
                    # A table cut by a page break reads on without a header.
                    table.append(((card, currency), line))
                elif mode == "summary" and card:
                    account = self._account_row(line, label_column)
                    if account:
                        key = (card, account[0])
                        summaries[key] = self._read_summary(account[1], file_path, key)

            for (row_card, row_currency), cells in self._group_rows(table):
                txn = self._parse_transaction_row(
                    cells, row_card, row_currency, file_path, len(transactions)
                )
                if txn:
                    transactions.append(txn)

        if has_summary:
            self._check_summaries(transactions, summaries, file_path)
        else:
            logger.warning(
                "%s: %s found no account summary; the rows are not checked",
                file_path,
                self.provider_id,
            )

        closing = self._find_closing_date(pages[0]) if pages else None
        if closing:
            self.stamp_closing_cycle(transactions, closing, cards=cards)
        else:
            self.assign_statement_periods(
                transactions, self._filename_period(file_path)
            )

        return transactions

    @staticmethod
    def _account_row(
        line: list[PdfCell], label_column: tuple[float, float]
    ) -> tuple[str, list[PdfCell]] | None:
        """The currency and amount cells of an account row of the summary.

        An account row prints its label in the header's first column, then
        the amounts; a misencoded label can split into several cells.
        """
        for i, cell in enumerate(line):
            account = _SUMMARY_ACCOUNT_RE.search(cell.text)
            if (
                account
                and label_column[0] <= cell.x0 <= label_column[1]
                and i + 1 < len(line)
                and _SUMMARY_AMOUNT_RE.match(line[i + 1].text)
            ):
                return iso_currency(account[1]), line[i + 1 :]
        return None

    @staticmethod
    def _read_summary(
        cells: list[PdfCell], file_path: Path, key: tuple[str, str]
    ) -> _Summary:
        """Read previous balance, purchases, payments and new balance.

        Some templates print a fifth amount, the installable balance, which
        the check does not use.
        """
        values = [
            value for cell in cells if (value := _summary_amount(cell.text)) is not None
        ]
        if len(cells) not in (4, 5) or len(values) != len(cells):
            raise ValueError(
                f"{file_path.name}: card {key[0]} {key[1]}: unreadable account summary"
            )
        return _Summary(*values[:4])

    @staticmethod
    def _check_summaries(
        transactions: list[Transaction],
        summaries: dict[tuple[str, str], _Summary],
        file_path: Path,
    ) -> None:
        """Check every account's rows against its printed summary.

        Purchases add to the balance owed and payments take from it; the
        expense rows add up to 本期支出金额 and the credit rows to 本期存入金额.
        """
        purchases: defaultdict[tuple[str, str], Decimal] = defaultdict(Decimal)
        payments: defaultdict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for txn in transactions:
            key = (txn.card_last4 or "", txn.currency)
            if key not in summaries:
                raise ValueError(
                    f"{file_path.name}: card {key[0]} {key[1]}: rows without an account summary"
                )
            totals = purchases if txn.amount > 0 else payments
            totals[key] += abs(txn.amount)
        for key, summary in summaries.items():
            where = f"{file_path.name}: card {key[0]} {key[1]}"
            if (
                summary.previous + summary.purchases - summary.payments
                != summary.new_balance
            ):
                raise ValueError(
                    f"{where}: previous balance + purchases - payments != new balance"
                )
            if purchases[key] != summary.purchases:
                raise ValueError(f"{where}: expense rows do not add up to purchases")
            if payments[key] != summary.payments:
                raise ValueError(f"{where}: credit rows do not add up to payments")

    @staticmethod
    def _group_rows(
        table: list[tuple[tuple[str, str], list[PdfCell]]],
    ) -> list[tuple[tuple[str, str], list[PdfCell]]]:
        """Group one page's table lines into transaction rows.

        A row's line starts with its 交易日 date; a description wrapped onto
        more lines prints them around that line, so every other line joins the
        nearest row within ``_ROW_REACH``. Consecutive rows can sit closer
        together than a description's own lines, so rows are seeded by their
        dates rather than cut at a fixed gap. Lines farther from every row are
        headings and page footers sharing the table's area.
        """
        rows = [
            (key, list(line)) for key, line in table if _DATE_RE.match(line[0].text)
        ]
        if not rows:
            return []
        for _, line in table:
            if _DATE_RE.match(line[0].text):
                continue
            top = line[0].top
            nearest = min(rows, key=lambda row: abs(row[1][0].top - top))
            if abs(nearest[1][0].top - top) <= _ROW_REACH:
                nearest[1].extend(line)
        return rows

    def _parse_transaction_row(
        self,
        cells: list[PdfCell],
        current_card: str,
        currency: str,
        file_path: Path,
        row_idx: int,
    ) -> Transaction | None:
        trans_date: str | None = None
        post_date: str | None = None
        row_last4: str | None = None
        description_cells: list[PdfCell] = []
        deposit: str = ""
        expense: str = ""

        for cell in cells:
            text = cell.text
            if _DATE_RE.match(text):
                if not trans_date:
                    trans_date = text
                elif not post_date:
                    post_date = text
            elif _LAST4_RE.match(text):
                row_last4 = text
            elif _AMOUNT_RE.match(text):
                if cell.x1 > _EXPENSE_RIGHT_OF:
                    expense = text.replace(",", "")
                else:
                    deposit = text.replace(",", "")
            else:
                description_cells.append(cell)

        if not trans_date:
            return None

        # The bank wraps a description at a fixed width, inside words too, so
        # its lines join without a space.
        description = "".join(
            cell.text for line in cell_lines(description_cells) for cell in line
        )
        if not description:
            return None

        if expense:
            amount = Decimal(expense)
        elif deposit:
            amount = -Decimal(deposit)
        else:
            return None

        parsed_date = self._parse_date(trans_date)
        if not parsed_date:
            return None

        metadata = {
            "original_trans_date": trans_date,
            "original_post_date": post_date or "",
        }
        # The statement is sectioned by card, so the section owns the row; the
        # row's own column shows the token of a device-bound card (Apple Pay),
        # which changes whenever the card is bound again.
        if row_last4 and row_last4 != current_card:
            metadata["device_last4"] = row_last4

        return Transaction(
            date=parsed_date,
            post_date=self._parse_date(post_date) if post_date else None,
            amount=amount,
            currency=currency,
            description=description,
            card_last4=current_card,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_idx + 1,
            metadata=metadata,
        )

    @staticmethod
    def _filename_period(file_path: Path) -> tuple[date, date] | None:
        """Span the previous and the statement month named in the file name.

        BOC's closing day varies per cardholder and the file name gives only
        the month, so the period is wide enough for any closing day.
        """
        filename_match = re.search(r"(\d{4})年(\d{2})月", file_path.name)
        if not filename_match:
            return None
        year = int(filename_match.group(1))
        month = int(filename_match.group(2))
        start = date(year - 1, 12, 1) if month == 1 else date(year, month - 1, 1)
        return start, date(year, month, calendar.monthrange(year, month)[1])

    def _find_closing_date(self, first_page: list[PdfCell]) -> date | None:
        """Read the closing date from the summary, printed after the due date."""
        for line in cell_lines(first_page):
            dates = [c.text for c in line if _DATE_RE.match(c.text)]
            if len(dates) >= 2:
                due = self._parse_date(dates[0])
                closing = self._parse_date(dates[1])
                if due and closing and closing < due:
                    return closing
        return None

    def _parse_date(self, date_str: str | None) -> date | None:
        if not date_str:
            return None
        try:
            parts = date_str.split("-")
            return date(int(parts[0]), int(parts[1]), int(parts[2]))
        except (ValueError, IndexError):
            return None
