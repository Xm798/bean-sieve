"""Tests for the ICBC (Asia) integrated account statement provider.

All sample data is synthetic: dates in 2030, invented amounts, placeholder
names, zero-patterned account and customer numbers.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.providers import PROVIDERS, auto_detect_provider, get_provider
from bean_sieve.providers._pdf import cell_lines, pdf_cells
from bean_sieve.providers.banks.debit.icbcasia import ICBCAsiaDebitProvider
from tests.helpers import AMOUNT_RE, select_coverage

ACCOUNT_NUMBER = "000-000-00000-0"
CUSTOMER_NUMBER = "000000000000000"
# Stands for a counterparty or card number printed in a description.
TOKEN = "PAYEE-TOKEN-7Q"
STATEMENT_DATE = "2030/07/23"
OPENING_DATE = "2030/06/24"
FRN = "FRN20300709PAYC0000000000005"
MARGIN_STRING = f"0-0+-E-N-000-{CUSTOMER_NUMBER}"
MARKERS = ("中國工商銀行（亞洲）有限公司", "户口摘要", "结单日期")


@dataclass(frozen=True)
class Put:
    x: float
    text: str
    right: bool = False
    size: float = 8.0


Line = list[Put]
Page = list[Line]


def header(number: int, total: int = 2, day: str = STATEMENT_DATE) -> Line:
    return [
        Put(56.7, "客户号码"), Put(170.1, CUSTOMER_NUMBER), Put(353.8, "结单日期"),
        Put(389.8, day), Put(521.7, "页数"), Put(541.7, str(number)),
        Put(549.7, "of"), Put(560.4, str(total)),
    ]  # fmt: skip


BANK: list[Line] = [
    [Put(368.5, "中國工商銀行（亞洲）有限公司", size=7.0)],
    [Put(368.5, "BANK ADDRESS LINE", size=6.5)],
    [Put(368.5, "www.icbcasia.com", size=6.5)],
]
FRONT: list[Line] = [
    [Put(56.7, "CUSTOMER NAME")],
    [Put(56.7, "ADDRESS LINE 1")],
    [Put(56.7, "户口摘要")],
    [Put(56.7, "综合理财户口")],
    [Put(56.7, "外幣儲蓄")],
]
SECTION: list[Line] = [[Put(56.7, "户口进支")], [Put(56.7, "综合理财户口")]]
COLUMNS: Line = [
    Put(77.3, "日期"), Put(173.1, "摘要"), Put(251.1, "货币"), Put(308.7, "支出"),
    Put(401.0, "存入"), Put(493.4, "结余"), Put(553.6, "注"),
]  # fmt: skip
ACCOUNT: Line = [Put(59.5, "綜合賬戶        账户号码："), Put(163.5, ACCOUNT_NUMBER)]
END: list[Line] = [
    [Put(56.7, "备注：")],
    [Put(79.4, "DR"), Put(94.5, "-"), Put(97.4, "负结余")],
]
FORM: Page = [
    [Put(29.2, "更改地址通知书", size=12.0)],
    [Put(29.2, "请填妥下列表格并寄回", size=10.0)],
    [Put(242.6, "存户核对收支项目对账表", size=10.0)],
    [Put(28.5, "各种交易代码：", size=12.0)],
    [Put(31.3, "IND", size=10.0), Put(92.3, "利息存入", size=10.0)],
]


def heading(name: str) -> Line:
    return [Put(59.5, name)]


def row(day: str, text: str, currency: str, dep: str = "", wd: str = "", bal: str = "") -> Line:  # fmt: skip
    cells = [Put(68.0, day)]
    x = 114.0
    for word in text.split(" "):
        cells.append(Put(x, word))
        x += 40
    cells.append(Put(251.1, currency))
    for x1, amount in ((360.6, wd), (451.7, dep), (545.4, bal)):
        if amount:
            cells.append(Put(x1, amount, right=True))
    return cells


def bf(currency: str, balance: str, day: str = OPENING_DATE, label: str = "承上结余") -> Line:  # fmt: skip
    return row(day, label, currency, bal=balance)


def close(currency: str, balance: str, day: str = STATEMENT_DATE) -> Line:
    return row(day, "户口结余", currency, bal=balance)


def ref(text: str = f"({FRN})") -> Line:
    return [Put(114.0, text)]


def totals(wd: str, dep: str) -> Line:
    return [Put(114.0, "进支摘要"), Put(360.6, wd, right=True), Put(451.7, dep, right=True)]  # fmt: skip


def quiet(name: str, currency: str, balance: str = "0.00") -> list[Line]:
    return [heading(name), bf(currency, balance), close(currency, balance)]


CNY_ROWS: list[Line] = [
    heading("人民幣儲蓄"),
    bf("CNY", "4,182.56"),
    row("2030/07/09", "FPS Transfer", "CNY", dep="905.43", bal="5,087.99"),
    ref(),
    row("2030/07/20", "利息存入", "CNY", dep="2.37", bal="5,090.36"),
    close("CNY", "5,090.36"),
]
TOTALS = totals("0.00", "907.80")


def statement(number: int, body: list[Line], total: int = 2, day: str = STATEMENT_DATE) -> Page:  # fmt: skip
    return [*BANK, header(number, total, day), *body]


def first_page(*after: Line) -> Page:
    return statement(1, [
        *FRONT, *SECTION, COLUMNS, ACCOUNT,
        *quiet("港元往來", "HKD"),
        heading("港元儲蓄"), bf("HKD", "65.26"),
        *after,
    ])  # fmt: skip


def second_page(*body: Line) -> Page:
    return statement(2, [COLUMNS, *body])


def default_pages() -> list[Page]:
    return [
        first_page(),
        FORM,
        second_page(
            close("HKD", "65.26"),
            *quiet("美元往來", "USD"),
            *quiet("人民幣往來", "CNY"),
            *CNY_ROWS,
            TOTALS,
            *END,
        ),
        [],
    ]


def with_cny(*lines: Line, tail: list[Line] | None = None) -> list[Page]:
    """The default statement with the 人民幣儲蓄 block and what follows replaced."""
    return [
        first_page(),
        FORM,
        second_page(close("HKD", "65.26"), *lines, *(END if tail is None else tail)),
        [],
    ]


def in_cny(*lines: Line) -> list[Page]:
    """The default statement with ``lines`` under the 人民幣儲蓄 heading."""
    return with_cny(heading("人民幣儲蓄"), *lines)


def _font(text: str) -> str:
    return "helv" if text.isascii() else "china-s"


def write_pdf(path: Path, pages: list[Page], *, margin_string: bool = True) -> Path:
    """Draw each page's lines 12 pt apart; statement pages get a vertical margin string."""
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page(width=595.28, height=841.89)
        for i, line in enumerate(lines):
            top = 28.4 + 12 * i
            for cell in line:
                x = cell.x
                if cell.right:
                    x -= fitz.get_text_length(cell.text, fontname=_font(cell.text), fontsize=cell.size)  # fmt: skip
                page.insert_text((x, top + cell.size), cell.text, fontname=_font(cell.text), fontsize=cell.size)  # fmt: skip
        if margin_string and any(line and line[0].text == "客户号码" for line in lines):
            # Rises from y 299.3 to a top level with the 15th line, the first
            # brought-forward row of the default statement.
            page.insert_text((585, 299.3), MARGIN_STRING, fontname="helv", fontsize=7, rotate=90)  # fmt: skip
    doc.save(path)
    doc.close()
    return path


