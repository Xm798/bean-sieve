"""JD.com (京东) payment platform statement provider."""

from __future__ import annotations

import csv
import logging
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ...core.types import DropReason, Transaction
from .. import register_provider
from .._tabular import find_csv_header_line, looks_like_date, read_text_lines
from ..base import BaseProvider

_HEADER_CELL = "交易时间"


def _normalize(line: str) -> str:
    # "datetime\t,field,...,field\t,field\t,field,": the TABs sit inside cells.
    return line.strip().replace("\t", "")


def _split_csv(line: str) -> list[str]:
    return [cell.strip() for cell in next(csv.reader([line]))]


@register_provider
class JDProvider(BaseProvider):
    """
    Provider for JD.com (京东) payment statements.

    File format:
    - Encoding: UTF-8 with BOM
    - Export info and tips, then the column header row, found by its first cell
      交易时间 so the preamble may grow or shrink; a file without one raises
    - Rows are read with the ``csv`` module, so a quoted field may hold commas
    - 交易时间 and the two order-ID cells end with a TAB before their comma
    - Columns: 交易时间, 商户名称, 交易说明, 金额, 收/付款方式, 交易状态, 收/支, 交易分类, 交易订单号, 商家订单号, 备注
    """

    provider_id = "jd"
    provider_name = "京东支付"
    supported_formats = [".csv"]
    filename_keywords = ["京东交易流水"]
    content_keywords = ["京东账号名", "交易订单号", "商家订单号"]
    refunds_netted = True
    reports_drops = True

    def parse(self, file_path: Path) -> list[Transaction]:
        self._reset_drops()
        transactions = []

        lines = read_text_lines(file_path)
        header_idx = find_csv_header_line(lines, _HEADER_CELL)
        if header_idx is None:
            raise ValueError(f"No {_HEADER_CELL} header row in {file_path}")
        columns = _split_csv(_normalize(lines[header_idx]))

        for line_num, line in enumerate(lines[header_idx + 1 :], start=header_idx + 2):
            normalized = _normalize(line)
            if not normalized:
                continue
            try:
                row_data = _split_csv(normalized)
                if not looks_like_date(row_data[0]):
                    continue

                while row_data and row_data[-1] == "":
                    row_data.pop()

                # An empty 备注 is dropped with the trailing fields above.
                if len(row_data) < len(columns) - 1:
                    logging.warning(
                        f"Line {line_num}: too few columns "
                        f"(expected at least {len(columns) - 1}, got {len(row_data)})"
                    )
                    self._record_drop(
                        DropReason.PARSE_ERROR,
                        raw=normalized,
                        source_file=file_path,
                        source_line=line_num,
                        detail=f"too few columns ({len(row_data)})",
                    )
                    continue

                while len(row_data) < len(columns):
                    row_data.append("")

                row = dict(zip(columns, row_data))
                tx = self._parse_row(row, file_path, line_num, normalized)
                if tx:
                    transactions.append(tx)
            except Exception as e:
                logging.warning(f"Failed to parse line {line_num}: {e}")
                self._record_drop(
                    DropReason.PARSE_ERROR,
                    raw=normalized,
                    source_file=file_path,
                    source_line=line_num,
                    detail=str(e),
                )

        return transactions

    def _parse_row(
        self,
        row: dict[str, str],
        file_path: Path,
        line_num: int,
        raw_line: str,
    ) -> Transaction | None:
        if not row.get("交易时间") or not row.get("金额"):
            self._record_drop(
                DropReason.PARSE_ERROR,
                raw=raw_line,
                source_file=file_path,
                source_line=line_num,
                detail="missing 交易时间 or 金额",
            )
            return None

        tx_type = row.get("收/支", "").strip()
        # 不计收支 rows are refunds and internal transfers.
        if tx_type == "不计收支":
            self._record_drop(
                DropReason.TYPE_FILTER,
                raw=raw_line,
                source_file=file_path,
                source_line=line_num,
                detail="不计收支",
            )
            return None

        # 金额 may carry a refund note; the row books the net amount:
        #   "300.00(已退款120.00)" → 180.00
        #   "100.00(已全额退款)" → 0
        amount_str = row["金额"].strip()
        refund_amount = Decimal(0)
        partial_match = re.search(r"\(已退款([\d,.]+)\)", amount_str)
        full_refund = "(已全额退款)" in amount_str
        if partial_match:
            refund_amount = Decimal(partial_match.group(1).replace(",", ""))
            amount_str = amount_str[: partial_match.start()]
        elif full_refund:
            amount_str = re.sub(r"\s*\(已全额退款\)", "", amount_str)
        amount = Decimal(amount_str.replace(",", ""))
        if full_refund:
            refund_amount = amount
        amount -= refund_amount

        if amount == 0:
            self._record_drop(
                DropReason.ZERO_AMOUNT,
                raw=raw_line,
                source_file=file_path,
                source_line=line_num,
                detail="已全额退款" if full_refund else "amount is 0",
            )
            return None

        # 金额 is unsigned; 收入 becomes negative.
        if tx_type == "收入":
            amount = -amount

        dt = datetime.strptime(row["交易时间"].strip(), "%Y-%m-%d %H:%M:%S")

        payment_method = row.get("收/付款方式", "")
        card_last4 = self._extract_card_last4(payment_method)

        description = row.get("交易说明", "").strip()
        payee = row.get("商户名称", "").strip()

        return Transaction(
            date=dt.date(),
            time=dt.time(),
            amount=amount,
            currency="CNY",
            description=description,
            payee=payee if payee else None,
            order_id=row.get("交易订单号", "").strip() or None,
            card_last4=card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=line_num,
            metadata={
                "method": payment_method,
                "transaction_type": tx_type,
                "transaction_status": row.get("交易状态", "").strip(),
                "transaction_category": row.get("交易分类", "").strip(),
                "merchant_order_id": row.get("商家订单号", "").strip(),
                "notes": row.get("备注", "").strip(),
                **({"refund_amount": str(refund_amount)} if refund_amount else {}),
            },
        )

    def _extract_card_last4(self, payment_method: str) -> str | None:
        """Read the card suffix in parentheses.

        Examples:
        - "数字人民币-中国银行钱包(1234)" -> "1234"
        - "中国银行信用卡(5678)" -> "5678"
        - "京东白条" -> None
        """
        if not payment_method:
            return None

        match = re.search(r"\((\d{4})\)", payment_method)
        if match:
            return match.group(1)

        return None
