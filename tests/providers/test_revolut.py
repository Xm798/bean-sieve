"""Tests for the Revolut (US) account statement PDF provider.

All statements are drawn here with synthetic values: dates in 2030, made-up
amounts and placeholder merchants.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.core.coverage import CoverageEntry, select
from bean_sieve.core.metadata_keys import ORIGINAL_AMOUNT, ORIGINAL_CURRENCY
from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.revolut import RevolutProvider

_FONT = "helv"
_ASCENDER = pymupdf.Font(_FONT).ascender
_ROW = 8.2
_DETAIL = 4.5
_HEADING = 12.4
_FEE = 10.5

_SPAN = "March 1, 2030 to March 31, 2030"
_CARD = ("Card: 000000******0000", "")
_FEES_LABEL = "Total fees paid (total package of services fees and total fees paid)"

Detail = tuple[str, str]


@dataclass
class _Row:
    day: str
    description: str
    money_out: str = ""
    money_in: str = ""
    balance: str = ""
    details: list[Detail] = field(default_factory=list)


def _rows() -> list[_Row]:
    return [
        _Row("Mar 3, 2030", "Apple Pay deposit by *0000", "", "$283.70", "$354.72",
             [("From: *0000", "")]),
        _Row("Mar 5, 2030", "MERCHANT A", "$37.83", "", "$316.89",
             [("Total without Fees", "$37.83"), ("To: MERCHANT A, City-a, ST", ""), _CARD]),
        _Row("Mar 9, 2030", "MERCHANT B", "$20.38", "", "$296.51",
             [("Standard Exchange Rate outside market hours: $0.62", ""),
              ("Total without Fees", "$19.76"),
              ("Revolut Rate $1.00 = 7.19 CNY (ECB rate* $1.00 = 7.21 CNY)", "142.07 CNY"),
              ("To: MERCHANT B*shop, City-b, CHN", ""), _CARD]),
        _Row("Mar 12, 2030", "Standard Delivery Charge", "$10.71", "", "$285.80", [_CARD]),
        _Row("Mar 18, 2030", "To USD High Yield Savings", "$100.25", "", "$185.55"),
        _Row("Mar 27, 2030", "Referral reward", "", "$38.76", "$224.31"),
    ]  # fmt: skip


def _reverted() -> list[_Row]:
    return [
        _Row("Mar 21, 2030", "MERCHANT C", "$8.96", details=[
            ("Total without Fees", "$8.96"), ("To: MERCHANT C, City-c", ""), _CARD]),
    ]  # fmt: skip


@dataclass
class _Statement:
    """A two-page statement laid out like the app's, values configurable."""

    title: str = "USD Statement"
    span: str = _SPAN
    generated: str | None = "Generated on Apr 2, 2030"
    generated_pages: tuple[int, ...] = (1, 2)
    generated_twice: bool = False
    reverted_span: str | None = None
    fees_span: str | None = None
    summary: tuple[str, str, str, str] = ("$71.02", "$169.17", "$322.46", "$224.31")
    total: tuple[str, str, str, str] | None = None
    extra_product: bool = False
    rows: list[_Row] = field(default_factory=_rows)
    # Lines drawn after the rows, as (x, text, size).
    trailing: list[tuple[float, str, float]] = field(default_factory=list)
    page2_rows: list[_Row] = field(default_factory=list)
    reverted: list[_Row] | None = field(default_factory=_reverted)
    fees: str = "$11.33"
    ranged_fees: bool = True
    other_fees: bool = True
    extra_heading: str | None = None
    holder: tuple[str, str] = ("TEST USER", "1 Example St")

    def write(self, path: Path) -> Path:
        doc = pymupdf.open()
        page = doc.new_page(width=595.28, height=841.88)

        def put(x: float, top: float, text: str, size: float = _ROW) -> None:
            page.insert_text(
                (x, top + _ASCENDER * size), text, fontname=_FONT, fontsize=size
            )

        def right(x1: float, top: float, text: str, size: float = _ROW) -> None:
            put(x1 - pymupdf.get_text_length(text, _FONT, size), top, text, size)

        def furniture(number: int) -> None:
            right(555.6, 69.6, self.title, 20.6)
            if self.generated is not None and number in self.generated_pages:
                right(553.5, 92.0, self.generated)
                if self.generated_twice:
                    right(553.5, 116.0, self.generated)
            right(555.6, 104.4, "Revolut Technologies Inc.")
            put(85.4, 741.2, "Report lost or stolen card")
            put(188.2, 740.9, "placeholder-legal-text", 6.2)
            put(39.7, 790.1, "© 2030 Revolut Technologies Inc.")
            put(500.0, 790.1, "Page  of")
            put(534.6, 790.1, str(number))
            put(551.0, 790.1, "2")

        def table(top: float, rows: list[_Row]) -> float:
            for row in rows:
                put(42.7, top, row.day)
                put(124.8, top, row.description)
                if row.money_out:
                    put(335.1, top, row.money_out)
                if row.money_in:
                    put(417.1, top, row.money_in)
                if row.balance:
                    right(555.6, top, row.balance)
                if not row.details:
                    top += 24.0
                    continue
                top += 10.2
                for text, amount in row.details:
                    put(124.8, top, text, _DETAIL)
                    if amount:
                        put(335.1, top, amount, _DETAIL)
                    top += 5.25
                top += 13.8 - 5.25
            return top

        def header(
            top: float,
            labels: list[str],
            balance: bool,
            xs: tuple[float, ...] = (42.7, 124.8, 335.1, 417.1),
        ) -> None:
            for x, label in zip(xs, labels, strict=True):
                put(x, top, label)
            if balance:
                right(555.6, top, "Balance")

        furniture(1)
        put(39.7, 144.0, self.holder[0], _HEADING)
        put(39.7, 170.0, self.holder[1])
        put(353.0, 170.8, "Account Number")
        put(432.2, 170.8, "000000000000")

        put(39.7, 264.8, "Balance summary", _HEADING)
        right(553.5, 293.8, "Closing")
        header(
            300.0,
            ["Product", "Opening balance", "Money out", "Money in"],
            False,
            (42.7, 253.0, 335.1, 417.1),
        )
        right(555.6, 306.2, "balance")
        products = [(325.3, "Account", self.summary)]
        if self.extra_product:
            products.append((337.0, "Savings", self.summary))
        products.append((350.0, "Total", self.total or self.summary))
        for top, label, (opening, money_out, money_in, closing) in products:
            put(42.7, top, label)
            put(253.0, top, opening)
            put(335.1, top, money_out)
            put(417.1, top, money_in)
            right(555.6, top, closing)
        put(42.7, 343.0 if self.extra_product else 335.8,
            "Where your transactions are remitted", _DETAIL)  # fmt: skip
        put(39.7, 369.2, "The balance on your statement might differ from the"
            " balance shown in your app.", _DETAIL)  # fmt: skip

        put(39.7, 411.4, f"Account transactions from {self.span}", _HEADING)
        header(440.4, ["Date", "Description", "Money out", "Money in"], True)
        top = table(459.5, self.rows)
        for x, text, size in self.trailing:
            put(x, top, text, size)
            top += 13.8

        page = doc.new_page(width=595.28, height=841.88)
        furniture(2)
        top = table(144.0, self.page2_rows)
        if self.extra_heading:
            put(39.7, top, self.extra_heading, _HEADING)
            top += 30.0
        if self.reverted is not None:
            put(39.7, top, f"Reverted from {self.reverted_span or self.span}", _HEADING)
            header(top + 29.0, ["Start date", "Description", "Money out", "Money in"],
                   False)  # fmt: skip
            top = table(top + 48.2, self.reverted) + 20.0
        fees: list[tuple[str, str]] = []
        if self.ranged_fees:
            fees.append(
                (f"Summary of fees from {self.fees_span or self.span}", self.fees)
            )
        if self.other_fees:
            fees += [
                ("Summary of fees (prior month): February", "$2.34"),
                ("Summary of fees · Year-to-Date", "$13.67"),
            ]
        for heading, amount in fees:
            put(39.7, top, heading, _HEADING)
            put(45.7, top + 31.0, _FEES_LABEL, _FEE)
            right(549.6, top + 31.0, amount, _FEE)
            top += 54.7

        doc.save(path)
        doc.close()
        return path