def parse(path: Path):
    return ICBCAsiaDebitProvider().parse(path)


def _one_page(path: Path, *texts: str) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    for i, text in enumerate(texts):
        page.insert_text((50, 60 + 20 * i), text, fontname=_font(text), fontsize=9)
    doc.save(path)
    doc.close()
    return path


class TestDetection:
    def test_registration(self):
        provider = get_provider("icbcasia_debit")
        assert isinstance(provider, ICBCAsiaDebitProvider)
        assert provider.supported_formats == [".pdf"]
        assert provider.filename_keywords == []

    def test_only_this_provider_claims_the_statement(self, tmp_path: Path):
        path = write_pdf(tmp_path / "2030-07_ICBC_statement.pdf", default_pages())

        assert [pid for pid, cls in PROVIDERS.items() if cls.can_handle(path)] == [
            "icbcasia_debit"
        ]
        detected = auto_detect_provider(path)
        assert detected is not None and detected.provider_id == "icbcasia_debit"

    @pytest.mark.parametrize("missing", MARKERS)
    def test_requires_all_three_markers(self, tmp_path: Path, missing: str):
        markers = [m for m in MARKERS if m != missing]
        assert not ICBCAsiaDebitProvider.can_handle(_one_page(tmp_path / "s.pdf", *markers))  # fmt: skip

    @pytest.mark.parametrize(
        "texts",
        [
            ("中国工商银行借记账户历史明细（电子版）", "户口摘要", "结单日期"),
            ("中国工商银行信用卡历史明细", "结单日期"),
            ("信用卡对账单（补）", "ICBC Peony Card Bank Statement"),
            ("綜合月結單", "www.bochk.com", "月結單日期"),
        ],
        ids=["icbc debit history", "icbc credit history", "icbc credit statement", "bochk"],
    )  # fmt: skip
    def test_other_statements_not_claimed(self, tmp_path: Path, texts):
        path = _one_page(tmp_path / "ICBC_statement.pdf", *texts)
        assert not ICBCAsiaDebitProvider.can_handle(path)

    def test_unreadable_file_not_claimed(self, tmp_path: Path):
        path = tmp_path / "s.pdf"
        path.write_bytes(b"not a pdf")
        assert not ICBCAsiaDebitProvider.can_handle(path)


