"""Tests for the CNCBI consolidated statement (PDF) path of ``cncbi_debit``.

All sample data is synthetic: dates in 2030, invented amounts, placeholder
names and zero-patterned account numbers.
"""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path

import fitz
import pytest

from bean_sieve.api import full_reconcile
from bean_sieve.core.types import ReconcileResult
from bean_sieve.providers import auto_detect_provider
from bean_sieve.providers.banks.credit.cncbi import CNCBICreditProvider
from bean_sieve.providers.banks.debit.cncbi import CNCBIDebitProvider
from tests.helpers import AMOUNT_RE, select_coverage


@dataclass(frozen=True)
class Put:
    x: float
    text: str
    size: float = 7.0
    right: bool = False


Line = list[Put]


@dataclass(frozen=True)
class Geometry:
    """One producer's layout: x positions of the body cells."""

    date_x: float
    type_x: float
    english_x: float
    detail_x: float
    header_x: tuple[float, float, float, float, float]
    amount_x1: tuple[float, float, float]
    merged_account_cells: bool
    garbled: bool


VARIANT_A = Geometry(59.5, 116.2, 210.6, 116.2, (77.6, 171.2, 322.7, 423.1, 510.1), (388.2, 476.1, 563.9), False, True)  # fmt: skip
VARIANT_B = Geometry(58.7, 109.7, 218.4, 109.7, (74.8, 178.0, 333.9, 425.3, 510.9), (388.5, 474.5, 561.3), True, False)  # fmt: skip


def chinese(g: Geometry, text: str) -> str:
    """Readable Chinese, or the glyph soup a custom-encoded font extracts as."""
    return "ZA" if g.garbled else text


def title(g: Geometry, cn: str, en: str) -> Line:
    return [Put(56.7, chinese(g, cn), 10.0), Put(130.0, en, 10.0)]


def product(g: Geometry, en: str = "Multi-currencies Statement Savings Account") -> list[Line]:  # fmt: skip
    return [[Put(58.7, chinese(g, "綜合貨幣結單儲蓄戶口"), 8.0)], [Put(58.7, en, 8.0)]]


def account(g: Geometry, number: str, ccy: str) -> Line:
    if g.merged_account_cells:
        return [
            Put(58.7, "賬戶號碼"), Put(86.7, f"Account No: {number}"),
            Put(204.1, "貨幣"), Put(218.1, f"CCY : {ccy}"),
            Put(280.3, "賬戶持有人"), Put(315.3, "Account Holder(s) : CUSTOMER NAME"),
        ]  # fmt: skip
    return [
        Put(59.5, "ÀÁ"), Put(75.0, "Account No:"), Put(122.0, number),
        Put(190.0, "/"), Put(205.0, "CCY :"), Put(230.0, ccy),
        Put(260.0, "n"), Put(275.0, "Account Holder(s) : CUSTOMER NAME"),
    ]  # fmt: skip


def chinese_header(g: Geometry) -> Line:
    if g.garbled:
        # Some garbled cells sit inside the amount columns.
        return [Put(75.2, "7"), Put(194.0, "/n"), Put(350.0, "ZA"), Put(440.0, "À"), Put(520.0, "Á")]  # fmt: skip
    return [Put(75.2, "日期"), Put(194.0, "進支詳情"), Put(344.2, "支出"), Put(430.2, "存入"), Put(516.6, "結餘")]  # fmt: skip


def header(g: Geometry, labels: tuple[str, ...] = ("Date", "Transaction Details", "Withdrawal", "Deposit", "Balance")) -> Line:  # fmt: skip
    return [Put(x, label) for x, label in zip(g.header_x, labels, strict=True)]


def row(g: Geometry, day: str, cn: str, en: str, w: str = "", d: str = "", bal: str = "") -> Line:  # fmt: skip
    cells = [Put(g.date_x, day), Put(g.type_x, chinese(g, cn))]
    if en:
        cells.append(Put(g.english_x, en))
    for x1, value in zip(g.amount_x1, (w, d, bal), strict=True):
        if value:
            cells.append(Put(x1, value, right=True))
    return cells


def type_line(g: Geometry, text: str) -> Line:
    return [Put(g.english_x, text)]


def detail(g: Geometry, text: str) -> Line:
    return [Put(g.detail_x, text)]


def summary(g: Geometry, w: str, d: str) -> Line:
    return [
        Put(g.detail_x, chinese(g, "進支摘要")),
        Put(140.0, "Transaction Summary"),
        Put(g.amount_x1[0], w, right=True),
        Put(g.amount_x1[1], d, right=True),
    ]


