"""Tests for the Capital One (Discover it) credit card PDF statement provider.

All statements are drawn here with synthetic values: dates in 2030+, made-up
amounts and placeholder merchants.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.core.metadata_keys import SECTION, STATEMENT_CYCLE
from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers._pdf import pdf_lines
from bean_sieve.providers.banks.credit.capitalone import CapitalOneCreditProvider

_FONT = "helv"
_ASCENDER = pymupdf.Font(_FONT).ascender

Row = tuple[str, str, str]


@dataclass
class _Section:
    title: str
    rows: list[Row]
    card: str = "2468"
    # Lines drawn between the column header and the rows, as (x, text).
    extra: list[tuple[float, str]] = field(default_factory=list)
    trans_line: bool = True
    column_header: bool = True
    # Lines drawn after the rows, as (x, text).
    trailer: list[tuple[float, str]] = field(default_factory=list)


@dataclass
class _Statement:
    """A two-page statement laid out like the bank's, values configurable."""

    sections: list[_Section] = field(default_factory=list)
    card: str = "2468"
    cycle: str = "12/27/2030 - 01/26/2031"
    page2_cycle: str | None = None
    summary_cycle: str | None = None
    header_cycle: bool = True
    previous: str = "$0.00"
    payments: list[str] = field(default_factory=lambda: ["$0.00"])
    transactions: str = "+ $0.00"
    cash_advances: str = "+ $0.00"
    fees: str = "+ $0.00"
    interest: str = "+ $0.00"
    new: str = "$0.00"
    omit_label: str | None = None
    total_fees: str = "$0.00"
    total_interest: str | None = "$0.00"
    fees_heading: bool = True
    # Drawn on a third page, followed by the fees block: sections under fresh
    # headings, then rows with no section heading above them.
    continued: list[_Section] = field(default_factory=list)
    orphan_rows: list[Row] = field(default_factory=list)

    def write(self, path: Path) -> Path:
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)

        def put(x: float, top: float, text: str, size: float = 9) -> None:
            page.insert_text(
                (x, top + _ASCENDER * size), text, fontname=_FONT, fontsize=size
            )

        def right(x1: float, top: float, text: str, size: float = 9) -> None:
            put(x1 - pymupdf.get_text_length(text, _FONT, size), top, text, size)

        def table_rows(top: float, rows: list[Row]) -> float:
            for day, description, amount in rows:
                put(38.2, top, day)
                put(74.2, top, description)
                right(406.0, top, amount)
                top += 13.9
            return top

        def header(number: int, cycle: str | None) -> None:
            put(553.7, 11.8, f"Page {number} of 3", 8)
            put(115.2, 18.1, f"Discover it Card ending in {self.card}", 8)
            put(115.2, 32.9, "CARDMEMBER SINCE 2030", 8)
            if cycle is not None:
                put(115.2, 47.3, f"OPEN TO CLOSE DATE: {cycle}", 8)

        header(1, self.cycle if self.header_cycle else None)
        put(41.8, 66.0, "Account Summary", 13)
        put(175.7, 70.2, self.summary_cycle or self.cycle, 8)
        put(288.0, 88.8, "New Balance")
        summary = [
            (89.5, "Previous Balance", [self.previous]),
            (103.4, "Payments and Credits", self.payments),
            (117.4, "Transactions", [self.transactions]),
            (131.3, "Cash Advances", [self.cash_advances]),
            (145.2, "Fees Charged", [self.fees]),
            (159.1, "Interest Charged", [self.interest]),
            (174.3, "New Balance:", [self.new]),
        ]
        for top, label, values in summary:
            if label == self.omit_label:
                continue
            put(38.2, top, label)
            x1 = 274.5
            for value in reversed(values):
                right(x1, top, value)
                x1 -= pymupdf.get_text_length(value, _FONT, 9) + 2
        put(288.0, 103.5, "$47.29")
        put(38.2, 380.0, "Pay or manage your account at discover.capitalone.com", 8)

        page = doc.new_page(width=612, height=792)
        header(2, self.page2_cycle or self.cycle)
        put(41.8, 66.7, "Transactions", 13)
        put(418.1, 66.7, "Rewards Summary", 13)
        put(102.5, 90.8, "Visit discover.capitalone.com  to see detailed transactions.")

        def draw_sections(top: float, sections: list[_Section]) -> float:
            for section in sections:
                put(38.2, top, f"CARDHOLDER A #{section.card}: {section.title}", 8)
                if section.trans_line:
                    put(38.2, top + 14.9, "TRANS.", 8)
                if section.column_header:
                    put(38.2, top + 24.7, "DATE", 8)
                    put(74.2, top + 24.7, section.title, 8)
                    put(371.0, top + 24.7, "AMOUNT", 8)
                    # The Rewards Summary column sits within a line's tolerance.
                    put(414.5, top + 25.9, "CASHBACK BONUS BALANCE")
                top += 37.6
                for x, text in section.extra:
                    put(x, top, text)
                    top += 13.9
                top = table_rows(top, section.rows)
                for x, text in section.trailer:
                    put(x, top, text)
                    top += 13.9
            return top

        top = draw_sections(108.6, self.sections)

        def fees_block(top: float) -> None:
            if self.fees_heading:
                put(41.8, top + 5.6, "Fees and Interest Charged", 13)
            put(38.2, top + 26.0, "TOTAL FEES FOR THIS PERIOD")
            right(406.0, top + 26.0, self.total_fees)
            if self.total_interest is not None:
                put(38.2, top + 53.6, "TOTAL INTEREST FOR THIS PERIOD")
                right(406.0, top + 53.6, self.total_interest)

        third_page = bool(self.continued or self.orphan_rows)
        if not third_page:
            fees_block(top)
        put(494.4, 759.7, "Continued on next page", 8)

        page = doc.new_page(width=612, height=792)
        header(3, self.cycle)
        top = draw_sections(66.7, self.continued)
        top = table_rows(max(top, 100.0), self.orphan_rows)
        if third_page:
            fees_block(top)

        doc.save(path)
        doc.close()
        return path


