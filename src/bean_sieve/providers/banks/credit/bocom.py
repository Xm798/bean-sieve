"""Bank of Communications (交通银行) credit card statement provider."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import ORIGINAL_AMOUNT, ORIGINAL_CURRENCY
from ....core.types import Transaction
from ... import register_provider
from ..._tabular import (
    CURRENCY_SYMBOLS,
    grouped_decimal,
    iso_currency,
    masked_card_last4,
)
from ...base import BaseProvider

logger = logging.getLogger(__name__)

_FULL_DATE_RE = re.compile(r"^\d{4}[-/]\d{2}[-/]\d{2}$")
_ROW_DATE_RE = re.compile(r"^(?:\d{4}[-/])?\d{2}[-/]\d{2}$")
_CARD_ROW_RE = re.compile(r"卡号末四位\s*(\d{4})")
_SECTION_HEADING_RE = re.compile(
    r"还款[、／/]退货(?:[、／/]|及)费用返还明细"
    r"|消费[、／/]取现(?:[、／/]|及)其他费用明细"
    r"|消费信贷分期交易明细"
)
# 2018–2019 statements list the credit that converts a purchase into 天使贷
# installments under the spending heading.
_INSTALMENT_CONVERSION_RE = re.compile(r"^天使贷转分期")
# A purchase converted to installments at the till: the statement lists it
# beside the installments themselves but bills only the monthly instalments.
_INSTALMENT_PURCHASE_RE = re.compile(
    r"^消费 (?:商户分期|扫码分期|好享贷|好商贷)-.*-分\d+期$|^商户分期 消费 .*<00/\d+>$"
)
_SUMMARY_HEADING = "本期账务说明"
_CURRENCY_SIGNS = "".join(CURRENCY_SYMBOLS)
_SUMMARY_VALUE_RE = re.compile(rf"([{_CURRENCY_SIGNS}])?\s*(?:(-?[\d,]+\.\d\d)|---)")
_SUMMARY_ACCOUNTS = {"人民币账户": "CNY", "美元账户": "USD"}
# The column header of the late-2018–2019 layout, which prints no 本期账务说明;
# the layouts before and after it write the slash half-width.
_UNSUMMARISED_LAYOUT_HEADER = "入账币种／金额"


@dataclass(frozen=True)
class _Row:
    trans_date: str
    post_date: str
    card_last4: str | None
    description: str
    original_amount: str
    billed_amount: str


@register_provider
class BOCOMCreditProvider(BaseProvider):
    """
    Bank of Communications email statements.

    Transaction sections:
    - 还款、退货、费用返还明细: payments/refunds (negative amounts)
    - 消费、取现、其他费用明细: spending/cash advances (positive amounts)

    BOCOM sends two statement layouts:
    - Legacy row cells: '', 交易日期 (MM/DD, or YYYY/MM/DD until 2021), 记账日期,
      卡末四位, 交易说明, 交易金额 (original currency, e.g. "HKD41.00"),
      入账金额 (billed currency, e.g. "CNY37.00").
    - Detail row cells: 交易日期 (YYYY-MM-DD, or YYYY/MM/DD until 2018), 记账日期,
      交易说明, 交易币种/金额 ("HKD 41.00"), 入账币种/金额. The card is given
      by a "卡号末四位 1234" row above its transactions, and only where the
      table groups them by card; otherwise the rows belong to the statement's
      own card. Section headings read "…及费用返还明细" / "…及其他费用明细".

    Statements up to 2019 put the section heading in the table's own first row,
    with "／" or "/" between the items, and list installments billed this cycle
    under a third heading, "消费信贷分期交易明细", as spending.

    The rows are checked against the 本期账务说明 summary, except purchases
    converted to installments at the till, which the statement lists without
    totalling them. Only the net change is checked, not its split into 还款
    and charges: a 2021 自助分期 conversion added an unlisted entry of equal
    amount to both sides. Statements of the late-2018–2019 layout print no
    summary; any other statement without a readable one logs a warning.
    """

    provider_id = "bocom_credit"
    provider_name = "交通银行信用卡"
    supported_formats = [".eml"]
    filename_keywords = ["交通银行"]
    content_keywords = ["交通银行信用卡电子账单"]
    per_card_statement = True  # BOCOM sends separate statements per card
    refund_by_description = True

    def parse(self, file_path: Path) -> list[Transaction]:
        html = self.extract_html_from_eml(file_path)
        soup = self.parse_html(html)

        text = soup.get_text()
        statement_period = self._extract_statement_period(text)
        statement_card = masked_card_last4(text)

        transactions: list[Transaction] = []
        tables = soup.find_all("table")
        row_counter = 0

        for table in tables:
            # Layout tables wrap the detail tables, so only a leaf table's rows
            # are read, each once.
            if table.find_all("table"):
                continue

            rows = table.find_all("tr")
            trans_rows: list[_Row] = []
            first_row = None
            card_last4 = statement_card
            for row in rows:
                cells = row.find_all("td")
                cell_texts = [c.get_text(strip=True) for c in cells]
                if len(cells) >= 7 and _ROW_DATE_RE.match(cell_texts[1]):
                    trans_date, post_date, row_card, desc, orig, billed = cell_texts[
                        1:7
                    ]
                elif len(cells) == 5 and _FULL_DATE_RE.match(cell_texts[0]):
                    trans_date, post_date, desc, orig, billed = cell_texts
                    row_card = card_last4
                else:
                    if len(cells) == 1 and (
                        card_match := _CARD_ROW_RE.search(cell_texts[0])
                    ):
                        card_last4 = card_match.group(1)
                    continue
                if first_row is None:
                    first_row = row
                trans_rows.append(
                    _Row(trans_date, post_date, row_card, desc, orig, billed)
                )

            if first_row is None:
                continue

            section = self._detect_section(first_row)

            for trans_row in trans_rows:
                row_counter += 1
                txn = self._parse_row(
                    trans_row, section, file_path, row_counter, statement_period
                )
                if txn:
                    transactions.append(txn)

        summary_text = soup.get_text("|", strip=True)
        summary = self._read_summary(summary_text, file_path)
        if summary is not None:
            self._check_summary(summary, transactions, file_path)
        elif _UNSUMMARISED_LAYOUT_HEADER not in summary_text:
            logger.warning(
                "%s: %s found no account summary; the rows are not checked",
                file_path,
                self.provider_id,
            )
        self.stamp_cycle(transactions, statement_period)
        return transactions

    def coverage(
        self,
        file_path: Path,  # noqa: ARG002
        transactions: list[Transaction],
    ) -> list[Coverage]:
        """Cover each card for the printed cycle.

        A reissue is sent in the same format as the original, so both are one
        source kind and the earlier file on the command line wins.
        """
        return self.cycle_coverages(transactions)

    def is_refund(self, tx: Transaction) -> bool:
        # "payment" includes repayments and fee credits, unlike refund_sections.
        return tx.metadata.get("section") == "payment" and super().is_refund(tx)

    def _detect_section(self, first_row) -> str | None:
        """Detect section type from the nearest heading before the table's rows.

        Searching from the first transaction row also finds a heading the table
        holds in its own first row.
        """
        heading = first_row.find_previous(string=_SECTION_HEADING_RE)
        if heading is None:
            return None
        return "payment" if "还款" in heading else "spending"

    @staticmethod
    def _read_summary(text: str, file_path: Path) -> dict[str, list[Decimal]] | None:
        """Read the 本期账务说明 terms per currency, 本期应还款 first.

        Returns None for a statement that prints no summary; a currency whose
        terms all print "---" is left out.
        """
        start = text.find(_SUMMARY_HEADING)
        if start < 0:
            return None
        formula = text.find("=", start)
        end = text.find("明细", formula) if formula >= 0 else -1
        values = list(_SUMMARY_VALUE_RE.finditer(text, formula, end)) if end > 0 else []
        if not values:
            raise ValueError(f"{file_path}: the account summary cannot be read")
        terms = 3 + text.count("+", formula, values[0].start())

        groups: dict[str, list[re.Match[str]]] = {}
        accounts = [
            (pos, currency)
            for label, currency in _SUMMARY_ACCOUNTS.items()
            if (pos := text.find(label, formula, end)) >= 0
        ]
        if accounts:
            for pos, currency in accounts:
                groups[currency] = [m for m in values if m.start() > pos][:terms]
        else:
            for match in values:
                if match.group(1) is None:
                    raise ValueError(
                        f"{file_path}: an account summary value has no currency"
                    )
                groups.setdefault(CURRENCY_SYMBOLS[match.group(1)], []).append(match)

        summary: dict[str, list[Decimal]] = {}
        for currency, matches in groups.items():
            amounts = [m.group(2) for m in matches]
            if all(a is None for a in amounts) and len(amounts) == terms:
                continue
            if len(amounts) != terms or None in amounts:
                raise ValueError(
                    f"{file_path}: the {currency} account summary cannot be read"
                )
            summary[currency] = [grouped_decimal(a) for a in amounts if a is not None]
        return summary

    @staticmethod
    def _check_summary(
        summary: dict[str, list[Decimal]],
        transactions: list[Transaction],
        file_path: Path,
    ) -> None:
        if not summary:
            return
        listed: defaultdict[str, Decimal] = defaultdict(Decimal)
        for tx in transactions:
            listed[tx.currency] += tx.amount
        for currency in listed.keys() - summary.keys():
            raise ValueError(
                f"{file_path}: {currency} rows have no account summary to check"
            )
        for currency, (balance, previous, credits, *charges) in summary.items():
            if previous - credits + sum(charges) != balance:
                raise ValueError(
                    f"{file_path}: the {currency} account summary does not add "
                    "up to its 本期应还款"
                )
            if listed[currency] != balance - previous:
                raise ValueError(
                    f"{file_path}: {currency} rows do not add up to the change "
                    "from 上期应还款 to 本期应还款"
                )

    def _extract_statement_period(self, text: str) -> tuple[date, date] | None:
        match = re.search(r"(\d{4})/(\d{2})/(\d{2})-(\d{4})/(\d{2})/(\d{2})", text)
        if match:
            start = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            end = date(int(match.group(4)), int(match.group(5)), int(match.group(6)))
            return (start, end)
        return None

    def _parse_row(
        self,
        row: _Row,
        section: str | None,
        file_path: Path,
        row_idx: int,
        statement_period: tuple[date, date] | None,
    ) -> Transaction | None:
        if _INSTALMENT_PURCHASE_RE.search(row.description):
            logger.warning(
                "Skipping unbilled installment purchase, row %d of %s",
                row_idx + 1,
                file_path,
            )
            return None
        if statement_period is None and not _FULL_DATE_RE.match(row.trans_date):
            raise ValueError(
                f"{file_path}: rows carry no year and the statement period is "
                "not printed, so their dates cannot be resolved"
            )
        try:
            trans_date = self._parse_row_date(row.trans_date, statement_period)
            # Some 2021 rows print a single digit in place of the post date.
            post_date = (
                self._parse_row_date(row.post_date, statement_period)
                if _ROW_DATE_RE.match(row.post_date)
                else None
            )
        except ValueError:
            return None

        amount, currency = self._parse_amount(row.billed_amount)
        if amount is None:
            return None

        # Amounts print unsigned; the section gives the direction.
        credit = section == "payment" or bool(
            _INSTALMENT_CONVERSION_RE.match(row.description)
        )
        amount = -abs(amount) if credit else abs(amount)

        metadata: dict = {
            "original_date": row.trans_date,
            "section": section or "unknown",
        }
        original_amount, original_currency = self._parse_amount(row.original_amount)
        if original_amount is not None and original_currency != currency:
            metadata[ORIGINAL_AMOUNT] = original_amount
            metadata[ORIGINAL_CURRENCY] = original_currency

        return Transaction(
            date=trans_date,
            post_date=post_date,
            amount=amount,
            currency=currency,
            description=row.description,
            card_last4=row.card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row_idx + 1,
            metadata=metadata,
        )

    def _parse_row_date(
        self, date_str: str, statement_period: tuple[date, date] | None
    ) -> date:
        if _FULL_DATE_RE.match(date_str):
            return date.fromisoformat(date_str.replace("/", "-"))
        assert statement_period is not None
        return self._parse_date_with_period(date_str, statement_period)

    def _parse_date_with_period(
        self, date_str: str, statement_period: tuple[date, date]
    ) -> date:
        """Resolve a MM/DD row to the latest such date on or before the period end.

        The statement closes on its period end, so a December row on a January
        statement is the previous December, and a November row on that same
        statement a settlement delayed from the November before it.
        """
        month, day = map(int, date_str.split("/"))
        return self.resolve_month_day(month, day, statement_period[1])

    def _parse_amount(self, amount_str: str) -> tuple[Decimal | None, str]:
        """Read 'CNY10.00' or 'USD 10.00'; an unreadable cell gives (None, 'CNY')."""
        match = re.match(r"([A-Z]{3})\s*([\d,]+\.?\d*)", amount_str)
        if not match:
            return None, "CNY"

        currency = iso_currency(match.group(1))
        amount_num = match.group(2).replace(",", "")

        try:
            return Decimal(amount_num), currency
        except Exception:
            return None, currency
