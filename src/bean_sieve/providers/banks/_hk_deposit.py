"""Table grammar shared by Hong Kong deposit-account statement PDFs.

These statements print, per account or currency, a table with a date column,
a description column and right-aligned deposit / withdrawal / balance
columns, framed by a brought-forward and a closing row. This module reads
that table and checks its running balance; each provider keeps its own page
furniture, headings, date formats and ``Transaction`` mapping.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path

from ...core.coverage import Coverage
from ...core.types import Transaction
from .._pdf import PdfCell

AMOUNT_RE = re.compile(r"\d{1,3}(?:,\d{3})*\.\d{2}")


class Column(Enum):
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    BALANCE = "balance"


class LineKind(Enum):
    OPENING = "opening"
    CLOSING = "closing"
    ROW = "row"


@dataclass(frozen=True)
class AmountColumns:
    """Where the right-aligned amount columns sit, read off the header line.

    A cell is an amount of column C when it fully matches AMOUNT_RE and its
    right edge falls in C's band: after the x0 of C's header cell, up to and
    including the x0 of the next header cell on the line (any cell, labelled
    or not), the last band open to the right. Amounts are classified by their
    right edge because a wider number starts further left, possibly left of
    its header.
    """

    bands: tuple[tuple[Column, float, float], ...]

    @classmethod
    def from_header(
        cls, line: Sequence[PdfCell], labels: Mapping[str, Column]
    ) -> AmountColumns | None:
        """None unless every label occurs exactly once as a whole cell of the line."""
        cells = sorted(line, key=lambda cell: cell.x0)
        bands: list[tuple[Column, float, float]] = []
        for label, column in labels.items():
            hits = [i for i, cell in enumerate(cells) if cell.text == label]
            if len(hits) != 1:
                return None
            i = hits[0]
            hi = cells[i + 1].x0 if i + 1 < len(cells) else float("inf")
            bands.append((column, cells[i].x0, hi))
        if not bands:
            return None
        return cls(tuple(sorted(bands, key=lambda band: band[1])))

    @property
    def left(self) -> float:
        """x0 of the first amount header: cells starting left of it are text."""
        return self.bands[0][1]

    def column(self, cell: PdfCell) -> Column | None:
        if not AMOUNT_RE.fullmatch(cell.text):
            return None
        for column, lo, hi in self.bands:
            if lo < cell.x1 <= hi:
                return column
        return None


@dataclass(frozen=True)
class LineParts:
    text: list[PdfCell]
    amounts: dict[Column, Decimal]


def split_line(
    line: Sequence[PdfCell], columns: AmountColumns, file_path: Path
) -> LineParts:
    """Split one printed line into its text cells, left to right, and its amounts.

    Raises ValueError naming the file for a cell starting at or right of
    ``columns.left`` that is not an amount inside a band, and for two amounts
    in one column.
    """
    text: list[PdfCell] = []
    amounts: dict[Column, Decimal] = {}
    for cell in sorted(line, key=lambda cell: cell.x0):
        column = columns.column(cell)
        if column is None:
            if cell.x0 >= columns.left:
                raise ValueError(
                    f"{file_path}: {cell.text!r} is not an amount of any column"
                )
            text.append(cell)
        elif column in amounts:
            raise ValueError(
                f"{file_path}: two {column.value} amounts on one line: "
                f"{[c.text for c in line]}"
            )
        else:
            amounts[column] = Decimal(cell.text.replace(",", ""))
    return LineParts(text, amounts)


@dataclass
class Row:
    """One transaction; ``day`` is the printed row date (the posting date)."""

    day: date
    descriptions: list[str]
    """The row's description lines in printing order: by default the dated
    line's text, then each continuation line."""
    amount: Decimal
    """bean-sieve sign: a withdrawal is positive, a deposit negative."""
    printed_balance: Decimal | None
    balance: Decimal
    """The running balance after this row, checked against the printed one
    wherever the statement prints it."""


@dataclass
class Block:
    """One account (or currency sub-account) table of one statement.

    ``key`` is the provider's account key; it becomes ``Coverage.account``
    and each row's ``card_last4``.
    """

    key: str
    currency: str
    opening: tuple[date, Decimal] | None = None
    closing: tuple[date, Decimal] | None = None
    rows: list[Row] = field(default_factory=list)

    @property
    def balance(self) -> Decimal:
        """The running balance after the last row: the opening (0 when none) before any."""
        if self.rows:
            return self.rows[-1].balance
        return self.opening[1] if self.opening else Decimal(0)


