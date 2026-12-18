"""Tests for the N26 monthly bank statement PDF provider.

Every statement is drawn here with synthetic values: dates in 2032, invented
amounts, zero-patterned IBANs and placeholder names.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.providers import auto_detect_provider
from bean_sieve.providers._pdf import first_page_text
from bean_sieve.providers.banks.debit.n26 import N26Provider
from tests.helpers import select_coverage

_FONT = pymupdf.Font("helv")
_OWN_IBAN = "DE00000000000000006170"
_HOLDER = "HOLDER NAME"
_ADDRESS = "STREET 1, 00000 CITY"
_TABLE_HEADING = [(44.5, None, "Description"), (375.5, None, "Booking Date"), (None, 550.7, "Amount")]  # fmt: skip
_QUARTERLY = "Quarterly statement of account including balance notification"

# (top, x0 or None, x1 or None, size, text); x1 right-aligns the text.
Cell = tuple[float, float | None, float | None, float, str]


@dataclass
class _Block:
    counterparty: str
    booked: str
    amount: str
    kind: str = "Outgoing Transfers"
    iban: str = "IBAN: FR0000000000000000 • BIC: QQQQFRAAXXX"
    references: list[str] = field(default_factory=list)
    value: str | None = None
    # Lines drawn in place of the type, IBAN, reference and value date lines.
    details: list[str] | None = None
    second_name: str | None = None

    def lines(self) -> list[str]:
        if self.details is not None:
            return self.details
        return [
            self.kind,
            self.iban,
            *self.references,
            f"Value Date {self.value or self.booked}",
        ]


@dataclass
class _Page:
    title: str
    heading: list[tuple[float | None, float | None, str]]
    cells: list[Cell] = field(default_factory=list)


def _blocks(blocks: list[_Block], top: float = 157.2) -> list[Cell]:
    cells: list[Cell] = []
    for block in blocks:
        cells += [
            (top, 43.8, None, 13.8, block.counterparty),
            (top + 1.95, None, 448.0, 13.8, block.booked),
            (top + 1.95, None, 551.5, 13.8, block.amount),
        ]
        line = top + 15.53
        if block.second_name is not None:
            cells.append((line, 43.8, None, 13.8, block.second_name))
            line += 15.98
        last = line
        for text in block.lines():
            cells.append((line, 43.8, None, 11.4, text))
            last, line = line, line + 15.98
        top = last + 23.84
    return cells


def _overview(totals: tuple[str, str, str, str]) -> list[Cell]:
    labels = ["Previous balance", "Outgoing transactions", "Incoming transactions", "Your new balance"]  # fmt: skip
    tops = [(152.6, 151.8), (178.8, 177.9), (204.9, 204.1), (231.7, 231.7)]
    cells: list[Cell] = []
    for label, (top, value_top), value in zip(labels, tops, totals, strict=True):
        cells += [(top, 43.8, None, 13.8, label), (value_top, None, 551.5, 13.8, value)]
    return cells


@dataclass
class _Statement:
    """A statement laid out like the bank's, every part overridable."""

    blocks: list[_Block] = field(default_factory=list)
    number: str | None = "03/2032"
    title: str | None = None
    period: str = "01.03.2032 until 31.03.2032"
    issued: str = "14.04.2032"
    totals: tuple[str, str, str, str] | None = None
    previous: str = "+250,00€"
    overview_title: str | None = None
    closing: list[str] = field(default_factory=lambda: ["Remark"])
    # Pages inserted after page 1, and extra cells drawn on page 1's body.
    inserted: list[_Page] = field(default_factory=list)
    appended: list[_Page] = field(default_factory=list)
    extra: list[Cell] = field(default_factory=list)
    own_bic: str = "NTSBDEB1XXX"
    footer_ibans: dict[int, str] = field(default_factory=dict)
    footer_numbers: dict[int, str | None] = field(default_factory=dict)
    page_numbers: dict[int, str] = field(default_factory=dict)

    def pages(self) -> list[_Page]:
        title = self.title or (
            f"Bank Statement Nr. {self.number}"
            if self.number
            else "Preliminary Statement"
        )
        overview = self.overview_title or (
            f"Overview Nr. {self.number}" if self.number else "Overview"
        )
        return [
            _Page(title, _TABLE_HEADING, [*_blocks(self.blocks), *self.extra]),
            *self.inserted,
            _Page(overview, [(44.5, None, "Description")], _overview(self.computed_totals())),
            *(
                _Page("Bank Statement", [(44.5, None, heading)], [(153.2, 43.8, None, 13.8, "placeholder-legal-text.")])
                for heading in self.closing
            ),
            *self.appended,
        ]  # fmt: skip

    def computed_totals(self) -> tuple[str, str, str, str]:
        if self.totals is not None:
            return self.totals
        amounts = [_euros(b.amount) for b in self.blocks]
        outgoing = sum((a for a in amounts if a < 0), Decimal(0))
        incoming = sum((a for a in amounts if a > 0), Decimal(0))
        new = _euros(self.previous) + outgoing + incoming
        return (self.previous, _total(outgoing), _total(incoming), _total(new))

    def write(self, path: Path) -> Path:
        doc = pymupdf.open()
        pages = self.pages()
        for n, page_spec in enumerate(pages, start=1):
            page = doc.new_page(width=595.275, height=841.875)
            writer = pymupdf.TextWriter(page.rect)

            def put(cell: Cell, writer: pymupdf.TextWriter = writer) -> None:
                top, x0, x1, size, text = cell
                if x0 is None:
                    assert x1 is not None
                    x0 = x1 - _FONT.text_length(text, fontsize=size)
                writer.append((x0, top + _FONT.ascender * size), text, font=_FONT, fontsize=size)  # fmt: skip

            # The bank's content stream runs footer, table, then title and period.
            number = self.footer_numbers.get(n, self.number)
            iban = self.footer_ibans.get(n, _OWN_IBAN)
            for cell in [
                (761.9, 42.8, None, 11.4, _HOLDER),
                (761.9, None, 552.5, 11.4, "Issued on"),
                (777.6, 42.8, None, 11.4, _ADDRESS),
                (777.9, None, 552.5, 11.4, self.issued),
                (793.6, 42.8, None, 11.4, f"IBAN: {iban} • BIC: {self.own_bic}"),
                *([(793.8, None, 549.9, 11.4, f"Nr. {number}")] if number else []),
                (809.8, None, 552.5, 11.4, self.page_numbers.get(n, f"{n} / {len(pages)}")),
            ]:  # fmt: skip
                put(cell)
            shift = 0.0 if n == 1 else -6.0
            for x0, x1, text in page_spec.heading:
                put((130.5 + shift, x0, x1, 13.8, text))
            for cell in page_spec.cells:
                put(cell)
            put((41.1 + shift, 43.8, None, 17.77, page_spec.title))
            put((80.1 + shift, 43.8, None, 12.0, self.period))
            writer.write_text(page)
        doc.save(path)
        doc.close()
        return path


