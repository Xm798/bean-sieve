"""Tests for the HSBC Hong Kong integrated account statement PDF.

All sample data is synthetic: dates in 2030-2031, invented amounts,
account and card numbers, placeholder merchants and branch.
"""

from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path

import fitz
import pytest

from bean_sieve.api import full_reconcile
from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.credit.hsbchk import HSBCHKCreditProvider
from bean_sieve.providers.banks.debit.hsbchk import HSBCHKDebitProvider
from tests.helpers import AMOUNT_RE, select_coverage

BANK = "The Hongkong and Shanghai Banking Corporation Limited"
ACCOUNT = "123-456789-001"
STEP = 8.4


@dataclass(frozen=True)
class Put:
    x: float
    text: str
    size: float = 6.7
    right: bool = False
    bold: bool = False


Line = list[Put]


def title(*texts: str) -> Line:
    """A section title; several texts are cells of one line."""
    return [Put(72.9 + 65 * i, text, 8.64, bold=True) for i, text in enumerate(texts)]


def heading(text: str) -> Line:
    return [Put(72.9, text, 7.68, bold=True)]


def amounts(edges: tuple[float, float, float], dep: str, wd: str, bal: str) -> Line:
    return [
        Put(x1, value, right=True)
        for x1, value in zip(edges, (dep, wd, bal), strict=True)
        if value
    ]


HKD_EDGES = (375.3, 451.4, 525.7)
FCY_EDGES = (375.3, 451.4, 525.3)


def hkd(day: str, text: str, dep: str = "", wd: str = "", bal: str = "") -> Line:
    cells = [Put(72.9, day)] if day else []
    if text:
        cells.append(Put(116.6, text))
    return cells + amounts(HKD_EDGES, dep, wd, bal)


def fcy(ccy: str, day: str, text: str, dep: str = "", wd: str = "", bal: str = "") -> Line:  # fmt: skip
    cells = [Put(72.9, ccy)] if ccy else []
    if day:
        cells.append(Put(93.1, day))
    if text:
        cells.append(Put(127.4, text))
    return cells + amounts(FCY_EDGES, dep, wd, bal)


HKD_HEADER: Line = [Put(72.9, "Date"), Put(118.8, "Transaction Details"), Put(350.4, "Deposit"), Put(414.7, "Withdrawal"), Put(501.1, "Balance")]  # fmt: skip
FCY_HEADER: Line = [Put(72.9, "CCY"), Put(95.4, "Date"), Put(129.6, "Transaction Details"), Put(349.6, "Deposit"), Put(414.7, "Withdrawal"), Put(500.8, "Balance")]  # fmt: skip

SUMMARY_HEADER: Line = [Put(207.1, "Account Number"), Put(274.8, "CCY"), Put(323.2, "Credit Limit"), Put(406.8, "Balance"), Put(478.0, "HKD Equivalent")]  # fmt: skip
DR_LINE: Line = [Put(380.8, "(DR=Debit"), Put(429.6, ")"), Put(475.6, "(DR=Debit"), Put(524.4, ")")]  # fmt: skip
DEPOSITS: Line = [Put(72.9, "HSBC Premier", 7.68, bold=True), Put(128.4, "- Deposits", 7.68, bold=True)]  # fmt: skip


def deposit(product: str, ccy: str, balance: str, equivalent: str, number: str = "") -> Line:  # fmt: skip
    cells = [Put(72.9, product)] if product else []
    if number:
        cells.append(Put(214.0, number))
    return cells + [Put(276.9, ccy), Put(431.3, balance, right=True), Put(526.1, equivalent, right=True)]  # fmt: skip


CARD_GROUP: list[Line] = [
    heading("Other Accounts - Credit Card"),
    [Put(72.9, "CARD PRODUCT-A")],
    [Put(198.9, "5000 1111 2222 0002"), Put(276.9, "HKD"), Put(360.7, "7,300.00", right=True), Put(431.3, "318.46", right=True), Put(432.0, "DR"), Put(526.1, "318.46", right=True), Put(526.8, "DR")],
    [Put(72.9, "Total"), Put(526.1, "318.46", right=True), Put(526.8, "DR")],
]  # fmt: skip


