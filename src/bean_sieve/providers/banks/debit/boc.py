"""Bank of China (中国银行) debit card statement provider."""

from __future__ import annotations

import csv
import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.types import Transaction
from ... import register_provider
from ..._tabular import (
    currency_code,
    find_header_line,
    join_description,
    read_text_lines,
    to_decimal,
)
from ...base import BaseProvider

logger = logging.getLogger(__name__)


@register_provider
class BOCDebitProvider(BaseProvider):
    """
    Provider for Bank of China (中国银行) debit card CSV statements.

    Downloaded from: https://ebsnew.boc.cn/boc15/login.html?locale=zh

    The download is UTF-16 LE with a BOM, tab-separated, newest row first:
    - Columns 交易日期 (date only), 业务摘要, 对方账户名称, 对方账户账号, 币种,
      钞/汇, 收入金额, 支出金额, 余额, 交易渠道, 网点名称, 附言
    - Amounts use thousand separators (commas)
    - Multi-currency support (人民币元, 港币, etc.)
    """

    provider_id = "boc_debit"
    provider_name = "中国银行借记卡"
    supported_formats = [".csv"]
    filename_keywords = ["中国银行"]
    content_keywords = ["业务摘要"]
    per_card_statement = True  # BOC exports one statement per card
    unkeyed_rows_share_account = True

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

    def parse(self, file_path: Path) -> list[Transaction]:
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