class TestParse:
    def test_rows(self, tmp_path: Path):
        txns = parse(write_pdf(tmp_path / "s.pdf", default_pages()))

        assert [
            (t.date, t.card_last4, t.currency, t.amount, t.description,
             t.metadata["balance"], t.metadata.get("reference"))
            for t in txns
        ] == [
            (date(2030, 7, 9), "0000-人民幣儲蓄", "CNY", Decimal("-905.43"), "FPS Transfer", "5087.99", FRN),
            (date(2030, 7, 20), "0000-人民幣儲蓄", "CNY", Decimal("-2.37"), "利息存入", "5090.36", None),
        ]  # fmt: skip

    def test_row_bookkeeping_fields(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = parse(path)

        assert [t.source_line for t in txns] == [1, 2]
        assert {t.source_file for t in txns} == {path}
        assert {t.provider for t in txns} == {"icbcasia_debit"}
        assert {t.statement_period for t in txns} == {(date(2030, 6, 24), date(2030, 7, 23))}  # fmt: skip
        assert all(
            t.post_date is None and t.time is None and t.order_id is None and t.payee is None
            for t in txns
        )  # fmt: skip

    def test_rows_in_several_blocks_in_print_order(self, tmp_path: Path):
        pages = with_cny(
            heading("美元往來"), bf("USD", "0.00"),
            row("2030/07/01", "利息存入", "USD", dep="0.62", bal="0.62"),
            close("USD", "0.62"),
            *CNY_ROWS, totals("0.00", "908.42"),
        )  # fmt: skip

        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [(t.card_last4, t.currency, t.amount) for t in txns] == [
            ("0000-美元往來", "USD", Decimal("-0.62")),
            ("0000-人民幣儲蓄", "CNY", Decimal("-905.43")),
            ("0000-人民幣儲蓄", "CNY", Decimal("-2.37")),
        ]

    def test_quiet_statement(self, tmp_path: Path):
        pages = with_cny(*quiet("人民幣儲蓄", "CNY", "4,182.56"))
        assert parse(write_pdf(tmp_path / "s.pdf", pages)) == []

    def test_account_opening_statement(self, tmp_path: Path):
        def block(name: str, currency: str) -> list[Line]:
            return [heading(name), bf(currency, "0.00", "2030/06/11", "新開戶"), close(currency, "0.00", "2030/06/23")]  # fmt: skip

        pages = [
            statement(1, [
                *FRONT, *SECTION, COLUMNS, ACCOUNT,
                *block("港元往來", "HKD"), *block("港元儲蓄", "HKD"),
            ], day="2030/06/23"),
            FORM,
            statement(2, [
                COLUMNS,
                *block("美元往來", "USD"), *block("人民幣往來", "CNY"), *block("人民幣儲蓄", "CNY"),
                *END,
            ], day="2030/06/23"),
            [],
        ]  # fmt: skip
        provider = ICBCAsiaDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", pages)

        assert provider.parse(path) == []
        assert [(c.account, c.start, c.end) for c in provider.coverage(path, [])] == [
            (f"0000-{name}", date(2030, 6, 11), date(2030, 6, 23))
            for name in ("港元往來", "港元儲蓄", "美元往來", "人民幣往來", "人民幣儲蓄")
        ]

    def test_section_ends_on_the_first_page(self, tmp_path: Path):
        pages = [
            statement(1, [*FRONT, *SECTION, COLUMNS, ACCOUNT, *CNY_ROWS, TOTALS, *END]),
            statement(2, [[Put(56.7, "placeholder disclaimer")]]),
        ]
        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 2

    def test_section_starts_on_a_later_page(self, tmp_path: Path):
        pages = [
            statement(1, FRONT),
            statement(2, [*SECTION, COLUMNS, ACCOUNT, *CNY_ROWS, TOTALS, *END]),
        ]
        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 2

    def test_form_and_empty_pages_anywhere(self, tmp_path: Path):
        pages = default_pages()
        reordered = [[], FORM, pages[0], pages[2]]
        assert len(parse(write_pdf(tmp_path / "s.pdf", reordered))) == 2
        assert len(parse(write_pdf(tmp_path / "t.pdf", [pages[0], pages[2]]))) == 2

    def test_reads_past_the_vertical_margin_string(self, tmp_path: Path):
        path = write_pdf(tmp_path / "s.pdf", default_pages())

        # Read with rotated text, the string would join a brought-forward row.
        merged = [line for line in cell_lines(pdf_cells(path)[0]) if line[-1].text == MARGIN_STRING]  # fmt: skip
        assert [c.text for c in merged[0]][1] == "承上结余"
        assert len(parse(path)) == 2


def _section(*lines: Line) -> list[Page]:
    return [statement(1, [*FRONT, *lines]), statement(2, [])]


DEPOSIT = row("2030/07/09", "FPS Transfer", "CNY", dep="905.43", bal="5,087.99")


class TestErrors:
    @pytest.mark.parametrize(
        ("pages", "message"),
        [
            (lambda: [[[Put(56.7, "placeholder page")]]], "page 1: unrecognised page"),
            (lambda: [FORM[1:]], "page 1: unrecognised page"),
            (lambda: [[]], "no statement page"),
            (lambda: [first_page(), FORM, statement(2, [COLUMNS], day="2030/07/24")], "page 3: 结单日期 2030-07-24 differs"),
            (lambda: [first_page(), statement(2, [COLUMNS], total=3)], "page total 3 differs"),
            (lambda: [first_page(), statement(3, [COLUMNS])], "statement page 3 printed where page 2"),
            (lambda: [statement(1, [], total=3)], "longer than 2 pages"),
            (lambda: [statement(1, [*FRONT, *SECTION, COLUMNS, ACCOUNT, *CNY_ROWS, TOTALS, *END])], "1 statement pages, the header prints 2"),
            (lambda: [statement(1, FRONT), statement(2, FRONT)], "no 户口进支 section"),
            (lambda: [statement(1, FRONT), statement(2, [*SECTION, COLUMNS, ACCOUNT, *CNY_ROWS, TOTALS])], "section never ends"),
            (lambda: [statement(1, FRONT), statement(2, [*SECTION, COLUMNS, ACCOUNT, *CNY_ROWS])], "section never ends"),
            (lambda: _section([Put(56.7, "户口进支")], [Put(56.7, "定期存款户口")]), "unsupported product"),
            (lambda: _section([Put(56.7, "户口进支")], COLUMNS), "no product heading"),
            (lambda: _section(*SECTION, ACCOUNT), "column header missing"),
            (lambda: _section(*SECTION, COLUMNS[:-1]), "column header missing"),
            (lambda: _section(*SECTION, COLUMNS, heading("港元往來")), "account line missing"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, ACCOUNT), "second integrated account"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, *quiet("港元往來", "HKD"), COLUMNS), "column header repeated"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, heading("外幣儲蓄")), "unsupported sub-account"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, *quiet("港元往來", "HKD"), *quiet("港元往來", "HKD")), "港元往來 printed twice"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, bf("HKD", "0.00")), "unexpected line outside a sub-account"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, *quiet("港元往來", "HKD"), bf("HKD", "0.00")), "unexpected line outside a sub-account"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, heading("港元往來"), bf("HKD", "0.00"), heading("港元儲蓄")), "heading before the 户口结余 row of 港元往來"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, heading("港元往來"), bf("HKD", "0.00"), *END), "备注： before the last 户口结余 row"),
            (lambda: _section(*SECTION, COLUMNS, ACCOUNT, *END), "备注： before the last 户口结余 row"),
            # Continuation pages.
            (lambda: [first_page(), FORM, statement(2, [close("HKD", "65.26")])], "page 3: continuation page does not start with the column header"),
            (lambda: [first_page(), statement(2, [])], "continuation page does not start"),
            (lambda: [statement(1, [*FRONT, *SECTION]), statement(2, [COLUMNS, ACCOUNT])], "breaks across pages at a place not seen"),
            (lambda: [statement(1, [*FRONT, *SECTION, COLUMNS, ACCOUNT]), statement(2, [COLUMNS, *quiet("港元往來", "HKD"), *END])], "breaks across pages at a place not seen"),
            (lambda: [statement(1, [*FRONT, *SECTION, COLUMNS, ACCOUNT, *CNY_ROWS, TOTALS]), statement(2, [COLUMNS, *END])], "breaks across pages"),
            (lambda: [first_page(row("2030/07/09", "FPS Transfer", "HKD", dep="3.00", bal="68.26")), second_page(ref(), close("HKD", "68.26"), *quiet("人民幣儲蓄", "CNY"), totals("0.00", "3.00"), *END)], "reference line not directly below a transaction row"),
            # Table lines.
            (lambda: in_cny(row("2030/06/24", "承上结余", "HKD", bal="0.00")), "line of 2030-06-24 in HKD, the sub-account is CNY"),
            (lambda: in_cny(bf("CNY", "3.00")[:2] + bf("CNY", "3.00")[3:]), "needs a description and a currency"),
            (lambda: in_cny([Put(68.0, "2030/06/24"), Put(251.1, "CNY"), Put(545.4, "3.00", right=True)]), "needs a description and a currency"),
            (lambda: in_cny([*bf("CNY", "3.00")[:2], Put(200.0, "CNY"), bf("CNY", "3.00")[3]]), "needs a description and a currency"),
            (lambda: in_cny(bf("CNY", "3.00", day="2030/06/31")), "unreadable date"),
            (lambda: in_cny(bf("CNY", "3.00", label="承上结余 X")), "unrecognised brought-forward row"),
            (lambda: in_cny(bf("CNY", "3.00", label="新開戶")), "brought-forward rows read both 承上结余 and 新開戶"),
            (lambda: in_cny(close("CNY", "0.00")), "人民幣儲蓄: no brought-forward row"),
            (lambda: in_cny(DEPOSIT), "人民幣儲蓄: no brought-forward row"),
            (lambda: in_cny(bf("CNY", "3.00"), row(STATEMENT_DATE, "户口结余 X", "CNY", bal="3.00")), "unrecognised closing row"),
            (lambda: in_cny(bf("CNY", "3.00"), close("CNY", "3.00", "2030/07/22")), "户口结余 dated 2030-07-22, the statement 2030-07-23"),
            (lambda: in_cny(bf("CNY", "3.00"), close("CNY", "3.51")), "0000-人民幣儲蓄 CNY, page 3, line at y=123.8: closing balance of 2030-07-23 differs"),
            (lambda: in_cny(bf("CNY", "4,182.56"), row("2030/07/09", "FPS Transfer", "CNY", wd="905.43", bal="3,277.13"), close("CNY", "3,277.13"), totals("905.43", "0.00")), "withdrawal rows have not been seen"),
            (lambda: in_cny(bf("CNY", "4,182.56"), row("2030/07/09", "FPS Transfer", "CNY", bal="4,182.56")), "prints no deposit"),
            (lambda: in_cny(bf("CNY", "4,182.56"), row("2030/07/09", "FPS Transfer", "CNY", dep="905.43")), "prints no balance"),
            (lambda: in_cny(bf("CNY", "4,182.56"), row("2030/07/09", "FPS Transfer", "CNY", dep="905.43", bal="5,088.02")), "balance printed after row 1 (2030-07-09) differs"),
            (lambda: in_cny(bf("CNY", "4,182.56"), DEPOSIT + [Put(553.6, "CR")]), "page 3, line at y=123.8: the cell at x=553.6 is not an amount of any column"),
            (lambda: in_cny(bf("CNY", "3.00") + [Put(560.0, "OD")]), "is not an amount"),
            (lambda: in_cny(bf("CNY", "4,182.56"), DEPOSIT, ref("FRN20300709PAYC0000000000005")), "人民幣儲蓄: unexpected line"),
            (lambda: in_cny(bf("CNY", "4,182.56"), DEPOSIT, [Put(114.0, "PAYEE A")]), "人民幣儲蓄: unexpected line"),
            (lambda: in_cny(bf("CNY", "4,182.56"), DEPOSIT, [Put(150.0, f"({FRN})")]), "人民幣儲蓄: unexpected line"),
            (lambda: in_cny(bf("CNY", "4,182.56"), DEPOSIT, [Put(114.0, "x"), Put(451.7, "3.00", right=True)]), "人民幣儲蓄: unexpected line"),
            (lambda: in_cny(bf("CNY", "4,182.56"), DEPOSIT, ref(), ref()), "reference line not directly below a transaction row"),
            (lambda: in_cny(bf("CNY", "4,182.56"), ref()), "reference line not directly below a transaction row"),
            # 进支摘要.
            (lambda: with_cny(*CNY_ROWS), "no 进支摘要 line on a statement with rows"),
            (lambda: with_cny(*quiet("人民幣儲蓄", "CNY"), totals("0.00", "0.00")), "进支摘要 printed on a statement without rows"),
            (lambda: with_cny(*CNY_ROWS, totals("0.00", "907.79")), "进支摘要 withdrawals and deposits differ from the totals of the rows"),
            (lambda: with_cny(*CNY_ROWS, totals("3.00", "907.80")), "进支摘要 withdrawals and deposits differ from the totals of the rows"),
            (lambda: with_cny(*CNY_ROWS, totals("0.00", "907.80")[:2]), "must print a withdrawal and a deposit total"),
            (lambda: with_cny(*CNY_ROWS, totals("0.00", "907.80") + [Put(545.4, "3.00", right=True)]), "must print a withdrawal and a deposit total"),
            (lambda: with_cny(*CNY_ROWS, totals("0.00", "907.80") + [Put(553.6, "CR")]), "page 3, line at y=172.4: the cell at x=553.6 is not an amount of any column"),
            (lambda: with_cny(*CNY_ROWS, TOTALS, TOTALS), "进支摘要 not followed by 备注："),
            (lambda: with_cny(*CNY_ROWS, TOTALS, *quiet("人民幣往來", "CNY")), "进支摘要 not followed by 备注："),
            (lambda: with_cny(*CNY_ROWS[:-1], TOTALS), "进支摘要 not directly after the last 户口结余 row"),
            (lambda: in_cny(bf("CNY", "4,182.56"), DEPOSIT, ref(), TOTALS), "进支摘要 not directly after the last 户口结余 row"),
            # Period.
            (lambda: in_cny(bf("CNY", "3.00", day="2030/06/25"), close("CNY", "3.00")), "brought-forward rows carry different dates"),
            (lambda: in_cny(bf("CNY", "4,182.56"), row("2030/06/23", "利息存入", "CNY", dep="2.37", bal="4,184.93"), close("CNY", "4,184.93"), totals("0.00", "2.37")), "outside the period"),
        ],
    )  # fmt: skip
    def test_raises_naming_file(self, tmp_path: Path, pages: Callable[[], list[Page]], message: str):  # fmt: skip
        path = write_pdf(tmp_path / "s.pdf", pages())
        with pytest.raises(ValueError, match=re.escape(str(path))) as error:
            parse(path)
        assert message in str(error.value)
        assert not AMOUNT_RE.search(str(error.value))
        text = str(error.value).replace(str(path), "")
        assert ACCOUNT_NUMBER not in text and CUSTOMER_NUMBER not in text
        assert "CUSTOMER NAME" not in text

    @pytest.mark.parametrize(
        ("pages", "message"),
        [
            (lambda: in_cny(bf("CNY", "4,182.56"), row("2030/07/09", f"FPS {TOKEN}", "CNY", dep="905.43", bal="5,088.99")), "0000-人民幣儲蓄 CNY, page 3, line at y=123.8: balance printed after row 1 (2030-07-09) differs from the balance the rows add up to"),
            (lambda: in_cny(bf("CNY", "4,182.56"), row("2030/07/09", f"FPS {TOKEN}", "CNY", dep="905.43", bal="5,087.99") + [Put(553.6, TOKEN)]), "page 3, line at y=123.8: the cell at x=553.6 is not an amount of any column"),
        ],
    )  # fmt: skip
    def test_shared_messages_quote_no_line_text(self, tmp_path: Path, pages: Callable[[], list[Page]], message: str):  # fmt: skip
        path = write_pdf(tmp_path / "s.pdf", pages())
        with pytest.raises(ValueError, match=re.escape(str(path))) as error:
            parse(path)
        text = str(error.value).removeprefix(f"{path}: ")
        assert text == message
        for private in (TOKEN, ACCOUNT_NUMBER, CUSTOMER_NUMBER, "CUSTOMER NAME"):
            assert private not in text