def summary(*lines: Line) -> list[Line]:
    return [
        title("Portfolio Summary"),
        SUMMARY_HEADER,
        DR_LINE,
        DEPOSITS,
        *lines,
        [Put(72.9, "Total"), Put(526.1, "18,876.15", right=True)],
        *CARD_GROUP,
    ]


DEFAULT_SUMMARY = [
    deposit("HKD Savings", "HKD", "6,186.14", "6,186.14", ACCOUNT),
    deposit("FCY Savings", "USD", "418.36", "3,259.59"),
    deposit("", "CNY", "8,697.91", "9,430.42"),
]

PAGE1_TOP: list[Line] = [title("Financial Overview"), []]
HISTORY_TITLE = title("HSBC Premier", "Account Transaction History")
EXCHANGE_RATES: list[Line] = [
    heading("Exchange Rate"),
    [Put(72.9, "USD"), Put(95.0, "7.791358"), Put(148.8, "CNY"), Put(173.0, "1.084217")],
]  # fmt: skip
HISTORY_END: list[Line] = [title("Total Relationship Balance"), [Put(72.9, "placeholder notice text")]]  # fmt: skip

HKD_BLOCK: list[Line] = [
    heading("HKD Savings"),
    HKD_HEADER,
    hkd("26 Dec", "B/F BALANCE", bal="2,407.53"),
    hkd("29 Dec", "DEPOSIT"),
    hkd("", "HC00000000000001   29DEC", dep="3,826.19", bal="6,233.72"),
    hkd("3 Jan", "MDC P MERCHANT-A", wd="58.64"),
    hkd("", "CASH REBATE 0000", dep="0.62"),
    hkd("", "REFUND P MERCHANT-B", dep="8.47", bal="6,184.17"),
    hkd("9 Jan", "N00000000001       -"),
    hkd("", "GOLD/EXCHANGE CREDIT", dep="712.46"),
    hkd("", "5000-1111-2222-0001"),
    hkd("", "N00000000002(09JAN31)", wd="712.46", bal="6,184.17"),
    hkd("26 Jan", "CREDIT INTEREST", dep="1.97", bal="6,186.14"),
]

FCY_BLOCK: list[Line] = [
    heading("Foreign Currency Savings"),
    FCY_HEADER,
    fcy("USD", "26 Dec", "B/F BALANCE", bal="418.36"),
    [],
    fcy("CNY", "26 Dec", "B/F BALANCE", bal="8,953.14"),
    fcy("", "30 Dec", "WITHDRAWAL", wd="472.58"),
    fcy("", "", "WITHDRAWAL"),
    fcy("", "", "HC00000000000002   30DEC", wd="1,265.93", bal="7,214.63"),
    fcy("", "2 Jan", "WITHDRAWAL"),
    fcy("", "", "HC00000000000003   31DEC", wd="703.47", bal="6,511.16"),
    fcy("", "20 Jan", "DEPOSIT", dep="2,186.75", bal="8,697.91"),
]


def default_pages() -> list[list[Line]]:
    return [
        [
            *PAGE1_TOP,
            *summary(*DEFAULT_SUMMARY),
            [],
            HISTORY_TITLE,
            *HKD_BLOCK,
            [],
            *EXCHANGE_RATES,
        ],  # fmt: skip
        [*FCY_BLOCK, [], *HISTORY_END],
    ]


def _put(page: fitz.Page, x: float, top: float, text: str, size: float = 6.7, right: bool = False, bold: bool = False) -> None:  # fmt: skip
    font = "hebo" if bold else "helv"
    if right:
        x -= fitz.get_text_length(text, fontname=font, fontsize=size)
    page.insert_text((x, top + size), text, fontname=font, fontsize=size)


