"""Wise balance statement CSV provider."""

from __future__ import annotations

import csv
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import IS_REFUND, REFERENCE
from ....core.types import ReconcileContext, Transaction
from ... import register_provider
from ..._tabular import parse_stamp, read_csv_rows
from ...base import BaseProvider

HEADER: tuple[str, ...] = (
    "TransferWise ID",
    "Date",
    "Date Time",
    "Amount",
    "Currency",
    "Description",
    "Payment Reference",
    "Running Balance",
    "Exchange From",
    "Exchange To",
    "Exchange Rate",
    "Payer Name",
    "Payee Name",
    "Payee Account Number",
    "Merchant",
    "Card Last Four Digits",
    "Card Holder Full Name",
    "Attachment",
    "Note",
    "Total fees",
    "Exchange To Amount",
    "Transaction Type",
    "Transaction Details Type",
)

_ID_RE = re.compile(r"^(?P<fee>FEE-)?(?P<prefix>TRANSFER|BALANCE|DIRECT_DEBIT)-\d+$")

# (id prefix, Transaction Type, Transaction Details Type) of every row kind
# the export is known to print; card, interest and cashback rows have column
# semantics nobody has verified, so they are rejected rather than guessed.
_ROW_KINDS = frozenset(
    {
        ("TRANSFER", "CREDIT", "DEPOSIT"),
        ("TRANSFER", "CREDIT", "MONEY_ADDED"),
        ("TRANSFER", "DEBIT", "TRANSFER"),
        ("TRANSFER", "CREDIT", "TRANSFER"),
        ("DIRECT_DEBIT", "DEBIT", "DIRECT_DEBIT"),
        ("BALANCE", "DEBIT", "CONVERSION"),
        ("BALANCE", "CREDIT", "CONVERSION"),
    }
)
_FEE_KINDS = frozenset(
    {("TRANSFER", "DEBIT", "TRANSFER"), ("BALANCE", "DEBIT", "CONVERSION")}
)
_EXCHANGE_COLUMNS = (
    "Exchange From",
    "Exchange To",
    "Exchange Rate",
    "Exchange To Amount",
)
_STAMP_FORMAT = "%d-%m-%Y %H:%M:%S.%f"
_CONVERSION = "CONVERSION"
_RETURN_SUFFIX = ":CREDIT"
# Plain decimals only: Decimal() would also take "NaN", "Infinity" and "1e3".
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass
class _Row:
    line: int
    cells: dict[str, str]
    is_fee: bool
    stamp: datetime
    amount: Decimal
    balance: Decimal
    total_fees: Decimal
    exchange_to_amount: Decimal | None

    @property
    def id(self) -> str:
        return self.cells["TransferWise ID"]

    @property
    def tx_type(self) -> str:
        return self.cells["Transaction Type"]

    @property
    def details_type(self) -> str:
        return self.cells["Transaction Details Type"]


