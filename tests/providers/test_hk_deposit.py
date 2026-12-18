"""Tests for the shared Hong Kong deposit-statement table reader.

Lines are built from synthetic cells; no bank layout is assumed beyond the
module's own grammar.
"""

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.core.coverage import with_rows
from bean_sieve.core.types import Transaction
from bean_sieve.providers._pdf import PdfCell, pdf_cells
from bean_sieve.providers.banks._hk_deposit import (
    AmountColumns,
    Block,
    BlockReader,
    Column,
    LineKind,
    Row,
    block_coverages,
    split_line,
    statement_period,
)
from tests.helpers import AMOUNT_RE

FILE = Path("statement-x.pdf")
D, W, B = Column.DEPOSIT, Column.WITHDRAWAL, Column.BALANCE
LABELS = {"Deposit": D, "Withdrawal": W, "Balance": B}


def cell(x0: float, text: str, x1: float | None = None) -> PdfCell:
    return PdfCell(100.0, x0, 7.5, text, x0 + 4 * len(text) if x1 is None else x1)


def amount(x1: float, text: str) -> PdfCell:
    """A right-aligned amount ending at ``x1``."""
    return cell(x1 - 4 * len(text), text, x1)


# Date, Details, Deposit, Withdrawal, Balance.
HEADER = [
    cell(60, "Date"),
    cell(110, "Details"),
    cell(340, "Deposit"),
    cell(440, "Withdrawal"),
    cell(530, "Balance"),
]
COLUMNS = AmountColumns.from_header(HEADER, LABELS)


def columns() -> AmountColumns:
    assert COLUMNS is not None
    return COLUMNS


def reader() -> BlockReader:
    return BlockReader(FILE, opening_labels=["B/F BALANCE"], closing_labels=["C/F"])


class TestAmountColumns:
    def test_bands_deposit_first(self):
        assert columns().bands == (
            (D, 340, 440),
            (W, 440, 530),
            (B, 530, float("inf")),
        )
        assert columns().left == 340

    def test_bands_withdrawal_first(self):
        header = [
            cell(60, "Date"),
            cell(110, "Details"),
            cell(340, "Withdrawal"),
            cell(440, "Deposit"),
            cell(530, "Balance"),
        ]
        found = AmountColumns.from_header(header, LABELS)

        assert found is not None
        assert found.column(amount(380, "15.51")) is W
        assert found.column(amount(480, "15.51")) is D

    def test_unlabelled_cell_bounds_the_band_before_it(self):
        header = [*HEADER, cell(580, "Note")]
        found = AmountColumns.from_header(header, LABELS)

        assert found is not None
        assert found.bands[-1] == (B, 530, 580)
        assert found.column(amount(590, "15.51")) is None

    @pytest.mark.parametrize(
        "header",
        [
            HEADER[:-1],
            [*HEADER, cell(590, "Balance")],
            [*HEADER[:2], cell(340, "Deposits"), *HEADER[3:]],
        ],
        ids=["missing", "twice", "not whole cell"],
    )
    def test_header_without_every_label_once(self, header):
        assert AmountColumns.from_header(header, LABELS) is None

    def test_amount_classified_by_right_edge(self):
        wide = amount(380, "2,718,281.00")

        assert wide.x0 < 340
        assert columns().column(wide) is D
        assert columns().column(amount(470, "8.00")) is W
        assert columns().column(amount(560, "8.00")) is B

    def test_right_edge_on_the_boundary_belongs_to_the_left_band(self):
        assert columns().column(amount(440, "8.00")) is D

    def test_non_amount_text_is_no_column(self):
        for text in ("-8.00", "8.00 DR", "(8.00)", "8.0", "4321.00"):
            assert columns().column(amount(560, text)) is None


class TestSplitLine:
    def test_text_and_amounts(self):
        line = [
            amount(560, "2,604.30"),
            cell(60, "2030/01/02"),
            cell(110, "TRANSFER"),
            amount(380, "13,750.00"),
        ]

        parts = split_line(line, columns(), FILE)

        assert [c.text for c in parts.text] == ["2030/01/02", "TRANSFER"]
        assert parts.amounts == {D: Decimal("13750.00"), B: Decimal("2604.30")}

    def test_long_text_reaching_into_the_bands_stays_text(self):
        line = [cell(110, "payee-a " * 40)]

        assert split_line(line, columns(), FILE).amounts == {}

    def test_amount_left_of_the_bands_is_text(self):
        parts = split_line([cell(110, "15.51")], columns(), FILE)

        assert [c.text for c in parts.text] == ["15.51"]
        assert parts.amounts == {}

    @pytest.mark.parametrize(
        "stray",
        [cell(450, "MEMO"), amount(560, "-8.00")],
        ids=["text", "signed"],
    )
    def test_stray_cell_in_the_bands_raises(self, stray):
        with pytest.raises(ValueError, match=str(FILE)):
            split_line([cell(60, "2030/01/02"), stray], columns(), FILE)

    def test_amount_right_of_a_bounded_band_raises(self):
        bounded = AmountColumns.from_header([*HEADER, cell(580, "Note")], LABELS)
        assert bounded is not None

        with pytest.raises(ValueError, match="not an amount"):
            split_line([amount(600, "8.00")], bounded, FILE)

    def test_two_amounts_in_one_column_raise(self):
        line = [amount(360, "3.00"), amount(400, "6.00")]

        with pytest.raises(ValueError, match="two deposit amounts"):
            split_line(line, columns(), FILE)


