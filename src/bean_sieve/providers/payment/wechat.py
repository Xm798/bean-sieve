"""WeChat Pay statement provider."""

from __future__ import annotations

import csv
import logging
import re
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from openpyxl import load_workbook

from ...core.metadata_keys import WITHDRAWAL_TARGET
from ...core.preset_rules import PresetRule, PresetRuleAction, PresetRuleCondition
from ...core.types import DropReason, Transaction
from .. import register_provider
from .._tabular import amount_cell_str, find_csv_header_line
from ..base import BaseProvider
from ._utils import extract_card_last4

logger = logging.getLogger(__name__)


class WechatOrderType(StrEnum):
    """WeChat order type (收/支 column)."""

    EXPENSE = "支出"
    INCOME = "收入"
    NEUTRAL = "/"


class WechatTxType(StrEnum):
    """WeChat transaction type (交易类型 column)."""

    CASH_IN = "零钱充值"
    CASH_WITHDRAW = "零钱提现"
    MERCHANT_WITHDRAW = "经营账户提现"
    MERCHANT_TOP_UP = "经营账户充值"
    CREDIT_CARD_REPAY = "信用卡还款"


# 零钱通转出-到招商银行(1234): the destination follows "到"
LINGQIANTONG_OUT_PREFIX = "^零钱通转出-到"
LINGQIANTONG_OUT_REGEX = re.compile(LINGQIANTONG_OUT_PREFIX + "(.+)$")

# 转入零钱通-来自招商银行(1234): the source follows "来自"
LINGQIANTONG_IN_PREFIX = "^转入零钱通-来自"
LINGQIANTONG_IN_REGEX = re.compile(LINGQIANTONG_IN_PREFIX + "(.+)$")

# 交易对方 of a 信用卡还款 row, e.g. 招商银行信用卡还款; it names no card suffix.
CREDIT_CARD_REPAY_SUFFIX = "还款"

# The column header row; the summary block above it varies in length by format.
WECHAT_HEADER_CELL = "交易时间"

_COL_AMOUNT = 5

COMMISSION_REGEX = re.compile(r"\d+\.\d{2}")

# Remarks such as 已优惠¥10.00
REBATE_REGEX = re.compile(r"已优惠¥?(\d+\.?\d*)")


def _non_empty_cell(value: object) -> str | None:
    text = str(value or "").strip()
    return text if text and text != "/" else None


def _is_red_packet(tx: Transaction) -> bool:
    return "红包" in str(tx.metadata.get("tx_type") or "")


# 起始时间：[2025-01-01 00:00:00] 终止时间：[2025-01-31 23:59:59]
STATEMENT_PERIOD_REGEX = re.compile(
    r"起始时间[：:]\s*\[?(\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}:\d{2}\]?\s*"
    r"终止时间[：:]\s*\[?(\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}:\d{2}\]?"
)