@register_provider
class WiseProvider(BaseProvider):
    """
    Provider for Wise per-currency balance statement CSVs.

    Each file lists one currency's balance, newest first. A fee is a row of
    its own (``FEE-<parent id>``) and is folded into its parent as
    ``Transaction.fee``; a conversion is booked from its sell row, priced with
    the bought amount, and the buy row in the other currency's file is dropped
    in pre_reconcile when the sell row is in the run.
    """

    provider_id = "wise"
    provider_name = "Wise"
    supported_formats = [".csv"]
    per_card_statement = True
    coverage_priority = ("export",)

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        head = cls._read_file_header(file_path, cls.CONTENT_HEADER_CHARS)
        lines = head.splitlines()
        if not lines:
            return False
        first = next(csv.reader(lines[:1]), [])
        return tuple(cell.strip() for cell in first) == HEADER

    def parse(self, file_path: Path) -> list[Transaction]:
        table = read_csv_rows(file_path, encodings=("utf-8",))
        if not table or tuple(table[0]) != HEADER:
            raise ValueError(f"{file_path}: not a Wise balance statement CSV")

        rows = [
            self._read_row(file_path, i + 1, cells)
            for i, cells in enumerate(table[1:], 1)
        ]
        self._check_file(file_path, rows)
        fee_rows = self._fold_fees(file_path, rows)

        transactions = [
            self._to_transaction(
                file_path, row, fee_rows.get(row.id) if row.tx_type == "DEBIT" else None
            )
            for row in reversed(rows)
            if not row.is_fee
        ]
        self.assign_statement_periods(transactions, None, by_booking=True)
        return transactions

    def coverage(
        self,
        file_path: Path,  # noqa: ARG002
        transactions: list[Transaction],
    ) -> list[Coverage]:
        return self.cycle_coverages(
            transactions, source="export", clip=True, uncycled_span=True
        )

    def pre_reconcile(
        self,
        transactions: list[Transaction],
        context: ReconcileContext,  # noqa: ARG002
    ) -> list[Transaction]:
        return self._merge_conversions(transactions)

    def is_refund(self, tx: Transaction) -> bool:
        return tx.is_income and bool(tx.metadata.get(IS_REFUND))

    def refund_key(self, tx: Transaction) -> str | None:
        if tx.metadata.get("type") != "TRANSFER" or not tx.order_id:
            return None
        return tx.order_id.removesuffix(_RETURN_SUFFIX)

    @staticmethod
    def _merge_conversions(transactions: list[Transaction]) -> list[Transaction]:
        """Drop the buy row of every conversion whose sell row is in the batch.

        The sell row already carries the bought amount as its price, so it
        books the whole exchange; a buy row whose sell row is not in the run
        stays as a plain inflow.
        """
        sells = {
            t.order_id: t
            for t in transactions
            if t.metadata.get("type") == _CONVERSION and t.price_amount is not None
        }
        result: list[Transaction] = []
        for txn in transactions:
            sell = sells.get(txn.order_id)
            is_buy = (
                txn.metadata.get("type") == _CONVERSION and txn.price_amount is None
            )
            if not is_buy or sell is None:
                result.append(txn)
                continue
            if txn.currency != sell.price_currency or -txn.amount != sell.price_amount:
                raise ValueError(
                    f"{txn.source_file}: conversion {txn.order_id} received "
                    f"{-txn.amount} {txn.currency}, but its sell row in "
                    f"{sell.source_file} bought {sell.price_amount} {sell.price_currency}"
                )
        return result

    @staticmethod
    def _read_row(file_path: Path, line: int, cells: list[str]) -> _Row:
        def fail(reason: str) -> ValueError:
            return ValueError(f"{file_path}: row {line}: {reason}")

        if len(cells) != len(HEADER):
            raise fail(f"expected {len(HEADER)} cells, found {len(cells)}")
        named = dict(zip(HEADER, cells, strict=True))

        def number(field: str) -> Decimal:
            text = named[field].replace(",", "")
            if not _NUMBER_RE.fullmatch(text):
                raise fail(f"{field} {named[field]!r} is not a number")
            return Decimal(text)

        stamp = parse_stamp(named["Date Time"], _STAMP_FORMAT)
        day = parse_stamp(named["Date"], "%d-%m-%Y")
        if stamp is None or day is None or day.date() != stamp.date():
            raise fail(
                f"unreadable or inconsistent Date {named['Date']!r} / "
                f"Date Time {named['Date Time']!r}"
            )

        match = _ID_RE.match(named["TransferWise ID"])
        is_fee = bool(match and match.group("fee"))
        kind = (
            match and match.group("prefix"),
            named["Transaction Type"],
            named["Transaction Details Type"],
        )
        if kind not in (_FEE_KINDS if is_fee else _ROW_KINDS):
            raise fail(
                f"unsupported row {named['TransferWise ID']!r} "
                f"({named['Transaction Type']}, {named['Transaction Details Type']})"
            )
        if named["Card Last Four Digits"]:
            raise fail("card rows are not supported")

        row = _Row(
            line=line,
            cells=named,
            is_fee=is_fee,
            stamp=stamp,
            amount=number("Amount"),
            balance=number("Running Balance"),
            total_fees=number("Total fees"),
            exchange_to_amount=(
                number("Exchange To Amount") if named["Exchange To Amount"] else None
            ),
        )
        if (row.amount > 0) != (row.tx_type == "CREDIT") or row.amount == 0:
            raise fail(f"Amount {row.amount} contradicts {row.tx_type}")
        if not named["Currency"]:
            raise fail("Currency is empty")
        if named["Exchange Rate"]:
            number("Exchange Rate")
        WiseProvider._check_exchange(row, fail)
        if row.is_fee and row.total_fees:
            raise fail(f"fee row prints Total fees {row.total_fees}")
        if (
            row.tx_type == "CREDIT"
            and row.total_fees
            and row.details_type != "TRANSFER"
        ):
            raise fail(f"credit row prints Total fees {row.total_fees}")
        return row

    @staticmethod
    def _check_exchange(row: _Row, fail: Callable[[str], ValueError]) -> None:
        cells = row.cells
        conversion = row.details_type == _CONVERSION and not row.is_fee
        filled = [bool(cells[c]) for c in _EXCHANGE_COLUMNS]
        if not conversion:
            if any(filled):
                raise fail("exchange columns filled outside a conversion")
            return
        if not all(filled):
            raise fail("conversion row without its exchange columns")
        currency, source, target = (
            cells["Currency"],
            cells["Exchange From"],
            cells["Exchange To"],
        )
        if row.tx_type == "DEBIT":
            consistent = source == currency != target
        else:
            consistent = (
                target == currency != source and row.exchange_to_amount == row.amount
            )
        if not consistent:
            raise fail(
                f"conversion {source}->{target} does not fit a "
                f"{row.tx_type} row in {currency}"
            )

    @staticmethod
    def _check_file(file_path: Path, rows: list[_Row]) -> None:
        currencies = {row.cells["Currency"] for row in rows}
        if len(currencies) > 1:
            raise ValueError(
                f"{file_path}: mixes currencies {', '.join(sorted(currencies))}"
            )

        seen: set[tuple[str, str]] = set()
        for row in rows:
            key = (row.id, row.tx_type)
            if key in seen:
                raise ValueError(
                    f"{file_path}: row {row.line}: {row.id} {row.tx_type} repeated"
                )
            seen.add(key)

        # The file lists rows newest first; the balance chain runs oldest first.
        for newer, older in zip(rows, rows[1:], strict=False):
            if newer.stamp < older.stamp:
                raise ValueError(
                    f"{file_path}: row {newer.line}: listed before an older row "
                    f"(rows must run newest first)"
                )
            if older.balance + newer.amount != newer.balance:
                raise ValueError(
                    f"{file_path}: row {newer.line}: Running Balance {newer.balance} "
                    f"!= {older.balance} + {newer.amount}"
                )

    @staticmethod
    def _fold_fees(file_path: Path, rows: list[_Row]) -> dict[str, _Row]:
        """Return each fee-paying DEBIT row's fee row by id, checked against it."""
        parents = {
            row.id: row for row in rows if not row.is_fee and row.tx_type == "DEBIT"
        }
        fee_rows: dict[str, _Row] = {}
        for row in rows:
            if not row.is_fee:
                continue
            parent_id = row.id.removeprefix("FEE-")
            parent = parents.get(parent_id)
            if parent is None:
                raise ValueError(
                    f"{file_path}: row {row.line}: fee {row.id} has no {parent_id} "
                    "DEBIT row in the file"
                )
            if (
                parent.details_type != row.details_type
                or parent.total_fees != -row.amount
            ):
                raise ValueError(
                    f"{file_path}: row {row.line}: fee {-row.amount} "
                    f"({row.details_type}) does not match {parent_id}'s Total fees "
                    f"{parent.total_fees} ({parent.details_type})"
                )
            fee_rows[parent_id] = row
        for parent in parents.values():
            if parent.total_fees and parent.id not in fee_rows:
                raise ValueError(
                    f"{file_path}: row {parent.line}: Total fees {parent.total_fees} "
                    f"of {parent.id} has no fee row"
                )
        return fee_rows

    def _to_transaction(
        self, file_path: Path, row: _Row, fee_row: _Row | None
    ) -> Transaction:
        cells = row.cells
        fee = -fee_row.amount if fee_row else None
        # The folded row ends where the later of the pair leaves the balance;
        # the file lists rows newest first.
        closing = fee_row if fee_row and fee_row.line < row.line else row
        currency = cells["Currency"]
        details_type = row.details_type
        is_return = row.tx_type == "CREDIT" and details_type == "TRANSFER"

        metadata: dict[str, object] = {
            "balance": closing.cells["Running Balance"],
            "type": details_type,
        }
        if cells["Payment Reference"]:
            metadata[REFERENCE] = cells["Payment Reference"]
        if details_type == _CONVERSION:
            metadata["exchange_rate"] = cells["Exchange Rate"]
        if is_return:
            metadata[IS_REFUND] = True

        description = cells["Description"]
        price_amount = price_currency = None
        if details_type == _CONVERSION and row.tx_type == "DEBIT":
            price_currency = cells["Exchange To"]
            price_amount = row.exchange_to_amount
            description = f"Currency Exchange ({currency}→{price_currency})"

        payee = next(
            (cells[c] for c in ("Payee Name", "Payer Name", "Merchant") if cells[c]),
            None,
        )
        return Transaction(
            date=row.stamp.date(),
            time=row.stamp.time().replace(microsecond=0),
            amount=-row.amount + (fee or 0),
            currency=currency,
            description=description,
            payee=payee,
            card_last4=currency,
            order_id=row.id + _RETURN_SUFFIX if is_return else row.id,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row.line,
            price_amount=price_amount,
            price_currency=price_currency,
            fee=fee,
            metadata=metadata,
        )