class TestBlockReader:
    def test_kind_by_label(self):
        r = BlockReader(FILE, opening_labels=["B/F", "BROUGHT FORWARD"], closing_labels=["C/F"])  # fmt: skip
        assert [
            r.kind(d)
            for d in [
                "BALANCE BROUGHT FORWARD",
                "B/F BALANCE",
                "C/F BALANCE",
                "TRANSFER",
            ]
        ] == [  # fmt: skip
            LineKind.OPENING,
            LineKind.OPENING,
            LineKind.CLOSING,
            LineKind.ROW,
        ]

    def test_opening_rows_continuations_closing(self):
        r = reader()
        block = r.enter("HKD", "HKD")
        r.add(block, date(2030, 1, 1), "B/F BALANCE", {B: Decimal("134.53")})
        r.add(block, date(2030, 1, 3), "TRANSFER", {D: Decimal("37.15"), B: Decimal("171.68")})  # fmt: skip
        r.add(block, None, "payee-a", {})
        r.add(block, None, "REF-1", {})
        r.add(block, date(2030, 1, 4), "CARD", {W: Decimal("6.85")})
        r.add(block, date(2030, 1, 31), "C/F BALANCE", {B: Decimal("164.83")})

        assert block.opening == (date(2030, 1, 1), Decimal("134.53"))
        assert block.closing == (date(2030, 1, 31), Decimal("164.83"))
        assert [
            (row.descriptions, row.amount, row.printed_balance) for row in block.rows
        ] == [
            (["TRANSFER", "payee-a", "REF-1"], Decimal("-37.15"), Decimal("171.68")),
            (["CARD"], Decimal("6.85"), None),
        ]

    def test_resume_after_page_break(self):
        r = reader()
        closed = r.enter("HKD", "HKD")
        r.add(closed, date(2030, 1, 31), "C/F", {B: Decimal("0.00")})
        first = r.enter("CNY", "CNY")
        r.add(first, date(2030, 1, 3), "TRANSFER", {D: Decimal("9.00")})

        assert r.enter("CNY", "CNY") is first
        r.add(first, None, "payee-a", {})
        assert r.blocks == [closed, first]
        assert first.rows[0].descriptions == ["TRANSFER", "payee-a"]

    def test_resume_of_an_earlier_block_raises(self):
        r = reader()
        r.enter("CNY", "CNY")
        r.enter("USD", "USD")

        with pytest.raises(ValueError, match=f"{FILE}: block 'CNY' printed again after block 'USD'"):  # fmt: skip
            r.enter("CNY", "CNY")

    def test_enter_after_closing_raises(self):
        r = reader()
        block = r.enter("HKD", "HKD")
        r.add(block, date(2030, 1, 31), "C/F", {B: Decimal("0.00")})

        with pytest.raises(ValueError, match="printed again"):
            r.enter("HKD", "HKD")

    def test_same_key_another_currency_opens_a_block(self):
        r = reader()
        hkd = r.enter("1234", "HKD")
        usd = r.enter("1234", "USD")

        assert usd is not hkd
        assert [(b.key, b.currency) for b in r.blocks] == [("1234", "HKD"), ("1234", "USD")]  # fmt: skip
        with pytest.raises(ValueError, match="block '1234 HKD' printed again after block '1234 USD'"):  # fmt: skip
            r.enter("1234", "HKD")

    @pytest.mark.parametrize(
        ("lines", "message"),
        [
            ([(None, "payee-a", {})], "before the first row"),
            ([(1, "B/F BALANCE", {B: 3}), (None, "payee-a", {})], "before the first row"),
            ([(3, "CARD", {W: 3}), (None, "x", {B: 3})], "undated line"),
            ([(3, "CARD", {W: 3}), (1, "B/F BALANCE", {B: 3})], "brought-forward row after"),
            ([(1, "B/F BALANCE", {B: 3}), (1, "B/F BALANCE", {B: 3})], "brought-forward row after"),
            ([(1, "B/F BALANCE", {D: 3, B: 3})], "balance and nothing else"),
            ([(1, "B/F BALANCE", {})], "balance and nothing else"),
            ([(31, "C/F", {W: 3, B: 3})], "balance and nothing else"),
            ([(3, "CARD", {B: 3})], "exactly one of deposit and withdrawal"),
            ([(3, "CARD", {D: 3, W: 3})], "exactly one of deposit and withdrawal"),
            ([(31, "C/F", {B: 0}), (None, "x", {})], "after the closing row"),
            ([(31, "C/F", {B: 0}), (31, "CARD", {W: 3})], "after the closing row"),
        ],
    )  # fmt: skip
    def test_layout_errors_name_the_file(self, lines, message):
        r = reader()
        block = r.enter("HKD", "HKD")
        with pytest.raises(ValueError, match=str(FILE)) as error:
            for day, text, amounts in lines:
                r.add(
                    block,
                    None if day is None else date(2030, 1, day),
                    text,
                    {k: Decimal(v) for k, v in amounts.items()},
                )
        assert message in str(error.value)