class TestCoverage:
    def test_one_coverage_per_sub_account(self, tmp_path: Path):
        provider = ICBCAsiaDebitProvider()
        path = write_pdf(tmp_path / "s.pdf", default_pages())
        txns = provider.parse(path)

        coverages = provider.coverage(path, txns)

        period = (date(2030, 6, 24), date(2030, 7, 23))
        assert [(c.account, c.start, c.end, len(c.rows), c.source) for c in coverages] == [
            ("0000-港元往來", *period, 0, "statement"),
            ("0000-港元儲蓄", *period, 0, "statement"),
            ("0000-美元往來", *period, 0, "statement"),
            ("0000-人民幣往來", *period, 0, "statement"),
            ("0000-人民幣儲蓄", *period, 2, "statement"),
        ]  # fmt: skip

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            ICBCAsiaDebitProvider().coverage(tmp_path / "s.pdf", [])

    def test_overlapping_copy_dropped(self, tmp_path: Path):
        first = write_pdf(tmp_path / "a.pdf", default_pages())
        second = write_pdf(tmp_path / "b.pdf", default_pages())

        selection, kept = select_coverage(ICBCAsiaDebitProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 2
        assert len(selection.adopted) == 5

    def test_consecutive_statements_abut(self, tmp_path: Path):
        def august(name: str, currency: str) -> list[Line]:
            return [heading(name), bf(currency, "0.00", "2030/07/24"), close(currency, "0.00", "2030/08/23")]  # fmt: skip

        names = (("港元往來", "HKD"), ("港元儲蓄", "HKD"), ("美元往來", "USD"), ("人民幣往來", "CNY"), ("人民幣儲蓄", "CNY"))  # fmt: skip
        later = [
            statement(1, [*FRONT, *SECTION, COLUMNS, ACCOUNT, *august(*names[0])], day="2030/08/23"),
            statement(2, [COLUMNS, *[line for n in names[1:] for line in august(*n)], *END], day="2030/08/23"),
        ]  # fmt: skip
        july = write_pdf(tmp_path / "a.pdf", default_pages())
        aug = write_pdf(tmp_path / "b.pdf", later)

        selection, kept = select_coverage(ICBCAsiaDebitProvider(), [july, aug])

        assert len(kept) == 2
        assert sorted(
            {(e.coverage.start, e.coverage.end) for e in selection.adopted}
        ) == [
            (date(2030, 6, 24), date(2030, 7, 23)),
            (date(2030, 7, 24), date(2030, 8, 23)),
        ]
        assert len(selection.adopted) == 10


def _two_sub_account_statement(path: Path) -> Path:
    """Deposits in 港元儲蓄 (page 1) and 人民幣儲蓄 (page 2)."""
    return write_pdf(path, [
        first_page(row("2030/07/05", "FPS Transfer", "HKD", dep="42.78", bal="108.04")),
        FORM,
        second_page(
            close("HKD", "108.04"),
            *quiet("美元往來", "USD"), *quiet("人民幣往來", "CNY"),
            *CNY_ROWS, totals("0.00", "950.58"), *END,
        ),
        [],
    ])  # fmt: skip


class TestReconcile:
    ACCOUNTS = {
        "0000-港元往來": "Assets:Bank:ICBCAsia:HKDCurrent",
        "0000-港元儲蓄": "Assets:Bank:ICBCAsia:HKDSavings",
        "0000-人民幣儲蓄": "Assets:Bank:ICBCAsia:CNYSavings",
    }
    LEDGER = """\
2030-01-01 open Assets:Bank:ICBCAsia:HKDCurrent HKD
2030-01-01 open Assets:Bank:ICBCAsia:HKDSavings HKD
2030-01-01 open Assets:Bank:ICBCAsia:CNYSavings CNY
2030-01-01 open Income:Transfer
2030-01-01 open Expenses:Misc

2030-07-05 * "payee-a" "hkd in"
  Assets:Bank:ICBCAsia:HKDSavings  42.78 HKD
  Income:Transfer

2030-07-09 * "payee-b" "cny in"
  Assets:Bank:ICBCAsia:CNYSavings  905.43 CNY
  Income:Transfer

2030-07-12 * "store-c" "not on the statement"
  Assets:Bank:ICBCAsia:HKDCurrent  -12.44 HKD
  Expenses:Misc

2030-07-30 * "store-d" "after the period"
  Assets:Bank:ICBCAsia:HKDSavings  -24.61 HKD
  Expenses:Misc
"""

    def _run(self, tmp_path: Path, card_filter: dict | None = None):
        import yaml

        from bean_sieve.api import full_reconcile

        provider: dict = {"accounts": self.ACCOUNTS}
        if card_filter:
            provider["card_filter"] = card_filter
        (tmp_path / "bean-sieve.yaml").write_text(
            yaml.safe_dump(
                {"providers": {"icbcasia_debit": provider}}, allow_unicode=True
            ),
            encoding="utf-8",
        )
        (tmp_path / "main.bean").write_text(self.LEDGER, encoding="utf-8")
        return full_reconcile(
            statement_paths=[_two_sub_account_statement(tmp_path / "s.pdf")],
            ledger_path=tmp_path / "main.bean",
            config_path=tmp_path / "bean-sieve.yaml",
            output_path=tmp_path / "pending.bean",
        )

    def test_sub_accounts_reconcile_against_their_own_accounts(self, tmp_path: Path):
        result = self._run(tmp_path)
        match = result.match_result

        assert sorted((t.card_last4, t.amount, p.posting.account) for t, p in match.matched) == [
            ("0000-人民幣儲蓄", Decimal("-905.43"), "Assets:Bank:ICBCAsia:CNYSavings"),
            ("0000-港元儲蓄", Decimal("-42.78"), "Assets:Bank:ICBCAsia:HKDSavings"),
        ]  # fmt: skip
        assert [(t.card_last4, t.account) for t in result.processed] == [
            ("0000-人民幣儲蓄", "Assets:Bank:ICBCAsia:CNYSavings")
        ]
        assert [p.txn.payee for p in match.extra] == ["store-c"]
        assert 'card_last4: "0000-人民幣儲蓄"' in (tmp_path / "pending.bean").read_text(encoding="utf-8")  # fmt: skip

    def test_excluded_sub_account_still_covers_its_period(self, tmp_path: Path):
        result = self._run(tmp_path, {"exclude": ["0000-港元儲蓄"]})
        match = result.match_result

        assert [t.card_last4 for t, _ in match.matched] == ["0000-人民幣儲蓄"]
        assert sorted(p.txn.payee for p in match.extra) == ["payee-a", "store-c"]
