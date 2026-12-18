"""Tests for the China CITIC Bank International dual-currency credit card provider.

All sample data is synthetic: future dates (2031), invented amounts, and
placeholder merchants and account numbers. Nothing is copied from real
statements.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.credit.cncbi import CNCBICreditProvider
from bean_sieve.providers.banks.debit.cncbi import CNCBIDebitProvider
from tests.helpers import select_coverage

# Courier at 8.5pt advances 5.1pt per character, the pitch of the bank's
# fixed-width body; body lines start at column 0 (x 45.5).
SIZE = 8.5
PITCH = 5.1
ORIGIN = 45.5
HKD_ACCOUNT = "6200-0000-1111-3006"
RMB_ACCOUNT = "8800-0000-1111-3006"
HKD_SUMMARY = ["136.80", "396.59", "83.70", "0.00", "0.00", "176.09CR"]
RMB_SUMMARY = ["0.00", "456.35", "1,504.95", "0.00", "0.00", "1,048.60"]
SUMMARY_EDGES = [111.0, 208.5, 290.1, 371.2, 452.9, 535.0]


def row(
    post: str,
    trans: str,
    description: str,
    amount: str,
    city: str = "",
    country: str = "",
    reference: str = "",
) -> str:
    cells = [" "] * 98
    for col, text in (
        (0, post),
        (10, trans),
        (19, description),
        (44, city),
        (56, country),
        (60, reference),
    ):
        cells[col : col + len(text)] = text
    number = amount.removesuffix("CR")
    cells[96 - len(number) : 96 + len(amount) - len(number)] = amount
    return "".join(cells).rstrip()


def at(col: int, text: str) -> str:
    return " " * col + text


RATES = [
    at(19, "*** FINANCE CHARGE ***"),
    at(42, "ANNUAL RATE          APR"),
    at(19, "RETAIL PURCHASE           29.23%           33.96%"),
    at(19, "CASH ADVANCE              26.70%           35.10%"),
]
LAST_ITEM = at(19, "*-*-*-*-*-*-* LAST ITEM *-*-*-*-*-*-*")
CONTINUE = at(30, "CONTINUE TO NEXT PAGE")

HKD_ROWS = [
    row("12/02/31", "11/02/31", "SHOP ALPHA LTD", "83.70", "HONG KONG", "HKG", "100000021131000001"),
    row("20/02/31", "20/02/31", "IBANKING PAYMENT FROM 000011112222", "136.80CR"),
    row("09/03/31", "09/03/31", "Card Welcome Offer", "256.64CR"),
    row("09/03/31", "09/03/31", "LAST STATEMENT MONTHLY CASH REBATE", "3.15CR"),
]  # fmt: skip
RMB_ROWS = [
    row("15/02/31", "14/02/31", "MERCHANT B", "268.40", "CITY-D", "CHN", "100000021431000002"),
    row("28/02/31", "28/02/31", "FPS FUND TRANSFER PAYER-A", "455.09CR"),
    row("03/03/31", "02/03/31", "MERCHANTCWITHAVERYLONGNAMEINCITYXYZ", "1,236.55", "", "CHN", "100000030231000003"),
    row("09/03/31", "09/03/31", "ODD DOLLARS", "1.26CR"),
]  # fmt: skip
PROMO = [
    at(10, "*" * 73),
    at(10, "*        PROMO NOTICE A" + " " * 42 + "7,777  *"),
    at(10, "*" * 73),
    at(19, "CUSTOMER ALERT: PROMO MESSAGE B"),
]


def section(currency: str, account: str, rows: list[str]) -> list[str]:
    return [f"{currency} ACCOUNT NUMBER {account}", *rows, *RATES, LAST_ITEM]


def standard_pages() -> list[list[str]]:
    hkd = section("HKD", HKD_ACCOUNT, HKD_ROWS)
    rmb = section("RMB", RMB_ACCOUNT, RMB_ROWS)
    # The page break falls before the RMB section's rate block.
    return [[*hkd, *PROMO, *rmb[:-5], CONTINUE], rmb[-5:]]


def write_statement(
    path: Path,
    pages: list[list[str]] | None = None,
    *,
    closing: str | None = "9 MAR 2031",
    due: str | None = "30 MAR 2031",
    summaries: list[tuple[str, list[str]]] | None = None,
    markers: list[str | None] | None = None,
    title: str = "CNCBI GBA DUAL CURRENCY",
    terms: bool = True,
) -> Path:
    pages = standard_pages() if pages is None else pages
    summaries = (
        [(HKD_ACCOUNT, HKD_SUMMARY), (RMB_ACCOUNT, RMB_SUMMARY)]
        if summaries is None
        else summaries
    )
    markers = (
        [f"Page {n} OF {len(pages)}" for n in range(1, len(pages) + 1)]
        if markers is None
        else markers
    )
    ascender = {name: pymupdf.Font(name).ascender for name in ("cour", "helv")}
    doc = pymupdf.open()

    def put(page, x: float, top: float, text: str, font="cour", size=SIZE) -> None:
        page.insert_text(
            (x, top + ascender[font] * size), text, fontname=font, fontsize=size
        )

    for body, marker in zip(pages, markers, strict=True):
        page = doc.new_page(width=595.28, height=841.89)
        put(page, 220.5, 36.0, title, "helv", 9)
        put(page, 220.5, 46.3, "CREDIT CARD MONTHLY STATEMENT", "helv", 9)
        put(page, 485.2, 63.9, "www.cncbinternational.com", "helv", 7)
        if marker:
            put(page, 500.1, 72.1, marker)
        put(page, 377.3, 113.0, "6200000011113006")
        put(page, 335.7, 217.6, "Statement", "helv", 7)
        put(page, 335.7, 224.0, "Date", "helv", 7)
        if closing:
            put(page, 437.9 - PITCH * (len(closing.split()[0]) - 1), 215.0, closing)
        if due:
            put(page, 437.9 - PITCH * (len(due.split()[0]) - 1), 242.3, due)
        put(page, 443.0, 269.5, "HKD27600")
        for (account, amounts), top in zip(summaries, (278.5, 333.0), strict=False):
            put(page, 73.3, top + 3.0, "Account", "helv", 7)
            put(page, 126.7, top, account)
            put(page, 50.0, top + 23.2, "Previous Balance", "helv", 5.4)
            for x1, amount in zip(SUMMARY_EDGES, amounts, strict=True):
                x1 += PITCH * 2 * amount.endswith("CR")
                put(page, x1 - PITCH * len(amount), top + 36.3, amount)
        put(page, 50.6, 394.0, "Post Date", "helv", 7)
        for index, text in enumerate(body):
            put(page, ORIGIN, 414.6 + 18.1 * index, text)
    if terms:
        page = doc.new_page(width=595.28, height=841.89)
        put(page, 45.5, 60.0, "MINIMUM PAYMENT", "helv", 7)
        put(page, 45.5, 450.0, "12/03/31  12/03/31 HK$9,999 by 5:00 p.m.", "cour")
    doc.save(path)
    doc.close()
    return path


@pytest.fixture
def statement(tmp_path: Path) -> Path:
    return write_statement(tmp_path / "2031-02_CNCBI_3006_statement.pdf")


def parse(path: Path) -> list:
    return CNCBICreditProvider().parse(path)


class TestDetection:
    def test_registered(self) -> None:
        provider = get_provider("cncbi_credit")
        assert isinstance(provider, CNCBICreditProvider)
        assert provider.supported_formats == [".pdf"]

    def test_detects_the_statement_by_its_first_page(self, tmp_path: Path) -> None:
        path = write_statement(tmp_path / "statement.pdf")
        provider = auto_detect_provider(path)
        assert isinstance(provider, CNCBICreditProvider)

    def test_debit_provider_does_not_claim_the_statement(self, statement) -> None:
        assert not CNCBIDebitProvider.can_handle(statement)

    def test_consolidated_statement_is_not_claimed(self, tmp_path: Path) -> None:
        # Its later pages mention the credit card; the first page never does.
        path = tmp_path / "2031-02_CNCBI_statement.pdf"
        doc = pymupdf.open()
        doc.new_page().insert_text((50, 60), "CONSOLIDATED STATEMENT")
        doc.new_page().insert_text(
            (50, 60),
            "www.cncbinternational.com Credit Card "
            "CREDIT CARD MONTHLY STATEMENT DUAL CURRENCY",
        )
        doc.save(path)
        doc.close()

        assert not CNCBICreditProvider.can_handle(path)
        assert not CNCBIDebitProvider.can_handle(path)
        assert not isinstance(auto_detect_provider(path), CNCBICreditProvider)

    def test_single_currency_product_is_not_claimed(self, tmp_path: Path) -> None:
        path = write_statement(tmp_path / "statement.pdf", title="CNCBI MASTERCARD")
        assert not CNCBICreditProvider.can_handle(path)


class TestParse:
    def test_rows_in_booking_order(self, statement: Path) -> None:
        rows = parse(statement)

        assert [
            (
                t.date,
                t.post_date,
                t.currency,
                t.card_last4,
                t.amount,
                t.description,
                t.source_line,
            )
            for t in rows
        ] == [
            (date(2031, 2, 11), date(2031, 2, 12), "HKD", "3006", Decimal("83.70"), "SHOP ALPHA LTD HONG KONG", 1),
            (date(2031, 2, 14), date(2031, 2, 15), "CNY", "3006", Decimal("268.40"), "MERCHANT B CITY-D", 2),
            (date(2031, 2, 20), date(2031, 2, 20), "HKD", "3006", Decimal("-136.80"), "IBANKING PAYMENT FROM 000011112222", 3),
            (date(2031, 2, 28), date(2031, 2, 28), "CNY", "3006", Decimal("-455.09"), "FPS FUND TRANSFER PAYER-A", 4),
            (date(2031, 3, 2), date(2031, 3, 3), "CNY", "3006", Decimal("1236.55"), "MERCHANTCWITHAVERYLONGNAMEINCITYXYZ", 5),
            (date(2031, 3, 9), date(2031, 3, 9), "HKD", "3006", Decimal("-256.64"), "Card Welcome Offer", 6),
            (date(2031, 3, 9), date(2031, 3, 9), "HKD", "3006", Decimal("-3.15"), "LAST STATEMENT MONTHLY CASH REBATE", 7),
        ]  # fmt: skip
        assert all(t.provider == "cncbi_credit" for t in rows)
        assert all(t.source_file == statement for t in rows)
        assert all(t.order_id is None and t.payee is None for t in rows)

    def test_merchant_rows_carry_reference_and_country(self, statement) -> None:
        public = [
            {k: v for k, v in t.metadata.items() if not k.startswith("_")}
            for t in parse(statement)
        ]

        assert public[0] == {"reference": "100000021131000001", "country": "HKG"}
        assert public[4] == {"reference": "100000030231000003", "country": "CHN"}
        assert public[2] == {}

    def test_cycle_ends_on_the_statement_date(self, statement) -> None:
        rows = parse(statement)
        assert {t.statement_period for t in rows} == {
            (date(2031, 2, 10), date(2031, 3, 9))
        }

    def test_payment_due_date_is_optional(self, tmp_path: Path) -> None:
        path = write_statement(tmp_path / "s.pdf", due=None)
        assert len(parse(path)) == 7

    def test_two_digit_statement_day(self, tmp_path: Path) -> None:
        path = write_statement(tmp_path / "s.pdf", closing="10 MAR 2031")
        assert {t.statement_period for t in parse(path)} == {
            (date(2031, 2, 11), date(2031, 3, 10))
        }

    def test_section_without_rows(self, tmp_path: Path) -> None:
        pages = [
            [
                *section("HKD", HKD_ACCOUNT, []),
                *section("RMB", RMB_ACCOUNT, RMB_ROWS),
            ]
        ]
        zero = ["0.00"] * 6
        path = write_statement(
            tmp_path / "s.pdf",
            pages,
            summaries=[(HKD_ACCOUNT, zero), (RMB_ACCOUNT, RMB_SUMMARY)],
        )
        provider = CNCBICreditProvider()
        rows = provider.parse(path)

        assert {t.currency for t in rows} == {"CNY"}
        coverages = provider.coverage(path, rows)
        assert [(c.account, c.start, c.end, len(c.rows)) for c in coverages] == [
            ("3006", date(2031, 2, 10), date(2031, 3, 9), 3)
        ]

    def test_rows_carry_their_section_across_a_page_break(self, tmp_path):
        hkd = section("HKD", HKD_ACCOUNT, HKD_ROWS)
        rmb = section("RMB", RMB_ACCOUNT, RMB_ROWS)
        pages = [[*hkd, *rmb[:3], CONTINUE], rmb[3:]]
        rows = parse(write_statement(tmp_path / "s.pdf", pages))

        assert [t.currency for t in rows].count("CNY") == 3
        assert len(rows) == 7

    def test_break_inside_the_rate_block(self, tmp_path: Path) -> None:
        hkd = section("HKD", HKD_ACCOUNT, HKD_ROWS)
        rmb = section("RMB", RMB_ACCOUNT, RMB_ROWS)
        pages = [[*hkd, *rmb[:-1], CONTINUE], rmb[-1:]]
        assert len(parse(write_statement(tmp_path / "s.pdf", pages))) == 7

    def test_terms_page_without_marker_is_ignored(self, tmp_path: Path) -> None:
        with_terms = parse(write_statement(tmp_path / "a.pdf"))
        without = parse(write_statement(tmp_path / "b.pdf", terms=False))
        assert len(with_terms) == len(without) == 7


class TestCoverage:
    def test_one_coverage_per_card_over_the_cycle(self, statement) -> None:
        provider = CNCBICreditProvider()
        rows = provider.parse(statement)

        coverages = provider.coverage(statement, rows)

        assert [
            (c.account, c.start, c.end, c.rows, c.source, c.itemized, c.clip)
            for c in coverages
        ] == [
            ("3006", date(2031, 2, 10), date(2031, 3, 9), rows, "statement", True, False)
        ]  # fmt: skip

    def test_coverage_requires_parse(self, statement) -> None:
        with pytest.raises(RuntimeError):
            CNCBICreditProvider().coverage(statement, [])

    @pytest.mark.parametrize("reverse", [False, True])
    def test_consecutive_statements_are_adjacent(self, tmp_path, reverse) -> None:
        march = write_statement(tmp_path / "march.pdf")
        # A quiet month that closes a day later than usual.
        quiet = [[*section("HKD", HKD_ACCOUNT, []), *section("RMB", RMB_ACCOUNT, [])]]
        april = write_statement(
            tmp_path / "april.pdf",
            quiet,
            closing="10 APR 2031",
            summaries=[
                (HKD_ACCOUNT, ["176.09CR", "0.00", "0.00", "0.00", "0.00", "176.09CR"]),
                (RMB_ACCOUNT, ["1,048.60", "0.00", "0.00", "0.00", "0.00", "1,048.60"]),
            ],
        )
        provider = CNCBICreditProvider()
        paths = [april, march] if reverse else [march, april]
        parsed = {path: provider.parse(path) for path in paths}

        cycles = {
            path.name: [(c.start, c.end) for c in provider.coverage(path, rows)]
            for path, rows in parsed.items()
        }
        assert cycles == {
            "march.pdf": [(date(2031, 2, 10), date(2031, 3, 9))],
            "april.pdf": [(date(2031, 3, 10), date(2031, 4, 10))],
        }

    def test_accounts_with_different_suffixes_cover_each_card(self, tmp_path):
        other = "8800-0000-1111-9002"
        pages = [
            [
                *section("HKD", HKD_ACCOUNT, HKD_ROWS),
                *section("RMB", other, RMB_ROWS),
            ]
        ]
        path = write_statement(
            tmp_path / "s.pdf",
            pages,
            summaries=[(HKD_ACCOUNT, HKD_SUMMARY), (other, RMB_SUMMARY)],
        )
        provider = CNCBICreditProvider()
        rows = provider.parse(path)

        coverages = provider.coverage(path, rows)
        assert [
            (c.account, c.start, c.end, {t.currency for t in c.rows}, len(c.rows))
            for c in coverages
        ] == [
            ("3006", date(2031, 2, 10), date(2031, 3, 9), {"HKD"}, 4),
            ("9002", date(2031, 2, 10), date(2031, 3, 9), {"CNY"}, 3),
        ]

    def test_redownloaded_statement_keeps_the_earlier_file(self, tmp_path) -> None:
        first = write_statement(tmp_path / "first.pdf")
        second = write_statement(tmp_path / "second.pdf", due=None)
        assert first.read_bytes() != second.read_bytes()

        selection, kept = select_coverage(CNCBICreditProvider(), [first, second])

        assert [e.path.name for e in selection.adopted] == ["first.pdf"]
        assert [d.entry.path.name for d in selection.drops] == ["second.pdf"]
        assert selection.mismatches == []
        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 7


class TestErrors:
    def write(self, tmp_path: Path, **kwargs) -> Path:
        return write_statement(tmp_path / "bad.pdf", **kwargs)

    def assert_rejected(self, path: Path, match: str) -> None:
        with pytest.raises(ValueError, match=match) as excinfo:
            parse(path)
        assert str(path) in str(excinfo.value)

    def test_foreign_currency_sub_line(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[0].insert(2, at(19, "USD 13.25"))
        self.assert_rejected(self.write(tmp_path, pages=pages), "unrecognised line")

    def test_wrapped_row_on_the_next_page(self, tmp_path: Path) -> None:
        hkd = section("HKD", HKD_ACCOUNT, HKD_ROWS)
        rmb = section("RMB", RMB_ACCOUNT, RMB_ROWS)
        pages = [[*hkd, *rmb[:3], CONTINUE], [at(19, "CONTINUED TEXT"), *rmb[3:]]]
        self.assert_rejected(self.write(tmp_path, pages=pages), "unrecognised line")

    def test_summary_off_by_one_cent(self, tmp_path: Path) -> None:
        summary = [*RMB_SUMMARY[:2], "1,504.96", *RMB_SUMMARY[3:]]
        path = self.write(
            tmp_path, summaries=[(HKD_ACCOUNT, HKD_SUMMARY), (RMB_ACCOUNT, summary)]
        )
        self.assert_rejected(path, "do not add up")

    def test_balance_identity(self, tmp_path: Path) -> None:
        summary = [*HKD_SUMMARY[:5], "179.46CR"]
        path = self.write(
            tmp_path, summaries=[(HKD_ACCOUNT, summary), (RMB_ACCOUNT, RMB_SUMMARY)]
        )
        self.assert_rejected(path, "do not add up")

    def test_odd_dollars_is_not_a_transaction(self, statement) -> None:
        assert all(t.description != "ODD DOLLARS" for t in parse(statement))

    def test_odd_dollars_is_required_by_the_summary(self, tmp_path: Path) -> None:
        rmb = [r for r in RMB_ROWS if "ODD DOLLARS" not in r]
        pages = [
            section("HKD", HKD_ACCOUNT, HKD_ROWS),
            section("RMB", RMB_ACCOUNT, rmb),
        ]
        self.assert_rejected(
            self.write(tmp_path, pages=[[*pages[0], *pages[1]]]), "do not add up"
        )

    def test_odd_dollars_after_the_statement_date(self, tmp_path: Path) -> None:
        rows = [
            row("10/03/31", "10/03/31", "ODD DOLLARS", "1.26CR")
            if "ODD DOLLARS" in r
            else r
            for r in RMB_ROWS
        ]
        pages = [
            [*section("HKD", HKD_ACCOUNT, HKD_ROWS), *section("RMB", RMB_ACCOUNT, rows)]
        ]
        self.assert_rejected(
            self.write(tmp_path, pages=pages), "after the statement date"
        )

    def test_odd_dollars_before_the_statement_date(self, tmp_path: Path) -> None:
        rows = [
            row("08/03/31", "08/03/31", "ODD DOLLARS", "1.26CR")
            if "ODD DOLLARS" in r
            else r
            for r in RMB_ROWS
        ]
        pages = [
            [*section("HKD", HKD_ACCOUNT, HKD_ROWS), *section("RMB", RMB_ACCOUNT, rows)]
        ]
        assert len(parse(self.write(tmp_path, pages=pages))) == 7

    def test_odd_dollars_as_a_debit(self, tmp_path: Path) -> None:
        rows = [
            row("09/03/31", "09/03/31", "ODD DOLLARS", "1.26")
            if "ODD DOLLARS" in r
            else r
            for r in RMB_ROWS
        ]
        pages = [
            [*section("HKD", HKD_ACCOUNT, HKD_ROWS), *section("RMB", RMB_ACCOUNT, rows)]
        ]
        self.assert_rejected(self.write(tmp_path, pages=pages), "ODD DOLLARS")

    def test_missing_summary_row(self, tmp_path: Path) -> None:
        path = self.write(tmp_path, summaries=[(HKD_ACCOUNT, HKD_SUMMARY)])
        self.assert_rejected(path, "summary rows")

    def test_summary_accounts_differ_from_sections(self, tmp_path: Path) -> None:
        other = "8800-0000-1111-9002"
        path = self.write(
            tmp_path,
            summaries=[(HKD_ACCOUNT, HKD_SUMMARY), (other, RMB_SUMMARY)],
        )
        self.assert_rejected(path, "do not match")

    def test_missing_statement_date(self, tmp_path: Path) -> None:
        self.assert_rejected(self.write(tmp_path, closing=None), "Statement Date")

    def test_missing_page_marker(self, tmp_path: Path) -> None:
        path = self.write(tmp_path, markers=[None, "Page 2 OF 2"])
        self.assert_rejected(path, "page marker")

    def test_misnumbered_pages(self, tmp_path: Path) -> None:
        path = self.write(tmp_path, markers=["Page 1 OF 2", "Page 1 OF 2"])
        self.assert_rejected(path, "numbered")

    def test_single_currency_layout(self, tmp_path: Path) -> None:
        pages = [section("HKD", HKD_ACCOUNT, HKD_ROWS)]
        path = self.write(
            tmp_path,
            pages=pages,
            summaries=[(HKD_ACCOUNT, HKD_SUMMARY), (RMB_ACCOUNT, RMB_SUMMARY)],
        )
        self.assert_rejected(path, "unsupported layout")

    def test_section_not_closed(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[-1].pop()
        self.assert_rejected(self.write(tmp_path, pages=pages), "not closed")

    def test_unexpected_line_in_rate_block(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[-1].insert(2, at(19, "OVERLIMIT FEE"))
        self.assert_rejected(self.write(tmp_path, pages=pages), "finance charge")

    def test_row_after_last_item(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[-1].append(row("09/03/31", "09/03/31", "STRAY ROW", "1.00"))
        self.assert_rejected(self.write(tmp_path, pages=pages), "outside a section")

    def test_invalid_row_date(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[0][1] = row("31/02/31", "11/02/31", "SHOP ALPHA LTD", "83.70")
        self.assert_rejected(self.write(tmp_path, pages=pages), "invalid date")

    def test_row_posted_after_the_statement_date(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[0][3] = row("10/03/31", "09/03/31", "Card Welcome Offer", "256.64CR")
        self.assert_rejected(self.write(tmp_path, pages=pages), "after the statement")

    def test_invalid_statement_date(self, tmp_path: Path) -> None:
        path = self.write(tmp_path, closing="31 FEB 2031")
        self.assert_rejected(path, "invalid statement date")

    def test_merchant_row_with_an_extra_word(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[0][1] = row(
            "12/02/31", "11/02/31", "SHOP ALPHA LTD", "83.70", "HONG KONG", "HKG",
            "100000021131000001 EXTRA",
        )  # fmt: skip
        self.assert_rejected(self.write(tmp_path, pages=pages), "merchant row")

    def test_second_amount_on_a_row(self, tmp_path: Path) -> None:
        pages = standard_pages()
        pages[0][2] = row(
            "20/02/31", "20/02/31", "IBANKING PAYMENT FROM 000011112222", "136.80CR"
        )
        pages[0][2] = pages[0][2][:84] + "13.25" + pages[0][2][89:]
        self.assert_rejected(self.write(tmp_path, pages=pages), "unrecognised row")
