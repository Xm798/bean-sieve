"""ICBC (工商银行) debit card statement provider."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.types import Transaction
from ... import register_provider
from ..._tabular import first_masked_card_last4, join_description, to_decimal
from ...base import BaseProvider
from .._icbc import icbc_detail_layout, read_icbc_detail


@register_provider
class ICBCDebitProvider(BaseProvider):
    """
    Provider for ICBC (工商银行) debit card CSV statements (明细查询文件下载).

    File format:
    - Encoding: UTF-8 with BOM
    - Header: 6 metadata lines, then column header at line 7
    - Columns (15): 交易日期, 摘要, 交易详情, 交易场所, 交易国家或地区简称,
      钞/汇, 交易金额(收入), 交易金额(支出), 交易币种,
      记账金额(收入), 记账金额(支出), 记账币种, 余额, 对方户名, 对方账户
    - Footer: summary row starting with "人民币合计"
    - Amounts use thousand separators (commas)

    Online banking names the credit card download ``hisdetail<digits>`` too,
    so the file is recognised by its header (钞/汇, no 记账日期); the credit
    layout belongs to icbc_credit.
    """

    provider_id = "icbc_debit"
    provider_name = "工商银行借记卡"
    supported_formats = [".csv"]
    content_keywords: list[str] = []
    per_card_statement = True  # ICBC exports one statement per card

    COLUMNS = {
        "date": "交易日期",
        "summary": "摘要",
        "detail": "交易详情",
        "location": "交易场所",
        "income": "记账金额(收入)",
        "expense": "记账金额(支出)",
        "balance": "余额",
        "counterparty": "对方户名",
        "counter_account": "对方账户",
    }

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        head = cls._read_file_header(file_path, cls.CONTENT_HEADER_CHARS)
        return icbc_detail_layout(head) == "debit"

    def parse(self, file_path: Path) -> list[Transaction]:
        detail = read_icbc_detail(file_path, "debit", self.COLUMNS)
        cols = detail.columns
        card_last4 = first_masked_card_last4(detail.preamble)

        transactions = []
        for row_num, row in detail.rows:
            txn = self._parse_row(row, cols, row_num, card_last4, file_path)
            if txn:
                transactions.append(txn)

        # The export lists rows newest first and has no time column, so the
        # reversal is what keeps same-date rows in booking order for the
        # balance directive.
        transactions.reverse()
        self.assign_statement_periods(transactions)
        return transactions

    def _parse_row(
        self,
        row: list[str],
        cols: dict[str, int],
        row_num: int,
        card_last4: str | None,
        file_path: Path,
    ) -> Transaction | None:
        if len(row) <= max(cols["income"], cols["expense"]):
            return None

        def cell(field: str) -> str:
            col = cols[field]
            return row[col] if col < len(row) else ""

        try:
            tx_date = date.fromisoformat(cell("date"))
        except ValueError:
            return None

        amount = self._parse_amount(cell("expense"), cell("income"))
        if amount is None:
            return None

        summary = cell("summary")
        detail = cell("detail")
        location = cell("location")
        counterparty = cell("counterparty")
        counter_account = cell("counter_account")
        balance = cell("balance").replace(",", "")
        description = join_description(summary, detail, location)

        return Transaction(
            date=tx_date,
            amount=amount,
            currency="CNY",
            description=description,
            payee=counterparty or None,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_num,
            metadata={
                "summary": summary,
                **({"detail": detail} if detail else {}),
                **({"location": location} if location else {}),
                **({"balance": balance} if balance else {}),
                **(
                    {"counterparty_account": counter_account} if counter_account else {}
                ),
            },
        )

    @staticmethod
    def _parse_amount(expense_str: str, income_str: str) -> Decimal | None:
        expense = to_decimal(expense_str)
        income = to_decimal(income_str)

        if expense is not None:
            return expense
        if income is not None:
            return -income
        return None