_PAYMENT_ROWS: list[Row] = [
    ("01/08", "PAYMENT-A", "- $164.39"),
    ("01/20", "CREDIT-B", "- $15.75"),
]
_PURCHASE_ROWS: list[Row] = [
    ("12/26", "MERCHANT A 800-000-0000 CA", "$42.17"),
    ("12/29", "MERCHANT B 800-000-0000 CA", "$6.58"),
    ("01/03", "MERCHANT C CA", "$125.38"),
    ("01/14", "MERCHANT D 800-000-0000 CA", "$1,018.05"),
]


def _full(**overrides) -> _Statement:
    values = {
        "sections": [
            _Section("PAYMENTS AND CREDITS", list(_PAYMENT_ROWS)),
            _Section("PURCHASES", list(_PURCHASE_ROWS)),
        ],
        "previous": "$213.46",
        "payments": ["-", "$180.14"],
        "transactions": "+ $1,192.18",
        "new": "$1,225.50",
    }
    values.update(overrides)
    return _Statement(**values)


def _purchases_only(rows: list[Row], total: str, **overrides) -> _Statement:
    values = {
        "sections": [_Section("PURCHASES", rows)],
        "transactions": f"+ {total}",
        "new": total,
    }
    values.update(overrides)
    return _Statement(**values)


def _parse(statement: _Statement, tmp_path: Path):
    path = statement.write(tmp_path / "statement.pdf")
    provider = CapitalOneCreditProvider()
    return provider, path, provider.parse(path)


def test_parses_rows_in_booking_order(tmp_path: Path) -> None:
    _, _, txns = _parse(_full(), tmp_path)

    assert [(t.date, t.amount) for t in txns] == [
        (date(2030, 12, 26), Decimal("42.17")),
        (date(2030, 12, 29), Decimal("6.58")),
        (date(2031, 1, 3), Decimal("125.38")),
        (date(2031, 1, 8), Decimal("-164.39")),
        (date(2031, 1, 14), Decimal("1018.05")),
        (date(2031, 1, 20), Decimal("-15.75")),
    ]
    assert [t.source_line for t in txns] == [3, 4, 5, 1, 6, 2]
    assert {t.currency for t in txns} == {"USD"}
    assert {t.card_last4 for t in txns} == {"2468"}
    assert {t.post_date for t in txns} == {None}
    assert {t.payee for t in txns} == {None}
    assert txns[0].description == "MERCHANT A 800-000-0000 CA"
    assert txns[3].metadata[SECTION] == "PAYMENTS AND CREDITS"
    assert txns[0].metadata[SECTION] == "PURCHASES"
    cycle = (date(2030, 12, 27), date(2031, 1, 26))
    assert {t.metadata[STATEMENT_CYCLE] for t in txns} == {cycle}
    # A row traded the day before the cycle widens the period to it.
    assert {t.statement_period for t in txns} == {(date(2030, 12, 26), cycle[1])}


def test_right_column_does_not_join_the_table(tmp_path: Path) -> None:
    path = _full().write(tmp_path / "statement.pdf")

    # Grouped without an x filter, the column header line takes the side column in.
    assert ["DATE", "PURCHASES", "AMOUNT", "CASHBACK BONUS BALANCE"] in pdf_lines(path)
    assert len(CapitalOneCreditProvider().parse(path)) == 6