def bf(g: Geometry, bal: str, day: str = "01/11/2030") -> Line:
    return row(g, day, "承上結餘", "B/F BALANCE", bal=bal)


def cf(g: Geometry, bal: str, day: str = "29/11/2030") -> Line:
    return row(g, day, "賬戶結餘", "C/F BALANCE", bal=bal)


def block_start(g: Geometry, number: str, ccy: str) -> list[Line]:
    return [*product(g), account(g, number, ccy), chinese_header(g), header(g)]


def activities(g: Geometry) -> list[Line]:
    return [
        title(g, "賬戶進支記錄", "Account Activities"),
        title(g, "存款", "Deposits"),
    ]


def hkd_block(g: Geometry) -> list[Line]:
    return [
        *block_start(g, "000-0-00000900", "HKD"),
        bf(g, "5,284.39"),
        row(g, "01/11/2030", "轉數快", "FPS Local/Overseas", d="2,371.56", bal="7,655.95"),
        type_line(g, "TRF CR"),
        detail(g, "FICT3011010000000001 PAYER A"),
        row(g, "06/11/2030", "轉數快", "FPS Local/Overseas", w="478.22", bal="7,177.73"),
        type_line(g, "TRF DR"),
        detail(g, "FOCT3011060000000002 PAYEE B"),
        row(g, "12/11/2030", "網上轉賬支出", "i-banking Transfer W/D", w="653.48", bal="6,524.25"),
        row(g, "29/11/2030", "利息存入", "Interest Credit", d="0.77", bal="6,525.02"),
        cf(g, "6,525.02"),
        summary(g, "1,131.70", "2,372.33"),
    ]  # fmt: skip


def jpy_block(g: Geometry) -> list[Line]:
    return [
        *block_start(g, "000-0-00000600", "JPY"),
        bf(g, "21,347.00"),
        row(g, "12/11/2030", "網上轉賬存入", "i-banking Transfer Dep.", d="6,925.00", bal="28,272.00"),
        row(g, "14/11/2030", "多幣扣賬卡", "MCY Debit Card", w="3,148.00", bal="25,124.00"),
        detail(g, "(Apple Pay: 0000)"),
        detail(g, "MERCHANT C CITY D KOR TRAN DATE 13/11/2030"),
        row(g, "14/11/2030", "現金回贈", "Cash Rebate", d="173.00", bal="25,297.00"),
        detail(g, "MERCHANT C CITY D KOR"),
        cf(g, "25,297.00"),
        summary(g, "3,148.00", "7,098.00"),
    ]  # fmt: skip


def cny_block(g: Geometry) -> list[Line]:
    return [
        *block_start(g, "000-0-00000700", "CNY"),
        bf(g, "857.26"),
        cf(g, "857.26"),
        summary(g, "0.00", "0.00"),
    ]


def usd_block(g: Geometry) -> list[Line]:
    return [
        *block_start(g, "000-0-00000800", "USD"),
        bf(g, "326.74"),
        row(g, "15/11/2030", "匯款存入", "Remittance Credit", d="1,719.38", bal="2,046.12"),
        detail(g, "IRR00000000001"),
        row(g, "20/11/2030", "匯款支出", "Remittance Debit", w="487.65", bal="1,558.47"),
        detail(g, "OCH00000000002"),
        row(g, "22/11/2030", "本行內部轉賬支出", "Int. Transfer W/D", w="92.13", bal="1,466.34"),
        cf(g, "1,466.34"),
        summary(g, "579.78", "1,719.38"),
    ]  # fmt: skip


def deposits_end(g: Geometry) -> list[Line]:
    return [
        title(g, "信用卡", "Credit Cards"),
        [Put(58.7, "Credit Card Account", 8.0)],
        [Put(87.5, "Account No: 0000-0000-0000-0000"), Put(229.4, "CCY : HKD")],
        title(g, "", "Relationship Balance"),
        [Put(260.7, "***** END OF STATEMENT *****")],
    ]


def portfolio(g: Geometry) -> list[Line]:
    return [
        title(g, "您的財務概況", "Your Portfolio Summary"),
        [Put(84.9, "Deposits"), Put(303.9, "7,413.62", right=True)],
    ]


def default_pages(g: Geometry = VARIANT_B) -> list[list[Line]]:
    return [
        portfolio(g),
        [*activities(g), *hkd_block(g), *jpy_block(g), *cny_block(g)],
        [*usd_block(g), *deposits_end(g)],
    ]