def write_pdf(
    path: Path,
    pages: list[list[Line]],
    dates: list[str] | None = None,
    *,
    footer: bool = True,
) -> Path:
    """Draw each page with its header and footer, one body line every 8.4 pt."""
    doc = fitz.open()
    for number, lines in enumerate(pages, start=1):
        page = doc.new_page(width=595.44, height=841.68)
        put = partial(_put, page)
        statement_date = dates[number - 1] if dates else "26 January 2031"
        if number == 1:
            put(368.4, 129.7, "Number")
            put(423.1, 129.7, ":")
            put(532.8, 129.7, ACCOUNT, right=True)
            put(368.4, 146.7, "Branch")
            put(406.3, 146.7, ":")
            put(532.1, 146.7, "BRANCH-A", right=True)
            put(503.0, 164.0, f"Page 1 of  {len(pages)}")
            if statement_date:
                put(534.3, 181.0, statement_date, right=True)
            put(244.8, 203.2, "M", 8.64)
            top = 230.0
        else:
            put(72.9, 107.1, "Number")
            put(214.0, 107.1, "Branch")
            put(503.2, 107.1, f"Page {number} of {len(pages)}")
            put(134.1, 115.3, ACCOUNT)
            put(277.4, 115.3, "BRANCH-A")
            if statement_date:
                put(535.3, 123.4, statement_date, right=True)
            top = 141.1
        for i, line in enumerate(lines):
            for cell in line:
                put(cell.x, top + STEP * i, cell.text, cell.size, cell.right, cell.bold)
        if footer:
            put(72.9, 817.0, BANK)
            put(412.5, 817.0, "HSBC Premier")
            put(507.6, 830.4, "IPSSTM0000", 3.9)
    doc.save(path)
    doc.close()
    return path


def parse(path: Path):
    return HSBCHKDebitProvider().parse(path)


def _rows(txns) -> list[tuple]:
    return [
        (t.source_line, t.date, str(t.amount), t.currency, t.card_last4, t.description, t.order_id, t.metadata["balance"])
        for t in txns
    ]  # fmt: skip


class TestDetection:
    def test_registration(self):
        provider = get_provider("hsbchk_debit")
        assert isinstance(provider, HSBCHKDebitProvider)
        assert provider.supported_formats == [".csv", ".pdf"]

    def test_detects_statement_by_content(self, tmp_path: Path):
        path = write_pdf(tmp_path / "2031-01_BANK_statement.pdf", default_pages())
        detected = auto_detect_provider(path)
        assert detected is not None and detected.provider_id == "hsbchk_debit"
        assert not HSBCHKCreditProvider.can_handle(path)

    @pytest.mark.parametrize(
        "drop",
        ["Financial Overview", "Portfolio Summary", BANK],
    )
    def test_requires_every_marker(self, tmp_path: Path, drop: str):
        texts = ["Financial Overview", "Portfolio Summary", BANK]
        path = _text_pdf(tmp_path / "s.pdf", [t for t in texts if t != drop])
        assert not HSBCHKDebitProvider.can_handle(path)

    def test_credit_card_statement_not_claimed(self, tmp_path: Path):
        path = _text_pdf(
            tmp_path / "card.pdf",
            [
                "Statement of HSBC CARD PRODUCT-A",
                "Post date Trans date Description of transaction Amount (HKD)",
                BANK,
            ],
        )
        assert not HSBCHKDebitProvider.can_handle(path)
        assert HSBCHKCreditProvider.can_handle(path)

    def test_securities_statement_not_claimed(self, tmp_path: Path):
        path = _text_pdf(
            tmp_path / "securities.pdf",
            ["Notes", "1. placeholder custody note", BANK, "INVSTM0000"],
        )
        assert not HSBCHKDebitProvider.can_handle(path)
        assert auto_detect_provider(path) is None


def _text_pdf(path: Path, texts: list[str]) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    for i, text in enumerate(texts):
        page.insert_text((50, 60 + 14 * i), text, fontname="helv", fontsize=8)
    doc.save(path)
    doc.close()
    return path