def above() -> BlockReader:
    return BlockReader(
        FILE,
        opening_labels=["B/F BALANCE"],
        closing_labels=["C/F"],
        description_above=True,
    )


def feed(r: BlockReader, block: Block, *lines: tuple[int | None, str, dict]) -> None:
    for day, text, amounts in lines:
        r.add(
            block,
            None if day is None else date(2030, 1, day),
            text,
            {k: Decimal(v) for k, v in amounts.items()},
        )


def summary(block: Block) -> list[tuple]:
    return [
        (row.day.day, row.descriptions, str(row.amount), row.printed_balance and str(row.printed_balance), str(row.balance))
        for row in block.rows
    ]  # fmt: skip


class TestDescriptionAbove:
    def test_dated_text_then_undated_amount_line(self):
        r = above()
        block = r.enter("HKD", "HKD")
        feed(r, block, (3, "DEPOSIT", {}), (None, "REF-A", {D: "37.58", B: "37.58"}))
        r.finish()

        assert summary(block) == [(3, ["DEPOSIT", "REF-A"], "-37.58", "37.58", "37.58")]

    def test_dated_line_with_amounts_is_a_whole_row(self):
        r = above()
        block = r.enter("HKD", "HKD")
        feed(r, block, (1, "B/F BALANCE", {B: "64.29"}), (4, "CREDIT INTEREST", {D: "0.62", B: "64.91"}))  # fmt: skip

        assert summary(block) == [(4, ["CREDIT INTEREST"], "-0.62", "64.91", "64.91")]

    def test_undated_amount_line_after_a_row_carries_the_day(self):
        r = above()
        block = r.enter("HKD", "HKD")
        feed(r, block, (5, "CARD A", {W: "4.63"}), (None, "CARD B", {W: "7.18"}))

        assert [(row.day, row.descriptions) for row in block.rows] == [
            (date(2030, 1, 5), ["CARD A"]),
            (date(2030, 1, 5), ["CARD B"]),
        ]

    def test_balance_printed_on_the_day_s_last_row_only(self):
        r = above()
        block = r.enter("HKD", "HKD")
        feed(r, block, (1, "B/F BALANCE", {B: "95.40"}), (5, "CARD A", {W: "4.63"}), (None, "CARD B", {W: "7.18", B: "83.59"}))  # fmt: skip

        assert summary(block) == [
            (5, ["CARD A"], "4.63", None, "90.77"),
            (5, ["CARD B"], "7.18", "83.59", "83.59"),
        ]

    def test_wrong_balance_on_the_day_s_last_row_raises(self):
        r = above()
        block = r.enter("HKD", "HKD")
        with pytest.raises(ValueError, match=re.escape(f"{FILE}: HKD: balance printed after row 2 (2030-01-05) differs from the balance the rows add up to")):  # fmt: skip
            feed(r, block, (1, "B/F BALANCE", {B: "95.40"}), (5, "CARD A", {W: "4.63"}), (None, "CARD B", {W: "7.18", B: "83.60"}))  # fmt: skip

    def test_two_two_line_rows_on_one_day(self):
        r = above()
        block = r.enter("CNY", "CNY")
        feed(
            r,
            block,
            (7, "WITHDRAWAL", {}),
            (None, "REF-C", {D: "14.86"}),
            (None, "WITHDRAWAL", {}),
            (None, "REF-D", {W: "3.95", B: "10.91"}),
        )
        r.finish()

        assert summary(block) == [
            (7, ["WITHDRAWAL", "REF-C"], "-14.86", None, "14.86"),
            (7, ["WITHDRAWAL", "REF-D"], "3.95", "10.91", "10.91"),
        ]

    @pytest.mark.parametrize(
        ("lines", "message"),
        [
            ([(None, "payee-a", {})], "line before the block's first dated row"),
            ([(1, "B/F BALANCE", {B: "3.37"}), (None, "payee-a", {W: "1.22"})], "line before the block's first dated row"),
            ([(3, "DEPOSIT", {}), (4, "WITHDRAWAL", {})], "line dated 2030-01-04 below 1 description lines without an amount"),
            ([(3, "DEPOSIT", {}), (1, "B/F BALANCE", {B: "3.37"})], "line dated 2030-01-01 below 1 description lines without an amount"),
            ([(3, "CARD", {W: "1.22"}), (None, "", {W: "2.96"})], "row 2 (2030-01-03) has no description"),
            ([(3, "CARD", {B: "1.22"})], "row 1 (2030-01-03) needs exactly one of deposit and withdrawal"),
        ],
    )  # fmt: skip
    def test_layout_errors_name_the_file(self, lines, message):
        r = above()
        block = r.enter("HKD", "HKD")
        with pytest.raises(ValueError, match=str(FILE)) as error:
            feed(r, block, *lines)
        assert message in str(error.value)

    def test_enter_another_block_while_lines_wait(self):
        r = above()
        block = r.enter("USD", "USD")
        feed(r, block, (3, "DEPOSIT", {}))

        with pytest.raises(ValueError, match=f"{FILE}: USD: 1 description lines without an amount before block 'CNY'"):  # fmt: skip
            r.enter("CNY", "CNY")

    def test_finish_while_lines_wait(self):
        r = above()
        feed(r, r.enter("HKD", "HKD"), (3, "CARD", {W: "1.22"}))
        feed(r, r.enter("USD", "USD"), (3, "DEPOSIT", {}), (None, "REF-E", {}))

        with pytest.raises(ValueError, match=re.escape(f"{FILE}: USD: 2 description lines without an amount after the last row")):  # fmt: skip
            r.finish()

    def test_resumed_block_keeps_its_waiting_lines(self):
        r = above()
        block = r.enter("HKD", "HKD")
        feed(r, block, (3, "DEPOSIT", {}))

        assert r.enter("HKD", "HKD") is block
        feed(r, block, (None, "REF-F", {D: "9.09"}))
        r.finish()

        assert summary(block) == [(3, ["DEPOSIT", "REF-F"], "-9.09", None, "9.09")]

    def test_carried_day_belongs_to_its_block(self):
        r = above()
        feed(r, r.enter("HKD", "HKD"), (3, "CARD", {W: "1.22"}))
        other = r.enter("USD", "USD")

        with pytest.raises(ValueError, match="USD: line before the block's first dated row"):  # fmt: skip
            feed(r, other, (None, "CARD", {W: "1.22"}))

    def test_resumed_block_keeps_its_carried_day(self):
        r = above()
        block = r.enter("HKD", "HKD")
        feed(r, block, (3, "CARD A", {W: "1.22"}))

        assert r.enter("HKD", "HKD") is block
        feed(r, block, (None, "CARD B", {W: "2.96"}))

        assert [row.day for row in block.rows] == [date(2030, 1, 3)] * 2

    def test_line_for_a_block_left_behind_raises(self):
        r = above()
        first = r.enter("HKD", "HKD")
        feed(r, first, (3, "CARD A", {W: "1.22"}))
        feed(r, r.enter("USD", "USD"), (5, "DEPOSIT", {}))

        with pytest.raises(ValueError, match=f"{FILE}: HKD: line after block 'USD' was entered"):  # fmt: skip
            feed(r, first, (None, "CARD B", {W: "2.96"}))
        assert len(first.rows) == 1

    @pytest.mark.parametrize(
        ("closing", "message"),
        [
            (False, "block 'HKD' printed again after block 'USD'"),
            (True, "block 'HKD' printed again after its closing row"),
        ],
    )
    def test_enter_an_earlier_block_while_lines_wait(self, closing, message):
        r = above()
        first = r.enter("HKD", "HKD")
        feed(r, first, (1, "B/F BALANCE", {B: "4.48"}))
        if closing:
            feed(r, first, (2, "C/F", {B: "4.48"}))
        feed(r, r.enter("USD", "USD"), (3, "DEPOSIT", {}))

        with pytest.raises(ValueError, match=f"{FILE}: {message}"):
            r.enter("HKD", "HKD")

    def test_through_cells(self):
        r = above()
        block = r.enter("HKD", "HKD")
        for line, day in (
            (
                [
                    cell(60, "2030/01/01"),
                    cell(110, "B/F BALANCE"),
                    amount(560, "56.42"),
                ],
                date(2030, 1, 1),
            ),
            ([cell(60, "2030/01/09"), cell(110, "DEPOSIT")], date(2030, 1, 9)),
            ([cell(110, "REF-B"), amount(380, "38.55"), amount(560, "94.97")], None),
        ):
            parts = split_line(line, columns(), FILE)
            texts = [c.text for c in parts.text if c.x0 >= 110]
            r.add(block, day, " ".join(texts), parts.amounts)
        r.add(block, None, "CARD", split_line([cell(110, "CARD"), amount(470, "3.15")], columns(), FILE).amounts)  # fmt: skip

        assert block.rows[0].descriptions == ["DEPOSIT", "REF-B"]
        assert block.rows[0].amount == Decimal("-38.55")
        assert [row.day for row in block.rows] == [date(2030, 1, 9)] * 2
        with pytest.raises(
            ValueError,
            match=re.escape("HKD: balance printed after row 3 (2030-01-09) differs"),
        ):
            r.add(block, None, "x", split_line([amount(380, "56.42"), amount(560, "94.97")], columns(), FILE).amounts)  # fmt: skip

    def test_default_mode_is_unchanged(self):
        r = reader()
        block = r.enter("HKD", "HKD")
        r.add(block, date(2030, 1, 3), "CARD", {W: Decimal("1.22")})
        r.add(block, None, "payee-a", {})
        r.finish()

        assert block.rows[0].descriptions == ["CARD", "payee-a"]
        with pytest.raises(ValueError, match="exactly one of deposit and withdrawal"):
            r.add(block, date(2030, 1, 4), "DEPOSIT", {})