def _put(page: fitz.Page, x: float, top: float, text: str, size: float = 7.0, right: bool = False) -> None:  # fmt: skip
    if not text:
        return
    font = "china-t" if any(ord(char) > 0xFF for char in text) else "helv"
    if right:
        x -= fitz.get_text_length(text, fontname=font, fontsize=size)
    page.insert_text((x, top + size), text, fontname=font, fontsize=size)


def write_pdf(
    path: Path,
    pages: list[list[Line]],
    g: Geometry = VARIANT_B,
    *,
    dates: list[str] | None = None,
    numbers: list[str] | None = None,
    notices: bool = True,
    site_line: bool = True,
    site: str = "www.cncbinternational.com",
    first_page: tuple[str, ...] = ("CONSOLIDATED STATEMENT",),
) -> Path:
    """Draw the numbered pages, one line every 11 pt, then a notices page."""
    doc = fitz.open()
    for number, lines in enumerate(pages, start=1):
        page = doc.new_page(width=595, height=842)

        put = partial(_put, page)

        if g.garbled and number == 1:
            put(56.7, 60.0, "CUSTOMER NAME", 8.0)
        if not g.garbled:
            put(56.7, 88.1, "綜合月結單", 11.0)
        for i, text in enumerate(first_page if number == 1 else ("CONSOLIDATED STATEMENT",)):  # fmt: skip
            put(56.7, 102.7 + 14 * i, text, 11.0)
        statement_date = dates[number - 1] if dates else "29 Nov, 2030"
        put(389.8, 105.7, chinese(g, "截數及發出"), 8.0)
        if statement_date:
            put(442.9, 105.7, "Statement and", 8.0)
            put(565.5, 105.7, statement_date, 8.0, right=True)
        put(389.8, 116.3, chinese(g, "日期"), 8.0)
        put(442.9, 116.3, "Issue Date", 8.0)
        put(389.8, 129.5, chinese(g, "頁數"), 8.0)
        put(442.9, 129.5, "Page Number", 8.0)
        put(565.5, 129.5, numbers[number - 1] if numbers else f"{number} of {len(pages)}", 8.0, right=True)  # fmt: skip
        if number == 1 and not g.garbled:
            put(56.7, 140.0, "CUSTOMER NAME", 8.0)
        for i, line in enumerate(lines):
            top = 160.0 + 11 * i
            for cell in line:
                put(cell.x, top, cell.text, cell.size, cell.right)
            if g.garbled and i % 7 == 3:
                put(2.4, top + 5.5, "|", 6.0)
        if site_line and number == len(pages):
            put(59.5, 160.0 + 11 * len(lines) + 20, f"Bank Service Fees & Charges posted at our website {site}")  # fmt: skip
        put(56.7, 785.8, "FORM-CODE-0", 6.0)
        put(248.9, 785.8, "00000000", 6.0)
    if notices:
        page = doc.new_page(width=595, height=842)
        _put(page, 56.7, 100.0, f"Important notices placeholder {site}", 7.0)
    doc.save(path)
    doc.close()
    return path


def parse(path: Path):
    return CNCBIDebitProvider().parse(path)


EXPECTED = [
    (date(2030, 11, 1), date(2030, 11, 1), Decimal("-2371.56"), "HKD", "0900", "FPS Local/Overseas TRF CR FICT3011010000000001 PAYER A", "FICT3011010000000001", "PAYER A", "FPS Local/Overseas TRF CR", "7655.95"),
    (date(2030, 11, 6), date(2030, 11, 6), Decimal("478.22"), "HKD", "0900", "FPS Local/Overseas TRF DR FOCT3011060000000002 PAYEE B", "FOCT3011060000000002", "PAYEE B", "FPS Local/Overseas TRF DR", "7177.73"),
    (date(2030, 11, 12), date(2030, 11, 12), Decimal("653.48"), "HKD", "0900", "i-banking Transfer W/D", None, None, "i-banking Transfer W/D", "6524.25"),
    (date(2030, 11, 12), date(2030, 11, 12), Decimal("-6925.00"), "JPY", "0600", "i-banking Transfer Dep.", None, None, "i-banking Transfer Dep.", "28272.00"),
    (date(2030, 11, 13), date(2030, 11, 14), Decimal("3148.00"), "JPY", "0600", "MCY Debit Card (Apple Pay: 0000) MERCHANT C CITY D KOR", None, None, "MCY Debit Card", "25124.00"),
    (date(2030, 11, 14), date(2030, 11, 14), Decimal("-173.00"), "JPY", "0600", "Cash Rebate MERCHANT C CITY D KOR", None, None, "Cash Rebate", "25297.00"),
    (date(2030, 11, 15), date(2030, 11, 15), Decimal("-1719.38"), "USD", "0800", "Remittance Credit IRR00000000001", None, None, "Remittance Credit", "2046.12"),
    (date(2030, 11, 20), date(2030, 11, 20), Decimal("487.65"), "USD", "0800", "Remittance Debit OCH00000000002", None, None, "Remittance Debit", "1558.47"),
    (date(2030, 11, 22), date(2030, 11, 22), Decimal("92.13"), "USD", "0800", "Int. Transfer W/D", None, None, "Int. Transfer W/D", "1466.34"),
    (date(2030, 11, 29), date(2030, 11, 29), Decimal("-0.77"), "HKD", "0900", "Interest Credit", None, None, "Interest Credit", "6525.02"),
]  # fmt: skip
PERIOD = (date(2030, 11, 1), date(2030, 11, 29))


