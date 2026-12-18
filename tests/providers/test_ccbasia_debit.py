"""Tests for the China Construction Bank (Asia) account statement provider.

All sample data is synthetic: dates in 2030, invented amounts, placeholder
payees, zero-patterned account numbers.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.ccbasia import CCBAsiaDebitProvider
from tests.helpers import (
    AMOUNT_RE,
    TOKEN,
    replace_line,
    select_coverage,
    write_image_only_pdf,
)

MULTI = "000000000300"
SAVINGS = "000000000400"
STATEMENT_DATE = "March 31, 2030"
MARKERS = ("財務總結(港元等值)", "Financial Summary(HKD Equiv.)", "戶口結餘綜合概況")


@dataclass(frozen=True)
class Put:
    x: float
    text: str
    size: float = 7.0
    right: bool = False


Line = list[Put]

TITLE: Line = [Put(72, "戶口進支記錄   Detailed  Account  Activities", 10)]
HEADER: list[Line] = [
    [Put(95.8, "帳戶/交易日期", 8), Put(218, "詳情", 8), Put(299, "生效日", 8), Put(372, "存入", 8), Put(450, "支出", 8), Put(528, "結餘", 8)],
    [Put(83.3, "Account/Trans. Date", 8), Put(204.4, "Description", 8), Put(290.5, "Value Date", 8), Put(365.4, "Deposit", 8), Put(436.5, "Withdrawal", 8), Put(521.5, "Balance", 8)],
]  # fmt: skip
TIME_DEPOSITS: list[Line] = [
    [Put(88.2, "存款類別/號碼/保證利率", 8)],
    [Put(77, "0000000000000000000*2 - CNY"), Put(197, "Mar 21, 30"), Put(369, "2.8500%"), Put(477, "49.63", right=True), Put(572, "6,904.73", right=True)],
]  # fmt: skip
NOTICE: list[Line] = [
    [Put(77, "如需要提供本行存款戶口號碼予其他機構，請參考以下填寫方法：", 8)],
    [Put(77, "You may follow the below instructions.", 8)],
]

PRODUCTS = {
    "多種貨幣儲蓄戶口": "Multi-Currency Statement Savings Account",
    "月結單儲蓄戶口": "Statement Savings Account",
}


def product(name: str, english: str | None = None) -> list[Line]:
    return [[Put(80, name)], [Put(80, english or PRODUCTS[name])]]


def block(number: str, currency: str) -> Line:
    return [Put(80, f"{number} - {currency}")]


def row(day: str, text: str, dep: str = "", wd: str = "", bal: str = "") -> Line:
    cells = [Put(80, day), Put(177, text)]
    for x1, value in ((416, dep), (494, wd), (572, bal)):
        if value:
            cells.append(Put(x1, value, right=True))
    return cells


def cont(text: str) -> Line:
    return [Put(177, text)]


def bf(balance: str, day: str = "Feb  28,  30") -> Line:
    return row(day, "上次結餘 BALANCE B/F", bal=balance)


def end(balance: str, day: str = "Mar  31,  30") -> Line:
    return row(day, "結餘 ENDING BALANCE", bal=balance)


def multi_blocks() -> list[Line]:
    return [
        *product("多種貨幣儲蓄戶口"),
        block(MULTI, "HKD"),
        bf("4,726.58"),
        row("Mar  3,  30", "FPS OUT CR:PERSONAL", wd="1,384.27", bal="3,342.31"),
        cont("PYMT//PAYEE A"),
        cont("轉帳Fund Transfer"),
        row("Mar  31,  30", "結息Interest Payment", dep="0.62", bal="3,342.93"),
        end("3,342.93"),
        block(MULTI, "CNY"),
        bf("46.52"),
        row("Mar  14,  30", "FPS IN CR:PERSONAL", dep="7,618.35", bal="7,664.87"),
        cont("PYMT//PAYEE B"),
        cont("轉帳Fund Transfer"),
        row("Mar  21,  30", "劃款Transferral", wd="6,904.73", bal="760.14"),
        end("760.14"),
    ]


def savings_blocks() -> list[Line]:
    return [
        *product("月結單儲蓄戶口"),
        block(SAVINGS, "HKD"),
        bf("319.76"),
        end("319.76"),
    ]


def table(*lines: Line) -> list[Line]:
    return [TITLE, *HEADER, *lines]


def broken_savings() -> tuple[list[Line], list[Line]]:
    """The savings block broken between two complete rows, its headings printed once."""
    return [
        *product("月結單儲蓄戶口"),
        block(SAVINGS, "HKD"),
        bf("319.76"),
        row("Mar  6,  30", "FPS IN CR:PERSONAL", dep="53.17", bal="372.93"),
        cont("PYMT//PAYEE C"),
        cont("轉帳Fund Transfer"),
    ], [
        row("Mar  18,  30", "PAYMENT TO CARD", wd="61.15", bal="311.78"),
        cont("信用卡還款Credit Card"),
        cont("Repayment"),
        end("311.78"),
    ]


def default_pages() -> list[list[Line]]:
    return [
        table(*multi_blocks(), *savings_blocks(), *TIME_DEPOSITS),
        [TITLE, *TIME_DEPOSITS[1:], *NOTICE],
    ]


# Droid Sans Fallback prints Latin letters proportionally beside Chinese, as
# the bank's font does, so a mixed line ends where the bank's would.
_CJK_FONT = pymupdf.Font("cjk")


def _put(page: pymupdf.Page, x: float, top: float, text: str, size: float = 7.0, right: bool = False) -> None:  # fmt: skip
    if text.isascii():
        if right:
            x -= pymupdf.get_text_length(text, fontname="helv", fontsize=size)
        page.insert_text((x, top + size), text, fontname="helv", fontsize=size)
        return
    if right:
        x -= _CJK_FONT.text_length(text, fontsize=size)
    writer = pymupdf.TextWriter(page.rect)
    writer.append((x, top + size), text, font=_CJK_FONT, fontsize=size)
    writer.write_text(page)


def write_pdf(
    path: Path,
    pages: list[list[Line]],
    dates: list[str | None] | None = None,
    *,
    markers: tuple[str, ...] = MARKERS,
    blank_page: bool = True,
) -> Path:
    """Draw a summary page, then each page of lines (one every 12 pt), then a blank page."""
    doc = pymupdf.open()
    bodies: list[list[Line]] = [[[Put(72, m, 10)] for m in markers], *pages]
    for number, lines in enumerate(bodies, start=1):
        page = doc.new_page(width=595, height=842)
        _put(page, 63, 126.5, "CUSTOMER NAME", 8)
        statement_date = dates[number - 1] if dates else STATEMENT_DATE
        if statement_date is not None:
            _put(page, 290, 132.7, "日期      Statement Date", 8)
            _put(page, 450, 132.7, statement_date, 8)
        _put(page, 290, 161.7, "頁數      Page", 8)
        _put(page, 450, 161.7, f"{number}   of", 8)
        _put(page, 480, 161.7, str(len(bodies)), 8)
        for i, line in enumerate(lines):
            for cell in line:
                _put(page, cell.x, 335 + 12 * i, cell.text, cell.size, cell.right)
    if blank_page:
        doc.new_page(width=595, height=842)
    doc.subset_fonts()
    doc.save(path)
    doc.close()
    return path


def parse(path: Path):
    return CCBAsiaDebitProvider().parse(path)


class TestDetection:
    def test_registration(self):
        provider = get_provider("ccbasia_debit")
        assert isinstance(provider, CCBAsiaDebitProvider)
        assert provider.supported_formats == [".pdf"]
        assert provider.filename_keywords == []

    def test_detects_statement_by_content(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        detected = auto_detect_provider(path)
        assert detected is not None and detected.provider_id == "ccbasia_debit"

    @pytest.mark.parametrize("missing", MARKERS)
    def test_requires_all_three_markers(self, tmp_path: Path, missing: str):
        markers = tuple(m for m in MARKERS if m != missing)
        path = write_pdf(tmp_path / "s.pdf", default_pages(), markers=markers)
        assert not CCBAsiaDebitProvider.can_handle(path)

    def test_credit_card_statement_not_claimed(self, tmp_path: Path):
        path = tmp_path / "2030-03_CCB_statement.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        _put(page, 60, 60, "Credit Card Statement 信用卡月結單", 10)
        _put(page, 60, 80, "Statement Date", 8)
        doc.save(path)
        doc.close()
        assert not CCBAsiaDebitProvider.can_handle(path)

    def test_scanned_advice_not_claimed(self, tmp_path: Path):
        path = write_image_only_pdf(tmp_path / "advice.pdf")
        assert not CCBAsiaDebitProvider.can_handle(path)


class TestParse:
    def test_rows(self, tmp_path: Path):
        txns = parse(write_pdf(tmp_path / "s.pdf", default_pages()))

        assert [
            (t.date, t.post_date, t.card_last4, t.currency, t.amount, t.description,
             t.metadata["transaction_type"], t.metadata["balance"])
            for t in txns
        ] == [
            (date(2030, 3, 3), None, "0300", "HKD", Decimal("1384.27"), "FPS OUT CR:PERSONAL PYMT//PAYEE A", "轉帳Fund Transfer", "3342.31"),
            (date(2030, 3, 31), None, "0300", "HKD", Decimal("-0.62"), "結息Interest Payment", "結息Interest Payment", "3342.93"),
            (date(2030, 3, 14), None, "0300", "CNY", Decimal("-7618.35"), "FPS IN CR:PERSONAL PYMT//PAYEE B", "轉帳Fund Transfer", "7664.87"),
            (date(2030, 3, 21), None, "0300", "CNY", Decimal("6904.73"), "劃款Transferral", "劃款Transferral", "760.14"),
        ]  # fmt: skip

    def test_row_bookkeeping_fields(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = parse(path)

        assert [t.source_line for t in txns] == [1, 2, 3, 4]
        assert {t.source_file for t in txns} == {path}
        assert {t.provider for t in txns} == {"ccbasia_debit"}
        assert {t.statement_period for t in txns} == {(date(2030, 3, 1), date(2030, 3, 31))}  # fmt: skip
        assert all(t.payee is None and t.order_id is None and t.fee is None for t in txns)  # fmt: skip

    def test_quiet_statement(self, tmp_path: Path):
        pages = [table(*product("月結單儲蓄戶口"), block(SAVINGS, "HKD"), bf("319.76"), end("319.76"), *NOTICE)]  # fmt: skip
        assert parse(write_pdf(tmp_path / "s.pdf", pages)) == []

    def test_mid_month_statement_date(self, tmp_path: Path):
        pages = [table(
            *product("月結單儲蓄戶口"),
            block(SAVINGS, "HKD"),
            bf("319.76", "Mar  15,  30"),
            row("Mar  16,  30", "結息Interest Payment", dep="0.63", bal="320.39"),
            end("320.39", "Apr  15,  30"),
        )]  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, ["April   15,  2030"] * 2))

        assert [(t.date, t.statement_period) for t in txns] == [
            (date(2030, 3, 16), (date(2030, 3, 16), date(2030, 4, 15))),
        ]

    def test_year_boundary(self, tmp_path: Path):
        pages = [table(
            *product("月結單儲蓄戶口"),
            block(SAVINGS, "HKD"),
            bf("319.76", "Nov  30,  30"),
            row("Dec  31,  30", "結息Interest Payment", dep="0.63", bal="320.39"),
            end("320.39", "Jan  2,  31"),
        )]  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, ["January 2, 2031"] * 2))

        assert [(t.date, t.statement_period) for t in txns] == [
            (date(2030, 12, 31), (date(2030, 12, 1), date(2031, 1, 2))),
        ]

    @pytest.mark.parametrize(
        "pages",
        [
            [table(*multi_blocks(), *savings_blocks(), *NOTICE)],
            [table(*multi_blocks(), *savings_blocks()), [TITLE, *NOTICE]],
            [table(*multi_blocks(), *savings_blocks(), *TIME_DEPOSITS), [TITLE, [Put(88.2, "存款類別/號碼/保證利率", 8)], *TIME_DEPOSITS[1:], *NOTICE]],
        ],
        ids=["notice after the table", "notice on the next page", "time deposits continued"],
    )  # fmt: skip
    def test_what_follows_the_table_is_skipped(self, tmp_path: Path, pages):
        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 4

    def test_without_blank_page(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages(), blank_page=False)
        assert len(parse(path)) == 4

    def test_narrative_lines_joined_before_the_type(self, tmp_path: Path):
        pages = [table(
            *product("月結單儲蓄戶口"),
            block(SAVINGS, "HKD"),
            bf("319.76"),
            row("Mar  09,  30", "PROMOTION X - TIER 1", dep="44.55", bal="364.31"),
            cont("REWARD"),
            cont("轉帳存入Deposit Via Transfer"),
            end("364.31"),
        )]  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [(t.date, t.description, t.metadata["transaction_type"]) for t in txns] == [  # fmt: skip
            (date(2030, 3, 9), "PROMOTION X - TIER 1 REWARD", "轉帳存入Deposit Via Transfer"),
        ]  # fmt: skip

    def test_wrapped_transaction_type(self, tmp_path: Path):
        first, second = broken_savings()
        txns = parse(write_pdf(tmp_path / "s.pdf", [table(*first, *second, *NOTICE)]))

        assert [(t.description, t.metadata["transaction_type"]) for t in txns] == [
            ("FPS IN CR:PERSONAL PYMT//PAYEE C", "轉帳Fund Transfer"),
            ("PAYMENT TO CARD", "信用卡還款Credit Card Repayment"),
        ]

    @pytest.mark.parametrize(
        ("lines", "kind"),
        [
            (["轉帳Fund Transfer", "Internationalisation"], "轉帳Fund Transfer Internationalisation"),
            (["轉帳存入Deposit Via Transfer", "Overseas Branch"], "轉帳存入Deposit Via Transfer Overseas Branch"),
        ],
        ids=["one word", "first of two words"],
    )  # fmt: skip
    def test_type_wraps_a_word_past_the_edge(self, tmp_path: Path, lines, kind):
        pages = _savings(row("Mar  3,  30", "FPS IN CR:PERSONAL", dep="0.62", bal="320.38"), *map(cont, lines), end("320.38"))  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [(t.description, t.metadata["transaction_type"]) for t in txns] == [
            ("FPS IN CR:PERSONAL", kind)
        ]


class TestPageBreak:
    def test_block_continues_on_the_next_page(self, tmp_path: Path):
        first, second = broken_savings()
        pages = [table(*multi_blocks(), *first), table(*second, *NOTICE)]
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert len(txns) == 6
        assert [
            (t.date, t.card_last4, t.currency, t.amount, t.description,
             t.metadata["transaction_type"], t.metadata["balance"], t.source_line)
            for t in txns[4:]
        ] == [
            (date(2030, 3, 6), "0400", "HKD", Decimal("-53.17"), "FPS IN CR:PERSONAL PYMT//PAYEE C", "轉帳Fund Transfer", "372.93", 5),
            (date(2030, 3, 18), "0400", "HKD", Decimal("61.15"), "PAYMENT TO CARD", "信用卡還款Credit Card Repayment", "311.78", 6),
        ]  # fmt: skip

    def test_coverage_unchanged_by_the_break(self, tmp_path: Path):
        first, second = broken_savings()
        provider = CCBAsiaDebitProvider()
        broken = write_pdf(tmp_path / "a.pdf", [table(*multi_blocks(), *first), table(*second, *NOTICE)])  # fmt: skip
        whole = write_pdf(tmp_path / "b.pdf", [table(*multi_blocks(), *first, *second, *NOTICE)])  # fmt: skip

        def shape(path: Path):
            coverages = provider.coverage(path, provider.parse(path))
            return [(c.account, c.start, c.end, len(c.rows), c.source) for c in coverages]  # fmt: skip

        period = (date(2030, 3, 1), date(2030, 3, 31))
        assert shape(whole) == [("0300", *period, 4, "statement"), ("0400", *period, 2, "statement")]  # fmt: skip
        assert shape(broken) == shape(whole)

    @pytest.mark.parametrize(
        "pages",
        [
            [table(*multi_blocks()), table(*savings_blocks(), *NOTICE)],
            [table(*multi_blocks()[:9]), table(*multi_blocks()[9:], *savings_blocks())],
            [table(*multi_blocks()[:7]), table(*multi_blocks()[7:11]), table(*multi_blocks()[11:], *savings_blocks(), *NOTICE)],
            [table(*multi_blocks(), *savings_blocks()), table(*TIME_DEPOSITS, *NOTICE)],
        ],
        ids=["between products", "between blocks", "two breaks", "no row after the header"],
    )  # fmt: skip
    def test_break_between_complete_lines(self, tmp_path: Path, pages):
        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 4


def _replace(old: Line, new: Line) -> list[list[Line]]:
    return replace_line(default_pages(), old, new)


def _savings(*lines: Line) -> list[list[Line]]:
    return [table(*product("月結單儲蓄戶口"), block(SAVINGS, "HKD"), bf("319.76"), *lines, *NOTICE)]  # fmt: skip


CLOSE = end("319.76")


class TestErrors:
    @pytest.mark.parametrize(
        ("pages", "dates", "message"),
        [
            (default_pages, [STATEMENT_DATE, None, STATEMENT_DATE], "page 2 prints no 日期 Statement Date"),
            (default_pages, [STATEMENT_DATE, STATEMENT_DATE, "March 30, 2030"], "page 3 statement date 2030-03-30 differs"),
            (default_pages, ["Mar 31, 2030"] * 3, "unreadable statement date"),
            (default_pages, ["March 32, 2030"] * 3, "unreadable statement date"),
            (lambda: [[*NOTICE]], None, "no 戶口進支記錄 Detailed Account Activities section"),
            (lambda: [[TITLE, HEADER[1], *multi_blocks()]], None, "not followed by its column header"),
            (lambda: [[TITLE, HEADER[0], HEADER[1][:-1], *multi_blocks()]], None, "not followed by its column header"),
            (lambda: [table(*NOTICE)], None, "no account"),
            (lambda: [table(*multi_blocks()), [TITLE, *savings_blocks(), *NOTICE]], None, "activity table continues on page 3"),
            (lambda: [table(*multi_blocks()), [*savings_blocks(), *NOTICE]], None, "activity table continues on page 3"),
            (lambda: [table(*multi_blocks()), [TITLE, block(SAVINGS, "HKD"), bf("3.00"), end("3.00")]], None, "activity table continues on page 3"),
            (lambda: [table(*multi_blocks(), *NOTICE, *savings_blocks())], None, "activity table continues on page 2"),
            (lambda: [table(*multi_blocks(), *savings_blocks(), *NOTICE, *HEADER)], None, "activity table continues on page 2"),
            (lambda: [table(*multi_blocks(), *NOTICE), table(*savings_blocks())], None, "activity table continues on page 3"),
            (lambda: [table(*multi_blocks(), *savings_blocks(), *NOTICE), [TITLE, row("Mar  18,  30", "結息Interest Payment", dep="0.62", bal="320.38")]], None, "activity table continues on page 3"),
            (lambda: [table(*multi_blocks(), *savings_blocks()), [TITLE, row("Mar  18,  30", "結息Interest Payment", dep="0.62", bal="320.38"), *NOTICE]], None, "activity table continues on page 3"),
            (lambda: [table(*multi_blocks()[:-1]), [TITLE, multi_blocks()[-1]]], None, "ends before its ENDING BALANCE row, at the end of page 2: page 3 does not repeat its column header"),
            (lambda: [table(*multi_blocks()[:-1]), [multi_blocks()[-1]]], None, "ends before its ENDING BALANCE row, at the end of page 2: page 3 does not repeat"),
            (lambda: [table(*multi_blocks()[:-1])], None, "ends before its ENDING BALANCE row, at the end of page 2, the last page"),
            (lambda: [table(*multi_blocks()[:-1], *NOTICE)], None, "ends before its ENDING BALANCE row, on page 2"),
            (lambda: [table(*multi_blocks(), [Put(80, "月結單儲蓄戶口")])], None, "ends inside product '月結單儲蓄戶口', at the end of page 2, the last page"),
            (lambda: [table(*multi_blocks(), *product("月結單儲蓄戶口"))], None, "ends inside product '月結單儲蓄戶口', at the end of page 2, the last page"),
            (lambda: [table(*multi_blocks(), *product("月結單儲蓄戶口")[:1]), table(*product("月結單儲蓄戶口")[1:], *savings_blocks()[2:])], None, "breaks between page 2 and page 3 inside product '月結單儲蓄戶口'"),
            (lambda: [table(*multi_blocks(), *product("月結單儲蓄戶口")), table(*savings_blocks()[2:])], None, "breaks between page 2 and page 3 inside product '月結單儲蓄戶口'"),
            (lambda: [table(*broken_savings()[0][:-1]), table(broken_savings()[0][-1], *broken_savings()[1])], None, "0400 HKD: activity table breaks between page 2 and page 3 inside row 1 (2030-03-06)"),
            (lambda: [table(*broken_savings()[0], *broken_savings()[1][:2]), table(*broken_savings()[1][2:])], None, "0400 HKD, page 3, line at y=370.5: activity table breaks between page 2 and page 3 inside a row"),
            (lambda: [table(*broken_savings()[0]), table(row("Mar  18,  30", "PAYMENT TO CARD", wd="61.15", bal="311.77"), *broken_savings()[1][1:])], None, "balance printed after row 2 (2030-03-18) differs"),
            (lambda: [table(*product("多種貨幣儲蓄戶口"), *savings_blocks())], None, "lists no account"),
            (lambda: _replace(product("月結單儲蓄戶口")[0], [Put(80, "往來戶口")]), None, "unexpected line"),
            (lambda: _replace(product("月結單儲蓄戶口")[1], [Put(80, "Multi-Currency Statement Savings Account")]), None, "followed by"),
            (lambda: [table(block(SAVINGS, "HKD"), bf("3.00"), end("3.00"))], None, "before any product heading"),
            (lambda: [table(*product("月結單儲蓄戶口"), bf("3.00"))], None, "before any account heading"),
            (lambda: [table(*product("月結單儲蓄戶口"), cont("PYMT//PAYEE A"))], None, "unexpected line"),
            (lambda: _savings(block(SAVINGS, "USD")), None, "printed before the ENDING BALANCE row of 0400"),
            (lambda: _savings(*product("多種貨幣儲蓄戶口")[:1]), None, "printed before the ENDING BALANCE row of 0400"),
            (lambda: _savings(CLOSE, block(SAVINGS, "HKD")), None, "printed again after its closing row"),
            (lambda: _savings(CLOSE, block("000000010400", "HKD")), None, "two account numbers share the suffix 0400"),
            (lambda: _savings(CLOSE, *product("多種貨幣儲蓄戶口"), block(SAVINGS, "USD")), None, "listed under"),
            (lambda: _savings([Put(63, "placeholder note")], CLOSE), None, "unexpected line"),
            (lambda: _savings(row("Foo  3,  30", "結息Interest Payment", dep="0.62", bal="320.38"), CLOSE), None, "unreadable row date 'Foo 3, 30'"),
            (lambda: _savings(row("Feb  30,  30", "結息Interest Payment", dep="0.62", bal="320.38"), CLOSE), None, "unreadable row date"),
            (lambda: _savings(row("Mar  3,  30", "結息Interest Payment", dep="0.62", bal="320.38") + [Put(299, "Mar 4, 30")], CLOSE), None, "Value Date column"),
            (lambda: _savings(row("Mar  3,  30", "結息Interest Payment", dep="0.62"), CLOSE), None, "prints no balance"),
            (lambda: _savings(row("Mar  3,  30", "", dep="0.62", bal="320.38"), CLOSE), None, "has no description"),
            (lambda: _savings(row("Mar  3,  30", "FPS IN CR:PERSONAL", dep="0.62", bal="320.38"), cont("PYMT//PAYEE A"), end("320.38")), None, "ends without a transaction type"),
            (lambda: _savings(row("Mar  3,  30", "FPS IN CR:PERSONAL", dep="0.62", bal="320.38"), cont("轉帳Fund Transfer"), cont("PAYEE C"), end("320.38")), None, "ends without a transaction type"),
            (lambda: _savings(row("Mar  3,  30", "FPS IN CR:PERSONAL", dep="0.62", bal="320.38"), cont("名稱NAME A"), cont("PAYEE C"), end("320.38")), None, "ends without a transaction type"),
            (lambda: _savings(row("Mar  3,  30", "PAYMENT TO CARD", wd="0.62", bal="319.14"), cont("信用卡還款Credit Card"), cont("Repayment"), cont("Repayment"), end("319.14")), None, "ends without a transaction type"),
            (lambda: _savings(row("Mar  3,  30", "結息Interest Payment", dep="0.62", bal="320.39"), CLOSE), None, "balance printed after row 1 (2030-03-03) differs"),
            (lambda: _savings(row("Mar  3,  30", "結息Interest Payment", dep="0.62", wd="0.62", bal="319.76"), CLOSE), None, "exactly one of deposit and withdrawal"),
            (lambda: _savings(row("Mar  3,  30", "結息Interest Payment", dep="0.62", bal="320.38"), cont("x") + [Put(416, "3.00", right=True)], CLOSE), None, "amounts on an undated line"),
            (lambda: _savings(row("Mar  3,  30", "結息Interest Payment", bal="320.38") + [Put(572, "9.00 DR")], CLOSE), None, "is not an amount"),
            (lambda: _savings(end("319.76", "Mar  30,  30")), None, "ENDING BALANCE dated 2030-03-30"),
            (lambda: _savings(row("Feb  28,  30", "結息Interest Payment", dep="0.62", bal="320.38"), end("320.38")), None, "outside the period"),
            (lambda: [table(*product("月結單儲蓄戶口"), block(SAVINGS, "HKD"), end("0.00"), *NOTICE)], None, "0400 HKD has no BALANCE B/F row"),
            (lambda: [table(*product("多種貨幣儲蓄戶口"), block(MULTI, "HKD"), bf("3.00"), end("3.00"), block(MULTI, "CNY"), row("Mar  3,  30", "結息Interest Payment", dep="6.00", bal="6.00"), end("6.00"), *NOTICE)], None, "0300 CNY has no BALANCE B/F row"),
            (lambda: [table(*multi_blocks(), *product("月結單儲蓄戶口"), block(SAVINGS, "HKD"), bf("3.00", "Feb  27,  30"), end("3.00"))], None, "different dates"),
        ],
    )  # fmt: skip
    def test_raises_naming_file(self, tmp_path: Path, pages, dates, message: str):
        path = write_pdf(tmp_path / "s.pdf", pages(), dates)
        with pytest.raises(ValueError, match=str(path)) as error:
            parse(path)
        assert message in str(error.value)
        assert not AMOUNT_RE.search(str(error.value))
        assert not re.search(r"\d{12}", str(error.value).replace(str(path), ""))

    @pytest.mark.parametrize(
        ("pages", "message"),
        [
            (lambda: _replace(product("月結單儲蓄戶口")[1], [Put(80, TOKEN)]), "page 2, line at y=574.5: product heading '月結單儲蓄戶口' not followed by 'Statement Savings Account'"),
            (lambda: _savings([Put(63, TOKEN)], CLOSE), "page 2, line at y=418.5: unexpected line in the activity table"),
            (lambda: _savings(row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62", bal="320.38") + [Put(299, TOKEN)], CLOSE), "page 2, line at y=418.5: text in the Value Date column"),
            (lambda: _savings(row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62"), CLOSE), "0400 HKD, page 2, line at y=418.5: row 1 (2030-03-03) prints no balance"),
            (lambda: _savings(row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62", bal="320.38"), cont(TOKEN), end("320.38")), "0400 HKD: row 1 (2030-03-03) ends without a transaction type"),
            (lambda: _savings(row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62", bal="320.39"), CLOSE), "0400 HKD, page 2, line at y=418.5: balance printed after row 1 (2030-03-03) differs from the balance the rows add up to"),
            (lambda: _savings(row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62", wd="0.62", bal="319.76"), CLOSE), "0400 HKD, page 2, line at y=418.5: row 1 (2030-03-03) needs exactly one of deposit and withdrawal"),
            (lambda: _savings(row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62", bal="320.38"), cont(TOKEN) + [Put(416, "3.00", right=True)], CLOSE), "0400 HKD, page 2, line at y=430.5: amounts on an undated line after row 1 (2030-03-03)"),
            (lambda: _savings(row("Mar  3,  30", f"FPS {TOKEN}", bal="320.38") + [Put(520, TOKEN)], CLOSE), "page 2, line at y=418.5: the cell at x=520.0 is not an amount of any column"),
            (lambda: _savings(cont(TOKEN), CLOSE), "0400 HKD, page 2, line at y=418.5: undated line before the first row"),
            (lambda: _savings(CLOSE, cont(TOKEN)), "0400 HKD, page 2, line at y=430.5: line after the closing row of 2030-03-31"),
            (lambda: [table(*product("月結單儲蓄戶口"), block(SAVINGS, "HKD"), bf("319.76"), row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62", bal="320.38"), cont(TOKEN)), table(cont("轉帳Fund Transfer"), end("320.38"))], "0400 HKD: activity table breaks between page 2 and page 3 inside row 1 (2030-03-03)"),
            (lambda: [table(*product("月結單儲蓄戶口"), block(SAVINGS, "HKD"), bf("319.76"), row("Mar  3,  30", f"FPS {TOKEN}", dep="0.62", bal="320.38"), cont("轉帳Fund Transfer")), table(cont(TOKEN), end("320.38"))], "0400 HKD, page 3, line at y=370.5: activity table breaks between page 2 and page 3 inside a row"),
        ],
    )  # fmt: skip
    def test_message_quotes_no_statement_text(
        self, tmp_path: Path, pages, message: str
    ):
        path = write_pdf(tmp_path / "s.pdf", pages())
        with pytest.raises(ValueError, match=re.escape(str(path))) as error:
            parse(path)
        text = str(error.value).removeprefix(f"{path}: ")
        assert text == message
        assert TOKEN not in text
        assert not re.search(r"\d{12}", text)


class TestCoverage:
    def test_one_coverage_per_account(self, tmp_path: Path):
        provider = CCBAsiaDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = provider.parse(path)

        coverages = provider.coverage(path, txns)

        period = (date(2030, 3, 1), date(2030, 3, 31))
        assert [(c.account, c.start, c.end, len(c.rows), c.source) for c in coverages] == [
            ("0300", *period, 4, "statement"),
            ("0400", *period, 0, "statement"),
        ]  # fmt: skip

    def test_quiet_statement_covers_every_account(self, tmp_path: Path):
        pages = [table(
            *product("多種貨幣儲蓄戶口"), block(MULTI, "HKD"), bf("3.00"), end("3.00"),
            *savings_blocks(), *NOTICE,
        )]  # fmt: skip
        provider = CCBAsiaDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", pages)

        assert [
            (c.account, len(c.rows))
            for c in provider.coverage(path, provider.parse(path))
        ] == [  # fmt: skip
            ("0300", 0),
            ("0400", 0),
        ]

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            CCBAsiaDebitProvider().coverage(tmp_path / "s.pdf", [])

    def test_overlapping_copy_dropped(self, tmp_path: Path):
        first = write_pdf(tmp_path / "a.pdf", default_pages())
        second = write_pdf(tmp_path / "b.pdf", default_pages())

        selection, kept = select_coverage(CCBAsiaDebitProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 4
        assert len(selection.adopted) == 2