@register_provider
class WechatProvider(BaseProvider):
    """
    Provider for WeChat Pay (微信支付) statement files.

    WeChat exports statements as either CSV or XLSX files with:
    - 17 header lines (metadata, statistics, notes)
    - Data columns:
      0: 交易时间 (Transaction time)
      1: 交易类型 (Transaction type)
      2: 交易对方 (Counterparty)
      3: 商品 (Item)
      4: 收/支 (Income/Expense)
      5: 金额(元) (Amount with ¥ prefix)
      6: 支付方式 (Payment method)
      7: 当前状态 (Status)
      8: 交易单号 (Transaction ID)
      9: 商户单号 (Merchant order ID)
      10: 备注 (Remarks)
    """

    provider_id = "wechat"
    provider_name = "微信支付"
    supported_formats = [".csv", ".xlsx"]
    filename_keywords = ["微信", "wechat", "weixin"]
    content_keywords = ["微信支付账单明细", "微信支付账单"]
    reports_drops = True

    _extract_card_last4 = staticmethod(extract_card_last4)

    def is_refund(self, tx: Transaction) -> bool:
        tx_type = str(tx.metadata.get("tx_type") or "")
        if not (
            tx.is_income
            and tx.metadata.get("order_type") == WechatOrderType.INCOME
            and tx_type.endswith("-退款")
            and tx_type.removesuffix("-退款").strip()
        ):
            return False
        if _is_red_packet(tx):
            return _non_empty_cell(tx.order_id) is not None
        return True

    def refund_key(self, tx: Transaction) -> str | None:
        # Red-packet refunds print the sent packet's merchant_id as their order_id.
        if not _is_red_packet(tx):
            return None
        if tx.is_expense:
            return _non_empty_cell(tx.metadata.get("merchant_id"))
        if self.is_refund(tx):
            return _non_empty_cell(tx.order_id)
        return None

    def is_refunded(self, tx: Transaction) -> bool:
        # Red packets pair by refund_key; return False so unkeyed fallback cannot claim one.
        if _is_red_packet(tx):
            return False
        return tx.metadata.get("status") == "已全额退款"

    def refund_method(self, tx: Transaction) -> str | None:
        return _non_empty_cell(tx.metadata.get("method"))

    def parse(self, file_path: Path) -> list[Transaction]:
        self._reset_drops()
        suffix = file_path.suffix.lower()

        if suffix == ".xlsx":
            return self._parse_xlsx(file_path)
        else:
            return self._parse_csv(file_path)

    def _parse_xlsx(self, file_path: Path) -> list[Transaction]:
        transactions = []

        wb = load_workbook(file_path, read_only=True, data_only=True)
        ws = wb.active
        if ws is None:
            raise ValueError(f"No active sheet in {file_path}")

        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        header_idx = next(
            (i for i, row in enumerate(rows) if row and row[0] == WECHAT_HEADER_CELL),
            None,
        )
        if header_idx is None:
            raise ValueError(f"No {WECHAT_HEADER_CELL} header row in {file_path}")

        header_text = "\n".join(
            " ".join(str(cell) for cell in row if cell is not None)
            for row in rows[:header_idx]
        )
        statement_period = self._extract_statement_period(header_text)

        for line_num, row in enumerate(rows):
            if line_num <= header_idx:
                continue

            row_data = [
                ""
                if cell is None
                else amount_cell_str(cell)
                if col == _COL_AMOUNT
                else str(cell)
                for col, cell in enumerate(row)
            ]

            if not row_data or all(not cell.strip() for cell in row_data):
                continue

            txn = self._parse_row_or_drop(
                row_data, file_path, line_num + 1, statement_period
            )
            if txn:
                transactions.append(txn)

        return transactions

    def _parse_csv(self, file_path: Path) -> list[Transaction]:
        transactions = []

        for encoding in ["utf-8", "gbk"]:
            try:
                with open(file_path, encoding=encoding, newline="") as f:
                    content = f.read()
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError(f"Cannot decode file {file_path}")

        # WeChat ends its ID cells with a tab.
        content = content.replace("\t", "")

        lines = content.splitlines()
        header_idx = find_csv_header_line(lines, WECHAT_HEADER_CELL)
        if header_idx is None:
            raise ValueError(f"No {WECHAT_HEADER_CELL} header row in {file_path}")
        statement_period = self._extract_statement_period("\n".join(lines[:header_idx]))

        for line_num, row in enumerate(csv.reader(lines)):
            if line_num <= header_idx:
                continue

            if not row or all(not cell.strip() for cell in row):
                continue

            txn = self._parse_row_or_drop(
                row, file_path, line_num + 1, statement_period
            )
            if txn:
                transactions.append(txn)

        return transactions

    def _parse_row_or_drop(
        self,
        row: list[str],
        file_path: Path,
        line_num: int,
        statement_period: tuple[date, date] | None,
    ) -> Transaction | None:
        if len(row) < 10:
            self._record_drop(
                DropReason.PARSE_ERROR,
                raw=",".join(row),
                source_file=file_path,
                source_line=line_num,
                detail=f"too few columns ({len(row)})",
            )
            return None
        try:
            return self._parse_row(row, file_path, line_num, statement_period)
        except Exception as e:
            logger.warning("Failed to parse line %s in %s: %s", line_num, file_path, e)
            self._record_drop(
                DropReason.PARSE_ERROR,
                raw=",".join(row),
                source_file=file_path,
                source_line=line_num,
                detail=str(e),
            )
            return None

    def _parse_row(
        self,
        row: list[str],
        file_path: Path,
        line_num: int,
        statement_period: tuple[date, date] | None = None,
    ) -> Transaction | None:
        row = [field.strip() for field in row]

        tx_time_str = row[0]
        tx_type_str = row[1]
        peer = row[2]
        item = row[3]
        order_type_str = row[4]
        amount_str = row[_COL_AMOUNT]
        method = row[6]
        status = row[7]
        order_id = row[8] if len(row) > 8 else ""
        merchant_id = row[9] if len(row) > 9 else ""
        remarks = row[10] if len(row) > 10 else ""

        order_type = self._get_order_type(order_type_str)
        withdrawal_target: str | None = None
        if order_type == WechatOrderType.NEUTRAL:
            # A withdrawal leaves the wallet, so it books as an expense.
            if tx_type_str in (
                WechatTxType.CASH_WITHDRAW.value,
                WechatTxType.MERCHANT_WITHDRAW.value,
            ):
                order_type = WechatOrderType.EXPENSE
                # method names the destination bank while the money leaves the
                # wallet: the bank becomes the withdrawal target for
                # contra_account resolution and method becomes the wallet, so
                # txn.account resolves to the wallet asset.
                source = (
                    "经营账户"
                    if tx_type_str == WechatTxType.MERCHANT_WITHDRAW.value
                    else "零钱"
                )
                if method and method != source:
                    withdrawal_target = method
                    method = source
            elif status in ("已存入零钱", "已存入经营账户"):
                order_type = WechatOrderType.INCOME
            elif tx_type_str == WechatTxType.MERCHANT_TOP_UP.value:
                order_type = WechatOrderType.EXPENSE
                withdrawal_target = "经营账户"
            elif match := LINGQIANTONG_OUT_REGEX.match(tx_type_str):
                order_type = WechatOrderType.EXPENSE
                withdrawal_target = match.group(1)
                method = "零钱通"
            # The three transfers below name their source in 支付方式.
            elif tx_type_str == WechatTxType.CASH_IN.value:
                order_type = WechatOrderType.INCOME
                withdrawal_target = method
                method = "零钱"
            elif match := LINGQIANTONG_IN_REGEX.match(tx_type_str):
                order_type = WechatOrderType.INCOME
                withdrawal_target = _non_empty_cell(method) or match[1]
                method = "零钱通"
            elif tx_type_str == WechatTxType.CREDIT_CARD_REPAY.value:
                order_type = WechatOrderType.EXPENSE
                withdrawal_target = peer.removesuffix(CREDIT_CARD_REPAY_SUFFIX)
            else:
                logger.warning(
                    "Skipped line %s in %s: no direction known for 交易类型 %s",
                    line_num,
                    file_path,
                    tx_type_str,
                )
                self._record_drop(
                    DropReason.UNKNOWN_TX_TYPE,
                    raw=",".join(row),
                    source_file=file_path,
                    source_line=line_num,
                    detail=f"交易类型: {tx_type_str}"
                    if tx_type_str
                    else "交易类型为空",
                )
                return None

        tx_datetime = datetime.strptime(tx_time_str, "%Y-%m-%d %H:%M:%S")

        amount_str = amount_str.lstrip("¥").strip()
        amount = Decimal(amount_str)

        commission = Decimal("0")
        if "服务费" in remarks:
            match = COMMISSION_REGEX.search(remarks)
            if match:
                commission = Decimal(match.group())
                # The amount column is gross: a withdrawal takes it all from the
                # wallet, while a collection credits the wallet net of the fee.
                if order_type == WechatOrderType.INCOME:
                    amount = amount - commission

        # The ¥ sign marks a CNY rebate.
        rebate = Decimal("0")
        rebate_currency: str | None = None
        if "已优惠" in remarks and "¥" in remarks:
            match = REBATE_REGEX.search(remarks)
            if match:
                rebate = Decimal(match.group(1))
                rebate_currency = "CNY"

        # Expenses are positive, income negative.
        if order_type == WechatOrderType.INCOME:
            amount = -amount

        description = _non_empty_cell(item) or tx_type_str

        return Transaction(
            date=tx_datetime.date(),
            time=tx_datetime.time(),
            amount=amount,
            currency="CNY",
            description=description,
            payee=peer,
            order_id=order_id,
            # Taken from the funding wallet, never the destination card: a card
            # suffix would make this row look like the bank statement's incoming
            # posting and get it deduplicated away.
            card_last4=self._extract_card_last4(method),
            provider=self.provider_id,
            source_file=file_path,
            source_line=line_num,
            statement_period=statement_period,
            fee=commission or None,
            metadata={
                "tx_type": tx_type_str,
                "method": method,
                "status": status,
                "merchant_id": merchant_id,
                "remarks": remarks,
                "order_type": order_type_str,
                "commission": str(commission) if commission else None,
                "rebate": str(rebate) if rebate else None,
                "rebate_currency": rebate_currency,
                WITHDRAWAL_TARGET: withdrawal_target,
            },
        )

    def _get_order_type(self, order_type_str: str) -> WechatOrderType:
        order_type_str = order_type_str.strip()
        try:
            return WechatOrderType(order_type_str)
        except ValueError:
            return WechatOrderType.NEUTRAL

    def _extract_statement_period(self, header_text: str) -> tuple[date, date] | None:
        match = STATEMENT_PERIOD_REGEX.search(header_text)
        if match:
            start_date = date.fromisoformat(match.group(1))
            end_date = date.fromisoformat(match.group(2))
            return (start_date, end_date)
        return None

    @classmethod
    def get_preset_rules(cls) -> list[PresetRule]:
        return [
            PresetRule(
                rule_id="wechat_to_balance",
                name="零钱收款",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"status": r"已存入零钱"},
                ),
                action=PresetRuleAction(account_keyword="零钱"),
                priority=90,
            ),
            PresetRule(
                rule_id="wechat_to_merchant",
                name="经营账户收款",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"status": r"已存入经营账户"},
                ),
                action=PresetRuleAction(account_keyword="经营账户"),
                priority=90,
            ),
            PresetRule(
                rule_id="wechat_cash_withdraw",
                name="零钱提现",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"tx_type": r"^零钱提现$"},
                ),
                action=PresetRuleAction(
                    account_keyword="零钱",
                    contra_account_metadata_key=WITHDRAWAL_TARGET,
                ),
                priority=90,
            ),
            PresetRule(
                rule_id="wechat_merchant_withdraw",
                name="经营账户提现",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"tx_type": r"^经营账户提现$"},
                ),
                action=PresetRuleAction(
                    account_keyword="经营账户",
                    contra_account_metadata_key=WITHDRAWAL_TARGET,
                ),
                priority=90,
            ),
            PresetRule(
                rule_id="wechat_merchant_top_up",
                name="经营账户充值",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"tx_type": r"^经营账户充值$"},
                ),
                # The funding side resolves through the row's method "零钱": a
                # "零钱" keyword would also hit a "零钱通" pattern.
                action=PresetRuleAction(
                    contra_account_metadata_key=WITHDRAWAL_TARGET,
                ),
                priority=90,
            ),
            # "零钱通" is not a substring of a "零钱" pattern, so this keyword
            # resolves to the 零钱通 mapping whatever order the mappings are in.
            PresetRule(
                rule_id="wechat_lingqiantong_out",
                name="零钱通转出",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"tx_type": LINGQIANTONG_OUT_PREFIX},
                ),
                action=PresetRuleAction(
                    account_keyword="零钱通",
                    contra_account_metadata_key=WITHDRAWAL_TARGET,
                ),
                priority=90,
            ),
            PresetRule(
                rule_id="wechat_lingqiantong_in",
                name="转入零钱通",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"tx_type": LINGQIANTONG_IN_PREFIX},
                ),
                action=PresetRuleAction(
                    account_keyword="零钱通",
                    contra_account_metadata_key=WITHDRAWAL_TARGET,
                ),
                priority=90,
            ),
            # The wallet side of the two below resolves through the row's
            # method, like 经营账户充值.
            PresetRule(
                rule_id="wechat_cash_top_up",
                name="零钱充值",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"tx_type": r"^零钱充值$"},
                ),
                action=PresetRuleAction(
                    contra_account_metadata_key=WITHDRAWAL_TARGET,
                ),
                priority=90,
            ),
            # 信用卡还款 names only the bank, so its card resolves through a
            # pattern such as "招商银行信用卡"; a card-specific pattern stays
            # unresolved and the row keeps the default contra account.
            PresetRule(
                rule_id="wechat_credit_card_repay",
                name="信用卡还款",
                provider="wechat",
                condition=PresetRuleCondition(
                    metadata={"tx_type": r"^信用卡还款$"},
                ),
                action=PresetRuleAction(
                    contra_account_metadata_key=WITHDRAWAL_TARGET,
                ),
                priority=90,
            ),
        ]