def chain(opening: str | None, *lines: tuple[int, str, dict], closing: str | None = None) -> Block:  # fmt: skip
    """Feed rows of (day, signed flow, printed balance or None) to one HKD block."""
    r = reader()
    block = r.enter("HKD", "HKD")
    if opening is not None:
        r.add(block, date(2030, 1, 1), "B/F BALANCE", {B: Decimal(opening)})
    for day, flow, printed in lines:
        value = Decimal(flow)
        amounts = {D: -value} if value < 0 else {W: value}
        if printed is not None:
            amounts[B] = Decimal(printed)
        r.add(block, date(2030, 1, day), "row", amounts)
    if closing is not None:
        r.add(block, date(2030, 1, 31), "C/F", {B: Decimal(closing)})
    return block


class TestBalanceChain:
    def test_running_balance_on_every_row(self):
        block = chain("169.25", (3, "-3.65", "172.90"), (4, "11.63", "161.27"), closing="161.27")  # fmt: skip

        assert [row.balance for row in block.rows] == [Decimal("172.90"), Decimal("161.27")]  # fmt: skip
        assert block.closing == (date(2030, 1, 31), Decimal("161.27"))

    def test_without_opening_starts_at_zero(self):
        block = chain(None, (3, "-26.81", "26.81"))

        assert block.rows[0].balance == Decimal("26.81")

    def test_balance_printed_on_some_rows(self):
        block = chain("70.53", (3, "6.00", None), (3, "6.00", "58.53"), (4, "6.00", None), closing="52.53")  # fmt: skip

        assert [row.balance for row in block.rows] == [Decimal(v) for v in ("64.53", "58.53", "52.53")]  # fmt: skip
        assert [row.printed_balance for row in block.rows] == [None, Decimal("58.53"), None]  # fmt: skip

    def test_unprinted_rows_checked_by_the_next_printed_balance(self):
        with pytest.raises(
            ValueError,
            match=re.escape("HKD: balance printed after row 2 (2030-01-03) differs"),
        ):
            chain("70.53", (3, "6.00", None), (3, "6.00", "59.53"))

    def test_unprinted_rows_checked_by_the_closing(self):
        with pytest.raises(
            ValueError,
            match=f"{FILE}: HKD: closing balance of 2030-01-31 differs from the balance the rows add up to",
        ):
            chain("70.53", (3, "6.00", "64.53"), (4, "12.52", None), closing="53.01")

    def test_without_closing_checks_to_last_printed_balance(self):
        block = chain("70.53", (3, "6.00", "64.53"), (4, "6.00", None))

        assert block.closing is None
        assert block.rows[-1].balance == Decimal("58.53")

    def test_row_mismatch_raises(self):
        with pytest.raises(ValueError, match=re.escape(f"{FILE}: HKD: balance printed after row 2 (2030-01-04) differs from the balance the rows add up to")) as error:  # fmt: skip
            chain(None, (3, "-9.00", "9.00"), (4, "2.00", "6.00"))
        assert not AMOUNT_RE.search(str(error.value))

    def test_closing_mismatch_raises(self):
        with pytest.raises(ValueError, match=f"{FILE}: HKD: closing balance of 2030-01-31 differs") as error:  # fmt: skip
            chain(None, (3, "-9.00", "9.00"), closing="10.87")
        assert not AMOUNT_RE.search(str(error.value))

    def test_empty_block_closes_on_its_opening(self):
        assert chain("28.34", closing="28.34").closing == (date(2030, 1, 31), Decimal("28.34"))  # fmt: skip
        with pytest.raises(
            ValueError, match="HKD: closing balance of 2030-01-31 differs"
        ):
            chain("28.34", closing="28.35")