def _euros(text: str) -> Decimal:
    return Decimal(text.removesuffix("€").replace(".", "").replace(",", "."))


def _total(value: Decimal) -> str:
    if value == 0:
        return "0,00€"
    return f"{'+' if value > 0 else '-'}{abs(value):.2f}€".replace(".", ",")


_MARCH = [
    _Block("employer-a", "03.03.2032", "+517,42€", "Income", "IBAN: AT000000000000000000 • BIC: QQQQATBBXXX"),
    _Block("utility-b", "09.03.2032", "-36,18€", iban="IBAN: NL00QQQQ0000000000 • BIC: QQQQNL3B", references=["contract-b-0000"], value="08.03.2032"),
    _Block("payee-c", "09.03.2032", "-142,57€", iban="IBAN: BE00000000000000 • BIC: QQQQBEBBXXX"),
    _Block("payee-d", "22.03.2032", "+6,83€", "Income", "IBAN: ES0000000000000000000000 • BIC: QQQQESAAXXX", ["ref-d"]),
]  # fmt: skip


def _final(**overrides) -> _Statement:
    return _Statement(**{"blocks": list(_MARCH), **overrides})


def _preliminary(
    period: str, issued: str, blocks: list[_Block], **overrides
) -> _Statement:
    return _Statement(blocks=blocks, number=None, period=period, issued=issued, **overrides)  # fmt: skip


def _parse(statement: _Statement, tmp_path: Path, name: str = "statement.pdf"):
    path = statement.write(tmp_path / name)
    provider = N26Provider()
    return provider, path, provider.parse(path)