def _parse(statement: _Statement, tmp_path: Path, name: str = "statement.pdf"):
    path = statement.write(tmp_path / name)
    provider = RevolutProvider()
    return provider, path, provider.parse(path)


def _raises(statement: _Statement, tmp_path: Path, message: str) -> None:
    path = statement.write(tmp_path / "statement.pdf")
    with pytest.raises(ValueError, match=message) as info:
        RevolutProvider().parse(path)
    assert str(path) in str(info.value)


def test_parses_every_row_shape(tmp_path: Path) -> None:
    _, path, txns = _parse(_Statement(), tmp_path)

    assert [(t.date, t.amount, t.fee) for t in txns] == [
        (date(2030, 3, 3), Decimal("-283.70"), None),
        (date(2030, 3, 5), Decimal("37.83"), None),
        (date(2030, 3, 9), Decimal("20.38"), Decimal("0.62")),
        (date(2030, 3, 12), Decimal("10.71"), None),
        (date(2030, 3, 18), Decimal("100.25"), None),
        (date(2030, 3, 27), Decimal("-38.76"), None),
    ]
    assert {t.payee for t in txns} == {None}
    assert [t.description for t in txns] == [
        "Apple Pay deposit by *0000",
        "MERCHANT A",
        "MERCHANT B",
        "Standard Delivery Charge",
        "To USD High Yield Savings",
        "Referral reward",
    ]
    assert [t.metadata for t in txns] == [
        {"balance": "354.72", "counterparty": "*0000"},
        {"balance": "316.89", "counterparty": "MERCHANT A, City-a, ST", "card": "0000"},
        {
            "balance": "296.51",
            "counterparty": "MERCHANT B*shop, City-b, CHN",
            "card": "0000",
            ORIGINAL_AMOUNT: "142.07",
            ORIGINAL_CURRENCY: "CNY",
            "exchange_rate": "7.19",
        },
        {"balance": "285.80", "card": "0000"},
        {"balance": "185.55"},
        {"balance": "224.31"},
    ]
    assert {t.currency for t in txns} == {"USD"}
    assert {t.card_last4 for t in txns} == {"USD"}
    assert {(t.post_date, t.time, t.order_id) for t in txns} == {(None, None, None)}
    assert [t.source_line for t in txns] == [1, 2, 3, 4, 5, 6]
    assert {t.source_file for t in txns} == {path}
    assert {t.statement_period for t in txns} == {(date(2030, 3, 1), date(2030, 3, 31))}