def _row(day: int, flow: str) -> Row:
    return Row(date(2030, 1, day), ["row"], Decimal(flow), None, Decimal(0))


def _block(key: str, opening: int | None, *days: int) -> Block:
    return Block(
        key,
        key,
        opening=None if opening is None else (date(2030, 1, opening), Decimal(0)),
        rows=[_row(day, "3.00") for day in days],
    )


class TestStatementPeriod:
    END = date(2030, 1, 31)

    def test_day_after_brought_forward_to_statement_date(self):
        blocks = [_block("HKD", 1, 2, 31), _block("CNY", None, 15), _block("USD", 1)]

        assert statement_period(blocks, self.END, FILE) == (date(2030, 1, 2), self.END)

    @pytest.mark.parametrize(
        ("blocks", "message"),
        [
            ([_block("HKD", None, 5)], "no brought-forward row"),
            ([_block("HKD", 1), _block("USD", 2)], "different dates"),
            ([_block("HKD", 31)], "not before the statement date"),
            ([_block("HKD", 1, 1)], "outside the period"),
            ([_block("HKD", 1), _block("USD", None, 1)], "outside the period"),
        ],
    )
    def test_raises_naming_file(self, blocks, message):
        with pytest.raises(ValueError, match=str(FILE)) as error:
            statement_period(blocks, self.END, FILE)
        assert message in str(error.value)

    def test_start_without_opening_takes_the_earliest_row(self):
        blocks = [_block("HKD", None, 9, 20), _block("CNY", None, 4)]

        assert statement_period(blocks, self.END, FILE, start_without_opening=True) == (date(2030, 1, 4), self.END)  # fmt: skip

    def test_start_without_opening_and_no_rows_raises(self):
        with pytest.raises(ValueError, match=f"{FILE}: no brought-forward row"):
            statement_period([_block("USD", None)], self.END, FILE, start_without_opening=True)  # fmt: skip

    def test_start_without_opening_ignored_when_a_block_has_one(self):
        blocks = [_block("HKD", None, 3), _block("USD", 1)]

        assert statement_period(blocks, self.END, FILE, start_without_opening=True) == (date(2030, 1, 2), self.END)  # fmt: skip
        with pytest.raises(ValueError, match="outside the period"):
            statement_period([_block("HKD", None, 1), _block("USD", 1)], self.END, FILE, start_without_opening=True)  # fmt: skip

    def test_start_without_opening_after_the_statement_date_raises(self):
        with pytest.raises(ValueError, match=f"{FILE}: earliest row 2030-01-05 is after"):  # fmt: skip
            statement_period([_block("HKD", None, 5)], date(2030, 1, 4), FILE, start_without_opening=True)  # fmt: skip

    def test_row_after_statement_date_raises(self):
        with pytest.raises(ValueError, match="outside the period"):
            statement_period([_block("HKD", 1, 5)], date(2030, 1, 4), FILE)