def fields(txns) -> list[tuple]:
    return [
        (t.date, t.post_date, t.amount, t.currency, t.card_last4, t.description,
         t.order_id, t.payee, t.metadata["transaction_type"], t.metadata["balance"])
        for t in txns
    ]  # fmt: skip


class TestDetection:
    @pytest.mark.parametrize("g", [VARIANT_A, VARIANT_B], ids=["A", "B"])
    def test_detects_by_content(self, tmp_path: Path, g: Geometry):
        path = write_pdf(tmp_path / "statement.pdf", default_pages(g), g)
        detected = auto_detect_provider(path)
        assert detected is not None and detected.provider_id == "cncbi_debit"

    def test_site_on_the_notices_page_only(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages(), site="www.example.com")
        assert not CNCBIDebitProvider.can_handle(path)

    @pytest.mark.parametrize(
        "first_page",
        [("CONSOLIDATED STATEMENT",), ("STATEMENT",)],
        ids=["no portfolio summary", "no title"],
    )
    def test_requires_first_page_markers(self, tmp_path: Path, first_page):
        pages = default_pages()
        if first_page == ("CONSOLIDATED STATEMENT",):
            pages[0] = pages[0][1:]
        path = write_pdf(tmp_path / "s.pdf", pages, first_page=first_page)
        assert not CNCBIDebitProvider.can_handle(path)

    def test_file_name_alone_does_not_match_a_pdf(self, tmp_path: Path):
        path = tmp_path / "2030-11_CNCBI_statement.pdf"
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "other document", fontname="helv")
        doc.save(path)
        doc.close()
        assert not CNCBIDebitProvider.can_handle(path)

    def test_credit_card_statement_is_not_claimed(self, tmp_path: Path):
        path = tmp_path / "2030-11_CNCBI_0000_statement.pdf"
        doc = fitz.open()
        page = doc.new_page()
        for i, text in enumerate(["CREDIT CARD MONTHLY STATEMENT", "DUAL CURRENCY", "www.cncbinternational.com"]):  # fmt: skip
            page.insert_text((50, 50 + 14 * i), text, fontname="helv")
        doc.save(path)
        doc.close()

        assert CNCBICreditProvider.can_handle(path)
        assert not CNCBIDebitProvider.can_handle(path)
        detected = auto_detect_provider(path)
        assert detected is not None and detected.provider_id == "cncbi_credit"

    def test_consolidated_statement_is_not_claimed_by_credit(self, tmp_path: Path):
        path = write_pdf(tmp_path / "2030-11_CNCBI_statement.pdf", default_pages())
        assert not CNCBICreditProvider.can_handle(path)


