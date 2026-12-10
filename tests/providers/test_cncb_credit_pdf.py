"""Tests for the China CITIC Bank credit card statement PDF.

Every value is synthetic: dates in 2030, placeholder merchants, invented
amounts and zero-patterned card masks. The builder places each run on its
baseline the way the statement does: descriptions are a cell centred on the
row, so their lines sit off the row's baseline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.core.metadata_keys import STATEMENT_CYCLE
from bean_sieve.providers import auto_detect_provider
from bean_sieve.providers.banks.credit.cncb import CNCBCreditProvider
from tests.helpers import select_coverage
from tests.providers.test_cncb import create_cncb_xls

CJK = "china-s"
HELV = "helv"
MASK_A = "0000-00**-****-1234"
MASK_B = "0000-00**-****-900"

# A description line is a CJK string or (text, font) fragments printed abutting.
Line = str | list[tuple[str, str]]

# x0 of trade date, post date, card, description, transaction and settlement amount.
VARIANTS = {
    "A": (18.0, 84.5, 168.6, 224.0, 380.0, 492.5),
    "B": (16.0, 80.4, 159.6, 210.5, 401.9, 503.4),
}
LINE_PITCH = 17.4
PAGE_BOTTOM = 860.0
PAGE_TOP = 93.7


@dataclass
class Row:
    trade: str
    post: str
    card: str
    amount: str
    desc: list[Line]
    trx: str | None = None
    settle_currency: str = "CNY"
    variant: str = "A"
    # Trailing description lines printed at the top of the next page.
    carry: int = 0
    # Baseline offset of a one-line description from its row.
    offset: float = 1.4


@dataclass
class Section:
    mask: str
    rows: list[Row]
    holder: str = "主卡：客户甲"
    currency: str = "CNY"


@dataclass
class Summary:
    mask: str
    previous: str
    payments: str
    new: str
    balance: str
    minimum: str = "0.00"
    currency: str = "CNY"


@dataclass
class Statement:
    closing: str
    due: str
    summaries: list[Summary]
    sections: list[Section]
    # Footer total to print instead of the real page count.
    total_pages: int | None = None
    blank_page: bool = False
    extra: list[tuple[float, float, str]] = field(default_factory=list)


def _width(text: str, font: str) -> float:
    if font == HELV:
        return fitz.get_text_length(text, HELV, 12)
    return fitz.Font(CJK).text_length(text, 12)


class Writer:
    def __init__(self) -> None:
        self.doc = fitz.open()
        self.pages: list[int] = []
        self.page: fitz.Page

    def new_page(self) -> None:
        self.page = self.doc.new_page(width=610, height=900)
        self.pages.append(self.page.number)

    def put(
        self, x: float, y: float, text: str, font: str = CJK, size: float = 12
    ) -> None:
        self.page.insert_text((x, y), text, fontname=font, fontsize=size)

    def line(self, x: float, y: float, line: Line) -> None:
        for text, font in [(line, CJK)] if isinstance(line, str) else line:
            self.put(x, y, text, font)
            x += _width(text, font)

    def statement(self, st: Statement) -> None:
        self.pages = []
        self.new_page()
        self.header(st)
        cursor = 560.4
        for section in st.sections:
            cursor = self.section(section, cursor)
        if cursor + 30 > PAGE_BOTTOM:
            self.new_page()
            cursor = PAGE_TOP
        y = cursor + 20
        self.put(26.0, y, "【", size=15)
        self.put(41.0, y, "温馨提示】", size=15)
        self.put(26.0, y + 27, "(1)", HELV, 13.5)
        self.put(
            42.5, y + 27, "本期应还款总额：是您本期账单的应还款合计金额。", size=13.5
        )
        if st.blank_page:
            self.new_page()
        total = st.total_pages or len(self.pages)
        for number, page in enumerate(self.pages, start=1):
            self.doc[page].insert_text(
                (269.2, 883.3),
                f"第 {number} 页 共 {total} 页",
                fontname=CJK,
                fontsize=12,
            )

    def header(self, st: Statement) -> None:
        put = self.put
        put(267.5, 118.1, "账单日")
        put(543.6, 125.7, st.closing, HELV)
        put(267.5, 134.7, "Statement Date", HELV)
        put(267.5, 173.6, "到期还款日")
        put(543.6, 181.2, st.due, HELV)
        put(267.5, 190.2, "Payment Due Date", HELV)
        put(30.1, 193.0, "示例地址行", size=13.5)
        put(267.5, 229.1, "本期应还款总额")
        put(437.7, 236.7, "CNY", HELV)
        put(544.4, 236.7, "100.00", HELV)
        put(30.1, 239.8, "客户甲 先生", size=13.5)
        put(267.5, 245.7, "Total Payment", HELV)
        put(5.0, 346.3, "【", size=15)
        put(20.0, 346.3, "卡片账单金额明细】", size=15)
        put(12.5, 372.6, "到期还款日：", size=15)
        put(102.5, 372.6, st.due[:4], HELV, 15)
        put(135.9, 372.6, "年03月10日", size=15)
        for x, text in ((210.3, "-"), (298.8, "+"), (389.2, "=")):
            put(x, 396.5, text, HELV, 11.25)
        for x, text in ((17.0, "卡号"), (130.2, "上期应还款额"), (226.7, "上期已还款额"),
                        (310.0, "本期新增金额"), (413.2, "账户账单金额"), (513.3, "最低还款额")):  # fmt: skip
            put(x, 397.8, text, size=11.25)
        for x, text in ((17.0, "Card Number"), (141.6, "Previous Balance"), (240.5, "Payments"),
                        (308.1, "New Charge"), (379.4, "Acct. Statement Balance"),
                        (500.2, "Acct. Min. Payment")):  # fmt: skip
            put(x, 410.7, text, HELV, 9)
        for index, s in enumerate(st.summaries):
            y = 439.5 + 36.7 * index
            cells = (
                s.mask,
                s.currency,
                s.previous,
                s.payments,
                s.new,
                s.balance,
                s.minimum,
            )
            for x, text in zip((17.0, 155.7, 185.7, 264.5, 343.2, 434.0, 524.7), cells, strict=True):  # fmt: skip
                put(x, y, text, HELV)
        put(188.5, 534.7, "【", size=15)
        put(203.5, 534.7, "本期账务明细】", size=15)
        for x, y, text in st.extra:
            put(x, y, text)

    def section(self, section: Section, y: float) -> float:
        if y + 100 > PAGE_BOTTOM:
            self.new_page()
            y = 126.0
        self.put(17.0, y, "卡号 ")
        self.put(44.3, y, section.mask, HELV)
        for x, text in zip((17.0, 88.2, 157.6, 269.4, 380.0, 492.5),
                           ("交易日", "银行记账日", "卡号后四位", "交易描述", "交易货币/金额", "记账货币/金额"),
                           strict=True):  # fmt: skip
            self.put(x, y + 24.9, text, size=11.25)
        for x, text in zip((17.0, 88.2, 158.7, 269.4, 380.0, 492.5),
                           ("Trans Date", "Post Date", "Card Number", "Description", "Trx.Amt", "Setl.Amt"),
                           strict=True):  # fmt: skip
            self.put(x, y + 37.8, text, HELV, 9)
        self.put(106.4, y + 61.2, section.currency, HELV, 11.25)
        self.put(130.1, y + 61.2, "交易", size=11.25)
        self.put(17.0, y + 61.9, section.holder)
        cursor = y + 61.9 + 16.9
        for row in section.rows:
            cursor = self.row(row, cursor)
        return cursor

    def row(self, row: Row, cursor: float) -> float:
        shown = len(row.desc) - row.carry
        span = (max(shown, 1) - 1) * LINE_PITCH / 2
        baseline = cursor + 9.4 + span
        if not row.carry and baseline + span + 10 > PAGE_BOTTOM:
            self.new_page()
            return self.row(row, PAGE_TOP - 9.4)
        x_trade, x_post, x_card, x_desc, x_trx, x_set = VARIANTS[row.variant]
        self.put(x_trade, baseline, row.trade, HELV)
        self.put(x_post, baseline, row.post, HELV)
        self.put(x_card, baseline, row.card, HELV)
        self.put(
            x_trx, baseline, row.trx or f"{row.settle_currency} {row.amount}", HELV
        )
        self.put(x_set, baseline, f"{row.settle_currency} {row.amount}", HELV)
        for index, line in enumerate(row.desc[:shown]):
            offset = row.offset if shown == 1 else 1.4 + (index * LINE_PITCH - span)
            self.line(x_desc, baseline + offset, line)
        if not row.carry:
            return baseline + span + 10.1
        self.new_page()
        for index, line in enumerate(row.desc[shown:]):
            self.line(x_desc, PAGE_TOP + index * LINE_PITCH, line)
        return PAGE_TOP + (row.carry - 1) * LINE_PITCH + 10.1

    def save(self, path: Path) -> Path:
        self.doc.save(path)
        return path


def write_pdf(path: Path, statements: list[Statement]) -> Path:
    writer = Writer()
    for st in statements:
        writer.statement(st)
    return writer.save(path)


def statement_a() -> Statement:
    return Statement(
        "2030-02-19",
        "2030-03-10",
        [
            Summary(MASK_A, "1150.80", "546.20", "585.10", "1189.70", "119.40"),
            Summary(MASK_B, "0.00", "0.00", "931.90", "931.90", "91.70"),
        ],
        [
            Section(
                MASK_A,
                [
                    Row("20300105", "20300121", "1234", "318.40", ["分期 store-c"]),
                    Row("20300122", "20300122", "1234", "41.90", ["消费 store-a"]),
                    Row(
                        "20300125",
                        "20300126",
                        "1234",
                        "136.20",
                        ["财付通－示例商户餐饮管理", "有限公司"],
                    ),
                    Row(
                        "20300127",
                        "20300127",
                        "1234",
                        "-7.28",
                        [
                            [("7.28", HELV), ("元现金奖励-活动返现", CJK)],
                            [("7.28", HELV), ("元", CJK)],
                        ],
                    ),
                    Row(
                        "20300203",
                        "20300205",
                        "1234",
                        "88.58",
                        [[("MERCHANT-X ONLINE ", HELV)], [("CITY-Y USA", HELV)]],
                        trx="USD 12.06",
                    ),
                    Row("20300208", "20300208", "1234", "-136.20", ["退货 shop-b"]),
                    Row(
                        "20300212",
                        "20300212",
                        "1234",
                        "-402.70",
                        ["自助还款－示例银行借记卡", "代扣"],
                        carry=1,
                        offset=0.0,
                    ),
                ],
            ),  # fmt: skip
            Section(
                MASK_B,
                [
                    Row("20300214", "20300215", "0900", "61.25", ["年费"], variant="B"),
                    Row(
                        "20300217",
                        "20300217",
                        "0900",
                        "870.65",
                        ["财付通－商户乙"],
                        variant="B",
                    ),
                ],
            ),  # fmt: skip
        ],
    )


def statement_b() -> Statement:
    return Statement(
        "2030-03-25",
        "2030-04-13",
        [
            Summary(MASK_A, "1189.70", "1189.70", "54.45", "54.45", "5.04"),
            Summary(MASK_B, "931.90", "931.90", "0.00", "0.00"),
        ],
        [
            Section(MASK_B, [Row("20300321", "20300321", "0900", "-931.90", ["自助还款"])]),
            Section(
                MASK_A,
                [
                    Row("20300302", "20300303", "1234", "54.45", ["消费 store-a"]),
                    Row("20300320", "20300320", "1234", "-1189.70", ["自助还款"]),
                ],
            ),
        ],
    )  # fmt: skip


EXPECTED = [
    ("2030-01-05", "2030-01-21", "1234", "318.40", "分期 store-c"),
    ("2030-01-22", "2030-01-22", "1234", "41.90", "消费 store-a"),
    ("2030-01-25", "2030-01-26", "1234", "136.20", "财付通－示例商户餐饮管理有限公司"),
    ("2030-01-27", "2030-01-27", "1234", "-7.28", "7.28元现金奖励-活动返现7.28元"),
    ("2030-02-03", "2030-02-05", "1234", "88.58", "MERCHANT-X ONLINE CITY-Y USA"),
    ("2030-02-08", "2030-02-08", "1234", "-136.20", "退货 shop-b"),
    ("2030-02-12", "2030-02-12", "1234", "-402.70", "自助还款－示例银行借记卡代扣"),
    ("2030-02-14", "2030-02-15", "0900", "61.25", "年费"),
    ("2030-02-17", "2030-02-17", "0900", "870.65", "财付通－商户乙"),
    ("2030-03-21", "2030-03-21", "0900", "-931.90", "自助还款"),
    ("2030-03-02", "2030-03-03", "1234", "54.45", "消费 store-a"),
    ("2030-03-20", "2030-03-20", "1234", "-1189.70", "自助还款"),
]

CYCLE_A = (date(2030, 1, 20), date(2030, 2, 19))
CYCLE_B = (date(2030, 2, 20), date(2030, 3, 25))


def _rows(transactions) -> list[tuple[str, str, str | None, str, str]]:
    return [
        (t.date.isoformat(), t.post_date.isoformat(), t.card_last4, str(t.amount), t.description)
        for t in transactions
    ]  # fmt: skip


@pytest.fixture
def two_statements(tmp_path: Path) -> Path:
    return write_pdf(tmp_path / "statement.pdf", [statement_a(), statement_b()])


def test_parses_every_row_in_printed_order(two_statements: Path) -> None:
    rows = CNCBCreditProvider().parse(two_statements)

    assert _rows(rows) == EXPECTED
    assert [t.source_line for t in rows] == list(range(1, 13))
    assert {t.currency for t in rows} == {"CNY"}
    assert all(t.provider == "cncb_credit" for t in rows)
    assert all(t.source_file == two_statements for t in rows)
    assert all(set(t.metadata) == {STATEMENT_CYCLE} for t in rows)
    assert all(t.payee is None and t.order_id is None for t in rows)
    assert all(t.price_amount is None and t.fee is None for t in rows)


def test_rows_match_the_xls_rows_of_the_same_transactions(
    tmp_path: Path, two_statements: Path
) -> None:
    xls = create_cncb_xls(
        [
            ["2030-01-22", "2030-01-22", "消费 store-a", "1234", "人民币", "人民币", "41.90", "41.90"],
            ["2030-02-03", "2030-02-05", "MERCHANT-X ONLINE CITY-Y USA", "1234", "美元", "人民币", "12.06", "88.58"],
        ],
        tmp_path / "x.xls",
    )  # fmt: skip
    provider = CNCBCreditProvider()
    from_xls = provider.parse(xls)
    from_pdf = {(t.date, t.amount): t for t in provider.parse(two_statements)}

    fields = ("date", "post_date", "amount", "currency", "description", "card_last4", "provider")  # fmt: skip
    for xls_row in from_xls:
        pdf_row = from_pdf[(xls_row.date, xls_row.amount)]
        assert [getattr(pdf_row, f) for f in fields] == [getattr(xls_row, f) for f in fields]  # fmt: skip
        assert set(pdf_row.metadata) - {STATEMENT_CYCLE} == set(xls_row.metadata)


def test_cycles_chain_through_a_billing_day_change(two_statements: Path) -> None:
    rows = CNCBCreditProvider().parse(two_statements)

    assert {t.metadata[STATEMENT_CYCLE] for t in rows[:9]} == {CYCLE_A}
    assert {t.metadata[STATEMENT_CYCLE] for t in rows[9:]} == {CYCLE_B}
    # The instalment row trades before cycle A but posts inside it.
    assert rows[0].statement_period == CYCLE_A
    assert all(t.statement_period == t.metadata[STATEMENT_CYCLE] for t in rows)


def test_coverage_per_card_per_statement(two_statements: Path) -> None:
    provider = CNCBCreditProvider()
    rows = provider.parse(two_statements)

    coverages = provider.coverage(two_statements, rows)

    assert [
        (c.account, c.start, c.end, [t.source_line for t in c.rows], c.source, c.clip)
        for c in coverages
    ] == [
        ("0900", *CYCLE_A, [8, 9], "statement", False),
        ("1234", *CYCLE_A, [1, 2, 3, 4, 5, 6, 7], "statement", False),
        ("0900", *CYCLE_B, [10], "statement", False),
        ("1234", *CYCLE_B, [11, 12], "statement", False),
    ]


def test_coverage_before_parse_raises(two_statements: Path) -> None:
    with pytest.raises(RuntimeError, match="before parse"):
        CNCBCreditProvider().coverage(two_statements, [])


def test_refund_is_recognised_by_description(two_statements: Path) -> None:
    provider = CNCBCreditProvider()
    rows = provider.parse(two_statements)
    assert [t.source_line for t in rows if provider.is_refund(t)] == [6]


def test_a_single_statement_parses_alike(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "one.pdf", [statement_b()])
    rows = CNCBCreditProvider().parse(pdf)

    assert _rows(rows) == EXPECTED[9:]
    # The first statement of a run falls back to a month before its closing.
    assert rows[0].metadata[STATEMENT_CYCLE] == (date(2030, 2, 26), date(2030, 3, 25))


def test_blank_pages_and_variant_b_rows_on_a_first_page(tmp_path: Path) -> None:
    st = statement_b()
    st.blank_page = True
    for row in st.sections[1].rows:
        row.variant = "B"
    pdf = write_pdf(tmp_path / "s.pdf", [st, statement_b_next()])

    rows = CNCBCreditProvider().parse(pdf)

    assert _rows(rows)[:3] == EXPECTED[9:]
    assert len(rows) == 4


def statement_b_next() -> Statement:
    return Statement(
        "2030-04-25",
        "2030-05-13",
        [Summary(MASK_A, "54.45", "54.45", "0.00", "0.00")],
        [
            Section(
                MASK_A, [Row("20300410", "20300410", "1234", "-54.45", ["自助还款"])]
            )
        ],
    )


def test_continuation_page_without_rows_joins_the_previous_row(tmp_path: Path) -> None:
    # The last row's second line lands on a page holding nothing else.
    st = statement_b_next()
    st.sections[0].rows = [
        Row("20300401", "20300402", "1234", "14.94", ["消费 store-a"]),
        Row("20300410", "20300410", "1234", "-69.39",
            ["自助还款－示例银行借记卡", "代扣"], carry=1),
    ]  # fmt: skip
    pdf = write_pdf(tmp_path / "s.pdf", [st])

    rows = CNCBCreditProvider().parse(pdf)

    assert [t.description for t in rows] == [
        "消费 store-a",
        "自助还款－示例银行借记卡代扣",
    ]


def test_three_line_description_follows_the_general_rule(tmp_path: Path) -> None:
    st = statement_b_next()
    st.sections[0].rows[0].desc = [
        "自助还款－示例银行借记卡",
        "代扣示例渠道示例渠道示例",
        "渠道",
    ]
    rows = CNCBCreditProvider().parse(write_pdf(tmp_path / "s.pdf", [st]))
    assert rows[0].description == "自助还款－示例银行借记卡代扣示例渠道示例渠道示例渠道"


def test_two_pdfs_without_shared_months_chain_their_cycles(tmp_path: Path) -> None:
    first = write_pdf(tmp_path / "first.pdf", [statement_a(), statement_b()])
    second = write_pdf(tmp_path / "second.pdf", [statement_b_next()])
    provider = CNCBCreditProvider()

    selection, kept = select_coverage(provider, [second, first])

    assert selection.drops == []
    assert len(kept) == 13
    (last,) = provider.coverage(second, [t for t in kept if t.source_file == second])
    # Parsed first, the second file's cycle still starts after the first's last closing.
    assert (last.start, last.end) == (date(2030, 3, 26), date(2030, 4, 25))


# Detection


@pytest.mark.parametrize("name", ["anything_2030.pdf", "中信信用卡已出账单明细.pdf"])
def test_detects_the_pdf_by_content_under_any_name(tmp_path: Path, name: str) -> None:
    pdf = write_pdf(tmp_path / name, [statement_b()])
    assert CNCBCreditProvider.can_handle(pdf)
    assert auto_detect_provider(pdf).provider_id == "cncb_credit"


def test_ignores_a_pdf_with_only_one_marker(tmp_path: Path) -> None:
    doc = fitz.open()
    doc.new_page().insert_text((50, 50), "卡片账单金额明细", fontname=CJK, fontsize=12)
    path = tmp_path / "other.pdf"
    doc.save(path)
    assert not CNCBCreditProvider.can_handle(path)


@pytest.mark.parametrize("name", ["中信信用卡账单.pdf", "已出账单明细.pdf"])
def test_keyword_named_pdf_of_another_layout_is_not_claimed(
    tmp_path: Path, name: str
) -> None:
    doc = fitz.open()
    doc.new_page().insert_text((50, 50), "其他账单", fontname=CJK, fontsize=12)
    path = tmp_path / name
    doc.save(path)
    assert not CNCBCreditProvider.can_handle(path)
    detected = auto_detect_provider(path)
    assert detected is None or detected.provider_id != "cncb_credit"


def test_pdf_of_another_layout_raises_when_parsed(tmp_path: Path) -> None:
    doc = fitz.open()
    doc.new_page().insert_text((50, 50), "其他账单", fontname=CJK, fontsize=12)
    path = tmp_path / "other.pdf"
    doc.save(path)
    with pytest.raises(ValueError, match=r"other\.pdf"):
        CNCBCreditProvider().parse(path)


# Integrity checks


def _raises(tmp_path: Path, statements: list[Statement], match: str) -> None:
    pdf = write_pdf(tmp_path / "bad.pdf", statements)
    with pytest.raises(ValueError, match=match) as info:
        CNCBCreditProvider().parse(pdf)
    assert "bad.pdf" in str(info.value)


def test_section_sum_off_by_a_cent_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[1].rows[0].amount = "57.91"
    _raises(tmp_path, [statement_a(), st], r"statement 2: card 0000.*rows sum to")


def test_section_missing_from_the_summary_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.summaries = st.summaries[:1]
    _raises(tmp_path, [st], "do not match the summary cards")


def test_summary_card_without_rows_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections = st.sections[1:]
    _raises(tmp_path, [st], "do not match the summary cards")


def test_card_section_without_rows_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.summaries[1] = Summary(MASK_B, "0.00", "0.00", "0.00", "0.00")
    st.sections[0].rows = []
    _raises(tmp_path, [st], "lists no rows")


def test_supplementary_holder_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[0].holder = "附属卡：客户乙"
    _raises(tmp_path, [st], "supplementary")


def test_settlement_in_usd_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[0].rows[0].settle_currency = "USD"
    _raises(tmp_path, [st], "settles in USD")


def test_section_in_another_currency_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[0].currency = "USD"
    _raises(tmp_path, [st], "lists USD transactions")


def test_summary_in_another_currency_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.summaries[0].currency = "USD"
    _raises(tmp_path, [st], "billed in USD")


def test_thousands_separator_in_the_summary_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.summaries[0].previous = "1,189.70"
    _raises(tmp_path, [st], "unrecognised summary row")


def test_thousands_separator_in_a_row_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[0].rows[0].amount = "-1,931.90"
    _raises(tmp_path, [st], "unrecognised transaction row")


def test_summary_that_does_not_add_up_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.summaries[0].new = "57.91"
    _raises(tmp_path, [st], "does not add up")


def test_truncated_statement_followed_by_another_raises(tmp_path: Path) -> None:
    st = statement_a()
    st.total_pages = 3
    _raises(tmp_path, [st, statement_b()], "page 3 is numbered 1 of 1")


def test_closing_dates_must_increase(tmp_path: Path) -> None:
    _raises(tmp_path, [statement_b(), statement_a()], "does not follow")


def test_row_card_of_another_section_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[0].rows[0].card = "1234"
    _raises(tmp_path, [st], "is not card")


def test_unknown_detail_line_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.extra = [(100.0, 635.0, "其他说明")]
    _raises(tmp_path, [st], "unrecognised detail line")


def test_unknown_holder_line_raises_without_the_name(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[0].holder = "主卡:客户丙"
    pdf = write_pdf(tmp_path / "bad.pdf", [st])
    with pytest.raises(ValueError, match="unrecognised card holder line") as info:
        CNCBCreditProvider().parse(pdf)
    assert "客户丙" not in str(info.value)


def test_row_posted_after_the_closing_date_raises(tmp_path: Path) -> None:
    st = statement_b()
    st.sections[0].rows[0].post = "20300326"
    _raises(tmp_path, [st], "row posted 2030-03-26 after the closing date 2030-03-25")


def test_third_date_in_the_date_column_raises(tmp_path: Path) -> None:
    writer = Writer()
    writer.statement(statement_b())
    writer.put(543.6, 150.0, "2030-03-26", HELV)
    pdf = writer.save(tmp_path / "bad.pdf")
    with pytest.raises(ValueError, match="statement 1: expected closing and due date, found 3"):  # fmt: skip
        CNCBCreditProvider().parse(pdf)


def test_continuation_without_a_previous_row_raises(tmp_path: Path) -> None:
    st = statement_b()
    # A line above the statement's first row, which has none below it.
    st.extra = [(224.0, 600.0, "示例")]
    _raises(tmp_path, [st], "continues no row")


# Statement selection against the XLS export

XLS_ROWS = [
    ["2030-03-20", "2030-03-20", "自助还款", "1234", "人民币", "人民币", "-1189.70", "-1189.70"],
    ["2030-03-02", "2030-03-03", "消费 store-a", "1234", "人民币", "人民币", "54.45", "54.45"],
]  # fmt: skip


@pytest.mark.parametrize("pdf_first", [True, False])
def test_pdf_month_displaces_the_xls_in_either_order(
    tmp_path: Path, two_statements: Path, pdf_first: bool
) -> None:
    xls = create_cncb_xls(XLS_ROWS, tmp_path / "中信信用卡已出账单明细.xls")
    paths = [two_statements, xls] if pdf_first else [xls, two_statements]

    selection, kept = select_coverage(CNCBCreditProvider(), paths)

    (drop,) = selection.drops
    assert drop.entry.path == xls
    assert len(drop.rows) == 2
    assert selection.mismatches == []
    assert all(t.source_file == two_statements for t in kept)
    assert len(kept) == 12


def test_xls_spanning_two_cycles_keeps_rows_outside_the_pdf(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "s.pdf", [statement_b()])
    xls = create_cncb_xls(
        [
            *XLS_ROWS,
            ["2030-02-20", "2030-02-22", "消费 store-d", "1234", "人民币", "人民币", "18.75", "18.75"],
        ],
        tmp_path / "中信信用卡已出账单明细.xls",
    )  # fmt: skip

    selection, kept = select_coverage(CNCBCreditProvider(), [xls, pdf])

    (drop,) = selection.drops
    assert drop.entry.path == xls
    assert [t.description for t in drop.rows] == ["自助还款", "消费 store-a"]
    # Booked 2030-02-22, before the PDF's fallback cycle starts on 2030-02-26.
    assert [t.description for t in kept if t.source_file == xls] == ["消费 store-d"]
    assert len(kept) == 4


def test_duplicate_xls_no_longer_doubles_rows(tmp_path: Path) -> None:
    first_dir, second_dir = tmp_path / "a", tmp_path / "b"
    first_dir.mkdir()
    second_dir.mkdir()
    first = create_cncb_xls(XLS_ROWS, first_dir / "中信信用卡已出账单明细.xls")
    second = create_cncb_xls(XLS_ROWS, second_dir / "中信信用卡已出账单明细.xls")

    selection, kept = select_coverage(CNCBCreditProvider(), [first, second])

    assert [d.entry.path for d in selection.drops] == [second]
    assert [t.source_file for t in kept] == [first, first]


CONFIG = """
providers:
  cncb_credit:
    accounts:
      "1234": Liabilities:CreditCard:CNCB