class TestStatementPeriodOpeningInPeriod:
    END = date(2030, 1, 31)

    def test_starts_on_the_brought_forward_date(self):
        blocks = [_block("HKD", 1, 1, 31), _block("CNY", None, 1), _block("USD", 1)]

        assert statement_period(blocks, self.END, FILE, opening_in_period=True) == (
            date(2030, 1, 1),
            self.END,
        )

    def test_opening_on_the_statement_date(self):
        blocks = [_block("HKD", 31, 31)]

        assert statement_period(blocks, self.END, FILE, opening_in_period=True) == (
            self.END,
            self.END,
        )

    @pytest.mark.parametrize(
        ("blocks", "message"),
        [
            ([_block("HKD", None, 5)], "no brought-forward row"),
            ([_block("HKD", 1), _block("USD", 2)], "different dates"),
            ([_block("HKD", 2, 1)], "outside the period"),
        ],
    )
    def test_raises_naming_file(self, blocks, message):
        with pytest.raises(ValueError, match=str(FILE)) as error:
            statement_period(blocks, self.END, FILE, opening_in_period=True)
        assert message in str(error.value)

    def test_opening_after_statement_date_raises(self):
        blocks = [Block("HKD", "HKD", opening=(date(2030, 2, 1), Decimal(0)))]

        with pytest.raises(ValueError, match="2030-02-01 is after the statement date"):
            statement_period(blocks, self.END, FILE, opening_in_period=True)

    @pytest.mark.parametrize(
        ("blocks", "start"),
        [
            ([_block("HKD", 1, 1), _block("USD", None, 3)], date(2030, 1, 1)),
            ([_block("HKD", None, 9), _block("USD", None, 4)], date(2030, 1, 4)),
        ],
    )
    def test_combined_with_start_without_opening(self, blocks, start):
        assert statement_period(blocks, self.END, FILE, opening_in_period=True, start_without_opening=True) == (start, self.END)  # fmt: skip