def test_reverted_rows_are_left_out(tmp_path: Path) -> None:
    _, _, txns = _parse(_Statement(), tmp_path)

    assert "MERCHANT C" not in {t.description for t in txns}


def test_optional_sections_may_be_absent(tmp_path: Path) -> None:
    _, _, txns = _parse(_Statement(reverted=None, other_fees=False), tmp_path)

    assert len(txns) == 6


def test_thousands_separator(tmp_path: Path) -> None:
    rows = _rows()
    rows[0].money_in = "$1,283.70"
    rows[0].balance = "$1,354.72"
    for row, balance in zip(
        rows[1:], ["$1,316.89", "$1,296.51", "$1,285.80", "$1,185.55", "$1,224.31"]
    ):
        row.balance = balance
    statement = _Statement(
        rows=rows, summary=("$71.02", "$169.17", "$1,322.46", "$1,224.31")
    )

    _, _, txns = _parse(statement, tmp_path)

    assert txns[0].amount == Decimal("-1283.70")
    assert txns[-1].metadata["balance"] == "1224.31"


def test_detects_statement(tmp_path: Path) -> None:
    path = _Statement().write(tmp_path / "anything.pdf")

    provider = auto_detect_provider(path)
    assert provider is not None
    assert provider.provider_id == "revolut"