class BlockReader:
    """Assemble the rows of a file's blocks; every layout error names the file.

    The balance chain runs as lines are added: each row's balance is the
    previous one (the opening, 0 when there is none) minus its amount, and a
    printed row or closing balance that differs raises. A block without a
    closing row is therefore checked up to its last printed balance only.

    By default a row's detail lines sit below its dated line. With
    ``description_above`` a row's description lines sit above the line
    carrying its amounts, and only a day's first line prints the date, which
    the following rows of the block carry; lines feed the block last entered,
    and ``finish()`` follows the last line. Its errors name rows by day and
    position, never by their text: a description may print a card number.
    """

    def __init__(
        self,
        file_path: Path,
        *,
        opening_labels: Collection[str],
        closing_labels: Collection[str],
        description_above: bool = False,
    ) -> None:
        self.file_path = file_path
        self.opening_labels = tuple(opening_labels)
        self.closing_labels = tuple(closing_labels)
        self.description_above = description_above
        self.blocks: list[Block] = []
        # Description lines and carried day of the last entered block; only
        # description_above sets them.
        self._pending: list[str] = []
        self._carried_day: date | None = None

    def error(self, message: str) -> ValueError:
        return ValueError(f"{self.file_path}: {message}")

    def enter(self, key: str, currency: str) -> Block:
        """Open the block of this key and currency, or resume it when a page break repeated its heading.

        Raises when the block was already closed (the account printed twice),
        or when another block was entered since (a page break resumes only the
        block it interrupted). With ``description_above``, also raises when it
        opens a new block while the last one holds description lines no amount
        line completed.
        """
        for block in self.blocks:
            if (block.key, block.currency) != (key, currency):
                continue
            if block.closing is not None:
                raise self.error(f"block {key!r} printed again after its closing row")
            if block is not self.blocks[-1]:
                raise self.error(
                    f"block {key!r} printed again after block {self.blocks[-1].key!r}"
                )
            return block
        if self._pending:
            raise self.error(
                f"{self.blocks[-1].key}: {len(self._pending)} description lines"
                f" without an amount before block {key!r}"
            )
        self._carried_day = None
        block = Block(key, currency)
        self.blocks.append(block)
        return block

    def kind(self, description: str) -> LineKind:
        """What a dated line is, by the opening and closing labels it contains."""
        if any(label in description for label in self.opening_labels):
            return LineKind.OPENING
        if any(label in description for label in self.closing_labels):
            return LineKind.CLOSING
        return LineKind.ROW

    def add(
        self,
        block: Block,
        day: date | None,
        description: str,
        amounts: Mapping[Column, Decimal],
    ) -> None:
        """Feed one table line.

        Dated line of kind OPENING (its description contains an opening
        label): the block's opening balance; only BALANCE allowed, block must
        have no rows yet.
        Dated line of kind CLOSING: the closing balance; only BALANCE allowed,
        and it must equal the running balance; the block accepts no further
        line.
        Other dated line: a new Row; exactly one of DEPOSIT / WITHDRAWAL,
        BALANCE optional and, when printed, equal to the running balance.
        Undated line without amounts: one more description line of the last
        row (raises when the block has no row yet or is closed).
        Undated line with amounts: raises.

        With ``description_above``, a line other than an opening or closing
        one adds its description to the lines waiting above; when it carries
        amounts they complete a Row of those lines, dated by the block's last
        dated row line (an opening line dates no row).
        """
        if block.closing is not None:
            raise self.error(
                f"{block.key}: line after the closing row: {description!r}"
            )
        if self.description_above:
            if block is not self.blocks[-1]:
                raise self.error(
                    f"{block.key}: line after block {self.blocks[-1].key!r} was entered"
                )
            self._add_description_above(block, day, description, amounts)
            return
        if day is None:
            if amounts:
                raise self.error(
                    f"{block.key}: amounts on an undated line: {description!r}"
                )
            if not block.rows:
                raise self.error(
                    f"{block.key}: description line before the first row: {description!r}"
                )
            block.rows[-1].descriptions.append(description)
            return

        kind = self.kind(description)
        if kind is not LineKind.ROW:
            self._frame_line(block, day, kind, description, amounts)
            return
        self._append_row(block, day, [description], amounts, repr(description))

    def _add_description_above(
        self,
        block: Block,
        day: date | None,
        description: str,
        amounts: Mapping[Column, Decimal],
    ) -> None:
        if day is not None:
            if self._pending:
                raise self.error(
                    f"{block.key}: line dated {day} below {len(self._pending)}"
                    " description lines without an amount"
                )
            kind = self.kind(description)
            if kind is not LineKind.ROW:
                self._frame_line(block, day, kind, description, amounts)
                return
            self._carried_day = day
        carried = self._carried_day
        if carried is None:
            raise self.error(f"{block.key}: line before the block's first dated row")
        if description:
            self._pending.append(description)
        if not amounts:
            return
        descriptions, self._pending = self._pending, []
        if not descriptions:
            raise self.error(f"{block.key}: row of {carried} has no description")
        self._append_row(
            block, carried, descriptions, amounts, f"row {len(block.rows) + 1}"
        )

    def _frame_line(
        self,
        block: Block,
        day: date,
        kind: LineKind,
        description: str,
        amounts: Mapping[Column, Decimal],
    ) -> None:
        """Take an opening or closing line's balance."""
        if kind is LineKind.OPENING:
            balance = self._balance_only(block, description, amounts)
            if block.opening is not None or block.rows:
                raise self.error(
                    f"{block.key}: brought-forward row after the block began"
                )
            block.opening = (day, balance)
            return
        closing = self._balance_only(block, description, amounts)
        if closing != block.balance:
            raise self.error(
                f"{block.key}: closing balance {closing},"
                f" the rows add up to {block.balance}"
            )
        block.closing = (day, closing)

    def _append_row(
        self,
        block: Block,
        day: date,
        descriptions: list[str],
        amounts: Mapping[Column, Decimal],
        label: str,
    ) -> None:
        deposit = amounts.get(Column.DEPOSIT)
        withdrawal = amounts.get(Column.WITHDRAWAL)
        if deposit is not None and withdrawal is None:
            amount = -deposit
        elif withdrawal is not None and deposit is None:
            amount = withdrawal
        else:
            raise self.error(
                f"{block.key}: row of {day} needs exactly one of deposit and"
                f" withdrawal: {label}"
            )
        balance = block.balance - amount
        printed = amounts.get(Column.BALANCE)
        if printed is not None and printed != balance:
            raise self.error(
                f"{block.key}: balance after the row of {day} ({label})"
                f" is {printed}, the rows add up to {balance}"
            )
        block.rows.append(Row(day, descriptions, amount, printed, balance))

    def finish(self) -> None:
        """Raise when the last block holds description lines no amount line completed.

        Only ``description_above`` leaves such lines; without it this does
        nothing.
        """
        if self._pending:
            raise self.error(
                f"{self.blocks[-1].key}: {len(self._pending)} description lines"
                " without an amount after the last row"
            )

    def _balance_only(
        self, block: Block, description: str, amounts: Mapping[Column, Decimal]
    ) -> Decimal:
        if set(amounts) != {Column.BALANCE}:
            raise self.error(
                f"{block.key}: {description!r} must print a balance and nothing else"
            )
        return amounts[Column.BALANCE]