class TestCoverages:
    def test_one_per_block_with_its_rows(self):
        period = (date(2030, 1, 2), date(2030, 1, 31))
        kept = block_coverages([_block("HKD", 1, 5), _block("USD", 1)], period)
        rows = [
            Transaction(date=date(2030, 1, 5), amount=Decimal(3), currency=c, description="x", card_last4=c)
            for c in ("HKD", "HKD", "CNY")
        ]  # fmt: skip

        covered = with_rows(kept, rows)

        assert [(c.account, c.start, c.end, c.source, len(c.rows)) for c in covered] == [
            ("HKD", *period, "statement", 2),
            ("USD", *period, "statement", 0),
        ]  # fmt: skip
        assert all(c.rows == [] for c in kept)

    def test_one_per_key_across_currencies(self):
        period = (date(2030, 1, 2), date(2030, 1, 31))
        blocks = [
            Block("1234", "HKD", rows=[_row(5, "3.00")]),
            Block("1234", "USD", rows=[_row(6, "3.00")]),
            Block("5678", "HKD"),
        ]
        rows = [
            Transaction(date=date(2030, 1, 5), amount=Decimal(3), currency=c, description="x", card_last4="1234")
            for c in ("HKD", "USD")
        ]  # fmt: skip

        covered = with_rows(block_coverages(blocks, period), rows)

        assert [(c.account, c.source, [t.currency for t in c.rows]) for c in covered] == [
            ("1234", "statement", ["HKD", "USD"]),
            ("5678", "statement", []),
        ]  # fmt: skip


def test_pdf_cell_right_edge(tmp_path: Path):
    path = tmp_path / "cells.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    width = pymupdf.get_text_length("5,862.40", fontname="helv", fontsize=8)
    page.insert_text((300 - width, 100), "5,862.40", fontname="helv", fontsize=8)
    page.insert_text((50, 100), "payee-a ", fontname="helv", fontsize=8)
    doc.save(path)
    doc.close()

    cells = pdf_cells(path)[0]

    assert [c.text for c in cells] == ["payee-a", "5,862.40"]
    assert cells[1].x1 == pytest.approx(300, abs=0.01)
    # A trailing blank is not part of the cell.
    assert cells[0].x1 == pytest.approx(
        50 + pymupdf.get_text_length("payee-a", fontname="helv", fontsize=8), abs=0.01
    )


def test_pdf_cells_horizontal_only(tmp_path: Path):
    path = tmp_path / "cells.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 100), "payee-a", fontname="helv", fontsize=8)
    page.insert_text((300, 100), "margin-b", fontname="helv", fontsize=8, rotate=90)
    doc.save(path)
    doc.close()

    assert sorted(c.text for c in pdf_cells(path)[0]) == ["margin-b", "payee-a"]
    assert [c.text for c in pdf_cells(path, horizontal_only=True)[0]] == ["payee-a"]


# Stands for a counterparty or card number printed on a statement line.
TOKEN = "PAYEE-TOKEN-7Q 5000111122220001"
WHERE = "page 2, line at y=300.0"


def _default_lines(*lines: tuple[int | None, str, dict]) -> None:
    r = reader()
    feed_where(r, r.enter("0001", "HKD"), *lines)


def _above_lines(*lines: tuple[int | None, str, dict]) -> None:
    r = above()
    feed_where(r, r.enter("0001", "HKD"), *lines)
    r.finish()


def feed_where(r: BlockReader, block: Block, *lines: tuple[int | None, str, dict]) -> None:  # fmt: skip
    for day, text, amounts in lines:
        r.add(
            block,
            None if day is None else date(2030, 1, day),
            text,
            {k: Decimal(v) for k, v in amounts.items()},
            where=WHERE,
        )


def _enter_after_closing() -> None:
    r = reader()
    feed_where(r, r.enter("0001", "HKD"), (31, f"C/F {TOKEN}", {B: 0}))
    r.enter("0001", "HKD")


def _enter_after_another() -> None:
    r = reader()
    r.enter("0001", "HKD")
    r.enter("0001", "USD")
    r.enter("0001", "HKD")


def _enter_while_lines_wait() -> None:
    r = above()
    feed_where(r, r.enter("0001", "HKD"), (3, TOKEN, {}))
    r.enter("0001", "USD")


def _line_for_a_block_left_behind() -> None:
    r = above()
    first = r.enter("0001", "HKD")
    feed_where(r, first, (3, TOKEN, {W: 1}))
    r.enter("0001", "USD")
    feed_where(r, first, (None, TOKEN, {W: 1}))


def _period(*rows: tuple[int, int], opening: int | None = 1, other_opening: int | None = None, **kwargs) -> None:  # fmt: skip
    block = Block("0001", "HKD")
    if opening is not None:
        block.opening = (date(2030, 1, opening), Decimal(0))
    block.rows = [Row(date(2030, month, day), [TOKEN], Decimal(1), None, Decimal(-1)) for month, day in rows]  # fmt: skip
    other = Block("0001", "USD")
    if other_opening is not None:
        other.opening = (date(2030, 1, other_opening), Decimal(0))
    statement_period([block, other], date(2030, 1, 31), FILE, **kwargs)


def _split(*line: PdfCell) -> None:
    split_line(list(line), columns(), FILE, where=WHERE)