"""
LEDGER = """
2030-01-01 open Liabilities:CreditCard:CNCB
2030-01-01 open Expenses:Food

2030-03-02 * "before the span"
  Liabilities:CreditCard:CNCB  -12.75 CNY
  Expenses:Food

2030-03-03 * "first day of the span"
  Liabilities:CreditCard:CNCB  -22.22 CNY
  Expenses:Food

2030-03-20 * "last day of the span"
  Liabilities:CreditCard:CNCB  -45.67 CNY
  Expenses:Food

2030-03-21 * "after the span"
  Liabilities:CreditCard:CNCB  -44.44 CNY
  Expenses:Food
"""


def _reconcile(tmp_path: Path, paths: list[Path], keep_overlap: bool):
    from bean_sieve.api import full_reconcile

    config = tmp_path / "bean-sieve.yaml"
    config.write_text(CONFIG, encoding="utf-8")
    ledger = tmp_path / "main.bean"
    ledger.write_text(LEDGER, encoding="utf-8")
    output = tmp_path / ("kept.bean" if keep_overlap else "pending.bean")
    result = full_reconcile(
        paths, ledger, config, output_path=output, keep_overlap=keep_overlap
    )
    return result, output.read_text(encoding="utf-8")


def test_xls_only_output_is_unchanged_by_coverage(tmp_path: Path) -> None:
    xls = create_cncb_xls(XLS_ROWS, tmp_path / "中信信用卡已出账单明细.xls")

    result, output = _reconcile(tmp_path, [xls], keep_overlap=False)
    _, without_coverage = _reconcile(tmp_path, [xls], keep_overlap=True)

    assert output == without_coverage
    assert result.coverage is not None and result.coverage.drops == []
    extra = sorted(p.posting.units.number for p in result.match_result.extra)
    assert extra == [Decimal("-45.67"), Decimal("-22.22")]


def test_row_booked_before_an_estimated_cycle_start_is_not_kept_twice(
    tmp_path: Path,
) -> None:
    # Alone in the run, statement B's cycle is estimated to start 2030-02-26,
    # after a row it lists as posted 2030-02-24; the XLS lists that row too.
    st = statement_b()
    st.summaries[0] = Summary(MASK_A, "1189.70", "1189.70", "84.45", "84.45", "5.04")
    early = Row("20300223", "20300224", "1234", "30.00", ["消费 store-e"])
    st.sections[1].rows.insert(0, early)
    pdf = write_pdf(tmp_path / "s.pdf", [st])
    xls = create_cncb_xls(
        [
            *XLS_ROWS,
            ["2030-02-23", "2030-02-24", "消费 store-e", "1234", "人民币", "人民币", "30.00", "30.00"],
        ],
        tmp_path / "中信信用卡已出账单明细.xls",
    )  # fmt: skip
    provider = CNCBCreditProvider()

    selection, kept = select_coverage(provider, [xls, pdf])

    card = next(
        c for c in provider.coverage(pdf, provider.parse(pdf)) if c.account == "1234"
    )
    assert (card.start, card.end) == (date(2030, 2, 24), date(2030, 3, 25))
    (drop,) = selection.drops
    assert drop.entry.path == xls
    assert len(drop.rows) == 3
    assert drop.unpaired == []
    assert [t.source_file for t in kept if t.description == "消费 store-e"] == [pdf]
    # A card without such a row keeps the estimated start.
    other = next(
        c for c in provider.coverage(pdf, provider.parse(pdf)) if c.account == "0900"
    )
    assert other.start == date(2030, 2, 26)


def test_row_booked_before_a_fixed_cycle_start_keeps_both_months(
    tmp_path: Path,
) -> None:
    # Statement A fixes statement B's start at 2030-02-20; a B row posted on
    # 2030-02-18 leaves that start, so the two months never compete.
    st = statement_b()
    st.summaries[0] = Summary(MASK_A, "1189.70", "1189.70", "84.45", "84.45", "5.04")
    st.sections[1].rows.insert(
        0, Row("20300217", "20300218", "1234", "30.00", ["消费 store-e"])
    )
    pdf = write_pdf(tmp_path / "s.pdf", [statement_a(), st])
    provider = CNCBCreditProvider()

    selection, kept = select_coverage(provider, [pdf])

    assert [
        (c.account, c.start, c.end) for c in provider.coverage(pdf, provider.parse(pdf))
    ] == [
        ("0900", *CYCLE_A),
        ("1234", *CYCLE_A),
        ("0900", *CYCLE_B),
        ("1234", *CYCLE_B),
    ]
    assert selection.drops == []
    assert len(kept) == len(EXPECTED) + 1