def test_detects_statement(tmp_path: Path) -> None:
    path = _full().write(tmp_path / "anything.pdf")

    provider = auto_detect_provider(path)
    assert provider is not None
    assert provider.provider_id == "capitalone_credit"


def test_other_pdf_is_not_detected(tmp_path: Path) -> None:
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), "Capital One 360 Checking", fontname=_FONT)
    path = tmp_path / "checking.pdf"
    doc.save(path)

    assert not CapitalOneCreditProvider.can_handle(path)


def test_unsigned_payments_summary(tmp_path: Path) -> None:
    _, _, txns = _parse(_full(payments=["$180.14"]), tmp_path)

    assert len(txns) == 6


def test_payments_summary_sign_in_one_span(tmp_path: Path) -> None:
    _, _, txns = _parse(_full(payments=["- $180.14"]), tmp_path)

    assert len(txns) == 6


def test_credit_balances_are_signed(tmp_path: Path) -> None:
    statement = _purchases_only(
        [("01/05", "MERCHANT E CA", "$21.95")],
        "$21.95",
        previous="- $58.61",
        new="- $36.66",
    )

    _, _, txns = _parse(statement, tmp_path)

    assert [t.amount for t in txns] == [Decimal("21.95")]


def test_payments_only(tmp_path: Path) -> None:
    statement = _Statement(
        sections=[
            _Section("PAYMENTS AND CREDITS", [("01/10", "PAYMENT-A", "- $1,187.46")])
        ],
        previous="$1,187.46",
        payments=["$1,187.46"],
    )

    _, _, txns = _parse(statement, tmp_path)

    assert [(t.date, t.amount) for t in txns] == [
        (date(2031, 1, 10), Decimal("-1187.46"))
    ]


def test_empty_payments_section_placeholder(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "$21.95")], "$21.95")
    statement.sections.insert(
        0,
        _Section(
            "PAYMENTS AND CREDITS",
            [],
            extra=[(74.2, "NO ACTIVITY FOR THIS BILLING PERIOD")],
        ),
    )

    _, _, txns = _parse(statement, tmp_path)

    assert [(t.date, t.amount) for t in txns] == [(date(2031, 1, 5), Decimal("21.95"))]


def test_empty_purchases_section_placeholder(tmp_path: Path) -> None:
    statement = _Statement(
        sections=[
            _Section("PAYMENTS AND CREDITS", [("01/10", "PAYMENT-A", "- $21.95")]),
            _Section(
                "PURCHASES", [], extra=[(74.2, "NO ACTIVITY FOR THIS BILLING PERIOD")]
            ),
        ],
        previous="$21.95",
        payments=["$21.95"],
    )

    _, _, txns = _parse(statement, tmp_path)

    assert [t.amount for t in txns] == [Decimal("-21.95")]


def test_placeholder_still_checks_the_summary(tmp_path: Path) -> None:
    statement = _Statement(
        sections=[
            _Section(
                "PAYMENTS AND CREDITS",
                [],
                extra=[(74.2, "NO ACTIVITY FOR THIS BILLING PERIOD")],
            )
        ],
        payments=["$5.00"],
    )

    _raises(statement, tmp_path, "PAYMENTS AND CREDITS")


def test_placeholder_followed_by_a_row_raises(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "$21.95")], "$21.95")
    statement.sections[0].extra = [(74.2, "NO ACTIVITY FOR THIS BILLING PERIOD")]

    _raises(statement, tmp_path, "after the PURCHASES placeholder")


def test_placeholder_without_heading_after_payments(tmp_path: Path) -> None:
    statement = _Statement(
        sections=[
            _Section(
                "PAYMENTS AND CREDITS",
                [("01/10", "PAYMENT-A", "- $21.95")],
                trailer=[(38.2, "NO ACTIVITY FOR THIS BILLING PERIOD")],
            )
        ],
        previous="$21.95",
        payments=["$21.95"],
    )

    _, _, txns = _parse(statement, tmp_path)

    assert [t.amount for t in txns] == [Decimal("-21.95")]


def test_placeholder_after_purchase_rows_raises(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "$21.95")], "$21.95")
    statement.sections[0].trailer = [(38.2, "NO ACTIVITY FOR THIS BILLING PERIOD")]

    _raises(statement, tmp_path, "unexpected line")


