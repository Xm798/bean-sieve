"""Tests for The Bank of East Asia (China) 个人交易明细 and 综合月结单 PDFs.

Every value is synthetic: dates in 2030, zero-patterned card numbers and
placeholder names. The export builder places cells by their top, the
statement builder runs by their baseline, as each parser reads them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.beacn import BEAChinaDebitProvider
from tests.helpers import select_coverage

HOLDER = "测试户名"
EXPORT_CARD = "6000****0090"
STATEMENT_CARD = "6000000000*****00090"
ACCOUNT_NO = "00000*****00030"

EXPORT_LABELS = ["交易日期", "交易类型", "币种", "交易金额", "交易后余额", "摘要", "交易对手信息"]  # fmt: skip
EXPORT_CENTRES = [69.5, 128.2, 175.7, 230.7, 308.1, 407.6, 510.8]

# (交易日期, 交易类型, 币种, 交易金额, 交易后余额, 摘要, 交易对手信息), newest
# first; "|" marks where a cell wraps.
ExportRow = tuple[str, str, str, str, str, str, str]
EXPORT_ROWS: list[ExportRow] = [
    ("20300321", "贷方利息资本|化（系统结|息）", "CNY", "+6.92", "6,029.51", "", ""),
    ("20300218", "网银贷记业务|来账", "CNY", "+3,690.25", "6,022.59", "", "payee-a"),
    ("20300207", "行内转帐支取-|非支票", "CNY", "-514.72", "2,332.34", "", "payee-a"),
    ("20300112", "冲正代销基金|购买转账支出", "CNY", "+936.58", "2,847.06", "", ""),
    (
        "20300112",
        "代销基金购买|转账支出",
        "CNY",
        "-936.58",
        "1,910.48",
        "",
        "payee-|fund-b",
    ),  # fmt: skip
    ("20300105", "网银贷记业务|来账", "CNY", "+2,847.06", "2,847.06", "", "payee-a"),
]

# (交易日期, 交易摘要, 存入, 支出, 结余), oldest first.
StatementRow = tuple[str, str, str, str, str]
STATEMENT_ROWS: list[StatementRow] = [
    ("2030/02/07", "行内转账支取", "0.00", "514.72", "2,332.34"),
    ("2030/02/18", "网银贷记业务来账", "3,690.25", "0.00", "6,022.59"),
]


def _font(text: str) -> str:
    return "helv" if text.isascii() else "china-s"


class Pdf:
    def __init__(self) -> None:
        self.doc = pymupdf.open()
        self.page = self.doc.new_page(width=595.3, height=841.9)

    def new_page(self) -> None:
        self.page = self.doc.new_page(width=595.3, height=841.9)

    def at_baseline(self, x: float, baseline: float, text: str, size: float) -> None:
        self.page.insert_text((x, baseline), text, fontname=_font(text), fontsize=size)

    def at_top(self, x: float, top: float, text: str, size: float) -> None:
        baseline = top + pymupdf.Font(_font(text)).ascender * size
        self.at_baseline(x, baseline, text, size)

    def centred(self, centre: float, top: float, text: str, size: float = 9.0) -> None:
        width = pymupdf.get_text_length(text, fontname=_font(text), fontsize=size)
        self.at_top(centre - width / 2, top, text, size)

    def right(
        self, right: float, baseline: float, text: str, size: float = 7.2
    ) -> None:
        width = pymupdf.get_text_length(text, fontname=_font(text), fontsize=size)
        self.at_baseline(right - width, baseline, text, size)

    def save(self, path: Path, **kwargs) -> Path:
        self.doc.save(path, **kwargs)
        self.doc.close()
        return path


@dataclass
class Export:
    rows: list[ExportRow] = field(default_factory=lambda: list(EXPORT_ROWS))
    card: str = EXPORT_CARD
    currency: str = "CNY"
    period: str = "20300101-20300331"
    tx_filter: str = "全部"
    amount_filter: str = "全部"
    labels: list[str] = field(default_factory=lambda: list(EXPORT_LABELS))
    # Label and value in one cell, as a single font prints them.
    merged: bool = False
    notice: bool = True
    footers: tuple[str, str] = ("Page 1/2", "Page 2/2")
    # (x centre, top, text) drawn into the first page's table area.
    extra: list[tuple[float, float, str]] = field(default_factory=list)
    # Cells on page 2 above its notice; the notice then moves there.
    page2: list[tuple[float, float, str]] = field(default_factory=list)

    def write(self, path: Path, **save) -> Path:
        pdf = Pdf()
        pdf.at_top(395.0, 63.2, "清单编号: 0000000000000040", 10.5)
        pdf.at_top(230.1, 108.4, "东亚中国个人交易明细", 13.5)
        for x, top, label, value in [
            (45.0, 147.9, "户名:", HOLDER),
            (208.1, 147.9, "账号/卡号:", self.card),
            (386.7, 147.9, "开户行:", "某分行"),
            (45.0, 175.6, "查询币种:", self.currency),
            (208.1, 175.6, "查询日期:", self.period),
            (386.7, 175.6, "申请时间:", "2030-04-02 09:15:00"),
            (45.0, 203.4, "交易类型:", self.tx_filter),
            (208.1, 203.4, "金额范围:", self.amount_filter),
        ]:
            if self.merged:
                pdf.at_top(x, top, label + value, 10.5)
            else:
                pdf.at_top(x, top, label, 10.5)
                width = pymupdf.get_text_length(
                    label, fontname="china-s", fontsize=10.5
                )
                pdf.at_top(x + width, top, value, 10.5)
        for centre, label in zip(EXPORT_CENTRES, self.labels, strict=True):
            pdf.centred(centre, 244.4, label)

        anchor = 244.4 + 22.2
        previous = 1
        for row in self.rows:
            lines = max(len(text.split("|")) for text in row)
            anchor += 32.8 if max(lines, previous) == 3 else 27.0
            for centre, text in zip(EXPORT_CENTRES, row, strict=True):
                parts = [part for part in text.split("|") if part]
                for j, part in enumerate(parts):
                    pdf.centred(centre, anchor + 12 * (j - (len(parts) - 1) / 2), part)
            previous = lines
        for centre, top, text in self.extra:
            pdf.centred(centre, top, text)
        if self.notice and not self.page2:
            pdf.at_top(44.2, 700.0, "声明:", 10.5)
        pdf.at_top(517.3, 818.4, self.footers[0], 10.5)
        if self.footers[1]:
            pdf.new_page()
            pdf.at_top(422.8, 10.7, "清单编号: 0000000000000040", 10.5)
            for centre, top, text in self.page2:
                pdf.centred(centre, top, text)
            if self.page2:
                pdf.at_top(44.2, 700.0, "声明:", 10.5)
            pdf.at_top(517.3, 818.4, self.footers[1], 10.5)
        return pdf.save(path, **save)


@dataclass
class Statement:
    rows: list[StatementRow] = field(default_factory=lambda: list(STATEMENT_ROWS))
    period: str = "2030/02/01 - 2030/02/28"
    extra_period: str | None = None
    card: str = STATEMENT_CARD
    currency: str = "CNY"
    heading: str = "人民币活期 CNY Current"
    second_account: bool = False
    closed: bool = True
    # (x0, text) lines drawn after the rows, inside the section.
    after_rows: list[tuple[float, str]] = field(default_factory=list)
    title: str = "东亚中国个人账户综合月结单"

    def write(self, path: Path, **save) -> Path:
        pdf = Pdf()
        put = pdf.at_baseline
        put(24.7, 125.6, self.title, 13.7)
        put(24.7, 141.1, "BEA China Consolidated Personal Bank Statement", 13.7)
        put(24.7, 169.2, "通讯地址", 7.2)
        put(78.5, 169.2, " :某地址", 7.2)
        put(400.8, 169.2, "客户编号", 7.2)
        put(431.2, 169.2, "Customer No. : 00000007", 7.2)
        put(400.8, 177.5, "结算周期", 7.2)
        put(431.2, 177.5, "Statement Date :", 7.2)
        put(478.9, 177.5, self.period, 7.2)
        if self.extra_period:
            put(478.9, 190.0, self.extra_period, 7.2)
        put(24.7, 200.0, f"尊敬的{HOLDER}", 7.2)
        put(24.7, 260.0, "定期存款 2030/01/15", 7.2)
        put(20.6, 809.9, "页数：", 6.0)
        put(40.3, 809.9, "1/3", 6.0)

        pdf.new_page()
        y = 286.2
        put(24.7, y, "账户交易记录", 9.5)
        put(84.4, y, "ACCOUNT ACTIVITIES", 9.5)
        y += 9.5
        blocks = 2 if self.second_account else 1
        for _ in range(blocks):
            put(24.7, y, "账户类型甲", 7.2)
            put(69.5, y, "Account Type A", 7.2)
            put(24.7, y + 9.0, f"账号：{ACCOUNT_NO} 某分行", 7.2)
            put(24.7, y + 17.3, f"卡号：{self.card} 某分行", 7.2)
            y += 33.4
            if self.rows:
                put(25.9, y, self.heading, 7.2)
                labels = [(44.4, "货币"), (99.9, "交易日期"), (225.3, "交易摘要"), (363.7, "存入"), (447.3, "支出"), (530.9, "结余")]  # fmt: skip
                english = [(36.1, "Currency"), (86.2, "Transaction Date"), (208.0, "Transaction Details"), (356.6, "Deposits"), (434.2, "Withdrawals"), (524.9, "Balance")]  # fmt: skip
                for x, text in labels:
                    put(x, y + 14.9, text, 7.2)
                for x, text in english:
                    put(x, y + 22.8, text, 7.2)
                y += 38.2
                for day, summary, deposit, withdrawal, balance in self.rows:
                    put(44.4, y, self.currency, 7.2)
                    put(96.5, y, day, 7.2)
                    width = pymupdf.get_text_length(summary, fontname="china-s", fontsize=7.2)  # fmt: skip
                    put(239.7 - width / 2, y, summary, 7.2)
                    pdf.right(411.7, y, deposit)
                    pdf.right(495.3, y, withdrawal)
                    pdf.right(578.8, y, balance)
                    y += 14.9
            else:
                put(24.7, y, "该账户当月无交易记录", 7.2)
                y += 14.9
        for x, text in self.after_rows:
            put(x, y, text, 7.2)
            y += 14.9
        if self.closed:
            put(24.7, y + 20.3, "投资交易记录", 9.5)
            put(84.4, y + 20.3, "INVESTMENT ACTIVITIES", 9.5)
        put(20.6, 809.9, "页数：", 6.0)
        put(40.3, 809.9, "2/3", 6.0)

        pdf.new_page()
        if not self.closed:
            put(24.7, 100.0, "投资交易记录", 9.5)
        put(24.7, 120.0, "重要提示", 7.2)
        put(20.6, 809.9, "页数：", 6.0)
        put(40.3, 809.9, "3/3", 6.0)
        return pdf.save(path, **save)


def parse(path: Path):
    return BEAChinaDebitProvider().parse(path)


class TestDetection:
    def test_detects_both_layouts(self, tmp_path):
        export = Export().write(tmp_path / "a.pdf")
        statement = Statement().write(tmp_path / "b.pdf")
        for path in (export, statement):
            provider = auto_detect_provider(path)
            assert provider is not None
            assert provider.provider_id == "beacn_debit"

    def test_ignores_other_pdfs(self, tmp_path):
        pdf = Pdf()
        pdf.at_top(50, 50, "东亚银行 其他文件", 12)
        path = pdf.save(tmp_path / "other.pdf")
        assert not BEAChinaDebitProvider.can_handle(path)

    def test_registered(self):
        assert isinstance(get_provider("beacn_debit"), BEAChinaDebitProvider)


class TestExport:
    def test_rows_oldest_first(self, tmp_path):
        txns = parse(Export().write(tmp_path / "e.pdf"))
        assert [
            (t.date, t.amount, t.description, t.payee, t.metadata) for t in txns
        ] == [
            (
                date(2030, 1, 5),
                Decimal("-2847.06"),
                "网银贷记业务来账",
                "payee-a",
                {"balance": "2847.06"},
            ),  # fmt: skip
            (
                date(2030, 1, 12),
                Decimal("936.58"),
                "代销基金购买转账支出",
                "payee-fund-b",
                {"balance": "1910.48"},
            ),  # fmt: skip
            (
                date(2030, 1, 12),
                Decimal("-936.58"),
                "冲正代销基金购买转账支出",
                None,
                {"balance": "2847.06"},
            ),  # fmt: skip
            (
                date(2030, 2, 7),
                Decimal("514.72"),
                "行内转帐支取-非支票",
                "payee-a",
                {"balance": "2332.34"},
            ),  # fmt: skip
            (
                date(2030, 2, 18),
                Decimal("-3690.25"),
                "网银贷记业务来账",
                "payee-a",
                {"balance": "6022.59"},
            ),  # fmt: skip
            (
                date(2030, 3, 21),
                Decimal("-6.92"),
                "贷方利息资本化（系统结息）",
                None,
                {"balance": "6029.51"},
            ),  # fmt: skip
        ]
        assert [t.source_line for t in txns] == [1, 2, 3, 4, 5, 6]
        assert {(t.card_last4, t.currency, t.provider) for t in txns} == {
            ("0090", "CNY", "beacn_debit")
        }

    def test_label_and_value_in_one_cell(self, tmp_path):
        split = parse(Export().write(tmp_path / "split.pdf"))
        merged = parse(Export(merged=True).write(tmp_path / "merged.pdf"))
        assert [(t.date, t.amount) for t in merged] == [
            (t.date, t.amount) for t in split
        ]

    def test_coverage_is_clipped_export_over_range(self, tmp_path):
        path = Export().write(tmp_path / "e.pdf")
        provider = BEAChinaDebitProvider()
        txns = provider.parse(path)
        [coverage] = provider.coverage(path, txns)
        assert (coverage.account, coverage.start, coverage.end) == (
            "0090",
            date(2030, 1, 1),
            date(2030, 3, 31),
        )
        assert (coverage.source, coverage.clip, coverage.rows) == ("export", True, txns)

    def test_export_without_rows_still_covers(self, tmp_path):
        path = Export(rows=[]).write(tmp_path / "e.pdf")
        provider = BEAChinaDebitProvider()
        assert provider.parse(path) == []
        [coverage] = provider.coverage(path, [])
        assert coverage.rows == []

    def test_summary_joins_description(self, tmp_path):
        rows: list[ExportRow] = [
            ("20300105", "网银贷记业务|来账", "CNY", "+17.59", "17.59", "memo-a", "")
        ]
        [txn] = parse(Export(rows=rows).write(tmp_path / "e.pdf"))
        assert txn.description == "网银贷记业务来账 | memo-a"
        assert txn.metadata == {"balance": "17.59", "summary": "memo-a"}

    def test_reversal_is_refund(self, tmp_path):
        provider = BEAChinaDebitProvider()
        txns = provider.parse(Export().write(tmp_path / "e.pdf"))
        assert [provider.is_refund(t) for t in txns] == [
            False,
            False,
            True,
            False,
            False,
            False,
        ]

    def test_later_page_without_notice_before_it(self, tmp_path):
        # The notice may start on page 2; page 2 then holds only its id above it.
        path = Export(notice=False).write(tmp_path / "e.pdf")
        assert len(parse(path)) == 6

    @pytest.mark.parametrize(
        ("export", "reason"),
        [
            (Export(tx_filter="转账"), "filtered"),
            (Export(amount_filter="300-400"), "filtered"),
            (Export(card="60000000"), "账号/卡号"),
            (Export(currency="人民币"), "查询币种"),
            (Export(period="20300331-20300101"), "查询日期"),
            (Export(period="2030-01-01"), "查询日期"),
            (
                Export(
                    labels=[*EXPORT_LABELS[:2], "交易金额", "币种", *EXPORT_LABELS[4:]]
                ),
                "column header",
            ),  # fmt: skip
            (Export(extra=[(459.2, 311.4, "x")]), "outside every column"),
            (Export(extra=[(128.2, 480.0, "孤立")]), "outside every row"),
            (Export(extra=[(69.5, 480.0, "2030-01-01")]), "交易日期"),
            (Export(extra=[(308.1, 338.2, "8.41")]), "row 2 has no single 交易后余额"),
            (Export(footers=("Page 1/2", "Page 3/2")), "page 2 is numbered"),
            (Export(footers=("Page 1/3", "")), "page 1 is numbered"),
            (Export(page2=[(128.2, 100.0, "网银贷记业务")]), "page 2"),
        ],
    )
    def test_rejects_layout(self, tmp_path, export, reason):
        path = export.write(tmp_path / "e.pdf")
        with pytest.raises(ValueError, match=reason) as excinfo:
            parse(path)
        _assert_private(str(excinfo.value), path)

    @pytest.mark.parametrize(
        ("row", "reason"),
        [
            (("20300105", "来账", "CNY", "17.59", "17.59", "", ""), "交易金额"),
            (("20300105", "来账", "CNY", "+0.00", "0.00", "", ""), "0.00"),
            (("20300105", "来账", "CNY", "+17.59", "-17.59", "", ""), "交易后余额"),
            (("20300105", "来账", "USD", "+17.59", "17.59", "", ""), "币种"),
            (("20300105", "", "CNY", "+17.59", "17.59", "", ""), "交易类型"),
            (("20300401", "来账", "CNY", "+17.59", "17.59", "", ""), "outside"),
            (("20300231", "来账", "CNY", "+17.59", "17.59", "", ""), "交易日期"),
        ],
    )
    def test_rejects_row(self, tmp_path, row, reason):
        path = Export(rows=[row]).write(tmp_path / "e.pdf")
        with pytest.raises(ValueError, match=reason):
            parse(path)

    def test_rejects_rows_out_of_order(self, tmp_path):
        rows = [EXPORT_ROWS[-1], EXPORT_ROWS[-2]]
        with pytest.raises(ValueError, match="newer than the row above"):
            parse(Export(rows=rows).write(tmp_path / "e.pdf"))

    def test_rejects_balance_break(self, tmp_path):
        rows = list(EXPORT_ROWS)
        rows[1] = ("20300218", "来账", "CNY", "+3,690.25", "6,022.60", "", "")
        with pytest.raises(ValueError, match="balance of row"):
            parse(Export(rows=rows).write(tmp_path / "e.pdf"))


class TestStatement:
    def test_rows(self, tmp_path):
        txns = parse(Statement().write(tmp_path / "s.pdf"))
        assert [
            (t.date, t.amount, t.description, t.payee, t.metadata, t.source_line)
            for t in txns
        ] == [
            (
                date(2030, 2, 7),
                Decimal("514.72"),
                "行内转账支取",
                None,
                {"balance": "2332.34"},
                1,
            ),  # fmt: skip
            (
                date(2030, 2, 18),
                Decimal("-3690.25"),
                "网银贷记业务来账",
                None,
                {"balance": "6022.59"},
                2,
            ),  # fmt: skip
        ]
        assert {(t.card_last4, t.currency) for t in txns} == {("0090", "CNY")}

    def test_coverage_is_whole_period(self, tmp_path):
        path = Statement().write(tmp_path / "s.pdf")
        provider = BEAChinaDebitProvider()
        txns = provider.parse(path)
        [coverage] = provider.coverage(path, txns)
        assert (coverage.account, coverage.start, coverage.end) == (
            "0090",
            date(2030, 2, 1),
            date(2030, 2, 28),
        )
        assert (coverage.source, coverage.clip) == ("statement", False)

    def test_month_without_rows(self, tmp_path):
        path = Statement(rows=[]).write(tmp_path / "s.pdf")
        provider = BEAChinaDebitProvider()
        assert provider.parse(path) == []
        [coverage] = provider.coverage(path, [])
        assert (coverage.account, coverage.rows, coverage.source) == (
            "0090",
            [],
            "statement",
        )

    @pytest.mark.parametrize(
        ("statement", "reason"),
        [
            (Statement(period="2030/02/01"), "结算周期"),
            (Statement(extra_period="2030/03/01 - 2030/03/31"), "结算周期"),
            (Statement(period="2030/02/28 - 2030/02/01"), "结算周期"),
            (Statement(second_account=True), "one account block"),
            (Statement(card="00000005"), "卡号"),
            (Statement(heading="美元活期 USD Current"), "unsupported block"),
            (Statement(closed=False), "does not end on page 2"),
            (Statement(after_rows=[(211.0, "续行摘要")]), "交易日期"),
            (Statement(currency="USD"), "货币"),
            (
                Statement(rows=[("2030/03/01", "来账", "17.59", "0.00", "17.59")]),
                "outside",
            ),  # fmt: skip
            (
                Statement(rows=[("2030/02/01", "来账", "17.59", "17.59", "17.59")]),
                "exactly one",
            ),  # fmt: skip
            (
                Statement(rows=[("2030/02/01", "来账", "0.00", "0.00", "17.59")]),
                "exactly one",
            ),  # fmt: skip
            (
                Statement(rows=[("2030/02/01", "来账", "-17.59", "0.00", "17.59")]),
                "存入",
            ),  # fmt: skip
            (
                Statement(rows=list(reversed(STATEMENT_ROWS))),
                "older than the row above",
            ),  # fmt: skip
            (
                Statement(
                    rows=[
                        STATEMENT_ROWS[0],
                        ("2030/02/18", "来账", "3,690.25", "0.00", "6,022.00"),
                    ]
                ),
                "balance of row 2",
            ),  # fmt: skip
        ],
    )
    def test_rejects_layout(self, tmp_path, statement, reason):
        path = statement.write(tmp_path / "s.pdf")
        with pytest.raises(ValueError, match=reason) as excinfo:
            parse(path)
        _assert_private(str(excinfo.value), path)


def test_rejects_pdf_with_both_titles(tmp_path):
    path = Statement(title="东亚中国个人账户综合月结单 东亚中国个人交易明细").write(
        tmp_path / "s.pdf"
    )
    with pytest.raises(ValueError, match="neither or both titles"):
        parse(path)


def test_statement_wins_its_month_over_export(tmp_path):
    export = Export().write(tmp_path / "e.pdf")
    statement = Statement().write(tmp_path / "s.pdf")
    for paths in ([export, statement], [statement, export]):
        _, kept = select_coverage(BEAChinaDebitProvider(), paths)
        by_file = {
            path: [t.date for t in kept if t.source_file == path] for path in paths
        }
        assert by_file[statement] == [date(2030, 2, 7), date(2030, 2, 18)]
        assert by_file[export] == [
            date(2030, 1, 5),
            date(2030, 1, 12),
            date(2030, 1, 12),
            date(2030, 3, 21),
        ]


def _assert_private(message: str, path: Path) -> None:
    assert str(path) in message
    for secret in (HOLDER, "某分行", "6000", ACCOUNT_NO, "00000007"):
        assert secret not in message