class TestParse:
    def test_rows(self, tmp_path: Path):
        _, path, txns = _parse(_final(closing=["Remark", _QUARTERLY]), tmp_path)

        assert [(t.date, t.post_date, t.amount, t.payee, t.description) for t in txns] == [
            (date(2032, 3, 3), None, Decimal("-517.42"), "employer-a", "Income"),
            (date(2032, 3, 8), date(2032, 3, 9), Decimal("36.18"), "utility-b", "contract-b-0000"),
            (date(2032, 3, 9), None, Decimal("142.57"), "payee-c", "Outgoing Transfers"),
            (date(2032, 3, 22), None, Decimal("-6.83"), "payee-d", "ref-d"),
        ]  # fmt: skip
        assert [t.source_line for t in txns] == [1, 2, 3, 4]
        assert {t.currency for t in txns} == {"EUR"}
        assert {t.card_last4 for t in txns} == {"6170"}
        assert {t.order_id for t in txns} == {None}
        assert {t.source_file for t in txns} == {path}
        assert {t.statement_period for t in txns} == {(date(2032, 3, 1), date(2032, 3, 31))}  # fmt: skip
        assert [t.metadata for t in txns[:2]] == [
            {
                "transaction_type": "Income",
                "counterparty_account": "AT000000000000000000",
                "counterparty_bic": "QQQQATBBXXX",
            },
            {
                "transaction_type": "Outgoing Transfers",
                "counterparty_account": "NL00QQQQ0000000000",
                "counterparty_bic": "QQQQNL3B",
                "reference": "contract-b-0000",
            },
        ]

    def test_holder_never_reaches_rows(self, tmp_path: Path):
        _, _, txns = _parse(_final(), tmp_path)

        dumped = " ".join(t.model_dump_json() for t in txns)
        for private in (_HOLDER, _ADDRESS, _OWN_IBAN):
            assert private not in dumped

    def test_same_day_rows_keep_printed_order(self, tmp_path: Path):
        blocks = [
            _Block("payee-x", "05.03.2032", "-26,39€"),
            _Block("payee-y", "05.03.2032", "-11,29€"),
            _Block("payee-z", "05.03.2032", "+38,27€", "Income"),
        ]

        _, _, txns = _parse(_final(blocks=blocks), tmp_path)

        assert [t.payee for t in txns] == ["payee-x", "payee-y", "payee-z"]

    def test_empty_final(self, tmp_path: Path):
        provider, path, txns = _parse(_final(blocks=[]), tmp_path)

        assert txns == []
        [coverage] = provider.coverage(path, txns)
        assert (coverage.account, coverage.start, coverage.end) == ("6170", date(2032, 3, 1), date(2032, 3, 31))  # fmt: skip
        assert (coverage.rows, coverage.source, coverage.clip) == (
            [],
            "statement",
            False,
        )

    def test_zero_balances(self, tmp_path: Path):
        _, _, txns = _parse(_final(blocks=[], previous="0,00€"), tmp_path)

        assert txns == []

    def test_preliminary(self, tmp_path: Path):
        statement = _preliminary(
            "01.04.2032 until 14.04.2032",
            "14.04.2032",
            [_Block("MERCHANT E", "06.04.2032", "-13,26€", references=["order-e"])],
        )

        provider, path, txns = _parse(statement, tmp_path)

        assert [(t.date, t.amount, t.description) for t in txns] == [
            (date(2032, 4, 6), Decimal("13.26"), "order-e")
        ]
        [coverage] = provider.coverage(path, txns)
        assert (coverage.start, coverage.end) == (date(2032, 4, 1), date(2032, 4, 14))
        assert (coverage.rows, coverage.source, coverage.clip) == (
            txns,
            "preliminary",
            True,
        )


class TestDetection:
    def test_detects_final_and_preliminary(self, tmp_path: Path):
        final = _final().write(tmp_path / "anything.pdf")
        preliminary = _preliminary("01.04.2032 until 14.04.2032", "14.04.2032", []).write(tmp_path / "other.pdf")  # fmt: skip

        for path in (final, preliminary):
            provider = auto_detect_provider(path)
            assert provider is not None
            assert provider.provider_id == "n26"

    def test_title_past_the_leading_characters(self, tmp_path: Path):
        path = _final().write(tmp_path / "s.pdf")

        assert first_page_text(path).index("Bank Statement Nr. ") > 500
        assert N26Provider.can_handle(path)

    @pytest.mark.parametrize(
        "statement",
        [
            _Statement(title="Kontoauszug Nr. 03/2032"),
            _Statement(own_bic="QQQQDEAAXXX"),
        ],
        ids=["german-title", "other-bic"],
    )
    def test_look_alikes_are_not_detected(self, tmp_path: Path, statement: _Statement):
        path = statement.write(tmp_path / "s.pdf")

        assert not N26Provider.can_handle(path)


