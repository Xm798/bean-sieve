"""China Construction Bank (建设银行) credit card statement provider."""

from __future__ import annotations

import logging
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from ....core.coverage import Coverage
from ....core.metadata_keys import ORIGINAL_AMOUNT, ORIGINAL_CURRENCY
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import pdf_lines
from ..._tabular import currency_code, header_columns, parse_stamp, read_csv_rows
from ...base import BaseProvider

logger = logging.getLogger(__name__)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The bank leaves an installment-plan refund out of the card balance: the
# refund reaches the card later as smaller monthly instalment rows.
_UNBILLED_REFUND_PREFIX = "分期退货"
# A card cell can add a second suffix or a channel to the card's own, as
# "1234/5678" or "1234/扫码"; the leading four digits name the card.
_CARD_RE = re.compile(r"^(\d{4})(?:/\S+)?$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CYCLE = r"(\d{4})/(\d{2})/(\d{2})-(\d{4})/(\d{2})/(\d{2})"
# The mail prints "Statement Cycle" between the label and the dates.
_MAIL_CYCLE_RE = re.compile(rf"账单周期(?:\s*Statement Cycle)?\s*{_CYCLE}")
# The reissue prints the cycle as a cell of its own, under a header row.
_PDF_CYCLE_RE = re.compile(rf"^{_CYCLE}$")

_CSV_COLUMNS = (
    "交易日",
    "入账日",
    "信用卡卡号",
    "类型",
    "入账币种",
    "入账金额",
    "交易描述",
)
# The export is GB18030: the default list's gbk fails on characters outside
# GBK, after which its big5 fallback would misread the file.
_CSV_ENCODINGS = ("utf-8", "gb18030")


@register_provider
class CCBCreditProvider(BaseProvider):
    """
    Provider for China Construction Bank (建设银行) credit card statements.

    Two formats carry the same detail table:
    - .eml: the mailed statement, an HTML table opened by "【交易明细】"
    - .pdf: the reissued statement (龙卡信用卡对账单) from the app, a text PDF

    Row columns: 交易日, 银行记账日, 卡号后四位, 交易描述, 交易币/金额,
    结算币/金额, each amount as a currency cell and a number cell. Negative
    amounts are payments and refunds. The cycle is printed as
    "2030/03/01-2030/03/31" under 账单周期.

    The .csv export from online banking (中国建设银行信用卡交易明细) lists the
    booked rows of an arbitrary range, newest first, several cards
    interleaved: 交易日, 入账日 (YYYYMMDD), the full card number behind a
    quote, 类型, 入账币种, 入账金额 signed like the mail's settlement amount,
    and 交易描述. It prints no range, so each card's period is the span of
    its booked dates. A row whose 交易日 starts with "*" is the total of an
    installment plan, which the bank does not bill; its monthly rows are.
    A 分期退货 row in any source is likewise outside the balance and skipped.
    """

    provider_id = "ccb_credit"
    provider_name = "建设银行信用卡"
    supported_formats = [".eml", ".pdf", ".csv"]
    filename_keywords = ["建设银行", "中国建设银行"]
    content_keywords = ["中国建设银行信用卡", "龙卡信用卡对账单"]
    per_card_statement = True  # CCB sends separate statements per card
    coverage_priority = ("statement", "reissue", "export")
    refund_by_description = True

    def parse(self, file_path: Path) -> list[Transaction]:
        suffix = file_path.suffix.lower()
        if suffix == ".csv":
            return self._parse_csv(file_path)
        if suffix == ".pdf":
            cycle, rows = self._read_pdf(file_path)
        else:
            cycle, rows = self._read_eml(file_path)

        transactions = [
            txn
            for row_idx, cells in enumerate(rows, start=1)
            if (txn := self._parse_row(cells, file_path, row_idx)) is not None
        ]
        self.stamp_cycle(transactions, cycle)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover each card for the printed cycle, or the export's booked span.

        The mail outranks its reissue, and the export only fills days no
        statement speaks for.
        """
        suffix = file_path.suffix.lower()
        if suffix == ".csv":
            return self.cycle_coverages(
                transactions, source="export", clip=True, uncycled_span=True
            )
        source = "reissue" if suffix == ".pdf" else "statement"
        return self.cycle_coverages(transactions, source=source)

    def is_refund(self, tx: Transaction) -> bool:
        return super().is_refund(tx) and "退税" not in self.original_description(tx)

    def _parse_csv(self, file_path: Path) -> list[Transaction]:
        rows = read_csv_rows(file_path, encodings=_CSV_ENCODINGS, strip_cells=False)
        header_idx, columns = next(
            (
                (i, cols)
                for i, row in enumerate(rows)
                if (cols := header_columns(row, _CSV_COLUMNS)) is not None
            ),
            (None, None),
        )
        if header_idx is None or columns is None:
            raise ValueError(f"No CCB transaction header in {file_path}")

        transactions = [
            txn
            for row_idx, row in enumerate(rows[header_idx + 1 :], start=1)
            if (txn := self._parse_csv_row(row, columns, file_path, row_idx))
            is not None
        ]
        transactions.reverse()
        # Rows sharing a trade date are listed in no booking order.
        transactions.sort(key=lambda txn: txn.booked_date)
        # The export lists booked rows only; a row traded long before it was
        # booked would otherwise stretch its card's period back to the trade.
        self.assign_statement_periods(transactions, by_booking=True)
        return transactions

    def _parse_csv_row(
        self,
        row: list[str],
        columns: dict[str, int],
        file_path: Path,
        row_idx: int,
    ) -> Transaction | None:
        def cell(name: str) -> str:
            idx = columns[name]
            return row[idx].strip() if idx < len(row) else ""

        trade_cell = cell("交易日")
        if trade_cell.startswith("*"):
            logger.debug(
                "Skipping unbilled installment total, row %d of %s", row_idx, file_path
            )
            return None
        trade = parse_stamp(trade_cell, "%Y%m%d")
        booked = parse_stamp(cell("入账日"), "%Y%m%d")
        card_digits = re.sub(r"\D", "", cell("信用卡卡号"))
        currency = currency_code(cell("入账币种"))
        try:
            amount = Decimal(cell("入账金额"))
        except ArithmeticError:
            amount = None
        if trade is None or booked is None or len(card_digits) < 4 or amount is None:
            logger.warning("Skipping unreadable row %d of %s", row_idx, file_path)
            return None
        if currency is None:
            logger.warning(
                "Skipping row %d of %s: unknown currency %s",
                row_idx,
                file_path,
                cell("入账币种"),
            )
            return None
        # The description is never quoted, so a comma inside it splits the row.
        description = ",".join(row[columns["交易描述"] :]).strip()
        if _is_unbilled_refund(description):
            logger.debug(
                "Skipping unbilled installment refund, row %d of %s", row_idx, file_path
            )
            return None
        metadata: dict[str, Any] = {}
        if txn_type := cell("类型"):
            metadata["transaction_type"] = txn_type
        return Transaction(
            date=trade.date(),
            post_date=booked.date(),
            amount=amount,
            currency=currency,
            description=description,
            card_last4=card_digits[-4:],
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_idx,
            metadata=metadata,
        )

    def _read_eml(
        self, file_path: Path
    ) -> tuple[tuple[date, date] | None, list[list[str]]]:
        soup = self.parse_html(self.extract_html_from_eml(file_path))
        rows: list[list[str]] = []
        for table in soup.find_all("table"):
            first_row = table.find("tr")
            if not first_row or "【交易明细】" not in first_row.get_text(strip=True):
                continue
            for row in table.find_all("tr"):
                cells = [c.get_text(strip=True) for c in row.find_all("td")]
                # A "*"-dated memo row fails the date match: the bank keeps it
                # out of the balance, so the drop is intended.
                if len(cells) >= 6 and _DATE_RE.match(cells[0]):
                    rows.append(cells)
        return _cycle(_MAIL_CYCLE_RE.search(soup.get_text())), rows

    def _read_pdf(
        self, file_path: Path
    ) -> tuple[tuple[date, date] | None, list[list[str]]]:
        """Read the reissue's cycle and its detail rows as the mail's eight cells.

        A row's cells share a line: two dates, the card suffix, the
        description (absent when blank) and two currency and amount pairs.
        """
        lines = pdf_lines(file_path)
        cycle = next(
            (m for line in lines for cell in line if (m := _PDF_CYCLE_RE.match(cell))),
            None,
        )
        return _cycle(cycle), [cells for line in lines if (cells := _pdf_row(line))]

    def _parse_row(
        self,
        cells: list[str],
        file_path: Path,
        row_idx: int,
    ) -> Transaction | None:
        try:
            trans_date_str = cells[0]
            post_date_str = cells[1]
            card_cell = cells[2]
            card_match = _CARD_RE.match(card_cell)
            card_last4 = card_match[1] if card_match else card_cell
            description = cells[3]
            if _is_unbilled_refund(description):
                logger.debug(
                    "Skipping unbilled installment refund, row %d of %s",
                    row_idx,
                    file_path,
                )
                return None

            trans_date = self._parse_date(trans_date_str)
            post_date = self._parse_date(post_date_str)

            pairs = self._amount_pairs(cells[4:])
            if not pairs:
                return None
            # The settlement amount is what the card is billed.
            currency, amount = pairs[-1]
            if amount is None:
                return None
            original_currency, original_amount = pairs[0]
            metadata: dict[str, Any] = {}
            if card_cell != card_last4:
                metadata["card_cell"] = card_cell
            if original_currency != currency and original_amount is not None:
                metadata[ORIGINAL_AMOUNT] = original_amount
                metadata[ORIGINAL_CURRENCY] = original_currency

            return Transaction(
                date=trans_date,
                post_date=post_date,
                amount=amount,
                currency=currency,
                description=description,
                card_last4=card_last4,
                provider=self.provider_id,
                source_file=file_path,
                source_line=row_idx,
                metadata=metadata,
            )
        except (IndexError, ValueError):
            return None

    def _parse_date(self, date_str: str) -> date:
        year, month, day = map(int, date_str.split("-"))
        return date(year, month, day)

    def _amount_pairs(self, cells: list[str]) -> list[tuple[str, Decimal | None]]:
        """Read the transaction and settlement (currency, amount) pairs, in that order.

        The cells are either [CNY, 金额, CNY, 金额] or [CNY金额, CNY金额].
        """
        if cells and _CURRENCY_RE.match(cells[0]):
            printed = list(zip(cells[0::2], cells[1::2], strict=False))[:2]
            return [(code, self._parse_amount(amount)) for code, amount in printed]
        pairs: list[tuple[str, Decimal | None]] = []
        for cell in cells[:2]:
            match = re.match(r"([A-Z]{3})([\d,.-]+)", cell)
            if match:
                pairs.append((match.group(1), self._parse_amount(match.group(2))))
        return pairs

    def _parse_amount(self, amount_str: str) -> Decimal | None:
        try:
            cleaned = amount_str.replace(",", "").strip()
            return Decimal(cleaned)
        except Exception:
            return None


def _is_unbilled_refund(description: str) -> bool:
    return description.startswith(_UNBILLED_REFUND_PREFIX)


def _cycle(match: re.Match[str] | None) -> tuple[date, date] | None:
    if match is None:
        return None
    y1, m1, d1, y2, m2, d2 = map(int, match.groups())
    return date(y1, m1, d1), date(y2, m2, d2)


def _pdf_row(cells: list[str]) -> list[str] | None:
    if len(cells) < 7 or not (
        _DATE_RE.match(cells[0])
        and _DATE_RE.match(cells[1])
        and _CARD_RE.match(cells[2])
        and _CURRENCY_RE.match(cells[-4])
        and _CURRENCY_RE.match(cells[-2])
    ):
        return None
    return [*cells[:3], " ".join(cells[3:-4]), *cells[-4:]]
