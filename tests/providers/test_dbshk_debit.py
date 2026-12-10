"""Tests for the DBS Bank (Hong Kong) consolidated statement provider.

All sample data is synthetic: dates in 2030, invented amounts, placeholder
payees, zero-patterned account numbers.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.providers import PROVIDERS, get_provider
from bean_sieve.providers._pdf import PdfCell
from bean_sieve.providers.banks.debit.dbshk import DBSHKDebitProvider, _join
from tests.helpers import AMOUNT_RE, select_coverage
from tests.website_exporter import load_exporter

ACCOUNT = "000-000-000000600"
OTHER_ACCOUNT = "000-000-000000800"
STATEMENT_DATE = "30-APR-2030"
BF_DATE = "01-APR-2030"
ACCOUNT_NUMBER_RE = re.compile(r"\d{3}-\d{3}-\d{9}")
# Stands for a counterparty or card number printed in a description.
TOKEN = "PAYEE-TOKEN-7Q"


@dataclass(frozen=True)
class Put:
    x: float
    text: str
    size: float = 7.0
    right: bool = False
    dy: float = 0.0


Line = list[Put]
Page = list[Line]


def _font(text: str) -> str:
    return "helv" if text.isascii() else "china-t"


def _width(text: str, size: float) -> float:
    return fitz.get_text_length(text, fontname=_font(text), fontsize=size)


def words(x: float, text: str, size: float = 7.0) -> Line:
    """Write ``text`` as the bank does: CJK and Latin runs as separate spans,
    touching where the text has no space between them."""
    puts: Line = []
    gap = False
    for match in re.finditer(r"[^\x00-\x7f]+|[\x00-\x7f]+", text):
        piece = match.group()
        content = piece.strip()
        if puts and (gap or piece[0] == " "):
            x += 2.3
        gap = piece[-1] == " "
        if content:
            puts.append(Put(x, content, size))
            x += _width(content, size)
    return puts


TITLE: Line = [Put(37.3, "戶口總覽及交易詳情", 13), Put(164.9, "Summary & Transaction History", 13)]  # fmt: skip
CASH: Line = [Put(36.9, "現金", 11), Put(61.8, "Cash", 11)]
OTHERS: Line = [Put(36.9, "其他", 11), Put(61.8, "Others", 11)]
SUBTITLE: Line = [Put(37.4, "交易詳情", 8), Put(71.6, "Transaction History", 8)]
HEADER_ZH: Line = [Put(37.4, "交易日期", 8), Put(186.9, "交易詳情", 8), Put(305.4, "貨幣", 8), Put(394.3, "存入", 8), Put(489.0, "支出", 8), Put(583.6, "結餘", 8)]  # fmt: skip
HEADER_EN: Line = [Put(37.4, "Transaction"), Put(79.0, "Date"), Put(183.1, "Transaction"), Put(305.9, "CUR"), Put(380.8, "Deposits"), Put(467.6, "Withdrawal"), Put(572.8, "Balance")]  # fmt: skip
CONTINUED_FROM: Line = [
    Put(37.4, "承接上頁"),
    Put(67.7, "Continued from previous page"),
]
CONTINUED_INTO: Line = [Put(37.4, "下頁待續"), Put(67.7, "Continued into next page")]
NOTE = Put(632.8, "NOTE TEXT A", 7.5)


def heading(number: str = ACCOUNT, product: str = "多種貨幣儲蓄戶口 Multi-Currency Savings Account") -> Line:  # fmt: skip
    chinese, english = product.split(" ", 1)
    return [
        Put(36.9, chinese, 10),
        Put(121.7, english, 9, dy=0.8),
        Put(284.5, "Account", 9, dy=0.8),
        Put(322.9, f"Number:   {number}", 9, dy=0.8),
    ]


def table_header(number: str = ACCOUNT) -> list[Line]:
    return [heading(number), SUBTITLE, HEADER_ZH, HEADER_EN]


def row(day: str, text: str, cur: str | None, dep: str = "", wd: str = "", bal: str = "") -> Line:  # fmt: skip
    cells = [Put(37.4, day), *words(102.1, text)]
    if cur:
        cells.append(Put(305.8, cur))
    for x1, value in ((410.3, dep), (505.0, wd), (599.6, bal)):
        if value:
            cells.append(Put(x1, value, right=True))
    return cells


def cont(text: str, x: float = 102.1) -> Line:
    return words(x, text)


def bf(cur: str, bal: str, day: str = BF_DATE) -> Line:
    return row(day, "承上結餘 BALANCE BROUGHT FORWARD", cur, bal=bal)


def close(cur: str, bal: str, day: str = STATEMENT_DATE) -> Line:
    return row(day, "戶口結餘 CLOSING BALANCE", cur, bal=bal)


def eq(bal: str, cur: str = "HKD") -> Line:
    return [Put(305.8, cur), Put(599.6, bal, right=True)]


def quiet(cur: str, bal: str = "0.00", equivalent: str = "0.00") -> list[Line]:
    return [bf(cur, bal), close(cur, bal), *([] if cur == "HKD" else [eq(equivalent)])]


AUD = quiet("AUD")
CNY = [
    bf("CNY", "0.00"),
    row(
        "03-APR-2030", "轉賬存入 TRF DEP PAYER A", "CNY", dep="3,817.42", bal="3,817.42"
    ),
    cont("FRN20300403PAYC0000000000"),
    row(
        "09-APR-2030",
        "銀聯APPLE PAY支付 UPI APPLE PAY MERCHANT B",
        "CNY",
        wd="1,246.85",
        bal="2,570.57",
    ),
    cont("STORE B"),
    cont("000001"),
    row(
        "15-APR-2030",
        "銀聯二維碼支付 UPI QR PAY MERCHANT C",
        "CNY",
        wd="71.36",
        bal="2,499.21",
    ),
    cont("000002"),
    row("30-APR-2030", "利息 INTEREST", "CNY", dep="0.62", bal="2,499.83"),
    cont("INTEREST POSTING"),
    close("CNY", "2,499.83"),
    eq("2,713.18"),
]
HKD = [
    bf("HKD", "2,639.18"),
    row(
        "11-APR-2030",
        "流動理財轉賬提取 MB TRF W/D 000000002",
        "HKD",
        wd="214.53",
        bal="2,424.65",
    ),
    cont("00000000000000000003"),
    row("30-APR-2030", "利息 INTEREST", "HKD", dep="0.63", bal="2,425.28"),
    cont("INTEREST POSTING"),
    close("HKD", "2,425.28"),
]
USD = [
    bf("USD", "386.24"),
    row(
        "22-APR-2030",
        "CR REF0000001 REF0000002 PAYER D",
        "USD",
        dep="1,158.67",
        bal="1,544.91",
    ),
    cont("REF0000002 PAYER D"),
    row(
        "25-APR-2030",
        "轉賬提取 TRANSFER WITHDRAWAL 000000001",
        "USD",
        wd="1,497.36",
        bal="47.55",
    ),
    cont("TO PAYEE E"),
    close("USD", "47.55"),
    eq("371.29"),
]
TOTALS = ("2,425.28", "3,084.47")


def first_page(*lines: Line) -> Page:
    return [TITLE, CASH, *table_header(), *lines]


def next_page(*lines: Line, number: str = ACCOUNT) -> Page:
    return [TITLE, *table_header(number), CONTINUED_FROM, *lines]


def default_pages() -> list[Page]:
    aud_bf = [*AUD[0], NOTE]
    return [
        first_page(aud_bf, *AUD[1:], *CNY, *HKD, CONTINUED_INTO),
        next_page(*USD),
        [TITLE, OTHERS, [Put(36.9, "INSURER PLAN TITLE", 9)]],
    ]


def section(*lines: Line) -> list[Page]:
    """The first section page holding ``lines``, then the 其他 Others page."""
    return [first_page(*lines), [TITLE, OTHERS]]


def hkd_only(*lines: Line) -> list[Page]:
    """One HKD block holding ``lines`` between B/F 148.69 and the end."""
    return section(bf("HKD", "148.69"), *lines)


def _put(page: fitz.Page, x: float, top: float, put: Put) -> None:
    if put.right:
        x -= _width(put.text, put.size)
    page.insert_text(
        (x, top + put.dy + put.size),
        put.text,
        fontname=_font(put.text),
        fontsize=put.size,
    )


def _line(page: fitz.Page, top: float, line: Line) -> None:
    for put in line:
        _put(page, put.x, top, put)


def write_pdf(
    path: Path,
    sections: list[Page] | None = None,
    *,
    cover_dates: tuple[str, ...] = (STATEMENT_DATE,),
    header_date: str | None = STATEMENT_DATE,
    totals: tuple[str | None, str | None] = TOTALS,
    overview_markers: bool = True,
    footer: str = "DBS Bank (Hong Kong) Limited (CE Number: XXX000)",
    page_numbers: bool = True,
    trailing: bool = True,
) -> Path:
    """Draw the cover, the overview, each section page (one line every 11 pt), then the wealth pages."""
    sections = default_pages() if sections is None else sections
    doc = fitz.open()
    total_pages = 1 + len(sections) + (2 if trailing else 0)
    numbered = 0

    def new_page(lines: list[Line], with_date: bool) -> None:
        nonlocal numbered
        numbered += 1
        page = doc.new_page(width=842, height=595)
        if page_numbers:
            _line(page, 59.5, [Put(34.0, "頁", 9), Put(46.0, "Page:", 9), Put(72.5, f"{numbered}/{total_pages}", 9)])  # fmt: skip
        if with_date and header_date is not None:
            _line(page, 87.1, [Put(660.5, "結單日期", 8), Put(696.5, f"Statement as of: {header_date}", 8)])  # fmt: skip
        top = 87.6
        for line in lines:
            _line(page, top, line)
            top += 11
        assert top < 540, "section page overflows into the footer"
        _line(page, 543.8, [Put(39.0, "星展銀行(香港)有限公司", 7.5), Put(140.0, footer, 7.5)])  # fmt: skip
        _line(page, 551.9, [Put(39.0, "BANK ADDRESS", 7.5)])
        _line(page, 560.0, [Put(726.0, "S/N:000000", 7.5)])

    cover = doc.new_page(width=842, height=595)
    _line(cover, 99.6, [Put(127.6, "CUSTOMER NAME")])
    for i, day in enumerate(cover_dates):
        _line(cover, 558.4 - 20 * i, [Put(633.3, "截至", 12), Put(661.3, "As", 12), Put(679.3, "of", 12), Put(693.3, day, 12)])  # fmt: skip

    overview: list[Line] = []
    if overview_markers:
        overview.append(
            words(36.9, "綜合月結單概況 Consolidated Statement Overview", 9)
        )
    overview.append(
        words(36.9, "零售產品組合概要 Retail Products Portfolio Summary", 9)
    )
    for label, value in zip(("港幣存款 HKD Deposits", "外幣存款 FCY Deposits"), totals, strict=True):  # fmt: skip
        if value is not None:
            overview.append([*words(36.9, label, 8), Put(595.9, value, 8, right=True)])
    new_page(overview, with_date=True)

    for lines in sections:
        new_page(lines, with_date=False)
    if trailing:
        new_page(
            [
                words(36.9, "你的資訊 Message For You", 11),
                [
                    Put(
                        36.9,
                        "See the Time Deposit section of Summary & Transaction History.",
                        8,
                    )
                ],
            ],
            with_date=True,
        )
        new_page(
            [
                [Put(36.9, "Portfolio Summary", 11)],
                [
                    Put(37.4, "01-APR-2030"),
                    Put(102.1, "FUND X"),
                    Put(305.8, "USD"),
                    Put(599.6, "6.85", right=True),
                ],
            ],
            with_date=True,
        )
    doc.save(path)
    doc.close()
    return path


def parse(path: Path):
    return DBSHKDebitProvider().parse(path)


class TestDetection:
    def test_registration(self):
        provider = get_provider("dbshk_debit")
        assert isinstance(provider, DBSHKDebitProvider)
        assert provider.supported_formats == [".pdf"]
        assert provider.filename_keywords == []
        assert provider.content_keywords == []

    def test_detects_statement_by_page_two(self, tmp_path: Path):
        path = write_pdf(tmp_path / "2030-04_statement.pdf")
        claimed = [pid for pid, cls in PROVIDERS.items() if cls.can_handle(path)]
        assert claimed == ["dbshk_debit"]

    @pytest.mark.parametrize(
        "kwargs",
        [{"overview_markers": False}, {"footer": "OTHER BANK LIMITED"}],
        ids=["no overview title", "no bank name"],
    )
    def test_requires_both_markers(self, tmp_path: Path, kwargs):
        assert not DBSHKDebitProvider.can_handle(
            write_pdf(tmp_path / "s.pdf", **kwargs)
        )

    def test_one_page_pdf_not_claimed(self, tmp_path: Path):
        path = tmp_path / "s.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((40, 60), "DBS Bank (Hong Kong) Limited", fontname="helv")
        page.insert_text((40, 80), "Consolidated Statement Overview", fontname="helv")
        doc.save(path)
        doc.close()
        assert not DBSHKDebitProvider.can_handle(path)

    def test_no_other_example_claimed(self):
        layout = load_exporter()
        others = [
            path
            for directory in sorted(layout.EXAMPLES_DIR.iterdir())
            if directory.is_dir() and directory.name != "dbshk_debit"
            for path in layout.statement_paths(directory)
        ]
        assert others
        assert [p for p in others if DBSHKDebitProvider.can_handle(p)] == []


def test_join_touching_spans_without_space():
    def cell(x0: float, x1: float, text: str) -> PdfCell:
        return PdfCell(0.0, x0, 7.0, text, x1)

    cells = [
        cell(102.1, 116.1, "銀聯"),
        cell(116.1, 155.0, "APPLE PAY"),
        cell(155.0, 169.0, "支付"),
        cell(171.3, 180.0, "UPI"),
        cell(182.3, 190.0, "QR"),
        cell(190.5, 230.0, "PAY   MERCHANT"),
    ]
    assert _join(cells) == "銀聯APPLE PAY支付 UPI QRPAY MERCHANT"


class TestParse:
    def test_rows(self, tmp_path: Path):
        txns = parse(write_pdf(tmp_path / "s.pdf"))

        assert [
            (t.date, t.currency, t.amount, t.description, t.card_last4, t.metadata)
            for t in txns
        ] == [
            (date(2030, 4, 3), "CNY", Decimal("-3817.42"), "轉賬存入 TRF DEP PAYER A FRN20300403PAYC0000000000", "0600", {"balance": "3817.42"}),
            (date(2030, 4, 9), "CNY", Decimal("1246.85"), "銀聯APPLE PAY支付 UPI APPLE PAY MERCHANT B STORE B 000001", "0600", {"balance": "2570.57"}),
            (date(2030, 4, 15), "CNY", Decimal("71.36"), "銀聯二維碼支付 UPI QR PAY MERCHANT C 000002", "0600", {"balance": "2499.21"}),
            (date(2030, 4, 30), "CNY", Decimal("-0.62"), "利息 INTEREST INTEREST POSTING", "0600", {"balance": "2499.83"}),
            (date(2030, 4, 11), "HKD", Decimal("214.53"), "流動理財轉賬提取 MB TRF W/D 000000002 00000000000000000003", "0600", {"balance": "2424.65"}),
            (date(2030, 4, 30), "HKD", Decimal("-0.63"), "利息 INTEREST INTEREST POSTING", "0600", {"balance": "2425.28"}),
            (date(2030, 4, 22), "USD", Decimal("-1158.67"), "CR REF0000001 REF0000002 PAYER D REF0000002 PAYER D", "0600", {"balance": "1544.91"}),
            (date(2030, 4, 25), "USD", Decimal("1497.36"), "轉賬提取 TRANSFER WITHDRAWAL 000000001 TO PAYEE E", "0600", {"balance": "47.55"}),
        ]  # fmt: skip

    def test_row_bookkeeping_fields(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf")
        txns = parse(path)

        assert [t.source_line for t in txns] == list(range(1, 9))
        assert {t.source_file for t in txns} == {path}
        assert {t.provider for t in txns} == {"dbshk_debit"}
        assert {t.statement_period for t in txns} == {(date(2030, 4, 1), date(2030, 4, 30))}  # fmt: skip
        assert all(
            t.post_date is None and t.payee is None and t.order_id is None and t.fee is None
            for t in txns
        )  # fmt: skip

    def test_row_on_the_brought_forward_date(self, tmp_path: Path):
        pages = hkd_only(
            row(BF_DATE, "轉賬存入 TRF DEP PAYER A", "HKD", dep="44.84", bal="193.53"),
            close("HKD", "193.53"),
        )
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, totals=("193.53", "0.00")))

        assert [(t.date, t.statement_period) for t in txns] == [
            (date(2030, 4, 1), (date(2030, 4, 1), date(2030, 4, 30))),
        ]

    def test_row_without_continuation_lines(self, tmp_path: Path):
        pages = hkd_only(
            row("05-APR-2030", "利息 INTEREST", "HKD", dep="0.63", bal="149.32"),
            close("HKD", "149.32"),
        )
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, totals=("149.32", "0.00")))

        assert [t.description for t in txns] == ["利息 INTEREST"]

    def test_page_break_inside_a_block(self, tmp_path: Path):
        pages = [
            first_page(
                bf("HKD", "148.69"),
                row(
                    "05-APR-2030",
                    "轉賬提取 TRANSFER WITHDRAWAL 000000001",
                    "HKD",
                    wd="28.83",
                    bal="119.86",
                ),
                cont("TO PAYEE E"),
                CONTINUED_INTO,
            ),
            next_page(
                row("06-APR-2030", "利息 INTEREST", "HKD", dep="0.63", bal="120.49"),
                cont("INTEREST POSTING"),
                close("HKD", "120.49"),
            ),
            [TITLE, OTHERS],
        ]
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, totals=("120.49", "0.00")))

        assert [(t.date, t.amount, t.description) for t in txns] == [
            (
                date(2030, 4, 5),
                Decimal("28.83"),
                "轉賬提取 TRANSFER WITHDRAWAL 000000001 TO PAYEE E",
            ),
            (date(2030, 4, 6), Decimal("-0.63"), "利息 INTEREST INTEREST POSTING"),
        ]

    def test_section_ends_on_a_page_without_title(self, tmp_path: Path):
        pages = [first_page(*quiet("HKD", "6.00")), [[Put(36.9, "OTHER CONTENT", 11)]]]
        assert (
            parse(write_pdf(tmp_path / "s.pdf", pages, totals=("6.00", "0.00"))) == []
        )

    def test_fcy_total_within_rounding(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", totals=("2,425.28", "3,084.49"))
        assert len(parse(path)) == 8

    def test_page_break_between_a_row_and_its_description_line(self, tmp_path: Path):
        pages = [
            first_page(
                bf("HKD", "3.00"),
                row("05-APR-2030", "利息 INTEREST", "HKD", dep="2.00", bal="5.00"),
                CONTINUED_INTO,
            ),
            next_page(cont("INTEREST POSTING"), close("HKD", "5.00")),
            [TITLE, OTHERS],
        ]
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, totals=("5.00", "0.00")))

        assert [t.description for t in txns] == ["利息 INTEREST INTEREST POSTING"]

    def test_fcy_total_sums_every_account(self, tmp_path: Path):
        pages = section(
            *quiet("USD", "4.00", "30.81"),
            *quiet("HKD", "6.00"),
            *table_header(OTHER_ACCOUNT),
            *quiet("USD", "3.00", "21.48"),
            *quiet("HKD", "9.53"),
        )
        path = write_pdf(tmp_path / "s.pdf", pages, totals=("15.53", "52.29"))

        assert parse(path) == []

    def test_second_account_keyed_by_its_own_number(self, tmp_path: Path):
        pages = section(
            *quiet("HKD", "6.00"),
            *table_header(OTHER_ACCOUNT),
            bf("HKD", "10.27"),
            row("05-APR-2030", "利息 INTEREST", "HKD", dep="2.00", bal="12.27"),
            close("HKD", "12.27"),
        )
        txns = parse(write_pdf(tmp_path / "s.pdf", pages, totals=("18.27", "0.00")))

        assert [(t.card_last4, t.currency, t.amount) for t in txns] == [("0800", "HKD", Decimal("-2.00"))]  # fmt: skip


CNY_BF = bf("CNY", "37.55")
CNY_ROW = row("05-APR-2030", "利息 INTEREST", "CNY", dep="3.00", bal="40.55")


class TestErrors:
    @pytest.mark.parametrize(
        ("pages", "kwargs", "message"),
        [
            (None, {"cover_dates": ()}, "expected one 截至 As of date"),
            (None, {"cover_dates": (STATEMENT_DATE, STATEMENT_DATE)}, "expected one 截至 As of date"),
            (None, {"cover_dates": ("31-FEB-2030",)}, "unreadable statement date"),
            (None, {"header_date": None}, "no 結單日期 Statement as of date"),
            (None, {"header_date": "29-APR-2030"}, "disagree with the cover"),
            (None, {"page_numbers": False}, "no page number above the section title"),
            ([], {}, "no 戶口總覽及交易詳情 Summary & Transaction History section"),
            ([first_page(*quiet("HKD", "2,425.28"))], {"trailing": False}, "section never ends"),
            ([[TITLE, OTHERS]], {}, "no account"),
            ([[TITLE, *table_header(), *quiet("HKD")], [TITLE, OTHERS]], {}, "no 現金 Cash part"),
            ([first_page(*quiet("HKD")), [TITLE, CASH]], {}, "現金 Cash part out of place"),
            ([[TITLE, [Put(36.9, "定期存款", 11), Put(81.8, "Time Deposit", 11)]]], {}, "unsupported section"),
            ([[TITLE, CASH, heading(product="定期存款 Time Deposit Account"), SUBTITLE]], {}, "unsupported account"),
            ([[TITLE, CASH, heading(), HEADER_ZH]], {}, "not followed by 交易詳情 Transaction History"),
            ([[TITLE, CASH, heading(), SUBTITLE, HEADER_EN]], {}, "unreadable column header"),
            ([[TITLE, CASH, heading(), SUBTITLE, HEADER_ZH, HEADER_EN[:-1]]], {}, "unreadable column header"),
            ([first_page(*quiet("HKD")), [TITLE, *quiet("USD")]], {}, "line before the column header"),
            ([first_page(*quiet("HKD", "6.00"), *table_header("000-000-000010600"), *quiet("USD"))], {}, "two account numbers end in 0600"),
            ([first_page(bf("HKD", "6.00"), *table_header(OTHER_ACCOUNT))], {}, "account heading inside an open block"),
            (section(CNY_BF, CNY_ROW, [Put(200, "STRAY TEXT")]), {}, "unexpected line"),
            (section(CNY_BF, row("05-APR-2030", "利息 INTEREST", None, dep="3.00", bal="40.55")), {}, "dated line without a currency"),
            (section(CNY_BF, row("05-APR-2030", "利息 INTEREST", "USD", dep="3.00", bal="40.55")), {}, "USD row in the CNY block"),
            (section(CNY_BF, close("USD", "37.55")), {}, "USD row in the CNY block"),
            (section(CNY_BF, row("05-APR-2030", "利息 INTEREST", "CNY", dep="3.00")), {}, "row prints no balance"),
            (section(CNY_BF, *quiet("USD")), {}, "brought-forward row before the CNY block closed"),
            (section(CNY_BF, close("CNY", "37.55"), *quiet("USD")), {}, "HKD-equivalent line missing"),
            (section(CNY_BF, close("CNY", "37.55"), OTHERS), {}, "HKD-equivalent line missing"),
            ([first_page(CNY_BF, close("CNY", "37.55")), [[Put(36.9, "OTHER CONTENT", 11)]]], {}, "section ends before an HKD-equivalent line"),
            (section(CNY_BF, close("CNY", "37.55"), CONTINUED_INTO), {}, "HKD-equivalent line missing"),
            (section(*quiet("HKD"), eq("0.00")), {}, "misplaced HKD-equivalent line"),
            (section(CNY_BF, close("CNY", "37.55"), eq("0.00", "CNY")), {}, "malformed HKD-equivalent line"),
            (section(CNY_BF, close("CNY", "37.55"), [Put(305.8, "HKD"), Put(410.3, "4.00", right=True)]), {}, "malformed HKD-equivalent line"),
            (section(CNY_BF, close("CNY", "37.55"), [Put(250, "X"), *eq("4.00")]), {}, "malformed HKD-equivalent line"),
            (section(CNY_BF, CNY_ROW, [Put(102.1, "x"), Put(410.3, "4.00", right=True)]), {}, "amounts on an undated line"),
            (section(CNY_BF, cont("FRN20300403PAYC0000000000")), {}, "unexpected line"),
            (section(bf("HKD", "0.00"), row("05-APR-2030", "利息 INTEREST", "HKD", dep="2.00", bal="2.00"), close("HKD", "2.00"), CNY_BF, cont("x")), {}, "0600 CNY, page 3, line at y=197.1: undated line before the first row"),
            (section(CNY_BF, CNY_ROW, close("CNY", "40.55"), eq("4.00"), cont("x")), {}, "0600 CNY, page 3, line at y=197.1: line after the closing row of 2030-04-30"),
            ([[TITLE, CASH, *table_header(), CONTINUED_FROM, *quiet("HKD")], [TITLE, OTHERS]], {}, "unexpected line"),
            (section(*quiet("HKD"), *table_header(OTHER_ACCOUNT), CONTINUED_FROM, *quiet("HKD")), {}, "unexpected line"),
            ([first_page(CNY_BF, close("CNY", "37.55"), CONTINUED_INTO), next_page(eq("4.00")), [TITLE, OTHERS]], {}, "HKD-equivalent line missing"),
            ([first_page(bf("HKD", "3.00"), CONTINUED_INTO), next_page(close("HKD", "3.00"), number=OTHER_ACCOUNT), [TITLE, OTHERS]], {}, "account heading inside an open block"),
            ([first_page(bf("HKD", "3.00"), CONTINUED_INTO), [TITLE, CONTINUED_FROM, close("HKD", "3.00")], [TITLE, OTHERS]], {}, "line before the column header"),
            (section(CNY_BF, CNY_ROW, close("CNY", "43.01")), {}, "0600 CNY, page 3, line at y=175.1: closing balance of 2030-04-30 differs"),
            (section(CNY_BF, row("05-APR-2030", "利息 INTEREST", "CNY", dep="3.00", bal="43.55")), {}, "CNY, page 3, line at y=164.1: balance printed after row 1 (2030-04-05) differs"),
            (section(CNY_BF, row("31-FEB-2030", "利息 INTEREST", "CNY", dep="3.00", bal="40.55")), {}, "unreadable date"),
            (section(CNY_BF, [*CNY_ROW[:-1], Put(340, "X"), CNY_ROW[-1]]), {}, "text in the currency column"),
            (section(CNY_BF, [*CNY_ROW, Put(308.0, "HKD", 7.5)]), {}, "two currencies on one line"),
            ([first_page(*quiet("HKD"), CONTINUED_INTO, [Put(102.1, "late")])], {}, "line after the continued-into marker"),
            ([first_page(bf("HKD", "0.00")), [[Put(36.9, "OTHER CONTENT", 11)]]], {}, "section ends inside the HKD block"),
            (section(*quiet("AUD"), *quiet("HKD")[:1], close("HKD", "0.00", "29-APR-2030")), {}, "closing date 2030-04-29 differs from the statement date 2030-04-30"),
            (section(*quiet("AUD"), bf("HKD", "0.00", "02-APR-2030"), close("HKD", "0.00")), {}, "different dates"),
            (section(bf("HKD", "0.00"), close("HKD", "0.00", "29-APR-2030")), {}, "closing date 2030-04-29 differs from the statement date 2030-04-30; such a statement has not been seen"),
            (section(bf("HKD", "0.00"), close("HKD", "0.00", "01-MAY-2030")), {}, "closing date 2030-05-01 differs from the statement date 2030-04-30"),
            (section(bf("HKD", "0.00"), row("31-MAR-2030", "利息 INTEREST", "HKD", dep="2.00", bal="2.00"), close("HKD", "2.00")), {"totals": ("2.00", "0.00")}, "outside the period"),
            (None, {"totals": ("2,425.29", "3,084.47")}, "overview HKD Deposits total differs from the closing balances of the HKD blocks"),
            (None, {"totals": ("2,425.28", "3,083.90")}, "overview FCY Deposits total differs from the HKD equivalents of the foreign-currency blocks"),
            (None, {"totals": (None, "3,084.47")}, "expected one HKD Deposits total"),
            (None, {"totals": ("2,425.28", None)}, "expected one FCY Deposits total"),
        ],
    )  # fmt: skip
    def test_raises_naming_file(self, tmp_path: Path, pages, kwargs, message: str):
        kwargs = {"totals": ("0.00", "0.00"), **kwargs} if pages is not None else kwargs
        path = write_pdf(tmp_path / "s.pdf", pages, **kwargs)
        with pytest.raises(ValueError, match=re.escape(str(path))) as error:
            parse(path)
        assert message in str(error.value)
        assert not AMOUNT_RE.search(str(error.value))
        assert not ACCOUNT_NUMBER_RE.search(str(error.value))

    @pytest.mark.parametrize(
        ("lines", "message"),
        [
            ([bf("HKD", "0.00"), row("05-APR-2030", "利息 INTEREST", "HKD", dep="2.00", bal="2.00"), close("HKD", "2.00"), cont("TEXT OUTSIDE A ROW")], "HKD, page 3, line at y=[\\d.]+: line after the closing row of 2030-04-30"),
            ([bf("HKD", "0.00"), row("05-APR-2030", "利息 INTEREST", "HKD", dep="2.00", bal="2.00"), close("HKD", "2.00"), bf("USD", "0.00"), cont("TEXT OUTSIDE A ROW")], "USD, page 3, line at y=[\\d.]+: undated line before the first row"),
        ],
        ids=["after a closing row", "after a brought-forward row"],
    )  # fmt: skip
    def test_stray_description_line_not_quoted(self, tmp_path: Path, lines, message):
        path = write_pdf(tmp_path / "s.pdf", section(*lines), totals=("2.00", "0.00"))
        with pytest.raises(ValueError, match=message) as error:
            parse(path)
        assert "TEXT OUTSIDE A ROW" not in str(error.value)

    @pytest.mark.parametrize(
        ("lines", "message"),
        [
            ([CNY_BF, row("05-APR-2030", TOKEN, "CNY", dep="3.00", bal="43.55")], "0600 CNY, page 3, line at y=164.1: balance printed after row 1 (2030-04-05) differs from the balance the rows add up to"),
            ([CNY_BF, row("05-APR-2030", TOKEN, "CNY", dep="3.00", wd="3.00", bal="40.55")], "0600 CNY, page 3, line at y=164.1: row 1 (2030-04-05) needs exactly one of deposit and withdrawal"),
            ([CNY_BF, CNY_ROW, [Put(102.1, TOKEN), Put(420.0, TOKEN)]], "page 3, line at y=175.1: the cell at x=420.0 is not an amount of any column"),
            ([CNY_BF, CNY_ROW, [Put(102.1, TOKEN), Put(410.3, "4.00", right=True)]], "0600 CNY, page 3, line at y=175.1: amounts on an undated line after row 1 (2030-04-05)"),
        ],
    )  # fmt: skip
    def test_shared_messages_quote_no_line_text(self, tmp_path: Path, lines, message):
        path = write_pdf(tmp_path / "s.pdf", section(*lines), totals=("0.00", "0.00"))
        with pytest.raises(ValueError, match=re.escape(str(path))) as error:
            parse(path)
        assert str(error.value).removeprefix(f"{path}: ") == message
        assert TOKEN not in str(error.value)
        assert not ACCOUNT_NUMBER_RE.search(str(error.value))

    def test_overview_total_printed_twice(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf")
        doc = fitz.open(path)
        doc[1].insert_text((36.9, 300), "港幣存款", fontname="china-t", fontsize=8)
        doc[1].insert_text((74.2, 300), "HKD Deposits", fontname="helv", fontsize=8)
        doc[1].insert_text((560, 300), "2,425.28", fontname="helv", fontsize=8)
        doc.saveIncr()
        doc.close()
        with pytest.raises(ValueError, match="expected one HKD Deposits total"):
            parse(path)


USD_BF = bf("USD", "6.00")
USD_ROW = row("05-APR-2030", "利息 INTEREST", "USD", dep="3.00", bal="9.00")
NO_CUR_ROW = row("05-APR-2030", "利息 INTEREST", None, dep="3.00", bal="9.00")
USD_DONE = [close("USD", "9.00"), eq("72.05")]


class TestTableLineKinds:
    """Every combination of dated / undated, currency printed or not, and an
    HKD-equivalent line pending after a foreign closing row or not."""

    @pytest.mark.parametrize(
        ("lines", "message"),
        [
            ([USD_BF, close("USD", "6.00"), bf("HKD", "0.00")], "HKD-equivalent line missing"),
            ([USD_BF, USD_ROW, *USD_DONE], None),
            ([USD_BF, close("USD", "6.00"), NO_CUR_ROW], "HKD-equivalent line missing"),
            ([USD_BF, NO_CUR_ROW], "dated line without a currency"),
            ([USD_BF, close("USD", "6.00"), eq("72.05")], None),
            ([USD_BF, USD_ROW, eq("72.05")], "misplaced HKD-equivalent line"),
            ([USD_BF, close("USD", "6.00"), cont("x")], "HKD-equivalent line missing"),
            ([USD_BF, USD_ROW, cont("x"), *USD_DONE], None),
        ],
        ids=[
            "dated, currency, pending",
            "dated, currency, not pending",
            "dated, no currency, pending",
            "dated, no currency, not pending",
            "undated, currency, pending",
            "undated, currency, not pending",
            "undated, no currency, pending",
            "undated, no currency, not pending",
        ],
    )  # fmt: skip
    def test_line_kind(self, tmp_path: Path, lines, message):
        path = write_pdf(tmp_path / "s.pdf", section(*lines), totals=("0.00", "72.05"))
        if message is None:
            assert len(parse(path)) == (1 if USD_ROW in lines else 0)
        else:
            with pytest.raises(ValueError, match=message):
                parse(path)


class TestCoverage:
    def test_one_coverage_for_the_account(self, tmp_path: Path):
        provider = DBSHKDebitProvider()
        path = write_pdf(tmp_path / "s.pdf")
        txns = provider.parse(path)

        assert [
            (c.account, c.start, c.end, len(c.rows), c.source)
            for c in provider.coverage(path, txns)
        ] == [("0600", date(2030, 4, 1), date(2030, 4, 30), 8, "statement")]

    def test_quiet_statement_still_covers(self, tmp_path: Path):
        pages = section(*quiet("AUD"), *quiet("HKD", "6.00"))
        provider = DBSHKDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", pages, totals=("6.00", "0.00"))

        assert [(c.account, len(c.rows)) for c in provider.coverage(path, provider.parse(path))] == [("0600", 0)]  # fmt: skip

    def test_two_accounts(self, tmp_path: Path):
        pages = section(
            *quiet("HKD", "6.00"), *table_header(OTHER_ACCOUNT), *quiet("HKD", "9.53")
        )
        provider = DBSHKDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", pages, totals=("15.53", "0.00"))

        assert [c.account for c in provider.coverage(path, provider.parse(path))] == ["0600", "0800"]  # fmt: skip

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            DBSHKDebitProvider().coverage(tmp_path / "s.pdf", [])

    def test_overlapping_copy_dropped(self, tmp_path: Path):
        first = write_pdf(tmp_path / "a.pdf")
        second = write_pdf(tmp_path / "b.pdf")

        selection, kept = select_coverage(DBSHKDebitProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 8
        assert len(selection.adopted) == 1