def test_repeated_placeholder_raises(tmp_path: Path) -> None:
    statement = _Statement(
        sections=[
            _Section(
                "PAYMENTS AND CREDITS",
                [],
                extra=[
                    (74.2, "NO ACTIVITY FOR THIS BILLING PERIOD"),
                    (74.2, "NO ACTIVITY FOR THIS BILLING PERIOD"),
                ],
            )
        ],
    )

    _raises(statement, tmp_path, "unexpected line")


def test_statement_without_sections_covers_its_card(tmp_path: Path) -> None:
    provider, path, txns = _parse(_Statement(), tmp_path)

    assert txns == []
    [coverage] = provider.coverage(path, txns)
    assert (coverage.account, coverage.start, coverage.end) == (
        "2468",
        date(2030, 12, 27),
        date(2031, 1, 26),
    )
    assert coverage.rows == []
    assert coverage.source == "statement"


def test_coverage_is_the_printed_cycle(tmp_path: Path) -> None:
    provider, path, txns = _parse(_full(), tmp_path)

    [coverage] = provider.coverage(path, txns)
    assert (coverage.account, coverage.start, coverage.end) == (
        "2468",
        date(2030, 12, 27),
        date(2031, 1, 26),
    )
    assert coverage.rows == txns


def test_coverage_per_section_card(tmp_path: Path) -> None:
    statement = _Statement(
        sections=[
            _Section("PURCHASES", [("01/05", "MERCHANT E CA", "$21.95")]),
            _Section("PURCHASES", [("01/06", "MERCHANT F CA", "$31.89")], card="1357"),
        ],
        transactions="+ $53.84",
        new="$53.84",
    )

    provider, path, txns = _parse(statement, tmp_path)

    assert [t.card_last4 for t in txns] == ["2468", "1357"]
    coverages = provider.coverage(path, txns)
    assert [(c.account, [t.amount for t in c.rows]) for c in coverages] == [
        ("2468", [Decimal("21.95")]),
        ("1357", [Decimal("31.89")]),
    ]


def test_coverage_header_card_comes_first(tmp_path: Path) -> None:
    statement = _purchases_only(
        [("01/05", "MERCHANT E CA", "$21.95")], "$21.95", card="9999"
    )
    statement.sections[0].card = "1357"

    provider, path, txns = _parse(statement, tmp_path)

    coverages = provider.coverage(path, txns)
    assert [(c.account, len(c.rows)) for c in coverages] == [("9999", 0), ("1357", 1)]


def test_coverage_before_parse_raises(tmp_path: Path) -> None:
    path = _full().write(tmp_path / "statement.pdf")

    with pytest.raises(RuntimeError, match="before parse"):
        CapitalOneCreditProvider().coverage(path, [])


def test_refund_pairing_is_not_offered() -> None:
    assert not CapitalOneCreditProvider.supports_refund_pairing()


def _raises(statement: _Statement, tmp_path: Path, match: str) -> None:
    path = statement.write(tmp_path / "statement.pdf")
    with pytest.raises(ValueError, match=match) as excinfo:
        CapitalOneCreditProvider().parse(path)
    assert str(path) in str(excinfo.value)


@pytest.mark.parametrize("title", ["FEES", "INTEREST CHARGED", "CASH ADVANCES"])
def test_unsupported_section_raises(tmp_path: Path, title: str) -> None:
    statement = _full()
    statement.sections.append(_Section(title, [("01/26", "LATE FEE", "$10.00")]))

    _raises(statement, tmp_path, f"unsupported section '{title}'")


@pytest.mark.parametrize(
    ("field_name", "value", "label"),
    [
        ("fees", "+ $10.00", "Fees Charged"),
        ("interest", "+ $1.67", "Interest Charged"),
        ("cash_advances", "+ $21.95", "Cash Advances"),
        ("total_fees", "$10.00", "TOTAL FEES FOR THIS PERIOD"),
        ("total_interest", "$1.67", "TOTAL INTEREST FOR THIS PERIOD"),
    ],
)
def test_non_zero_fee_interest_or_cash_raises(
    tmp_path: Path, field_name: str, value: str, label: str
) -> None:
    _raises(_full(**{field_name: value}), tmp_path, f"non-zero {label}; fee")


def test_purchases_total_mismatch_raises(tmp_path: Path) -> None:
    _raises(_full(transactions="+ $1,193.24"), tmp_path, "PURCHASES rows total")


def test_payments_total_mismatch_raises(tmp_path: Path) -> None:
    _raises(_full(payments=["-", "$203.28"]), tmp_path, "PAYMENTS AND CREDITS rows")


def test_balance_mismatch_raises(tmp_path: Path) -> None:
    _raises(_full(new="$1,203.43"), tmp_path, "New Balance")