def statement_period(
    blocks: Sequence[Block],
    statement_date: date,
    file_path: Path,
    *,
    opening_in_period: bool = False,
    start_without_opening: bool = False,
) -> tuple[date, date]:
    """(day after the brought-forward date, statement date).

    With ``opening_in_period`` the period starts on the brought-forward date
    itself, for a bank that dates the brought-forward row on the period's
    first day.

    Every block with an opening row must carry the same opening date; a
    block without one (a currency first used in the period) shares it.
    Raises when opening dates differ, when the period would start after the
    statement date, or when a row's printed date falls outside the period.
    When no block has an opening row it raises, unless
    ``start_without_opening`` starts the period at the earliest row of any
    block (an account's first statement brings nothing forward); it still
    raises when there is no row either.

    The two keywords combine: ``opening_in_period`` applies to a file with
    brought-forward rows and ``start_without_opening`` to one without any.
    """
    openings = sorted({block.opening[0] for block in blocks if block.opening})
    if not openings:
        days = [row.day for block in blocks for row in block.rows]
        if not start_without_opening or not days:
            raise ValueError(
                f"{file_path}: no brought-forward row, period start unknown"
            )
        start = min(days)
        if start > statement_date:
            raise ValueError(
                f"{file_path}: earliest row {start} is after the statement"
                f" date {statement_date}"
            )
    elif len(openings) > 1:
        raise ValueError(
            f"{file_path}: brought-forward rows carry different dates: {openings}"
        )
    else:
        start = openings[0] if opening_in_period else openings[0] + timedelta(days=1)
        if start > statement_date:
            relation = "is after" if opening_in_period else "is not before"
            raise ValueError(
                f"{file_path}: brought-forward date {openings[0]} {relation} the"
                f" statement date {statement_date}"
            )
    for block in blocks:
        for row in block.rows:
            if not start <= row.day <= statement_date:
                raise ValueError(
                    f"{file_path}: {block.key}: row of {row.day} outside the"
                    f" period {start} - {statement_date}"
                )
    return start, statement_date


def block_coverages(
    blocks: Sequence[Block], period: tuple[date, date]
) -> list[Coverage]:
    """One statement Coverage per block key, keys whose blocks have no rows included; rows left empty."""
    return [
        Coverage(key, *period, source="statement")
        for key in dict.fromkeys(block.key for block in blocks)
    ]


def with_rows(
    kept: Sequence[Coverage], transactions: Sequence[Transaction]
) -> list[Coverage]:
    """``kept``, each given the transactions whose card_last4 is its account."""
    return [
        replace(cov, rows=[t for t in transactions if t.card_last4 == cov.account])
        for cov in kept
    ]