class TestCoverage:
    def test_one_provider_keeps_each_file(self, tmp_path: Path):
        final = _final().write(tmp_path / "final.pdf")
        preliminary = _preliminary("01.04.2032 until 14.04.2032", "14.04.2032", []).write(tmp_path / "preliminary.pdf")  # fmt: skip
        provider = N26Provider()
        parsed = {path: provider.parse(path) for path in (final, preliminary)}

        coverages = [c for path in (preliminary, final) for c in provider.coverage(path, parsed[path])]  # fmt: skip

        assert [(c.start, c.end, c.source, len(c.rows)) for c in coverages] == [
            (date(2032, 4, 1), date(2032, 4, 14), "preliminary", 0),
            (date(2032, 3, 1), date(2032, 3, 31), "statement", 4),
        ]

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            N26Provider().coverage(tmp_path / "s.pdf", [])

    @pytest.mark.parametrize("final_first", [True, False])
    def test_final_displaces_preliminary(self, tmp_path: Path, final_first: bool):
        final = _final().write(tmp_path / "final.pdf")
        preliminary = _preliminary(
            "01.03.2032 until 15.03.2032", "15.03.2032", _MARCH[:3]
        ).write(tmp_path / "preliminary.pdf")
        paths = [final, preliminary] if final_first else [preliminary, final]

        selection, kept = select_coverage(N26Provider(), paths)

        assert [(t.source_file, t.payee) for t in kept] == [
            (final, b.counterparty) for b in _MARCH
        ]
        [drop] = selection.drops
        assert drop.entry.path == preliminary
        assert len(drop.rows) == 3

    @pytest.mark.parametrize("earlier_first", [True, False])
    def test_two_preliminaries_list_each_row_once(
        self, tmp_path: Path, earlier_first: bool
    ):
        shared = _Block("MERCHANT E", "06.04.2032", "-13,26€")
        later = _Block("payee-f", "12.04.2032", "-54,83€")
        earlier = _preliminary("01.04.2032 until 10.04.2032", "10.04.2032", [shared]).write(tmp_path / "p1.pdf")  # fmt: skip
        latest = _preliminary("01.04.2032 until 14.04.2032", "14.04.2032", [shared, later]).write(tmp_path / "p2.pdf")  # fmt: skip
        paths = [earlier, latest] if earlier_first else [latest, earlier]

        _, kept = select_coverage(N26Provider(), paths)

        assert sorted((t.date, t.payee) for t in kept) == [
            (date(2032, 4, 6), "MERCHANT E"),
            (date(2032, 4, 12), "payee-f"),
        ]


def _row(**overrides) -> _Statement:
    return _final(blocks=[replace(_MARCH[2], **overrides)])