class TestParse:
    @pytest.mark.parametrize("g", [VARIANT_A, VARIANT_B], ids=["A", "B"])
    def test_rows(self, tmp_path: Path, g: Geometry):
        txns = parse(write_pdf(tmp_path / "s.pdf", default_pages(g), g))

        assert fields(txns) == EXPECTED

    def test_bookkeeping_fields(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = parse(path)

        assert [t.source_line for t in txns] == list(range(1, 11))
        assert {t.source_file for t in txns} == {path}
        assert {t.provider for t in txns} == {"cncbi_debit"}
        assert {t.statement_period for t in txns} == {PERIOD}

    def test_without_notices_page(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages(), notices=False)
        assert len(parse(path)) == 10

    def test_wide_amount_starting_left_of_its_header(self, tmp_path: Path):
        g = VARIANT_B
        pages = [portfolio(g), [
            *activities(g), *block_start(g, "000-0-00000900", "HKD"),
            bf(g, "5,284.39"),
            row(g, "02/11/2030", "存入", "Interest Credit", d="8,765,432.19", bal="8,770,716.58"),
            cf(g, "8,770,716.58"),
            summary(g, "0.00", "8,765,432.19"),
            *deposits_end(g),
        ]]  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [t.amount for t in txns] == [Decimal("-8765432.19")]

    def test_end_line_closes_the_deposits(self, tmp_path: Path):
        g = VARIANT_B
        pages = [portfolio(g), [*activities(g), *cny_block(g), [Put(260.7, "***** END OF STATEMENT *****")]]]  # fmt: skip

        assert parse(write_pdf(tmp_path / "s.pdf", pages)) == []

    @pytest.mark.parametrize("g", [VARIANT_A, VARIANT_B], ids=["A", "B"])
    def test_block_resumed_after_a_page_break(self, tmp_path: Path, g: Geometry):
        block = hkd_block(g)
        pages = [
            portfolio(g),
            [*activities(g), *block[:9]],
            [account(g, "000-0-00000900", "HKD"), chinese_header(g), header(g), *block[9:], *deposits_end(g)],
        ]  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, g))

        assert fields(txns) == [e for e in EXPECTED if e[4] == "0900"]

    def test_rows_continuing_on_the_next_page(self, tmp_path: Path):
        g = VARIANT_B
        block = hkd_block(g)
        pages = [portfolio(g), [*activities(g), *block[:9]], [*block[9:], *deposits_end(g)]]  # fmt: skip

        assert fields(parse(write_pdf(tmp_path / "s.pdf", pages))) == [e for e in EXPECTED if e[4] == "0900"]  # fmt: skip

    def test_activities_on_a_later_page(self, tmp_path: Path):
        g = VARIANT_B
        pages = [portfolio(g), [title(g, "賬戶摘要", "Account Summary")], *default_pages(g)[1:]]  # fmt: skip

        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 10


def _one_block(g: Geometry, *lines: Line, close: str = "5,284.39", totals: tuple[str, str] = ("0.00", "0.00")) -> list[list[Line]]:  # fmt: skip
    return [portfolio(g), [
        *activities(g), *block_start(g, "000-0-00000900", "HKD"), bf(g, "5,284.39"),
        *lines, cf(g, close), summary(g, *totals), *deposits_end(g),
    ]]  # fmt: skip


def _swap(pages: list[list[Line]], old: Line, *new: Line) -> list[list[Line]]:
    out = []
    for page in pages:
        lines: list[Line] = []
        for line in page:
            lines.extend(new if line == old else [line])
        out.append(lines)
    return out


B = VARIANT_B


