"""Tests for the shared Hong Kong deposit-statement table reader.

Lines are built from synthetic cells; no bank layout is assumed beyond the
module's own grammar.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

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
    with_rows,
)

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
        assert found.column(amount(380, "16.00")) is W
        assert found.column(amount(480, "16.00")) is D

    def test_unlabelled_cell_bounds_the_band_before_it(self):
        header = [*HEADER, cell(580, "Note")]
        found = AmountColumns.from_header(header, LABELS)

        assert found is not None
        assert found.bands[-1] == (B, 530, 580)
        assert found.column(amount(590, "16.00")) is None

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
        parts = split_line([cell(110, "16.00")], columns(), FILE)

        assert [c.text for c in parts.text] == ["16.00"]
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
        r.add(block, date(2030, 1, 1), "B/F BALANCE", {B: Decimal("140.00")})
        r.add(block, date(2030, 1, 3), "TRANSFER", {D: Decimal("37.15"), B: Decimal("177.15")})  # fmt: skip
        r.add(block, None, "payee-a", {})
        r.add(block, None, "REF-1", {})
        r.add(block, date(2030, 1, 4), "CARD", {W: Decimal("6.85")})
        r.add(block, date(2030, 1, 31), "C/F BALANCE", {B: Decimal("170.30")})

        assert block.opening == (date(2030, 1, 1), Decimal("140.00"))
        assert block.closing == (date(2030, 1, 31), Decimal("170.30"))
        assert [
            (row.descriptions, row.amount, row.printed_balance) for row in block.rows
        ] == [
            (["TRANSFER", "payee-a", "REF-1"], Decimal("-37.15"), Decimal("177.15")),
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
        with pytest.raises(ValueError, match="block '1234' printed again after block '1234'"):  # fmt: skip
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
        block = chain("160.00", (3, "-3.65", "163.65"), (4, "12.00", "151.65"), closing="151.65")  # fmt: skip

        assert [row.balance for row in block.rows] == [Decimal("163.65"), Decimal("151.65")]  # fmt: skip
        assert block.closing == (date(2030, 1, 31), Decimal("151.65"))

    def test_without_opening_starts_at_zero(self):
        block = chain(None, (3, "-26.00", "26.00"))

        assert block.rows[0].balance == Decimal("26.00")

    def test_balance_printed_on_some_rows(self):
        block = chain("70.00", (3, "6.00", None), (3, "6.00", "58.00"), (4, "6.00", None), closing="52.00")  # fmt: skip

        assert [row.balance for row in block.rows] == [Decimal(v) for v in ("64.00", "58.00", "52.00")]  # fmt: skip
        assert [row.printed_balance for row in block.rows] == [None, Decimal("58.00"), None]  # fmt: skip

    def test_unprinted_rows_checked_by_the_next_printed_balance(self):
        with pytest.raises(ValueError, match="is 59.00, the rows add up to 58.00"):
            chain("70.00", (3, "6.00", None), (3, "6.00", "59.00"))

    def test_unprinted_rows_checked_by_the_closing(self):
        with pytest.raises(ValueError, match=f"{FILE}: HKD: closing balance 53.00"):
            chain("70.00", (3, "6.00", "64.00"), (4, "12.00", None), closing="53.00")

    def test_without_closing_checks_to_last_printed_balance(self):
        block = chain("70.00", (3, "6.00", "64.00"), (4, "6.00", None))

        assert block.closing is None
        assert block.rows[-1].balance == Decimal("58.00")

    def test_row_mismatch_raises(self):
        with pytest.raises(ValueError, match=f"{FILE}: HKD: balance after the row of 2030-01-04 .* is 6.00, the rows add up to 7.00"):  # fmt: skip
            chain(None, (3, "-9.00", "9.00"), (4, "2.00", "6.00"))

    def test_closing_mismatch_raises(self):
        with pytest.raises(ValueError, match=f"{FILE}: HKD: closing balance 11.00"):
            chain(None, (3, "-9.00", "9.00"), closing="11.00")

    def test_empty_block_closes_on_its_opening(self):
        assert chain("27.00", closing="27.00").closing == (date(2030, 1, 31), Decimal("27.00"))  # fmt: skip
        with pytest.raises(ValueError, match="closing balance 27.01"):
            chain("27.00", closing="27.01")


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
    doc = fitz.open()
    page = doc.new_page()
    width = fitz.get_text_length("5,862.40", fontname="helv", fontsize=8)
    page.insert_text((300 - width, 100), "5,862.40", fontname="helv", fontsize=8)
    page.insert_text((50, 100), "payee-a ", fontname="helv", fontsize=8)
    doc.save(path)
    doc.close()

    cells = pdf_cells(path)[0]

    assert [c.text for c in cells] == ["payee-a", "5,862.40"]
    assert cells[1].x1 == pytest.approx(300, abs=0.01)
    # A trailing blank is not part of the cell.
    assert cells[0].x1 == pytest.approx(
        50 + fitz.get_text_length("payee-a", fontname="helv", fontsize=8), abs=0.01
    )