def test_detects_other_currency_to_name_it(tmp_path: Path) -> None:
    path = _Statement(title="EUR Statement").write(tmp_path / "statement.pdf")

    assert RevolutProvider.can_handle(path)
    with pytest.raises(ValueError, match="Revolut EUR statement not supported"):
        RevolutProvider().parse(path)


def test_other_revolut_pdf_is_not_detected(tmp_path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    for top, text in enumerate(
        ["USD Savings Statement", "Revolut Technologies Inc.", "Balance summary"]
    ):
        page.insert_text((50, 50 + 20 * top), text, fontname=_FONT)
    path = tmp_path / "Revolut_statement.pdf"
    doc.save(path)

    assert not RevolutProvider.can_handle(path)


def test_registered() -> None:
    assert isinstance(get_provider("revolut"), RevolutProvider)


def test_whole_month_is_a_statement(tmp_path: Path) -> None:
    provider, path, txns = _parse(_Statement(), tmp_path)

    [coverage] = provider.coverage(path, txns)
    assert (coverage.account, coverage.start, coverage.end) == (
        "USD",
        date(2030, 3, 1),
        date(2030, 3, 31),
    )
    assert (coverage.source, coverage.clip) == ("statement", False)
    assert coverage.rows == txns


@pytest.mark.parametrize(
    ("span", "start", "end"),
    [
        ("March 3, 2030 to March 31, 2030", date(2030, 3, 3), date(2030, 3, 31)),
        ("March 1, 2030 to March 27, 2030", date(2030, 3, 1), date(2030, 3, 27)),
        ("February 1, 2030 to March 31, 2030", date(2030, 2, 1), date(2030, 3, 31)),
    ],
)
def test_other_ranges_are_clipped_exports(
    tmp_path: Path, span: str, start: date, end: date
) -> None:
    provider, path, txns = _parse(_Statement(span=span), tmp_path)

    [coverage] = provider.coverage(path, txns)
    assert (coverage.start, coverage.end) == (start, end)
    assert (coverage.source, coverage.clip) == ("export", True)
    assert {t.statement_period for t in txns} == {(start, end)}


@pytest.mark.parametrize(
    ("generated", "source"),
    [
        ("Generated on Apr 1, 2030", "statement"),
        ("Generated on March 31, 2030", "export"),
        ("Generated on Mar 17, 2030", "export"),
        ("Generated on Mar 1, 2030", "export"),
    ],
)
def test_whole_month_generated_by_its_last_day_is_an_export(
    tmp_path: Path, generated: str, source: str
) -> None:
    provider, path, txns = _parse(_Statement(generated=generated), tmp_path)

    [coverage] = provider.coverage(path, txns)
    assert (coverage.start, coverage.end) == (date(2030, 3, 1), date(2030, 3, 31))
    assert (coverage.source, coverage.clip) == (source, source == "export")


def test_generated_before_the_range_raises(tmp_path: Path) -> None:
    _raises(
        _Statement(generated="Generated on Feb 28, 2030"),
        tmp_path,
        "generated on 2030-02-28, before the statement range starts on 2030-03-01",
    )


@pytest.mark.parametrize(
    ("generated", "message"),
    [
        (None, r"page 1: no 'Generated on <date>' line"),
        ("Generated on Marc 40, 2030", "page 1: unreadable date on the 'Generated on'"),
        ("Generated on Feb 30, 2030", "page 1: unreadable date on the 'Generated on'"),
        ("Generated on 2030-04-02", "page 1: unreadable date on the 'Generated on'"),
    ],
)
def test_missing_or_unreadable_generation_date_raises(
    tmp_path: Path, generated: str | None, message: str
) -> None:
    _raises(_Statement(generated=generated), tmp_path, message)


def test_two_generation_lines_raise(tmp_path: Path) -> None:
    _raises(
        _Statement(generated_twice=True),
        tmp_path,
        "page 1: several 'Generated on' lines above the body",
    )


def test_generation_line_on_a_later_page_only_raises(tmp_path: Path) -> None:
    _raises(
        _Statement(generated_pages=(2,)),
        tmp_path,
        "page 1: no 'Generated on <date>' line",
    )


def _february(year: int, last_day: int, generated: str) -> _Statement:
    def moved(rows: list[_Row]) -> list[_Row]:
        return [
            replace(r, day=r.day.replace("Mar", "Feb").replace("2030", str(year)))
            for r in rows
        ]

    return _Statement(
        span=f"February 1, {year} to February {last_day}, {year}",
        generated=f"Generated on {generated}",
        rows=moved(_rows()),
        reverted=moved(_reverted()),
    )


@pytest.mark.parametrize(
    ("year", "last_day", "generated", "source"),
    [
        (2032, 29, "Feb 29, 2032", "export"),
        (2032, 29, "Mar 1, 2032", "statement"),
        (2031, 28, "Feb 28, 2031", "export"),
        (2031, 28, "Mar 1, 2031", "statement"),
    ],
)
def test_february_is_complete_once_generated_after_its_last_day(
    tmp_path: Path, year: int, last_day: int, generated: str, source: str
) -> None:
    provider, path, txns = _parse(_february(year, last_day, generated), tmp_path)

    [coverage] = provider.coverage(path, txns)
    assert (coverage.start, coverage.end) == (
        date(year, 2, 1),
        date(year, 2, last_day),
    )
    assert (coverage.source, coverage.clip) == (source, source == "export")


def test_partial_range_generated_after_it_ends_is_an_export(tmp_path: Path) -> None:
    statement = _Statement(span="March 3, 2030 to March 31, 2030")
    provider, path, txns = _parse(statement, tmp_path)

    [coverage] = provider.coverage(path, txns)
    assert (coverage.source, coverage.clip) == ("export", True)


@pytest.mark.parametrize("late_first", [True, False])
def test_month_generated_late_wins_over_one_generated_early(
    tmp_path: Path, late_first: bool
) -> None:
    provider = RevolutProvider()
    files = {
        "late": _Statement(generated="Generated on Apr 2, 2030"),
        "early": _Statement(generated="Generated on Mar 31, 2030"),
    }
    order = ["late", "early"] if late_first else ["early", "late"]
    ranks = {kind: i for i, kind in enumerate(provider.coverage_priority)}
    entries = []
    for name in order:
        path = files[name].write(tmp_path / f"{name}.pdf")
        txns = provider.parse(path)
        entries.extend(
            CoverageEntry("revolut", path, c, ranks[c.source])
            for c in provider.coverage(path, txns)
        )

    selection = select(entries)

    [drop] = selection.drops
    assert (drop.entry.path.stem, [w.path.stem for w in drop.winners]) == (
        "early",
        ["late"],
    )
    assert drop.rows == drop.entry.coverage.rows
    assert selection.keep(drop.entry.coverage.rows) == []
    assert selection.mismatches == []


def test_generation_error_does_not_quote_the_line(tmp_path: Path) -> None:
    path = _Statement(generated="Generated on Marc 40, 2030").write(
        tmp_path / "statement.pdf"
    )
    with pytest.raises(ValueError) as info:
        RevolutProvider().parse(path)
    assert "Marc 40" not in str(info.value)


def test_coverage_before_parse_raises(tmp_path: Path) -> None:
    path = _Statement().write(tmp_path / "statement.pdf")

    with pytest.raises(RuntimeError, match="before parse"):
        RevolutProvider().coverage(path, [])


def _with_row(index: int, **changes: object) -> list[_Row]:
    rows = _rows()
    for name, value in changes.items():
        setattr(rows[index], name, value)
    return rows


_LAYOUT_ERRORS: list[tuple[_Statement, str]] = [
        (_Statement(extra_product=True), "balance summary out of the seen layout"),
        (
            _Statement(total=("$71.02", "$169.17", "$322.46", "$224.32")),
            "Total .* differs from Account",
        ),
        (
            _Statement(summary=("$71.02", "$169.17", "$322.46", "$224.32")),
            "balance summary does not add up",
        ),
        (
            _Statement(summary=("$71.02", "$169.18", "$322.47", "$224.31")),
            "money out rows total 169.17, the balance summary prints 169.18",
        ),
        (
            _Statement(rows=_with_row(4, balance="$185.56")),
            "printed balance 185.56, the rows add up to 185.55",
        ),
        (
            _Statement(rows=_with_row(1, details=[("Reference: ref-a", "")])),
            r"page 1: transaction row 2 \(2030-03-05\), detail line 1:"
            r" unexpected details",
        ),
        (
            _Statement(rows=_with_row(5, details=[_CARD])),
            r"transaction row 6 \(2030-03-27\): unexpected details"
            r" \['CARD'\] with money in",
        ),
        (
            _Statement(
                rows=_with_row(
                    1,
                    details=[
                        ("To: MERCHANT A, City-a, ST", ""),
                        ("Total without Fees", "$37.83"),
                        _CARD,
                    ],
                )
            ),
            r"unexpected details \['TO', 'NET', 'CARD'\] with money out",
        ),
        (
            _Statement(rows=_with_row(0, details=[("Total without Fees", "$283.70")])),
            r"unexpected details \['NET'\] with money in",
        ),
        (
            _Statement(
                rows=_with_row(
                    1, details=[("Total without Fees", "")] + _rows()[1].details[1:]
                )
            ),
            "NET detail line .* without an amount",
        ),
        (
            _Statement(
                rows=_with_row(
                    1,
                    details=[("Total without Fees", "$37.82")] + _rows()[1].details[1:],
                )
            ),
            "Total without Fees \\$37.82 is not 37.83",
        ),
        (
            _Statement(
                reverted=[
                    _Row(
                        "Mar 21, 2030",
                        "MERCHANT C",
                        money_in="$8.96",
                        details=_reverted()[0].details,
                    )
                ]
            ),  # fmt: skip
            r"page 2: reverted row 1 \(2030-03-21\): unexpected details",
        ),
        (_Statement(fees="$11.34"), "fees in the rows total 11.33, .* prints 11.34"),
        (
            _Statement(
                page2_rows=[_Row("Mar 30, 2030", "MERCHANT D", "$7.66", "", "$216.65")]
            ),
            "page 2: a table continues from the previous page",
        ),
        (
            _Statement(trailing=[(124.8, "wrapped description", _ROW)]),
            "transaction table line 17: line without a date",
        ),
        (
            _Statement(trailing=[(124.8, "From: *0000", _DETAIL)], rows=[]),
            "detail line before the first row",
        ),
        (
            _Statement(span="March 4, 2030 to March 31, 2030"),
            r"transaction row 1 \(2030-03-03\) outside the statement range",
        ),
        (
            _Statement(span="March 31, 2030 to March 1, 2030"),
            "statement range ends before it starts",
        ),
        (
            _Statement(reverted_span="March 1, 2030 to March 30, 2030"),
            "'Reverted from .*' differs from",
        ),
        (
            _Statement(fees_span="March 2, 2030 to March 31, 2030"),
            "'Summary of fees from .*' differs from",
        ),
        (
            _Statement(rows=_with_row(1, day="Mar 2, 2030")),
            r"transaction row 2 \(2030-03-02\) dated before the row above it",
        ),
        (_Statement(rows=_with_row(4, money_out="$0.00")), "zero amount"),
        (_Statement(extra_heading="Pending from March 1, 2030"), "unknown section"),
        (
            _Statement(trailing=[(124.8, "odd-size line", 6.0)]),
            "transaction table line 17: unexpected line",
        ),
        (
            _Statement(fees_span=None, other_fees=False, fees="11.33"),
            "unreadable fee total",
        ),
        (
            _Statement(
                rows=_with_row(
                    2,
                    details=[
                        d
                        if not d[0].startswith("Revolut Rate")
                        else (d[0], "142.07 USD")
                        for d in _rows()[2].details
                    ],
                )
            ),
            "original amount '142.07 USD' is not in CNY",
        ),
]  # fmt: skip


@pytest.mark.parametrize(("statement", "message"), _LAYOUT_ERRORS)
def test_layout_errors_raise(
    tmp_path: Path, statement: _Statement, message: str
) -> None:
    _raises(statement, tmp_path, message)


def test_empty_table_raises(tmp_path: Path) -> None:
    statement = _Statement(
        rows=[], summary=("$71.02", "$0.00", "$0.00", "$71.02"), fees="$0.00"
    )

    _raises(statement, tmp_path, "no transactions in the table")


def test_missing_ranged_fee_summary_raises(tmp_path: Path) -> None:
    _raises(_Statement(ranged_fees=False), tmp_path, "sections out of the seen layout")


def test_sections_out_of_order_raise(tmp_path: Path) -> None:
    statement = _Statement(extra_heading="Balance summary", reverted=None)

    _raises(statement, tmp_path, "sections out of the seen layout")


# Distinctive stand-ins for the text a real statement prints about people and
# merchants; no error message may repeat any of them.
_PRIVATE = ("QZXDESC", "QZXTO", "QZXFROM", "QZXHOLDER", "QZXADDR", "QZXLINE")
_PRIVATE_CARD = "924680******3157"


def _with_private_text(statement: _Statement) -> _Statement:
    def detail(text: str, amount: str) -> Detail:
        for prefix, private in (
            ("Card: ", f"Card: {_PRIVATE_CARD}"),
            ("To: ", "To: QZXTO shop, QZXTO city"),
            ("From: ", "From: QZXFROM"),
            ("Reference: ", "Reference: QZXLINE"),
        ):
            if text.startswith(prefix):
                return private, amount
        return text, amount

    def row(r: _Row) -> _Row:
        # The fee check reads this description, so it keeps its text.
        description = r.description
        if description != "Standard Delivery Charge":
            description = f"QZXDESC {description}"
        return replace(
            r, description=description, details=[detail(*d) for d in r.details]
        )

    def trailing(x: float, text: str, size: float) -> tuple[float, str, float]:
        private = detail(text, "")[0]
        return x, private if private != text else f"QZXLINE {text}", size

    heading = statement.extra_heading
    return replace(
        statement,
        rows=[row(r) for r in statement.rows],
        page2_rows=[row(r) for r in statement.page2_rows],
        reverted=None
        if statement.reverted is None
        else [row(r) for r in statement.reverted],
        trailing=[trailing(*t) for t in statement.trailing],
        extra_heading=heading
        if heading in (None, "Balance summary")
        else f"QZXHOLDER {heading}",
        holder=("QZXHOLDER NAME", "QZXADDR 1 Street"),
    )


@pytest.mark.parametrize(("statement", "message"), _LAYOUT_ERRORS)
def test_layout_errors_never_echo_private_text(
    tmp_path: Path, statement: _Statement, message: str
) -> None:
    path = _with_private_text(statement).write(tmp_path / "statement.pdf")

    with pytest.raises(ValueError, match=message) as info:
        RevolutProvider().parse(path)

    text = str(info.value)
    assert str(path) in text
    for token in (*_PRIVATE, "924680", "3157"):
        assert token not in text
