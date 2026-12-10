"""Bank of China (中国银行) credit card statement provider."""

from __future__ import annotations

import calendar
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.types import Transaction
from ... import register_provider
from ..._pdf import open_pdf
from ...base import BaseProvider

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_CARD_HEADER_RE = re.compile(r"\(卡号[：:]\s*(\d+)\)")


@register_provider
class BOCCreditProvider(BaseProvider):
    """
    Bank of China PDF statements, possibly several cards merged (合并账单).

    Transaction table columns: 交易日, 银行记账日, 卡号后四位, 交易描述, 存入, 支出.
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
        doc = open_pdf(file_path)
        transactions: list[Transaction] = []

        closing = self._find_closing_date(doc)

        cards: set[str] = set()
        # Pages are stacked into one coordinate space, so a table cut by a page
        # break reads on without a header; page footers end up far from every
        # row and are left out by ``_group_by_row``.
        blocks: list[tuple[float, float, float, str]] = []
        page_top = 0.0
        for page_num in range(doc.page_count):
            page = doc[page_num]
            # A card without transactions still prints its section header.
            cards.update(
                number[-4:] for number in _CARD_HEADER_RE.findall(str(page.get_text()))
            )
            blocks.extend(
                (page_top + float(b[1]), float(b[2]), float(b[0]), str(b[4]).strip())
                for b in sorted(page.get_text("blocks"), key=lambda b: float(b[1]))
                if int(b[6]) == 0
            )
            page_top += float(page.rect.height)

        doc.close()

        row_counter = 0
        for card, trans_blocks in self._find_tables(blocks):
            for row_blocks in self._group_by_row(trans_blocks):
                txn = self._parse_transaction_row(
                    row_blocks,
                    card,
                    file_path,
                    row_counter,
                )
                if txn:
                    row_counter += 1
                    transactions.append(txn)

        if closing:
            self.stamp_closing_cycle(transactions, closing, cards=cards)
        else:
            self.assign_statement_periods(
                transactions, self._filename_period(file_path)
            )

        return transactions

    def _find_tables(
        self, blocks: list[tuple[float, float, float, str]]
    ) -> list[tuple[str, list[tuple[float, float, float, str]]]]:
        """Collect the transaction tables from the statement's text blocks.

        Blocks are (y0, x1, x0, text) in reading order. A merged statement
        stacks one section per card, so a table belongs to the card of the
        last section header and runs from its "Expenditure" header to the
        next card header, the loyalty-plan section, or the document end.
        """
        tables: list[tuple[str, list[tuple[float, float, float, str]]]] = []
        table_blocks: list[tuple[float, float, float, str]] | None = None
        current_card: str | None = None
        body_start = 0.0

        for y0, x1, x0, content in blocks:
            card_match = _CARD_HEADER_RE.search(content)
            if card_match:
                table_blocks = None
                current_card = card_match.group(1)[-4:]
            elif content == "Expenditure":
                table_blocks = None
                if current_card:
                    table_blocks = []
                    tables.append((current_card, table_blocks))
                    body_start = y0 + 30  # skip the rest of the header row
            elif "Loyalty Plan" in content or "积分奖励计划" in content:
                table_blocks = None
            elif table_blocks is not None and content and y0 >= body_start:
                table_blocks.append((y0, x1, x0, content))

        return tables

    def _group_by_row(
        self, blocks: list[tuple[float, float, float, str]], tolerance: float = 20
    ) -> list[list[tuple[float, float, str]]]:
        """Group blocks into transaction rows, anchored on the date column.

        Each transaction row begins with a block whose first line is the
        transaction date (交易日 column). Such blocks seed the rows; every other
        fragment (e.g. a description wrapping onto a second visual line) is
        attached to the nearest anchor by y-coordinate, provided it lies within
        ``tolerance`` of it; farther blocks are section headings and page
        footers that share the table's area, and are left out.

        Anchoring is used instead of a flat y-tolerance because consecutive rows
        can be closer together than a description's own line spacing: a blanket
        tolerance wide enough to absorb a wrapped description would also merge
        two adjacent rows, dropping a transaction. When no date anchors are
        present (e.g. synthetic input), fall back to proximity grouping.
        """
        if not blocks:
            return []

        anchors: list[tuple[float, float, float, str]] = []
        others: list[tuple[float, float, float, str]] = []
        for block in blocks:
            first_line = block[3].split("\n", 1)[0].strip()
            (anchors if _DATE_RE.match(first_line) else others).append(block)

        if not anchors:
            return self._group_by_proximity(blocks, tolerance)

        anchors.sort(key=lambda b: b[0])
        anchor_ys = [b[0] for b in anchors]
        rows: list[list[tuple[float, float, str]]] = [
            [(b[1], b[2], b[3])] for b in anchors
        ]

        for y0, x1, x0, content in others:
            idx, anchor_y = min(enumerate(anchor_ys), key=lambda t: abs(t[1] - y0))
            if abs(anchor_y - y0) <= tolerance:
                rows[idx].append((x1, x0, content))

        return rows

    def _group_by_proximity(
        self, blocks: list[tuple[float, float, float, str]], tolerance: float
    ) -> list[list[tuple[float, float, str]]]:
        sorted_blocks = sorted(blocks, key=lambda b: (b[0], b[2]))

        rows: list[list[tuple[float, float, str]]] = []
        current_row: list[tuple[float, float, str]] = []
        current_y: float | None = None

        for y0, x1, x0, content in sorted_blocks:
            if current_y is None or abs(y0 - current_y) > tolerance:
                if current_row:
                    rows.append(current_row)
                current_row = [(x1, x0, content)]
                current_y = y0
            else:
                current_row.append((x1, x0, content))

        if current_row:
            rows.append(current_row)

        return rows

    def _parse_transaction_row(
        self,
        row_blocks: list[tuple[float, float, str]],
        current_card: str,
        file_path: Path,
        row_idx: int,
    ) -> Transaction | None:
        sorted_blocks = sorted(row_blocks, key=lambda b: b[1])

        trans_date: str | None = None
        post_date: str | None = None
        row_last4: str | None = None
        description_parts: list[str] = []
        deposit: str = ""
        expense: str = ""

        for x1, _, content in sorted_blocks:
            lines = content.split("\n")
            for line in lines:
                line = line.strip()
                if not line:
                    continue

                if re.match(r"^\d{4}-\d{2}-\d{2}$", line):
                    if not trans_date:
                        trans_date = line
                    elif not post_date:
                        post_date = line
                    continue

                if re.match(r"^\d{4}$", line):
                    row_last4 = line
                    continue

                amount_match = re.match(r"^[\d,]+\.\d{2}$", line)
                if amount_match:
                    amount_str = line.replace(",", "")
                    # The 支出 column ends right of x=500, 存入 left of it.
                    if x1 > 500:
                        expense = amount_str
                    else:
                        deposit = amount_str
                    continue

                description_parts.append(line)

        if not trans_date:
            return None

        description = "".join(description_parts).strip()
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
            currency="CNY",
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

    def _find_closing_date(self, doc) -> date | None:
        if doc.page_count == 0:
            return None

        # Summary block layout: "payment_due_date\nclosing_date\n..."
        for block in doc[0].get_text("blocks"):
            content = str(block[4])
            lines = [ln.strip() for ln in content.split("\n") if ln.strip()]
            if (
                len(lines) >= 2
                and _DATE_RE.match(lines[0])
                and _DATE_RE.match(lines[1])
            ):
                due = self._parse_date(lines[0])
                closing = self._parse_date(lines[1])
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