_ERRORS = [
    pytest.param(_row(kind="Direct Debit"), "transaction 1: transaction type is not one of", id="unknown-type"),
    pytest.param(_row(details=["Outgoing Transfers", "Value Date 09.03.2032", "Value Date 09.03.2032"]), "no counterparty IBAN / BIC line", id="no-iban"),
    pytest.param(_row(details=["Outgoing Transfers", "IBAN: BE00000000000000 • BIC: QQQQBEBBXXX", "ref-c"]), "no Value Date line", id="no-value-date"),
    pytest.param(_row(details=["Outgoing Transfers", "Value Date 09.03.2032"]), "expected type, IBAN and Value Date", id="short-block"),
    pytest.param(_row(amount="+142,57€"), "is signed against its type", id="sign-mismatch"),
    pytest.param(_row(amount="-0,00€"), "signed zero amount", id="zero-amount"),
    pytest.param(_row(amount="-3.528,14€"), "thousands separator, which is not supported yet", id="thousands"),
    pytest.param(_final(blocks=[replace(_MARCH[2], amount="-142,57$")], totals=("+250,00€", "0,00€", "0,00€", "+250,00€")), "unreadable amount", id="foreign-currency"),
    pytest.param(_row(references=["ref-c", "ref-c-continued"]), "a reference over several lines is not supported yet", id="wrapped-reference"),
    pytest.param(_row(second_name="payee-c-continued"), "2 transactions but 1 date and amount lines", id="wrapped-counterparty"),
    pytest.param(_row(booked="09/03/2032"), "unreadable booking date", id="booking-date"),
    pytest.param(_row(booked="01.04.2032"), "booked outside the period", id="outside-period"),
    pytest.param(_final(blocks=[_MARCH[1], _MARCH[0]]), "transaction 2 is booked before the one above", id="order"),
    pytest.param(_final(totals=("+250,00€", "-178,74€", "+524,25€", "+595,51€")), "Outgoing transactions -178.74", id="outgoing-total"),
    pytest.param(_final(totals=("+250,00€", "-178,75€", "+524,26€", "+595,51€")), "Incoming transactions 524.26", id="incoming-total"),
    pytest.param(_final(totals=("+250,00€", "-178,75€", "+524,25€", "+595,51€")), "Your new balance 595.51", id="new-balance"),
    pytest.param(_final(blocks=[], previous="-7,00€"), "negative Previous balance is not supported yet", id="negative-balance"),
    pytest.param(_final(totals=("+1.250,00€", "-178,75€", "+524,25€", "+1.595,50€")), "thousands separator", id="thousands-total"),
    pytest.param(_final(closing=["Spaces"]), "page 3: unknown section heading", id="unknown-heading"),
    pytest.param(_final(closing=["Remark"], inserted=[_Page("Spaces Overview", [(44.5, None, "Description")])]), "page 2: expected the 'Overview Nr. 03/2032' page", id="unknown-page"),
    pytest.param(_final(inserted=[_Page("Bank Statement Nr. 03/2032", _TABLE_HEADING, _blocks([_MARCH[3]], 151.2))]), "multi-page transaction lists are not supported yet", id="multi-page"),
    pytest.param(_final(closing=[]), "no closing Remark page", id="no-remark"),
    pytest.param(_final(footer_ibans={2: "DE00000000000000003090"}), "page 2: the footer IBAN differs from page 1's", id="footer-iban"),
    pytest.param(_final(footer_numbers={3: "02/2032"}), "page 3: footer prints '02/2032', expected Nr. 03/2032", id="footer-number"),
    pytest.param(_preliminary("01.04.2032 until 14.04.2032", "14.04.2032", [], footer_numbers={1: "04/2032"}), "expected no Nr.", id="preliminary-number"),
    pytest.param(_final(number="02/2032"), "page 1: statement Nr. 02/2032 is not the period's month", id="number-month"),
    pytest.param(_final(overview_title="Overview"), "expected the 'Overview Nr. 03/2032' page", id="overview-title"),
    pytest.param(_final(page_numbers={2: "2 / 4"}), "page 2: footer page number is not 2 / 3", id="page-number"),
    pytest.param(_final(period="15.03.2032 until 14.04.2032", blocks=[]), "is not within one month", id="period-months"),
    pytest.param(_final(title="Kontoauszug Nr. 03/2032"), "page 1: not an N26 English bank statement", id="german"),
    pytest.param(_final(extra=[(300.0, None, 448.0, 13.8, "31.03.2032"), (300.0, None, 551.5, 13.8, "-3,00€")]), "4 transactions but 5 date and amount lines", id="orphan-amount"),
    pytest.param(_final(extra=[(157.2, 200.0, None, 13.8, "stray")]), "a description line holds several cells", id="extra-cell"),
]  # fmt: skip


# A cell the parser cannot place may hold a name or a reference, so no message
# quotes it.
_PRIVY = "PRIVY"
_FREE_TEXT_ERRORS = [
    pytest.param(_final(blocks=[replace(_MARCH[2], amount=_PRIVY)], totals=("+250,00€", "0,00€", "0,00€", "+250,00€")), "page 1: transaction 1: unreadable amount", id="amount"),
    pytest.param(_row(booked=_PRIVY), "page 1: transaction 1: unreadable booking date", id="booking-date"),
    pytest.param(_final(period=_PRIVY), "page 1: unreadable statement period", id="period"),
    pytest.param(_final(totals=(_PRIVY, "0,00€", "0,00€", "+250,00€")), "page 2: Previous balance: unreadable amount", id="total"),
    pytest.param(_final(closing=[_PRIVY]), "page 3: unknown section heading", id="heading"),
    pytest.param(_final(appended=[_Page(_PRIVY, [(44.5, None, "Remark")])]), "page 4: unknown page title", id="title"),
]  # fmt: skip


class TestErrors:
    @pytest.mark.parametrize(("statement", "message"), _FREE_TEXT_ERRORS)
    def test_free_text_is_not_quoted(self, tmp_path: Path, statement: _Statement, message: str):  # fmt: skip
        path = statement.write(tmp_path / "statement.pdf")

        with pytest.raises(ValueError, match=str(path)) as error:
            N26Provider().parse(path)

        assert message in str(error.value)
        assert _PRIVY not in str(error.value)

    @pytest.mark.parametrize(("statement", "message"), _ERRORS)
    def test_raises_naming_the_file(self, tmp_path: Path, statement: _Statement, message: str):  # fmt: skip
        path = statement.write(tmp_path / "statement.pdf")

        with pytest.raises(ValueError, match=str(path)) as error:
            N26Provider().parse(path)

        assert message in str(error.value)
        for private in (_HOLDER, _ADDRESS, _OWN_IBAN):
            assert private not in str(error.value)