EXPECTED = [
    (1, date(2030, 12, 29), "-3826.19", "HKD", "HKD", "DEPOSIT HC00000000000001 29DEC", "HC00000000000001", "6,233.72"),
    (8, date(2030, 12, 30), "472.58", "CNY", "CNY", "WITHDRAWAL", None, "8,480.56"),
    (9, date(2030, 12, 30), "1265.93", "CNY", "CNY", "WITHDRAWAL HC00000000000002 30DEC", "HC00000000000002", "7,214.63"),
    (10, date(2031, 1, 2), "703.47", "CNY", "CNY", "WITHDRAWAL HC00000000000003 31DEC", "HC00000000000003", "6,511.16"),
    (2, date(2031, 1, 3), "58.64", "HKD", "HKD", "MDC P MERCHANT-A", None, "6,175.08"),
    (3, date(2031, 1, 3), "-0.62", "HKD", "HKD", "CASH REBATE 0000", None, "6,175.70"),
    (4, date(2031, 1, 3), "-8.47", "HKD", "HKD", "REFUND P MERCHANT-B", None, "6,184.17"),
    (5, date(2031, 1, 9), "-712.46", "HKD", "HKD", "N00000000001 - GOLD/EXCHANGE CREDIT", None, "6,896.63"),
    (6, date(2031, 1, 9), "712.46", "HKD", "HKD", "5000-1111-2222-0001 N00000000002(09JAN31)", None, "6,184.17"),
    (11, date(2031, 1, 20), "-2186.75", "CNY", "CNY", "DEPOSIT", None, "8,697.91"),
    (7, date(2031, 1, 26), "-1.97", "HKD", "HKD", "CREDIT INTEREST", None, "6,186.14"),
]  # fmt: skip
PERIOD = (date(2030, 12, 27), date(2031, 1, 26))


