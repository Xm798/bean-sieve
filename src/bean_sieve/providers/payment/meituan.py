"""Meituan (美团) payment platform statement provider."""

from __future__ import annotations

import csv
import logging
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path

from ...core.types import DropReason, Transaction
from .. import register_provider
from .._tabular import find_csv_header_line, read_text_lines
from ..base import BaseProvider
from ._utils import extract_card_last4


class MeituanTxType(StrEnum):
    """Meituan order direction (收/支 column)."""

    EXPENSE = "支出"
    INCOME = "收入"
    NEUTRAL = "不计收支"
    EMPTY = ""


# The summary block above the column header varies in length.
_HEADER_CELL = "交易创建时间"

_COLUMNS_THROUGH_PAID_AMOUNT = 8

# Date only, unlike Alipay and WeChat: 起始时间：[2025-01-01] 终止时间：[2025-01-31]
STATEMENT_PERIOD_REGEX = re.compile(
    r"起始时间[：:]\s*\[?(\d{4}-\d{2}-\d{2})\]?\s+"
    r"终止时间[：:]\s*\[?(\d{4}-\d{2}-\d{2})\]?"
)


@register_provider
class MeituanProvider(BaseProvider):
    """
    Provider for Meituan (美团) statement CSV files.

    Meituan exports statements as UTF-8 (with BOM) CSV files with:
    - A preamble (metadata, statistics, tips, section title) of varying length,
      then the column header row, found by its first cell 交易创建时间
    - Data columns:
      0: 交易创建时间 (Creation time)
      1: 交易成功时间 (Success time)
      2: 交易类型 (Transaction type, e.g. 支付/退款)
      3: 订单标题 (Order title)
      4: 收/支 (Income/Expense)
      5: 支付方式 (Payment method)
      6: 订单金额 (Order amount with ¥ prefix)
      7: 实付金额 (Actual paid amount with ¥ prefix)
      8: 交易单号 (Order ID)
      9: 商家单号 (Merchant order ID)
      10: 备注 (Remarks)

    Notes:
    - There is no counterparty column; the order title reads
      ``商户名-商品/订单号``, and the part before the first ``-`` is the payee.
    - Refund (退款) rows are standalone income tagged ``#refund``: a refund's
      order ID shares no prefix with the original payment, so it cannot be
      linked to it.
    """

    provider_id = "meituan"
    provider_name = "美团"
    supported_formats = [".csv"]
    filename_keywords = ["美团"]
    content_keywords = ["美团交易账单明细"]
    refund_by_tag = True
    reports_drops = True

    _extract_card_last4 = staticmethod(extract_card_last4)

    def parse(self, file_path: Path) -> list[Transaction]:
        self._reset_drops()
        transactions: list[Transaction] = []

        lines = read_text_lines(file_path)
        header_idx = find_csv_header_line(lines, _HEADER_CELL)
        if header_idx is None:
            raise ValueError(f"No {_HEADER_CELL} header row in {file_path}")

        statement_period = self._extract_statement_period("".join(lines[:header_idx]))

        reader = csv.reader(lines[header_idx + 1 :])
        for line_num, row in enumerate(reader, start=header_idx + 2):
            if not row or all(not cell.strip() for cell in row):
                continue

            if len(row) < _COLUMNS_THROUGH_PAID_AMOUNT:
                self._drop(
                    DropReason.PARSE_ERROR,
                    row,
                    file_path,
                    line_num,
                    f"too few columns ({len(row)})",
                )
                continue

            try:
                txn = self._parse_row(row, file_path, line_num, statement_period)
            except Exception as e:
                logging.warning(f"Failed to parse line {line_num} in {file_path}: {e}")
                self._drop(DropReason.PARSE_ERROR, row, file_path, line_num, str(e))
                continue
            if txn:
                transactions.append(txn)

        return transactions

    def _parse_row(
        self,
        row: list[str],
        file_path: Path,
        line_num: int,
        statement_period: tuple[date, date] | None = None,
    ) -> Transaction | None:
        # Meituan appends a tab to order and merchant IDs.
        row = [field.strip() for field in row]

        create_time_str = row[0]
        success_time_str = row[1]
        tx_type_str = row[2]
        title = row[3]
        direction_str = row[4]
        method = row[5]
        order_amount_str = row[6]
        paid_amount_str = row[7]
        order_id = row[8] if len(row) > 8 else ""
        merchant_id = row[9] if len(row) > 9 else ""
        remarks = row[10] if len(row) > 10 else ""

        try:
            direction = MeituanTxType(direction_str)
        except ValueError:
            self._drop(
                DropReason.UNKNOWN_TX_TYPE, row, file_path, line_num, direction_str
            )
            return None
        # A blank 收/支 and 不计收支 are deliberate skips.
        if direction in (MeituanTxType.EMPTY, MeituanTxType.NEUTRAL):
            self._drop(
                DropReason.TYPE_FILTER,
                row,
                file_path,
                line_num,
                direction_str or "empty 收/支",
            )
            return None

        time_str = success_time_str or create_time_str
        tx_datetime = datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")

        # 实付金额 is what left the account; 订单金额 is before discounts.
        amount = self._parse_amount(paid_amount_str)
        if amount is None:
            self._drop(
                DropReason.PARSE_ERROR,
                row,
                file_path,
                line_num,
                f"unreadable 实付金额 {paid_amount_str!r}",
            )
            return None

        # Expenses are positive, income negative.
        if direction == MeituanTxType.INCOME and amount > 0:
            amount = -amount

        # A title without "-" (e.g. "话费充值100元") has no payee.
        payee: str | None = None
        description = title
        if "-" in title:
            prefix, remainder = title.split("-", 1)
            payee = prefix.strip() or None
            description = remainder.strip() or title

        metadata: dict[str, str] = {
            "tx_type": tx_type_str,
            "method": method,
        }
        if merchant_id:
            metadata["merchant_id"] = merchant_id
        if remarks and remarks != "/":
            metadata["remarks"] = remarks
        order_amount = self._parse_amount(order_amount_str)
        if order_amount is not None and order_amount != abs(amount):
            metadata["order_amount"] = str(order_amount)

        tags = ["refund"] if tx_type_str == "退款" else []

        return Transaction(
            date=tx_datetime.date(),
            time=tx_datetime.time(),
            amount=amount,
            currency="CNY",
            description=description,
            payee=payee,
            order_id=order_id or None,
            card_last4=self._extract_card_last4(method),
            provider=self.provider_id,
            source_file=file_path,
            source_line=line_num,
            statement_period=statement_period,
            tags=tags,
            metadata=metadata,
        )

    @staticmethod
    def _parse_amount(value: str) -> Decimal | None:
        cleaned = value.lstrip("¥￥").replace(",", "").strip()
        if not cleaned:
            return None
        try:
            return Decimal(cleaned)
        except (InvalidOperation, ValueError):
            return None

    def _drop(
        self,
        reason: DropReason,
        row: list[str],
        file_path: Path,
        line_num: int,
        detail: str,
    ) -> None:
        self._record_drop(
            reason,
            raw=",".join(row),
            source_file=file_path,
            source_line=line_num,
            detail=detail,
        )

    def _extract_statement_period(self, header_text: str) -> tuple[date, date] | None:
        match = STATEMENT_PERIOD_REGEX.search(header_text)
        if match:
            start_date = date.fromisoformat(match.group(1))
            end_date = date.fromisoformat(match.group(2))
            return (start_date, end_date)
        return None
