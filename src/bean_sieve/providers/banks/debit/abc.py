"""Agricultural Bank of China (农业银行) debit card statement provider."""

from __future__ import annotations

import logging
import re
from datetime import date, time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ....core.types import DropReason, Transaction
from ... import register_provider
from ..._tabular import (
    amount_cell_str,
    join_description,
    load_openpyxl_workbook,
    looks_like_date,
    masked_card_last4,
    sheet_head_contains,
)
from ...base import BaseProvider

logger = logging.getLogger(__name__)


@register_provider
class ABCDebitProvider(BaseProvider):
    """
    Provider for Agricultural Bank of China (农业银行) debit card XLSX statements.

    Downloaded from: https://perbank.abchina.com/EbankSite/ebank/startup
    Path: 个人网上银行 → 账户明细查询 → 导出

    File format:
    - Format: XLSX (may have .xls extension)
    - Row 1: "账户明细查询"
    - Row 2: account info (账户, 户名, 起始/截止日期)
    - Row 3: column headers
    - Row 4+: data rows
    - Columns: 交易日期, 交易时间, 交易金额, 本次余额, 对方户名, 对方账号,
               交易行, 交易渠道, 交易类型, 交易用途, 交易摘要
    - All cells are string type
    """

    provider_id = "abc_debit"
    provider_name = "农业银行借记卡"
    supported_formats = [".xlsx", ".xls"]
    filename_pattern = re.compile(r"detail\d{8}")
    per_card_statement = True  # ABC exports one statement per card
    reports_drops = True

    COL_TX_DATE = 0  # 交易日期
    COL_TX_TIME = 1  # 交易时间
    COL_AMOUNT = 2  # 交易金额 (signed: -expense, +income)
    COL_BALANCE = 3  # 本次余额
    COL_COUNTERPARTY_NAME = 4  # 对方户名
    COL_COUNTERPARTY_ACCOUNT = 5  # 对方账号
    COL_BANK = 6  # 交易行
    COL_CHANNEL = 7  # 交易渠道
    COL_TX_TYPE = 8  # 交易类型
    COL_PURPOSE = 9  # 交易用途
    COL_SUMMARY = 10  # 交易摘要

    HEADER_KEYWORDS = ("交易日期", "交易时间")
    TITLE_MARKER = "账户明细查询"
    # The title is generic, so ABC-specific column names back it up.
    CONTENT_MARKERS = (TITLE_MARKER, "本次余额", "交易用途")

    def parse(self, file_path: Path) -> list[Transaction]:
        self._reset_drops()
        wb = load_openpyxl_workbook(file_path)
        sheet = wb.active
        if sheet is None:
            raise ValueError(f"No active sheet in {file_path}")

        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            return []

        if not rows[0][0] or self.TITLE_MARKER not in str(rows[0][0]):
            logger.warning(
                "Row 1 does not contain '%s' in %s, skipping",
                self.TITLE_MARKER,
                file_path,
            )
            return []

        card_last4 = self._extract_card_last4(rows)
        header_idx = self._find_header_row(rows)

        transactions = []
        for row_idx, row in enumerate(rows[header_idx + 1 :], header_idx + 2):
            txn = self._parse_row(row, row_idx, card_last4, file_path)
            if txn:
                transactions.append(txn)

        self.assign_statement_periods(transactions)
        return transactions

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        return sheet_head_contains(file_path, cls.CONTENT_MARKERS, nrows=10)

    @staticmethod
    def _extract_card_last4(rows: list) -> str | None:
        """Card suffix from the account cell in row 2."""
        if len(rows) < 2 or not rows[1][0]:
            return None
        return masked_card_last4(str(rows[1][0]))

    def _find_header_row(self, rows: list) -> int:
        for idx in range(min(10, len(rows))):
            cell = str(rows[idx][0] or "").strip()
            if any(kw in cell for kw in self.HEADER_KEYWORDS):
                return idx
        return 2

    def _parse_row(
        self,
        row: tuple,
        row_idx: int,
        card_last4: str | None,
        file_path: Path,
    ) -> Transaction | None:
        if not row:
            return None

        date_str = str(row[self.COL_TX_DATE] or "").strip()
        if not looks_like_date(date_str):
            return None

        tx_date = self._parse_date(date_str)
        if tx_date is None:
            self._record_drop(
                DropReason.PARSE_ERROR,
                raw=self._format_raw(row),
                source_file=file_path,
                source_line=row_idx,
                detail=f"invalid date: {date_str}",
            )
            return None

        tx_time = self._parse_time(row[self.COL_TX_TIME])

        amount = self._parse_amount(row[self.COL_AMOUNT])
        if amount is None:
            raw_amount = amount_cell_str(
                "" if row[self.COL_AMOUNT] is None else row[self.COL_AMOUNT]
            )
            self._record_drop(
                DropReason.PARSE_ERROR,
                raw=self._format_raw(row),
                source_file=file_path,
                source_line=row_idx,
                detail=f"invalid amount: {raw_amount}"
                if raw_amount
                else "missing amount",
            )
            return None
        if amount == 0:
            self._record_drop(
                DropReason.ZERO_AMOUNT,
                raw=self._format_raw(row),
                source_file=file_path,
                source_line=row_idx,
                detail="amount is 0",
            )
            return None

        counterparty = str(row[self.COL_COUNTERPARTY_NAME] or "").strip()
        purpose = str(row[self.COL_PURPOSE] or "").strip()
        summary = str(row[self.COL_SUMMARY] or "").strip()
        description = join_description(purpose, summary)

        balance = amount_cell_str(row[self.COL_BALANCE] or "")
        counterparty_account = str(row[self.COL_COUNTERPARTY_ACCOUNT] or "").strip()
        bank = str(row[self.COL_BANK] or "").strip()
        channel = str(row[self.COL_CHANNEL] or "").strip()
        tx_type = str(row[self.COL_TX_TYPE] or "").strip()

        metadata: dict[str, str] = {"summary": summary}
        if balance:
            metadata["balance"] = balance
        if counterparty_account:
            metadata["counterparty_account"] = counterparty_account
        if bank:
            metadata["bank"] = bank
        if channel:
            metadata["channel"] = channel
        if tx_type:
            metadata["tx_type"] = tx_type

        return Transaction(
            date=tx_date,
            time=tx_time,
            amount=amount,
            currency="CNY",
            description=description,
            payee=counterparty or None,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_idx,
            metadata=metadata,
        )

    @staticmethod
    def _format_raw(row: tuple) -> str:
        return ",".join("" if cell is None else str(cell).strip() for cell in row)

    @staticmethod
    def _parse_date(value: str) -> date | None:
        try:
            parts = value.split("-")
            return date(int(parts[0]), int(parts[1]), int(parts[2]))
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _parse_time(value) -> time | None:
        time_str = str(value or "").strip()
        if not time_str:
            return None
        try:
            parts = time_str.split(":")
            return time(int(parts[0]), int(parts[1]), int(parts[2]))
        except (ValueError, IndexError):
            return None

    def _parse_amount(self, value) -> Decimal | None:
        try:
            cleaned = amount_cell_str("" if value is None else value).replace(",", "")
            if not cleaned:
                return None
            d = Decimal(cleaned)
            return -d  # the export signs expenses negative
        except (ValueError, InvalidOperation):
            return None