class TestParse:
    def test_rows(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = parse(path)

        assert _rows(txns) == EXPECTED
        assert {t.statement_period for t in txns} == {PERIOD}
        assert {t.source_file for t in txns} == {path}
        assert {t.provider for t in txns} == {"hsbchk_debit"}
        assert all(t.payee is None and t.post_date is None for t in txns)
        assert all(set(t.metadata) == {"balance"} for t in txns)

    def test_history_on_page_two_after_the_title(self, tmp_path: Path):
        page1, page2 = default_pages()
        split = page1.index(HISTORY_TITLE) + 1
        pages = [page1[:split], [*page1[split:], *page2]]

        assert _rows(parse(write_pdf(tmp_path / "s.pdf", pages))) == EXPECTED

    def test_summary_continues_on_page_two(self, tmp_path: Path):
        page1, page2 = default_pages()
        cards = page1.index(CARD_GROUP[0])
        pages = [
            page1[:cards],
            [SUMMARY_HEADER, DR_LINE, *page1[cards:], *page2],
        ]

        assert _rows(parse(write_pdf(tmp_path / "s.pdf", pages))) == EXPECTED

    def test_hkd_savings_only(self, tmp_path: Path):
        pages = [[
            *PAGE1_TOP,
            *summary(DEFAULT_SUMMARY[0]),
            HISTORY_TITLE,
            *HKD_BLOCK,
            *HISTORY_END,
        ]]  # fmt: skip

        assert {t.card_last4 for t in parse(write_pdf(tmp_path / "s.pdf", pages))} == {"HKD"}  # fmt: skip

    def test_first_statement_starts_at_its_earliest_row(self, tmp_path: Path):
        txns = parse(write_pdf(tmp_path / "s.pdf", first_statement()))

        assert [(t.date, t.currency, str(t.amount), t.metadata["balance"]) for t in txns] == [
            (date(2030, 12, 29), "HKD", "-3826.19", "3,826.19"),
            (date(2030, 12, 30), "CNY", "-2186.75", "2,186.75"),
            (date(2031, 1, 2), "CNY", "703.47", "1,483.28"),
            (date(2031, 1, 3), "HKD", "58.64", "3,767.55"),
            (date(2031, 1, 3), "HKD", "-0.62", "3,768.17"),
            (date(2031, 1, 3), "HKD", "-8.47", "3,776.64"),
            (date(2031, 1, 9), "HKD", "-712.46", "4,489.10"),
            (date(2031, 1, 9), "HKD", "712.46", "3,776.64"),
            (date(2031, 1, 26), "HKD", "-1.97", "3,778.61"),
        ]  # fmt: skip
        assert {t.statement_period for t in txns} == {(date(2030, 12, 29), date(2031, 1, 26))}  # fmt: skip


def first_statement() -> list[list[Line]]:
    """The account's first statement: no block brings a balance forward."""
    hkd_rows = [
        hkd("29 Dec", "DEPOSIT"),
        hkd("", "HC00000000000001   29DEC", dep="3,826.19", bal="3,826.19"),
        hkd("3 Jan", "MDC P MERCHANT-A", wd="58.64"),
        hkd("", "CASH REBATE 0000", dep="0.62"),
        hkd("", "REFUND P MERCHANT-B", dep="8.47", bal="3,776.64"),
        hkd("9 Jan", "N00000000001       -"),
        hkd("", "GOLD/EXCHANGE CREDIT", dep="712.46"),
        hkd("", "5000-1111-2222-0001"),
        hkd("", "N00000000002(09JAN31)", wd="712.46", bal="3,776.64"),
        hkd("26 Jan", "CREDIT INTEREST", dep="1.97", bal="3,778.61"),
    ]
    cny_rows = [
        fcy("CNY", "30 Dec", "DEPOSIT", dep="2,186.75", bal="2,186.75"),
        fcy("", "2 Jan", "WITHDRAWAL"),
        fcy("", "", "HC00000000000003   31DEC", wd="703.47", bal="1,483.28"),
    ]
    return [[
        *PAGE1_TOP,
        *summary(
            deposit("HKD Savings", "HKD", "3,778.61", "3,778.61", ACCOUNT),
            deposit("FCY Savings", "CNY", "1,483.28", "1,608.20"),
        ),
        HISTORY_TITLE,
        heading("HKD Savings"),
        HKD_HEADER,
        *hkd_rows,
        heading("Foreign Currency Savings"),
        FCY_HEADER,
        *cny_rows,
        *HISTORY_END,
    ]]  # fmt: skip


def _replace(old: Line, *new: Line) -> list[list[Line]]:
    pages = default_pages()
    return [
        [out for line in page for out in (new if line == old else [line])]
        for page in pages
    ]


def _insert_after(anchor: Line, *new: Line) -> list[list[Line]]:
    pages = default_pages()
    for page in pages:
        if anchor in page:
            i = page.index(anchor) + 1
            page[i:i] = list(new)
    return pages


def _without(*lines: Line) -> list[list[Line]]:
    return [[line for line in page if line not in lines] for page in default_pages()]


class TestErrors:
    @pytest.mark.parametrize(
        ("pages", "dates", "message"),
        [
            (default_pages, ["26 January 2031", ""], "page 2 prints no statement date"),
            (default_pages, ["26 January 2031", "27 January 2031"], "differs from 2031-01-26"),
            (lambda: _insert_after(HKD_BLOCK[-1], [Put(484.2, "25 January 2031")]), None, "page 1, line at y=473.1: the cell at x=484.2 is not an amount of any column"),
            (lambda: [PAGE1_TOP], None, "no Portfolio Summary"),
            (lambda: [[*PAGE1_TOP, *summary(*DEFAULT_SUMMARY)]], None, "no Account Transaction History section"),
            (lambda: [default_pages()[0], FCY_BLOCK], None, "section never ends"),
            (lambda: _replace(heading("HKD Savings"), heading("HKD Current")), None, "unsupported product 'HKD Current'"),
            (lambda: _insert_after(FCY_BLOCK[-1], heading("Foreign Currency Savings"), FCY_HEADER, fcy("EUR", "26 Dec", "B/F BALANCE", bal="3.65")), None, "Foreign Currency Savings printed twice"),
            (lambda: _insert_after(FCY_BLOCK[-1], fcy("USD", "20 Jan", "DEPOSIT", dep="7.19", bal="425.55")), None, "USD printed twice"),
            (lambda: _replace(fcy("USD", "26 Dec", "B/F BALANCE", bal="418.36"), fcy("", "26 Dec", "B/F BALANCE", bal="418.36")), None, "line before any currency"),
            (lambda: _replace(fcy("", "", "WITHDRAWAL"), fcy("USD", "", "WITHDRAWAL")), None, "currency USD on an undated line"),
            (lambda: _insert_after(HKD_BLOCK[-1], [Put(100.0, "x"), Put(116.6, "DEPOSIT")]), None, "unexpected line"),
            (lambda: _replace(HKD_HEADER, HKD_HEADER[:-1]), None, "unrecognised column header under HKD Savings"),
            (lambda: _replace(hkd("3 Jan", "MDC P MERCHANT-A", wd="58.64"), hkd("3 Jan", "MDC P MERCHANT-A", wd="58.64", bal="6,175.08")), None, "prints a balance but is not the day's last row"),
            (lambda: _replace(hkd("26 Jan", "CREDIT INTEREST", dep="1.97", bal="6,186.14"), hkd("26 Jan", "CREDIT INTEREST", dep="1.97")), None, "is the day's last row but prints no balance"),
            (lambda: _replace(DEFAULT_SUMMARY[0], deposit("HKD Savings", "HKD", "6,186.15", "6,186.15", ACCOUNT)), None, "HKD: Portfolio Summary balance differs from the balance the rows add up to"),
            (lambda: _insert_after(DEFAULT_SUMMARY[2], deposit("", "EUR", "5.44", "42.17")), None, "Portfolio Summary lists"),
            (lambda: _replace(DEFAULT_SUMMARY[1], [*deposit("FCY Savings", "USD", "418.36", "3,259.59"), Put(432.0, "DR")]), None, "overdrawn balance"),
            (lambda: _insert_after(DEFAULT_SUMMARY[2], deposit("Time Deposit", "HKD", "5.44", "5.44")), None, "unsupported deposit product 'Time Deposit'"),
            (lambda: _replace(EXCHANGE_RATES[1], [Put(72.9, "placeholder")]), None, "unrecognised line after Exchange Rate at page 1"),
            (lambda: _insert_after(HKD_BLOCK[-1], hkd("", "DEPOSIT")), None, "HKD: 1 description lines without an amount before block 'USD'"),
            (lambda: _insert_after(FCY_BLOCK[-1], fcy("", "", "5000-1111-2222-0001")), None, "CNY: 1 description lines without an amount after the last row"),
            (lambda: [[*PAGE1_TOP, *summary(DEFAULT_SUMMARY[0]), HISTORY_TITLE, *HKD_BLOCK, hkd("", "DEPOSIT"), *HISTORY_END]], None, "HKD: 1 description lines without an amount after the last row"),
            (lambda: [[*PAGE1_TOP, *summary(DEFAULT_SUMMARY[0]), HISTORY_TITLE, *HKD_BLOCK, hkd("", "DEPOSIT")], [*HISTORY_END]], None, "HKD: 1 description lines without an amount after the last row"),
            (lambda: _without(*HISTORY_END), None, "section never ends"),
            (lambda: _replace(hkd("26 Jan", "CREDIT INTEREST", dep="1.97", bal="6,186.14"), hkd("26 Jan", "CREDIT INTEREST", dep="0.00", bal="6,184.17")), None, "zero amount"),
            (lambda: _replace(hkd("26 Jan", "CREDIT INTEREST", dep="1.97", bal="6,186.14"), hkd("30 Feb", "CREDIT INTEREST", dep="1.97", bal="6,186.14")), None, "invalid month/day 02/30"),
            (lambda: _replace(hkd("29 Dec", "DEPOSIT"), hkd("21 Dec", "DEPOSIT")), None, "outside the period"),
            (lambda: [[*PAGE1_TOP, *summary(*DEFAULT_SUMMARY), HISTORY_TITLE, *HKD_BLOCK[:6]], [*HKD_BLOCK[6:], *FCY_BLOCK, *HISTORY_END]], None, "HKD Savings table continues across a page break"),
            (lambda: _replace(HISTORY_TITLE, HISTORY_TITLE, title("placeholder"), *summary(*DEFAULT_SUMMARY), HISTORY_TITLE), None, "unexpected line"),
            (lambda: [[*PAGE1_TOP, HISTORY_TITLE, *summary(*DEFAULT_SUMMARY)]], None, "Account Transaction History before the Portfolio Summary"),
            (lambda: _replace(DEPOSITS, DEPOSITS, *DEFAULT_SUMMARY, DEPOSITS), None, "two Deposits groups"),
            (lambda: _replace(HISTORY_TITLE, title("HSBC One", "Account Transaction History")), None, "unsupported tier in 'HSBC One Account Transaction History'"),
            (lambda: _replace(DEPOSITS, [Put(72.9, "HSBC One", 7.68, bold=True), Put(128.4, "- Deposits", 7.68, bold=True)]), None, "unsupported tier in 'HSBC One - Deposits'"),
            (lambda: _replace(hkd("26 Jan", "CREDIT INTEREST", dep="1.97", bal="6,186.14"), hkd("26 Jan", "CREDIT INTEREST", dep="1.97", bal="6,186.24")), None, "HKD, page 1, line at y=464.7: balance printed after row 7 (2031-01-26) differs"),
            (lambda: _replace(hkd("", "N00000000002(09JAN31)", wd="712.46", bal="6,184.17"), hkd("", "N00000000002(09JAN31)", wd="712.46", bal="6,184.18")), None, "HKD, page 1, line at y=456.3: balance printed after row 6 (2031-01-09) differs"),
            (lambda: _replace(DEFAULT_SUMMARY[0], [*DEFAULT_SUMMARY[0], Put(432.0, "DR")]), None, "overdrawn balance in the Portfolio Summary at page 1"),
            (lambda: _replace(DEFAULT_SUMMARY[0], [*DEFAULT_SUMMARY[0], Put(360.7, "7,300.00", right=True)]), None, "unrecognised Portfolio Summary line at page 1"),
            (lambda: _insert_after(HKD_BLOCK[-1], [Put(100.0, "MERCHANT-C"), Put(116.6, "5000-1111-2222-0001")]), None, "unexpected line at page 1"),
            (lambda: _insert_after(HKD_BLOCK[-1], [Put(116.6, "MERCHANT-C"), Put(484.2, "5000-1111-2222-0001")]), None, "the cell at x=484.2 is not an amount of any column"),
            (lambda: _replace(HKD_BLOCK[11], hkd("", "MERCHANT-C", dep="1.00", wd="712.46", bal="6,184.17")), None, "HKD, page 1, line at y=456.3: row 6 (2031-01-09) needs exactly one of deposit and withdrawal"),
            (lambda: _insert_after(HKD_HEADER, hkd("", "MERCHANT-C 5000-1111-2222-0001")), None, "line before the block's first dated row"),
            (lambda: _insert_after(HKD_BLOCK[-1], hkd("", "MERCHANT-C 5000-1111-2222-0001")), None, "HKD: 1 description lines without an amount"),
        ],
    )  # fmt: skip
    def test_raises_naming_file(self, tmp_path: Path, pages, dates, message: str):
        path = write_pdf(tmp_path / "s.pdf", pages(), dates)
        with pytest.raises(ValueError, match=str(path)) as error:
            parse(path)
        assert message in str(error.value)
        assert not AMOUNT_RE.search(str(error.value))
        # Summary lines print the account number, descriptions a card number.
        assert not [
            text
            for text in (ACCOUNT, "5000-1111-2222-0001", "MERCHANT")
            if text in str(error.value)
        ]

    def test_page_without_footer(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages(), footer=False)
        with pytest.raises(ValueError, match=f"{path}: page 1 has no footer"):
            parse(path)


class TestCoverage:
    def test_one_statement_coverage_per_block(self, tmp_path: Path):
        provider = HSBCHKDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = provider.parse(path)

        assert [(c.account, c.start, c.end, len(c.rows), c.source, c.clip) for c in provider.coverage(path, txns)] == [
            ("HKD", *PERIOD, 7, "statement", False),
            ("USD", *PERIOD, 0, "statement", False),
            ("CNY", *PERIOD, 4, "statement", False),
        ]  # fmt: skip

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            HSBCHKDebitProvider().coverage(tmp_path / "s.pdf", [])

    def test_csv_reports_no_coverage(self, tmp_path: Path):
        provider = HSBCHKDebitProvider()
        path = _csv(tmp_path)

        assert provider.coverage(path, provider.parse(path)) == []

    def test_overlapping_copy_dropped(self, tmp_path: Path):
        first = write_pdf(tmp_path / "a.pdf", default_pages())
        second = write_pdf(tmp_path / "b.pdf", default_pages())

        selection, kept = select_coverage(HSBCHKDebitProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 11
        assert len(selection.adopted) == 3


def _csv(tmp_path: Path) -> Path:
    path = tmp_path / "TransactionHistory.csv"
    path.write_text(
        "Date,Description,Billing amount,Billing currency,Balance,Balance currency\n"
        '03/01/2031,MDC P MERCHANT-A,"-58.64"\t,HKD,"6,175.08"\t,HKD\n',
        encoding="utf-8",
    )
    return path


LEDGER = """
2030-01-01 open Assets:Bank:HSBCHK:HKD
2030-01-01 open Assets:Bank:HSBCHK:CNY
2030-01-01 open Expenses:Misc

2031-01-03 * "MERCHANT-A"
  Assets:Bank:HSBCHK:HKD  -58.64 HKD
  Expenses:Misc

2031-01-15 * "payee-x" "absent from the statement"
  Assets:Bank:HSBCHK:HKD  -38.94 HKD
  Expenses:Misc
"""


def _reconcile(
    tmp_path: Path,
    accounts: str,
    *statements: Path,
    extra: str = "",
    output: Path | None = None,
):
    config = tmp_path / "bean-sieve.yaml"
    config.write_text(
        "defaults:\n  currency: HKD\n  date_tolerance: 1\n"
        f"providers:\n  hsbchk_debit:\n    accounts:\n{accounts}{extra}",
        encoding="utf-8",
    )
    ledger = tmp_path / "ledger.bean"
    ledger.write_text(LEDGER, encoding="utf-8")
    return full_reconcile(
        list(statements), ledger, config_path=config, output_path=output
    )


class TestReconcile:
    def test_currency_keys(self, tmp_path: Path):
        pdf = write_pdf(tmp_path / "s.pdf", default_pages())
        result = _reconcile(
            tmp_path,
            '      "HKD": Assets:Bank:HSBCHK:HKD\n      "CNY": Assets:Bank:HSBCHK:CNY\n',
            pdf,
        )

        assert len(result.match_result.matched) == 1
        assert {t.account for t in result.processed} == {"Assets:Bank:HSBCHK:HKD", "Assets:Bank:HSBCHK:CNY"}  # fmt: skip
        assert [e.txn.date for e in result.match_result.extra] == [date(2031, 1, 15)]

    def test_default_key_leaves_pdf_rows_unassigned(self, tmp_path: Path):
        """A key naming no currency places no PDF row on an account.

        Matching still pairs a row with a ledger posting by date and amount,
        and the statement period still bounds Extra on the configured account.
        """
        pdf = write_pdf(tmp_path / "s.pdf", default_pages())
        out = tmp_path / "pending.bean"
        result = _reconcile(
            tmp_path, '      "default": Assets:Bank:HSBCHK:HKD\n', pdf, output=out
        )

        assert [t.description for t, _ in result.match_result.matched] == ["MDC P MERCHANT-A"]  # fmt: skip
        assert {t.account for t in result.processed} == {None}
        assert len(result.processed) == 10
        assert "Assets:Bank:HSBCHK:HKD  3826.19 HKD" not in out.read_text()
        assert "Assets:FIXME  3826.19 HKD" in out.read_text()
        assert [e.txn.date for e in result.match_result.extra] == [date(2031, 1, 15)]

    def test_card_filter_excludes_a_currency(self, tmp_path: Path):
        pdf = write_pdf(tmp_path / "s.pdf", default_pages())
        result = _reconcile(
            tmp_path,
            '      "HKD": Assets:Bank:HSBCHK:HKD\n',
            pdf,
            extra="    card_filter:\n      exclude: [CNY, USD]\n",
        )

        assert {t.currency for t in result.processed} == {"HKD"}
        assert {t.account for t in result.processed} == {"Assets:Bank:HSBCHK:HKD"}

    def test_pdf_and_csv_over_one_period_are_not_deduplicated(self, tmp_path: Path):
        pdf = write_pdf(tmp_path / "s.pdf", default_pages())
        result = _reconcile(
            tmp_path, '      "HKD": Assets:Bank:HSBCHK:HKD\n', pdf, _csv(tmp_path)
        )

        merchant = [t for t in result.processed if t.description == "MDC P MERCHANT-A"]
        assert result.coverage is not None
        assert result.coverage.drops == []
        assert len(merchant) + len(result.match_result.matched) == 2