def test_missing_cycle_header_raises(tmp_path: Path) -> None:
    _raises(_full(header_cycle=False), tmp_path, "OPEN TO CLOSE DATE")


def test_disagreeing_page_cycle_raises(tmp_path: Path) -> None:
    _raises(
        _full(page2_cycle="11/27/2030 - 12/26/2030"),
        tmp_path,
        "page 2: cycle .* disagrees",
    )


def test_disagreeing_summary_cycle_raises(tmp_path: Path) -> None:
    _raises(_full(summary_cycle="11/27/2030 - 12/26/2030"), tmp_path, "page 1: cycle")


def test_inverted_cycle_raises(tmp_path: Path) -> None:
    _raises(_Statement(cycle="01/26/2031 - 12/27/2030"), tmp_path, "starts after")


def test_pdf_without_anchors_raises(tmp_path: Path) -> None:
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), "discover.capitalone.com", fontname=_FONT)
    path = tmp_path / "other.pdf"
    doc.save(path)

    with pytest.raises(ValueError, match="not a Capital One .* layout"):
        CapitalOneCreditProvider().parse(path)


def test_missing_summary_label_raises(tmp_path: Path) -> None:
    _raises(
        _full(omit_label="Cash Advances"),
        tmp_path,
        "Account Summary lacks Cash Advances",
    )


def test_unreadable_summary_amount_raises(tmp_path: Path) -> None:
    _raises(_full(previous="213.46"), tmp_path, "unreadable Previous Balance")


def test_missing_fees_heading_raises(tmp_path: Path) -> None:
    _raises(_Statement(fees_heading=False), tmp_path, "no Fees and Interest Charged")


def test_missing_interest_total_raises(tmp_path: Path) -> None:
    _raises(_full(total_interest=None), tmp_path, "no TOTAL INTEREST FOR THIS PERIOD")


def test_unexpected_line_in_section_raises(tmp_path: Path) -> None:
    statement = _full()
    statement.sections[1].extra = [(74.2, "EXCHANGE RATE 0.000000")]

    _raises(statement, tmp_path, "page 2: unexpected line .* PURCHASES section")


def test_purchase_with_minus_sign_raises(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "- $21.95")], "$21.95")

    _raises(statement, tmp_path, "wrong sign for the PURCHASES section")


def test_unsigned_payment_raises(tmp_path: Path) -> None:
    statement = _Statement(
        sections=[_Section("PAYMENTS AND CREDITS", [("01/10", "PAYMENT-A", "$21.95")])],
        previous="$21.95",
        payments=["$21.95"],
    )

    _raises(statement, tmp_path, "wrong sign for the PAYMENTS AND CREDITS section")


def test_rows_continue_on_a_later_page_under_fresh_headings(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "$21.95")], "$98.22")
    statement.continued = [
        _Section("PURCHASES", [("01/06", "MERCHANT F CA", "$31.89")]),
        _Section("PURCHASES", [("01/07", "MERCHANT G CA", "$44.38")], card="1357"),
    ]

    provider, path, txns = _parse(statement, tmp_path)

    assert [(t.amount, t.card_last4, t.source_line) for t in txns] == [
        (Decimal("21.95"), "2468", 1),
        (Decimal("31.89"), "2468", 2),
        (Decimal("44.38"), "1357", 3),
    ]
    coverages = provider.coverage(path, txns)
    assert [(c.account, len(c.rows)) for c in coverages] == [("2468", 2), ("1357", 1)]


def test_rows_continuing_without_heading_raise(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "$21.95")], "$21.95")
    statement.orphan_rows = [("01/06", "MERCHANT F CA", "$31.89")]

    _raises(statement, tmp_path, "page 3: row .* outside every section")


def test_invalid_row_date_raises(tmp_path: Path) -> None:
    statement = _purchases_only([("13/05", "MERCHANT E CA", "$21.95")], "$21.95")

    _raises(statement, tmp_path, "page 2: invalid month/day 13/05")


def test_missing_trans_line_raises(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "$21.95")], "$21.95")
    statement.sections[0].trans_line = False

    _raises(statement, tmp_path, "expected 'TRANS.' under the PURCHASES heading")


def test_missing_column_header_raises(tmp_path: Path) -> None:
    statement = _purchases_only([("01/05", "MERCHANT E CA", "$21.95")], "$21.95")
    statement.sections[0].column_header = False

    _raises(statement, tmp_path, "expected 'DATE PURCHASES AMOUNT'")


def test_registered() -> None:
    assert isinstance(get_provider("capitalone_credit"), CapitalOneCreditProvider)