class TestErrors:
    @pytest.mark.parametrize(
        ("build", "kwargs", "message"),
        [
            (default_pages, {"dates": ["29 Nov, 2030", "", "29 Nov, 2030"]}, "page 2 prints no statement date"),
            (default_pages, {"dates": ["29 Nov, 2030", "28 Nov, 2030", "29 Nov, 2030"]}, "differs from"),
            (default_pages, {"dates": ["29 Nvb, 2030"] * 3}, "prints no statement date"),
            (default_pages, {"numbers": ["1 of 3", "3 of 3", "3 of 3"]}, "page 2 is numbered"),
            (default_pages, {"numbers": ["1 of 3", "2 of 4", "3 of 3"]}, "page 2 is numbered"),
            (lambda: [portfolio(B)], {}, "no Account Activities section"),
            (lambda: [portfolio(B), [title(B, "賬戶進支記錄", "Account Activities"), title(B, "投資", "Investments")]], {}, "not Deposits"),
            (lambda: [portfolio(B), [*activities(B), *hkd_block(B)]], {"site_line": False}, "the Deposits part never ends"),
            (lambda: [portfolio(B), [*activities(B), *deposits_end(B)]], {}, "no account under Deposits"),
            (lambda: [portfolio(B), [*activities(B), *hkd_block(B), title(B, "投資", "Investments")]], {}, "unsupported category 'Investments'"),
            (lambda: _swap(default_pages(), product(B)[1], [Put(58.7, "Time Deposit Account", 8.0)]), {}, "unsupported product 'Time Deposit Account'"),
            (lambda: _swap(default_pages(), account(B, "000-0-00000700", "CNY"), [Put(86.7, "Account No: 000-0-00000700")]), {}, "unreadable account line"),
            (lambda: _swap(default_pages(), account(B, "000-0-00000700", "CNY"), account(B, "000-0-00010900", "CNY")), {}, "share the key 0900"),
            (lambda: _swap(default_pages(), account(B, "000-0-00000700", "CNY"), account(B, "000-0-00000900", "CNY")), {}, "printed in HKD and CNY"),
            (lambda: _swap(default_pages(), account(B, "000-0-00000700", "CNY"), account(B, "000-0-00000900", "HKD")), {}, "printed again after its closing row"),
            (lambda: _swap(default_pages(), chinese_header(B)), {}, "unreadable column header"),
            (lambda: _swap(default_pages(), header(B), header(B, ("Date", "Details", "Withdrawal", "Deposit", "Balance"))), {}, "unreadable column header"),
            (lambda: _one_block(B, [Put(58.7, "placeholder note")]), {}, "unexpected line"),
            (lambda: _one_block(B, [Put(B.detail_x, "x"), Put(500.0, "7.00 DR")]), {}, "is not an amount"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "Interest Credit", bal="5,284.39")), {}, "exactly one of deposit and withdrawal"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "Interest Credit", d="1.00", w="1.00", bal="5,284.39")), {}, "exactly one of deposit and withdrawal"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "Interest Credit", d="1.00")), {}, "prints no balance"),
            (lambda: _one_block(B, row(B, "02/11/2030", "存入", "", d="1.00", bal="5,285.39"), close="5,285.39"), {}, "has no transaction type"),
            (lambda: _one_block(B, row(B, "31/11/2030", "x", "Interest Credit", d="1.00", bal="5,285.39"), close="5,285.39"), {}, "unreadable date '31/11/2030'"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "Interest Credit", d="1.00", bal="5,286.39"), close="5,286.39"), {}, "balance printed after row 1 (2030-11-02) differs"),
            (lambda: _one_block(B, close="5,284.40"), {}, "0900 HKD, page 2, line at y=247.5: closing balance of 2030-11-29 differs"),
            (lambda: _one_block(B, detail(B, "FICT3011010000000001 PAYER A")), {}, "before the first row"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "FPS Local/Overseas", d="1.00", bal="5,285.39"), detail(B, "FICT3011020000000001 PAYER A"), type_line(B, "TRF CR"), close="5,285.39", totals=("0.00", "1.00")), {}, "after a detail line"),
            (lambda: _one_block(B, close="5,284.39", totals=("0.00", "0.01")), {}, "Transaction Summary totals differ from the totals of the rows"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "Interest Credit", d="1.00", bal="5,285.39"), close="5,285.39", totals=("0.00", "0.00")), {}, "Transaction Summary totals differ from the totals of the rows"),
            (lambda: _swap(_one_block(B), summary(B, "0.00", "0.00"), [Put(140.0, "Transaction Summary"), Put(B.amount_x1[0], "0.00", right=True)]), {}, "needs both totals"),
            (lambda: _swap(_one_block(B), cf(B, "5,284.39"), summary(B, "0.00", "0.00"), cf(B, "5,284.39")), {}, "Transaction Summary before the C/F BALANCE row"),
            (lambda: _swap(_one_block(B), summary(B, "0.00", "0.00")), {}, "unexpected line"),
            (lambda: [portfolio(B), [*activities(B), *block_start(B, "000-0-00000900", "HKD"), bf(B, "5,284.39"), *deposits_end(B)]], {}, "unexpected line"),
            (lambda: [portfolio(B), [*activities(B), *block_start(B, "000-0-00000900", "HKD"), bf(B, "5,284.39"), cf(B, "5,284.39"), *deposits_end(B)]], {}, "unexpected line"),
            (lambda: _swap(_one_block(B), cf(B, "5,284.39"), cf(B, "5,284.39", "28/11/2030")), {}, "C/F BALANCE dated 2030-11-28"),
            (lambda: _swap(_one_block(B), bf(B, "5,284.39"), row(B, "02/11/2030", "x", "Interest Credit", d="1.00", bal="1.00")), {}, "0900 HKD has no B/F BALANCE row"),
            (lambda: _swap(default_pages(), bf(B, "857.26"), bf(B, "857.26", "02/11/2030")), {}, "different dates"),
            (lambda: _swap(_one_block(B), bf(B, "5,284.39"), bf(B, "5,284.39", "30/11/2030")), {}, "is after the statement date"),
            (lambda: _one_block(B, row(B, "31/10/2030", "x", "Interest Credit", d="1.00", bal="5,285.39"), close="5,285.39", totals=("0.00", "1.00")), {}, "outside the period"),
            (lambda: _one_block(B, row(B, "14/11/2030", "x", "MCY Debit Card", w="1.00", bal="5,283.39"), detail(B, "MERCHANT C TRAN DATE 15/11/2030"), close="5,283.39", totals=("1.00", "0.00")), {}, "card date 2030-11-15 after the row date 2030-11-14"),
            (lambda: _one_block(B, row(B, "14/11/2030", "x", "MCY Debit Card", w="1.00", bal="5,283.39"), detail(B, "MERCHANT C TRAN DATE 31/11/2030"), close="5,283.39", totals=("1.00", "0.00")), {}, "unreadable card date"),
            (lambda: _one_block(B, row(B, "14/11/2030", "x", "MCY Debit Card", w="1.00", bal="5,283.39"), detail(B, "A TRAN DATE 13/11/2030"), detail(B, "B TRAN DATE 12/11/2030"), close="5,283.39", totals=("1.00", "0.00")), {}, "several card dates"),
            (lambda: [portfolio(B), [*activities(B), *hkd_block(B)[:9]], [account(B, "000-0-00000800", "USD"), chinese_header(B), header(B), *hkd_block(B)[9:], *deposits_end(B)]], {}, "begins before block 0900 closes"),
            (lambda: [portfolio(B), [*activities(B), *hkd_block(B)[:9]], [*product(B), account(B, "000-0-00000900", "HKD"), chinese_header(B), header(B), *hkd_block(B)[9:], *deposits_end(B)]], {}, "unexpected line"),
        ],
    )  # fmt: skip
    def test_raises_naming_file(self, tmp_path: Path, build, kwargs, message: str):
        path = write_pdf(tmp_path / "s.pdf", build(), **kwargs)
        with pytest.raises(ValueError, match=str(path)) as error:
            parse(path)
        assert message in str(error.value)
        assert not AMOUNT_RE.search(str(error.value))

    @pytest.mark.parametrize(
        ("build", "message"),
        [
            (lambda: _swap(default_pages(), account(B, "000-0-00000700", "CNY"), [Put(86.7, "Account No: 000-0-00000700"), Put(315.3, "Account Holder(s) : CUSTOMER NAME")]), "unreadable account line on page 2"),
            (lambda: _swap(default_pages(), account(B, "000-0-00000700", "CNY"), account(B, "000-0-00010900", "CNY")), "two account numbers share the key 0900"),
            (lambda: [portfolio(B), [*activities(B), *hkd_block(B)[:9]], [account(B, "000-0-00000800", "USD"), chinese_header(B), header(B), *hkd_block(B)[9:], *deposits_end(B)]], "account 0800 begins before block 0900 closes"),
            (lambda: _swap(default_pages(), header(B), [Put(58.7, "CUSTOMER NAME"), Put(178.0, "PAYER A")]), "unreadable column header on page 2"),
            (lambda: _one_block(B, [Put(58.7, "CUSTOMER NAME")]), "unexpected line at page 2, line at y="),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "FPS Local/Overseas", d="1.00", bal="5,285.39"), detail(B, "FICT3011020000000001 PAYER A"), type_line(B, "TRF CR PAYER A"), close="5,285.39", totals=("0.00", "1.00")), "0900 HKD: transaction type line after a detail line on page 2"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "FPS Local/Overseas PAYER A", d="1.00")), "row of 2030-11-02 prints no balance"),
            (lambda: _one_block(B, row(B, "14/11/2030", "x", "MCY Debit Card", w="1.00", bal="5,283.39"), detail(B, "MERCHANT C TRAN DATE 15/11/2030"), close="5,283.39", totals=("1.00", "0.00")), "card date 2030-11-15 after the row date 2030-11-14"),
            (lambda: _one_block(B, row(B, "14/11/2030", "x", "MCY Debit Card", w="1.00", bal="5,283.39"), detail(B, "MERCHANT C TRAN DATE 31/11/2030"), close="5,283.39", totals=("1.00", "0.00")), "unreadable card date on the row of 2030-11-14"),
            (lambda: _one_block(B, row(B, "14/11/2030", "x", "MCY Debit Card", w="1.00", bal="5,283.39"), detail(B, "MERCHANT C TRAN DATE 13/11/2030"), detail(B, "MERCHANT C TRAN DATE 12/11/2030"), close="5,283.39", totals=("1.00", "0.00")), "several card dates on the row of 2030-11-14"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "FPS PAYER A", d="1.00", bal="5,285.39"), [Put(B.detail_x, "PAYER A"), Put(B.amount_x1[0], "PAYER A")], close="5,285.39", totals=("0.00", "1.00")), "page 2, line at y=258.5: the cell at x=388.5 is not an amount of any column"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "FPS PAYER A", d="1.00", bal="5,286.39"), close="5,286.39", totals=("0.00", "1.00")), "0900 HKD, page 2, line at y=247.5: balance printed after row 1 (2030-11-02) differs from the balance the rows add up to"),
            (lambda: _one_block(B, row(B, "02/11/2030", "x", "FPS PAYER A", d="1.00", w="1.00", bal="5,284.39"), totals=("1.00", "1.00")), "0900 HKD, page 2, line at y=247.5: row 1 (2030-11-02) needs exactly one of deposit and withdrawal"),
            (lambda: _one_block(B, detail(B, "FICT3011010000000001 PAYER A")), "0900 HKD, page 2, line at y=247.5: undated line before the first row"),
        ],
    )  # fmt: skip
    def test_message_names_no_page_text(self, tmp_path: Path, build, message: str):
        path = write_pdf(tmp_path / "s.pdf", build())
        with pytest.raises(ValueError, match=str(path)) as error:
            parse(path)
        text = str(error.value).removeprefix(f"{path}: ")
        assert text.startswith(message)
        for private in ("000-0-", "CUSTOMER NAME", "PAYER A", "MERCHANT C"):
            assert private not in text

    def test_page_without_page_number(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        doc = fitz.open(path)
        doc.insert_page(1, text="placeholder page")
        doc.saveIncr()
        doc.close()

        with pytest.raises(ValueError, match=f"{path}: page 2 has no Page Number"):
            parse(path)


class TestCoverage:
    def test_one_coverage_per_block(self, tmp_path: Path):
        provider = CNCBIDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = provider.parse(path)

        assert [(c.account, c.start, c.end, len(c.rows), c.source) for c in provider.coverage(path, txns)] == [
            ("0900", *PERIOD, 4, "statement"),
            ("0600", *PERIOD, 3, "statement"),
            ("0700", *PERIOD, 0, "statement"),
            ("0800", *PERIOD, 3, "statement"),
        ]  # fmt: skip

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            CNCBIDebitProvider().coverage(tmp_path / "s.pdf", [])

    def test_csv_covers_nothing(self, tmp_path: Path):
        path = tmp_path / "CNCBI.csv"
        path.write_text(
            "过账日,交易日,账项资料,支出,收入,结余,\n"
            '02/11/2030,02/11/2030,利息存入,,4.36,"48.47",\n',
            encoding="utf-8",
        )
        provider = CNCBIDebitProvider()

        assert provider.coverage(path, provider.parse(path)) == []

    def test_overlapping_copy_dropped(self, tmp_path: Path):
        first = write_pdf(tmp_path / "a.pdf", default_pages())
        second = write_pdf(tmp_path / "b.pdf", default_pages(VARIANT_A), VARIANT_A)

        selection, kept = select_coverage(CNCBIDebitProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 10
        assert len(selection.adopted) == 4


def _reconcile(tmp_path: Path, accounts: dict[str, str]) -> tuple[ReconcileResult, str]:  # fmt: skip
    statement = write_pdf(tmp_path / "s.pdf", default_pages())
    ledger = tmp_path / "ledger.bean"
    ledger.write_text(
        "".join(f"2030-01-01 open {a}\n" for a in sorted(set(accounts.values()))),
        encoding="utf-8",
    )
    config = tmp_path / "bean-sieve.yaml"
    config.write_text(
        json.dumps({"providers": {"cncbi_debit": {"accounts": accounts}}}),
        encoding="utf-8",
    )
    output = tmp_path / "pending.bean"
    result = full_reconcile(
        [statement], ledger_path=ledger, config_path=config, output_path=output
    )
    return result, output.read_text(encoding="utf-8")


class TestAccounts:
    def test_rows_go_to_the_account_of_their_suffix(self, tmp_path: Path):
        accounts = {
            "0900": "Assets:Bank:CNCBI:HKD",
            "0600": "Assets:Bank:CNCBI:JPY",
            "0800": "Assets:Bank:CNCBI:USD",
        }
        result, output = _reconcile(tmp_path, accounts)

        assert {(t.card_last4, t.account) for t in result.match_result.missing} == set(
            accounts.items()
        )
        assert "Assets:FIXME" not in output

    def test_single_default_key_leaves_rows_unassigned(self, tmp_path: Path):
        # The rows carry their account suffix, which a "default" key does not
        # name; the sole account goes only to rows without a key.
        result, output = _reconcile(tmp_path, {"default": "Assets:Bank:CNCBI:HKD"})

        assert len(result.match_result.missing) == 10
        assert {t.account for t in result.match_result.missing} == {None}
        assert output.count("  Assets:FIXME  ") == 10
        assert "Assets:Bank:CNCBI:HKD" not in output