class TestMessagesQuoteNoText:
    """Every error of the module fires on lines carrying a description token, which no message repeats."""

    @pytest.mark.parametrize(
        ("run", "message"),
        [
            (lambda: _split(cell(110, TOKEN), cell(400, TOKEN)), f"{FILE}: {WHERE}: the cell at x=400.0 is not an amount of any column"),
            (lambda: _split(cell(110, TOKEN), amount(380, "1.00"), amount(390, "2.00")), f"{FILE}: {WHERE}: two deposit amounts on one line"),
            (_enter_after_closing, f"{FILE}: block '0001 HKD' printed again after its closing row"),
            (_enter_after_another, f"{FILE}: block '0001 HKD' printed again after block '0001 USD'"),
            (_enter_while_lines_wait, f"{FILE}: 0001 HKD: 1 description lines without an amount before block '0001 USD'"),
            (lambda: _default_lines((31, f"C/F {TOKEN}", {B: 0}), (None, TOKEN, {})), f"{FILE}: 0001 HKD, {WHERE}: line after the closing row of 2030-01-31"),
            (lambda: _default_lines((None, TOKEN, {})), f"{FILE}: 0001 HKD, {WHERE}: undated line before the first row"),
            (lambda: _default_lines((3, TOKEN, {W: 3}), (None, TOKEN, {B: 3})), f"{FILE}: 0001 HKD, {WHERE}: amounts on an undated line after row 1 (2030-01-03)"),
            (lambda: _default_lines((1, f"B/F BALANCE {TOKEN}", {D: 3, B: 3})), f"{FILE}: 0001 HKD, {WHERE}: opening line of 2030-01-01 must print a balance and nothing else"),
            (lambda: _default_lines((31, f"C/F {TOKEN}", {W: 3, B: 3})), f"{FILE}: 0001 HKD, {WHERE}: closing line of 2030-01-31 must print a balance and nothing else"),
            (lambda: _default_lines((3, TOKEN, {W: 3}), (4, f"B/F BALANCE {TOKEN}", {B: 3})), f"{FILE}: 0001 HKD, {WHERE}: brought-forward row after the block began"),
            (lambda: _default_lines((31, f"C/F {TOKEN}", {B: 3})), f"{FILE}: 0001 HKD, {WHERE}: closing balance of 2030-01-31 differs from the balance the rows add up to"),
            (lambda: _default_lines((3, TOKEN, {W: 1}), (4, TOKEN, {B: 3})), f"{FILE}: 0001 HKD, {WHERE}: row 2 (2030-01-04) needs exactly one of deposit and withdrawal"),
            (lambda: _default_lines((3, TOKEN, {W: 3, B: 3})), f"{FILE}: 0001 HKD, {WHERE}: balance printed after row 1 (2030-01-03) differs from the balance the rows add up to"),
            (lambda: _above_lines((None, TOKEN, {})), f"{FILE}: 0001 HKD, {WHERE}: line before the block's first dated row"),
            (lambda: _above_lines((3, TOKEN, {}), (4, TOKEN, {})), f"{FILE}: 0001 HKD, {WHERE}: line dated 2030-01-04 below 1 description lines without an amount"),
            (lambda: _above_lines((3, TOKEN, {W: 1}), (None, "", {W: 2})), f"{FILE}: 0001 HKD, {WHERE}: row 2 (2030-01-03) has no description"),
            (lambda: _above_lines((3, TOKEN, {W: 1}), (None, TOKEN, {W: 2, B: 9})), f"{FILE}: 0001 HKD, {WHERE}: balance printed after row 2 (2030-01-03) differs from the balance the rows add up to"),
            (lambda: _above_lines((3, TOKEN, {}), (None, TOKEN, {})), f"{FILE}: 0001 HKD: 2 description lines without an amount after the last row"),
            (_line_for_a_block_left_behind, f"{FILE}: 0001 HKD, {WHERE}: line after block '0001 USD' was entered"),
            (lambda: _period((1, 5), opening=None), f"{FILE}: no brought-forward row, period start unknown"),
            (lambda: _period((2, 5)), f"{FILE}: 0001 HKD: row 1 (2030-02-05) outside the period 2030-01-02 - 2030-01-31"),
            (lambda: _period((2, 5), opening=None, start_without_opening=True), f"{FILE}: earliest row 2030-02-05 is after the statement date 2030-01-31"),
            (lambda: _period(other_opening=2), f"{FILE}: brought-forward rows carry different dates"),
            (lambda: _period(opening=31), f"{FILE}: brought-forward date 2030-01-31 is not before the statement date 2030-01-31"),
        ],
    )  # fmt: skip
    def test_error_fires_without_the_line_text(self, run, message):
        with pytest.raises(ValueError) as error:
            run()

        assert str(error.value).startswith(message)
        for private in ("PAYEE-TOKEN-7Q", "5000111122220001"):
            assert private not in str(error.value)
