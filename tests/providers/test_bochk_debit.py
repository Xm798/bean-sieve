"""Tests for the Bank of China (Hong Kong) consolidated monthly statement provider.

All sample data is synthetic: dates in 2030, invented amounts, placeholder
payees, account and customer numbers.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path

import fitz
import pytest

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.bochk import BOCHKDebitProvider
from tests.helpers import AMOUNT_RE, select_coverage

FONT = "china-t"
HKD_NO = "000-000-0-000001-0"
FX_NO = "000-000-0-000002-0"
OTHER_NO = "000-000-0-000009-0"
# Stands for a counterparty or card number printed in a description.
TOKEN = "PAYEE-TOKEN-7Q"


@dataclass(frozen=True)
class Put:
    x: float
    text: str
    size: float = 7.5
    right: bool = False


Line = list[Put]


def heading(name: str = "港元儲蓄", number: str = HKD_NO) -> list[Line]:
    return [
        [Put(57, f"{name} ({number})", 10.5)],
        [Put(61, "日期"), Put(113, "交易摘要"), Put(346, "存入"), Put(448, "提取"), Put(535, "原幣結餘")],
    ]  # fmt: skip


def cur(code: str) -> Line:
    return [Put(113, code)]


def row(day: str, kind: str, dep: str = "", wd: str = "", bal: str = "") -> Line:
    cells = [Put(61, day), Put(113, kind)]
    for x1, value in ((359, dep), (461, wd), (563, bal)):
        if value:
            cells.append(Put(x1, value, right=True))
    return cells


def detail(text: str) -> Line:
    return [Put(113, text)]


SECTION_START: list[Line] = [
    [Put(57, "賬戶交易詳情", 13.5)],
    [Put(57, "存款", 13.0)],
    [Put(61, "儲蓄賬戶", 11.5)],
]
SECTION_END: list[Line] = [
    [Put(57, "以中銀卡或中銀信用卡於銀行賬戶進行交易時：", 6.5)],
    [Put(57, "重要事項", 13.5)],
]


def hkd_block() -> list[Line]:
    return [
        *heading(),
        row("2030/02/25", "承前結餘", bal="3,086.52"),
        row("2030/02/27", "POS轉賬交易", wd="54.29", bal="3,032.23"),
        detail("MCI:2030/02/25/ MERCHANT A"),
        detail("REF0001"),
        row("2030/02/27", "轉賬交易", dep="7.93", bal="3,040.16"),
        detail("REBATE MCI:2030/02/25/ HKD"),
        detail("7.93/MERCHANT A REF0001"),
        row("2030/03/02", "轉賬交易", dep="9,418.60", bal="12,458.76"),
        detail("FPS/PAYEE B"),
        detail("NAME/FRN2030030200"),
        detail("01"),
        row("2030/03/05", "自動櫃員機現金交易", wd="1,470.00", bal="10,988.76"),
        detail("ATM"),
        row("2030/03/20", "利息", dep="46.27", bal="11,035.03"),
        row("2030/03/25", "今期結餘", bal="11,035.03"),
    ]


def cny_rows_page1() -> list[Line]:
    return [
        *heading("外幣儲蓄", FX_NO),
        cur("CNY"),
        row("2030/03/12", "轉賬交易", dep="1,742.83", bal="1,742.83"),
        detail("FPS/PAYEE C/FRN203003"),
    ]


def page2_lines() -> list[Line]:
    return [
        *heading("外幣儲蓄", FX_NO),
        cur("CNY"),
        row("2030/03/18", "轉賬交易", wd="237.61", bal="1,505.22"),
        detail("FPS/PAYEE D/F20300318"),
        row("2030/03/20", "利息", dep="38.64", bal="1,543.86"),
        row("2030/03/25", "今期結餘", bal="1,543.86"),
        cur("USD"),
        row("2030/02/25", "承前結餘", bal="4.83"),
        row("2030/03/25", "今期結餘", bal="4.83"),
        *SECTION_END,
    ]


def default_pages() -> list[list[Line]]:
    return [[*SECTION_START, *hkd_block(), *cny_rows_page1()], page2_lines()]


def _put(
    page: fitz.Page,
    x: float,
    top: float,
    text: str,
    size: float = 7.5,
    right: bool = False,
) -> None:
    if right:
        x -= fitz.get_text_length(text, fontname=FONT, fontsize=size)
    page.insert_text((x, top + size), text, fontname=FONT, fontsize=size)


def write_pdf(
    path: Path,
    pages: list[list[Line]],
    dates: list[str] | None = None,
    *,
    title: str = "綜合月結單",
    site: str = "www.bochk.com",
) -> Path:
    """Draw each page with its header and footer, one line every 14 pt."""
    doc = fitz.open()
    for number, lines in enumerate(pages, start=1):
        page = doc.new_page(width=595, height=842)

        put = partial(_put, page)

        put(57, 113.4, "CUSTOMER NAME", 11)
        put(404, 113.4, title, 15)
        put(404, 135.2, "「理財」客戶號碼")
        put(566, 135.2, "00000000", right=True)
        statement_date = dates[number - 1] if dates else "2030/03/25"
        if statement_date:
            put(404, 149.0, "月結單日期")
            put(566, 149.0, statement_date, right=True)
        put(404, 162.1, "頁數")
        put(566, 162.1, f"{number}/{len(pages)}", right=True)
        for i, line in enumerate(lines):
            for cell in line:
                put(cell.x, 200 + 14 * i, cell.text, cell.size, cell.right)
        put(57, 805.0, "地址：BANK ADDRESS")
        put(220, 805.0, "「理財」熱線：HOTLINE")
        put(440, 805.0, f"網址：{site}")
    doc.save(path)
    doc.close()
    return path


def parse(path: Path):
    return BOCHKDebitProvider().parse(path)


class TestDetection:
    def test_registration(self):
        provider = get_provider("bochk_debit")
        assert isinstance(provider, BOCHKDebitProvider)
        assert provider.supported_formats == [".pdf"]
        assert provider.filename_keywords == []

    def test_detects_statement_by_content(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        detected = auto_detect_provider(path)
        assert detected is not None and detected.provider_id == "bochk_debit"

    @pytest.mark.parametrize(
        "markers",
        [{"title": "综合月结单"}, {"site": "www.example.com"}],
        ids=["simplified title", "no site"],
    )
    def test_requires_both_markers(self, tmp_path: Path, markers):
        path = write_pdf(tmp_path / "s.pdf", default_pages(), **markers)
        assert not BOCHKDebitProvider.can_handle(path)

    def test_file_name_alone_does_not_match(self, tmp_path: Path):
        path = tmp_path / "2030-03_BOCHK_statement.pdf"
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "other document", fontname="helv")
        doc.save(path)
        doc.close()
        assert not BOCHKDebitProvider.can_handle(path)


def _hkd_only(*rows: Line, bf: str = "2030/02/25") -> list[list[Line]]:
    return [[
        *SECTION_START,
        *heading(),
        row(bf, "承前結餘", bal="5,273.00"),
        *rows,
        *SECTION_END,
    ]]  # fmt: skip


class TestParse:
    def test_rows(self, tmp_path: Path):
        txns = parse(write_pdf(tmp_path / "s.pdf", default_pages()))

        assert [
            (t.date, t.post_date, t.amount, t.currency, t.card_last4, t.description,
             t.metadata["transaction_type"], t.metadata["balance"])
            for t in txns
        ] == [
            (date(2030, 2, 25), date(2030, 2, 27), Decimal("54.29"), "HKD", "HKD", "MERCHANT A REF0001", "POS轉賬交易", "3032.23"),
            (date(2030, 2, 27), None, Decimal("-7.93"), "HKD", "HKD", "REBATE MCI:2030/02/25/ HKD 7.93/MERCHANT A REF0001", "轉賬交易", "3040.16"),
            (date(2030, 3, 2), None, Decimal("-9418.60"), "HKD", "HKD", "FPS/PAYEE B NAME/FRN2030030200 01", "轉賬交易", "12458.76"),
            (date(2030, 3, 5), None, Decimal("1470.00"), "HKD", "HKD", "ATM", "自動櫃員機現金交易", "10988.76"),
            (date(2030, 3, 20), None, Decimal("-46.27"), "HKD", "HKD", "利息", "利息", "11035.03"),
            (date(2030, 3, 12), None, Decimal("-1742.83"), "CNY", "CNY", "FPS/PAYEE C/FRN203003", "轉賬交易", "1742.83"),
            (date(2030, 3, 18), None, Decimal("237.61"), "CNY", "CNY", "FPS/PAYEE D/F20300318", "轉賬交易", "1505.22"),
            (date(2030, 3, 20), None, Decimal("-38.64"), "CNY", "CNY", "利息", "利息", "1543.86"),
        ]  # fmt: skip

    def test_row_bookkeeping_fields(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = parse(path)

        assert [t.source_line for t in txns] == list(range(1, 9))
        assert {t.source_file for t in txns} == {path}
        assert {t.provider for t in txns} == {"bochk_debit"}
        assert {t.statement_period for t in txns} == {(date(2030, 2, 26), date(2030, 3, 25))}  # fmt: skip
        assert all(t.payee is None and t.order_id is None for t in txns)

    def test_statement_day_moves(self, tmp_path: Path):
        pages = _hkd_only(
            row("2030/02/24", "轉賬交易", wd="297.46", bal="4,975.54"),
            detail("DIRECT PAY TO SMART A/C"),
            row("2030/03/27", "今期結餘", bal="4,975.54"),
            bf="2030/02/23",
        )
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, ["2030/03/27"]))

        assert [(t.date, t.statement_period) for t in txns] == [
            (date(2030, 2, 24), (date(2030, 2, 24), date(2030, 3, 27))),
        ]

    def test_one_foreign_currency(self, tmp_path: Path):
        lines = [
            *SECTION_START,
            *hkd_block(),
            *heading("外幣儲蓄", FX_NO),
            cur("USD"),
            row("2030/02/25", "承前結餘", bal="4.83"),
            row("2030/03/25", "今期結餘", bal="4.83"),
            *SECTION_END,
        ]
        txns = parse(write_pdf(tmp_path / "s.pdf", [lines]))

        assert {t.currency for t in txns} == {"HKD"}

    def test_section_after_notes_on_a_later_page(self, tmp_path: Path):
        notes = [[Put(57, "Σ placeholder footnote", 6.5)], [Put(57, "Δ placeholder footnote", 6.5)]]  # fmt: skip
        pages = [[[Put(57, "財務摘要", 13.5)]], [*notes, *SECTION_START, *hkd_block(), *SECTION_END]]  # fmt: skip

        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 5

    def test_notice_pages_after_the_section(self, tmp_path: Path):
        pages = [*default_pages(), [[Put(57, "placeholder notice", 7.5)]]]

        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 8

    def test_hkd_block_across_page_break(self, tmp_path: Path):
        block = hkd_block()
        split = 9  # after the FPS row's first detail line
        pages = [
            [*SECTION_START, *block[:split]],
            [*heading(), *block[split:], *SECTION_END],
        ]
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [t.description for t in txns][2] == "FPS/PAYEE B NAME/FRN2030030200 01"
        assert len(txns) == 5

    @pytest.mark.parametrize("word", ["ATM", "HKD"])
    def test_three_letter_detail_after_an_hkd_page_break(self, tmp_path: Path, word):
        pages = [
            [*SECTION_START, *heading(), row("2030/02/25", "承前結餘", bal="5,273.00"),
             row("2030/03/05", "自動櫃員機現金交易", wd="384.19", bal="4,888.81")],
            [*heading(), detail(word), detail("placeholder-a"),
             row("2030/03/25", "今期結餘", bal="4,888.81"), *SECTION_END],
        ]  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [(t.currency, t.description) for t in txns] == [("HKD", f"{word} placeholder-a")]  # fmt: skip

    def test_year_boundary(self, tmp_path: Path):
        pages = _hkd_only(
            row("2031/01/02", "POS轉賬交易", wd="297.46", bal="4,975.54"),
            detail("MCI:2030/12/31/ MERCHANT A"),
            row("2031/01/05", "今期結餘", bal="4,975.54"),
            bf="2030/12/24",
        )
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, ["2031/01/05"]))

        assert [(t.date, t.post_date, t.statement_period) for t in txns] == [
            (date(2030, 12, 31), date(2031, 1, 2), (date(2030, 12, 25), date(2031, 1, 5))),
        ]  # fmt: skip

    def test_three_letter_detail_after_a_row_is_no_currency(self, tmp_path: Path):
        lines = [
            *SECTION_START,
            *heading("外幣儲蓄", FX_NO),
            cur("USD"),
            row("2030/02/25", "承前結餘", bal="141.77"),
            row("2030/03/05", "自動櫃員機現金交易", wd="30.55", bal="111.22"),
            detail("ATM"),
            row("2030/03/25", "今期結餘", bal="111.22"),
            *SECTION_END,
        ]
        txns = parse(write_pdf(tmp_path / "s.pdf", [lines]))

        assert [(t.currency, t.description) for t in txns] == [("USD", "ATM")]


CLOSE = row("2030/03/25", "今期結餘", bal="5,273.00")


def _replace(old: Line, new: Line) -> list[list[Line]]:
    return [[new if line == old else line for line in page] for page in default_pages()]


def _insert_after(anchor: Line, *new: Line) -> list[list[Line]]:
    pages = default_pages()
    for page in pages:
        if anchor in page:
            i = page.index(anchor) + 1
            page[i:i] = list(new)
    return pages


class TestErrors:
    @pytest.mark.parametrize(
        ("pages", "dates", "message"),
        [
            (default_pages, ["2030/03/25", ""], "prints no 月結單日期"),
            (default_pages, ["2030/03/25", "2030/03/26"], "differs from"),
            (lambda: [[[Put(57, "placeholder", 7.5)]]], None, "no 賬戶交易詳情 section"),
            (lambda: [[*SECTION_START, *hkd_block()]], None, "section never ends"),
            (lambda: [[*SECTION_START, *SECTION_END]], None, "no account"),
            (lambda: _replace(SECTION_START[1], [Put(57, "投資", 13.0)]), None, "unsupported section, only 存款 is read"),
            (lambda: _replace(SECTION_START[2], [Put(61, "定期存款", 11.5)]), None, "unsupported section, only 儲蓄賬戶 is read"),
            (lambda: _replace(heading()[0], heading("港元往來")[0]), None, "unsupported account"),
            (lambda: _replace(heading()[0], [Put(57, "港元儲蓄", 10.5)]), None, "unrecognised account heading"),
            (lambda: _replace(heading()[1], heading()[1][:-1]), None, "unexpected line"),
            (lambda: _insert_after(heading()[1], cur("USD")), None, "outside 外幣儲蓄"),
            (lambda: _replace(cur("CNY"), cur("HKD")), None, "HKD printed under two account numbers"),
            (lambda: [default_pages()[0], [*heading("外幣儲蓄", "000-000-0-000009-0"), *page2_lines()[2:]]], None, "CNY printed under two account numbers"),
            (lambda: [[*SECTION_START, *heading("外幣儲蓄", FX_NO), row("2030/03/12", "轉賬交易", dep="5.00", bal="5.00")]], None, "unexpected line"),
            (lambda: [[*SECTION_START, *hkd_block(), *hkd_block(), *SECTION_END]], None, "printed again after its closing row"),
            (lambda: _insert_after(detail("ATM"), [Put(57, "placeholder note", 7.5)]), None, "unexpected line"),
            (lambda: _insert_after(detail("ATM"), [Put(113, "x"), Put(500, "7.00 DR")]), None, "is not an amount"),
            (lambda: _hkd_only(row("2030/03/01", "轉賬交易", bal="5,273.00"), CLOSE), None, "exactly one of deposit and withdrawal"),
            (lambda: _hkd_only(row("2030/03/01", "轉賬交易", dep="3.00", wd="3.00", bal="5,273.00"), CLOSE), None, "exactly one of deposit and withdrawal"),
            (lambda: _hkd_only(row("2030/03/01", "轉賬交易", dep="3.00"), CLOSE), None, "prints no balance"),
            (lambda: _hkd_only(row("2030/03/01", "", dep="3.00", bal="5,276.00"), CLOSE), None, "has no transaction type"),
            (lambda: _hkd_only(row("2030/03/25", "今期結餘", dep="3.00", bal="5,273.00")), None, "balance and nothing else"),
            (lambda: _hkd_only(row("2030/03/01", "轉賬交易", dep="3.00", bal="5,276.00"), row("2030/02/25", "承前結餘", bal="5,276.00"), CLOSE), None, "brought-forward row after"),
            (lambda: _hkd_only(detail("FPS/PAYEE A"), CLOSE), None, "before the first row"),
            (lambda: _hkd_only(row("2030/03/01", "轉賬交易", dep="3.00", bal="5,277.00"), CLOSE), None, "HKD, page 1, line at y=284.0: balance printed after row 1 (2030-03-01) differs"),
            (lambda: _hkd_only(row("2030/03/25", "今期結餘", bal="5,251.00")), None, "HKD, page 1, line at y=284.0: closing balance of 2030-03-25 differs"),
            (lambda: _hkd_only(), None, "has no 今期結餘 row"),
            (lambda: _hkd_only(row("2030/03/24", "今期結餘", bal="5,273.00")), None, "今期結餘 dated 2030-03-24"),
            (lambda: _hkd_only(row("2030/02/25", "轉賬交易", dep="3.00", bal="5,276.00"), row("2030/03/25", "今期結餘", bal="5,276.00")), None, "outside the period"),
            (lambda: _hkd_only(row("2030/02/30", "轉賬交易", dep="3.00", bal="5,276.00"), CLOSE), None, "unreadable date"),
            (lambda: _replace(row("2030/02/25", "承前結餘", bal="4.83"), row("2030/02/24", "承前結餘", bal="4.83")), None, "different dates"),
            (lambda: [[*SECTION_START, *heading("外幣儲蓄", FX_NO), cur("CNY"), row("2030/03/01", "轉賬交易", dep="5.00", bal="5.00"), row("2030/03/25", "今期結餘", bal="5.00"), *SECTION_END]], None, "no brought-forward row"),
            (lambda: _hkd_only(row("2030/03/01", "POS轉賬交易", wd="297.46", bal="4,975.54"), detail("MCI:2030/02/30/ MERCHANT A"), row("2030/03/25", "今期結餘", bal="4,975.54")), None, "unreadable card date"),
            (lambda: _hkd_only(row("2030/03/01", "POS轉賬交易", wd="297.46", bal="4,975.54"), detail("MCI:2030/03/02/ MERCHANT A"), row("2030/03/25", "今期結餘", bal="4,975.54")), None, "HKD: row 1 (2030-03-01): card date 2030-03-02 after the row date"),
            (lambda: [
                [*SECTION_START, *heading("外幣儲蓄", FX_NO), cur("CNY"), row("2030/02/25", "承前結餘", bal="5.00")],
                [*heading("外幣儲蓄", FX_NO), cur("USD"), row("2030/02/25", "承前結餘", bal="5.00"), row("2030/03/25", "今期結餘", bal="5.00")],
                [*heading("外幣儲蓄", FX_NO), cur("CNY"), row("2030/03/25", "今期結餘", bal="5.00"), *SECTION_END],
            ], None, "block 'CNY' printed again after block 'USD'"),
        ],
    )  # fmt: skip
    def test_raises_naming_file(self, tmp_path: Path, pages, dates, message: str):
        path = write_pdf(tmp_path / "s.pdf", pages(), dates)
        with pytest.raises(ValueError, match=str(path)) as error:
            parse(path)
        assert message in str(error.value)
        assert not AMOUNT_RE.search(str(error.value))

    @pytest.mark.parametrize(
        ("pages", "message"),
        [
            (lambda: _replace(SECTION_START[1], [Put(57, TOKEN, 13.0)]), "unsupported section, only 存款 is read"),
            (lambda: _replace(heading()[0], [Put(57, f"港元儲蓄 ({HKD_NO}) {TOKEN}", 10.5)]), "unrecognised account heading"),
            (lambda: _replace(heading()[0], heading("港元往來")[0]), "unsupported account '港元往來'"),
            (lambda: [default_pages()[0], [*heading("外幣儲蓄", OTHER_NO), *page2_lines()[2:]]], "CNY printed under two account numbers"),
            (lambda: _insert_after(detail("ATM"), [Put(57, TOKEN, 7.5)]), "unexpected line"),
            (lambda: _insert_after(detail("ATM"), [Put(113, TOKEN), Put(500, TOKEN)]), "the cell at x=500.0 is not an amount of any column"),
            (lambda: _insert_after(detail("ATM"), [Put(113, TOKEN), Put(359, "1.00", right=True), Put(361, "2.00", right=True)]), "two deposit amounts on one line"),
            (lambda: _hkd_only(detail(TOKEN), CLOSE), "HKD, page 1, line at y=284.0: undated line before the first row"),
            (lambda: _hkd_only(row("2030/03/01", f"轉賬交易 {TOKEN}", dep="3.00"), CLOSE), "HKD, page 1, line at y=284.0: row 1 (2030-03-01) prints no balance"),
            (lambda: _hkd_only(row("2030/03/01", f"轉賬交易 {TOKEN}", bal="5,273.00"), CLOSE), "HKD, page 1, line at y=284.0: row 1 (2030-03-01) needs exactly one of deposit and withdrawal"),
            (lambda: _hkd_only(row("2030/03/01", f"轉賬交易 {TOKEN}", dep="3.00", bal="5,277.00"), CLOSE), "HKD, page 1, line at y=284.0: balance printed after row 1 (2030-03-01) differs from the balance the rows add up to"),
            (lambda: _hkd_only(row("2030/03/01", f"轉賬交易 {TOKEN}", dep="3.00", bal="5,276.00"), detail(TOKEN), row("2030/03/01", "轉賬交易", dep="1.00"), CLOSE), "HKD, page 1, line at y=312.0: row 2 (2030-03-01) prints no balance"),
            (lambda: _hkd_only(row("2030/03/01", "轉賬交易", dep="3.00", bal="5,276.00"), detail(TOKEN), [Put(113, TOKEN), Put(359, "1.00", right=True)], CLOSE), "HKD, page 1, line at y=312.0: amounts on an undated line after row 1 (2030-03-01)"),
            (lambda: _hkd_only(row("2030/03/25", f"今期結餘 {TOKEN}", dep="3.00", bal="5,273.00")), "closing line of 2030-03-25 must print a balance and nothing else"),
            (lambda: _hkd_only(CLOSE, detail(TOKEN)), "HKD, page 1, line at y=298.0: line after the closing row of 2030-03-25"),
            (lambda: _hkd_only(row("2030/03/01", "轉賬交易", dep="3.00", bal="5,276.00"), row("2030/03/02", f"承前結餘 {TOKEN}", bal="5,276.00"), CLOSE), "brought-forward row after the block began"),
            (lambda: _hkd_only(row("2030/03/01", "POS轉賬交易", wd="1.00", bal="5,272.00"), detail(f"MCI:2030/03/02/ {TOKEN}"), row("2030/03/25", "今期結餘", bal="5,272.00")), "HKD: row 1 (2030-03-01): card date 2030-03-02 after the row date"),
            (lambda: _hkd_only(row("2030/03/01", "POS轉賬交易", wd="1.00", bal="5,272.00"), detail(f"MCI:2030/02/30/ {TOKEN}"), row("2030/03/25", "今期結餘", bal="5,272.00")), "HKD: row 1 (2030-03-01): unreadable card date 2030/02/30"),
            (lambda: _hkd_only(row("2030/02/20", f"轉賬交易 {TOKEN}", dep="3.00", bal="5,276.00"), row("2030/03/25", "今期結餘", bal="5,276.00")), "HKD: row 1 (2030-02-20) outside the period"),
        ],
    )  # fmt: skip
    def test_message_quotes_no_statement_text(self, tmp_path: Path, pages, message):
        path = write_pdf(tmp_path / "s.pdf", pages())
        with pytest.raises(ValueError, match=re.escape(str(path))) as error:
            parse(path)
        text = str(error.value)
        assert message in text
        for private in (TOKEN, HKD_NO, FX_NO, OTHER_NO, "CUSTOMER NAME"):
            assert private not in text


def test_section_running_into_the_page_one_code_line_raises(tmp_path: Path):
    path = write_pdf(tmp_path / "s.pdf", [[*SECTION_START, *hkd_block()[:5]], [*heading(), *hkd_block()[5:], *SECTION_END]])  # fmt: skip
    doc = fitz.open(path)
    _put(doc[0], 524, 792.0, "0001/0002/", 6.0)
    doc.saveIncr()
    doc.close()

    with pytest.raises(
        ValueError,
        match=rf"{re.escape(str(path))}: page 1, line at y=[\d.]+: the cell at x=524\.0 is not an amount",
    ):
        parse(path)


class TestCoverage:
    def test_one_coverage_per_block(self, tmp_path: Path):
        provider = BOCHKDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = provider.parse(path)

        coverages = provider.coverage(path, txns)

        period = (date(2030, 2, 26), date(2030, 3, 25))
        assert [(c.account, c.start, c.end, len(c.rows), c.source) for c in coverages] == [
            ("HKD", *period, 5, "statement"),
            ("CNY", *period, 3, "statement"),
            ("USD", *period, 0, "statement"),
        ]  # fmt: skip

    def test_rows_follow_the_transactions_passed(self, tmp_path: Path):
        provider = BOCHKDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        kept = [t for t in provider.parse(path) if t.card_last4 == "CNY"]

        assert [len(c.rows) for c in provider.coverage(path, kept)] == [0, 3, 0]

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            BOCHKDebitProvider().coverage(tmp_path / "s.pdf", [])

    def test_overlapping_copy_dropped(self, tmp_path: Path):
        first = write_pdf(tmp_path / "a.pdf", default_pages())
        second = write_pdf(tmp_path / "b.pdf", default_pages())

        selection, kept = select_coverage(BOCHKDebitProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 8
        assert len(selection.adopted) == 3
