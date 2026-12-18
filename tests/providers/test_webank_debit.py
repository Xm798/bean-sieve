"""Tests for the WeBank 客户交易明细表 PDF.

Every value is synthetic: dates in 2031, zero-patterned account numbers and
placeholder names. The builder places each cell by its top, the way the
statement prints a table without row rules.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.webank import WeBankDebitProvider
from tests.helpers import run_full_reconcile, select_coverage

ACCOUNT = "6200000000000008521"
HOLDER = "测试用户甲"
HOLDER_PINYIN = "CESHI YONGHU JIA"
CARD = "62000000000|00008521"

X = {
    "date": 37.2,
    "counterparty": 82.04,
    "counterparty_account": 140.06,
    "counterparty_bank": 224.46,
    "summary": 282.49,
    "remark": 340.51,
    "card": 385.35,
}
X1 = {"amount": 494.8, "balance": 560.7}
LABELS = ["交易日期", "对方户名", "对方账号", "对方行名", "摘要", "备注", "交易卡号", "交易金额", "账户余额"]  # fmt: skip
LABEL_X = [*X.values(), 462.76, 528.7]
SINGLE = ("date", "summary", "amount", "balance")

Part = dict[str, list[str]]


def row(
    day: str,
    summary: str,
    amount: str,
    balance: str,
    payee: str = "",
    account: str = "",
    bank: str = "",
    remark: str = "",
    card: str = CARD,
) -> Part:
    """One table row; "|" marks where a cell wraps onto its next line."""
    texts = {
        "date": day,
        "counterparty": payee,
        "counterparty_account": account,
        "counterparty_bank": bank,
        "summary": summary,
        "remark": remark,
        "card": card,
        "amount": amount,
        "balance": balance,
    }
    return {col: text.split("|") for col, text in texts.items() if text}


def head(part: Part) -> Part:
    return {col: lines[:1] for col, lines in part.items()}


def tail(part: Part) -> Part:
    return {col: lines[1:] for col, lines in part.items() if lines[1:]}


# Newest first, as printed; R3 is split by the page break.
R6 = row("20310330", "账户扣划", "-1937.26", "943.77", "测试用户乙", "620000000000|3907", "示例银行")  # fmt: skip
R5 = row("20310328", "财付通扣款", "-78.94", "2881.03", "示例商户乙", "900000007", "示例银行", "40000000|00000000|00006")  # fmt: skip
R4 = row("20310321", "入息", "31.86", "2959.97", card="")
R3 = row("20310305", "理财子转出", "691.84", "2928.11", "示例户名丙|-示例子户-|示例产品丙", "100000000000|00000000002", "示例银行股份|有限公司")  # fmt: skip
R2 = row("20310305", "基金申购", "-1836.29", "2236.27", "示例户名丁|-示例子户-|示例产品丁", "100000000000|00000000001", "示例银行股份|有限公司")  # fmt: skip
R1 = row("20310302", "转账汇款", "4072.56", "4072.56", "测试用户乙", "620000000000|3907", "示例银行股份|有限公司", "备注甲")  # fmt: skip

PAGES: list[list[Part]] = [[R6, R5, R4, head(R3)], [tail(R3), R2, R1]]


@dataclass
class Header:
    account: str = ACCOUNT
    currency: tuple[str, str] = ("人民币", "CNY")
    start: tuple[str, str] = ("2031年03月01日", "2031-03-01")
    end: tuple[str, str] = ("2031年03月31日", "2031-03-31")
    title: str = "深圳前海微众银行客户交易明细表"
    labels: list[str] = field(default_factory=lambda: list(LABELS))


class Pdf:
    def __init__(self) -> None:
        self.doc = pymupdf.open()
        self.page = self.doc.new_page(width=595, height=842)

    def put(self, x: float, top: float, text: str, size: float = 8.0) -> None:
        font = "helv" if text.isascii() else "china-s"
        baseline = top + pymupdf.Font(font).ascender * size
        self.page.insert_text((x, baseline), text, fontname=font, fontsize=size)

    def labelled(
        self, x: float, top: float, label: str, value: str, size: float = 10.0
    ) -> None:
        # A value more than 10pt right of its label stays a cell of its own.
        width = pymupdf.get_text_length(label, "china-s", size)
        self.put(x - width - 12, top, label, size)
        self.put(x, top, value, 10.0)

    def header(self, h: Header) -> None:
        self.put(193.95, 71.96, h.title, 14)
        self.put(162.45, 91.96, "BANK ACCOUNT TRANSACTION DETAILS", 14)
        self.put(110.07, 112.4, "账号/卡号：", 10)
        self.put(169.07, 117.4, h.account, 10)
        self.put(78.21, 122.4, "Account/Card No.：", 5)
        self.labelled(169.07, 140.4, "户名：", HOLDER)
        self.labelled(432.83, 140.4, "币种：", h.currency[0])
        self.labelled(169.07, 150.4, "Account Name：", HOLDER_PINYIN, 5)
        self.labelled(432.83, 150.4, "Currency：", h.currency[1], 5)
        self.labelled(169.07, 168.4, "起始日期：", h.start[0])
        self.labelled(432.83, 168.4, "终止日期：", h.end[0])
        self.labelled(169.07, 178.4, "Start Date(YYYY-MM-DD)：", h.start[1], 5)
        self.labelled(432.83, 178.4, "End Date(YYYY-MM-DD)：", h.end[1], 5)
        for x, label in zip(LABEL_X, h.labels, strict=False):
            self.put(x, 194.12, label)
        for x in LABEL_X:
            self.put(x, 202.12, "Label", 6)

    def part(self, top: float, part: Part, shift: float = 0.0) -> float:
        """Draw a row (or part of one) centred on its tallest cell; return its last line's top."""
        n = max(len(lines) for lines in part.values())
        centre = top + 4 * (n - 1)
        for col, lines in part.items():
            for j, text in enumerate(lines):
                line_top = centre + 8 * (j - (len(lines) - 1) / 2)
                if col in SINGLE:
                    line_top += shift
                if col in X1:
                    x = X1[col] - pymupdf.get_text_length(text, "helv", 8.0)
                else:
                    x = X[col]
                self.put(x, line_top, text)
        return centre + 4 * (n - 1)


def write(
    path: Path,
    pages: list[list[Part]] | None = None,
    *,
    headers: dict[int, Header] | None = None,
    footers: dict[int, str | None] | None = None,
    extra: Sequence[tuple[int, float, float, str]] = (),
) -> Path:
    """Write the statement; ``headers``/``footers`` override a page (1-based)."""
    pages = PAGES if pages is None else pages
    pdf = Pdf()
    for number, parts in enumerate(pages, start=1):
        if number > 1:
            pdf.page = pdf.doc.new_page(width=595, height=842)
        pdf.header((headers or {}).get(number, Header()))
        top = 235.12
        last = 235.12 - 12
        for part in parts:
            # The first part of a row split by the page break prints its
            # single-line cells half a point lower.
            shift = 0.5 if number < len(pages) and part is parts[-1] else 0.0
            last = pdf.part(top, part, shift)
            top = last + 12
        footer = (footers or {}).get(number, f"第{number}页共{len(pages)}页")
        footer_top = 768.12 if number < len(pages) else last + 20
        if footer is not None:
            pdf.put(169.7, footer_top, footer)
        pdf.put(298.95, footer_top, "打印时间：2031-04-01 09:00:00")
        pdf.put(35.2, 799.78, "微众银行", 7)
        pdf.put(35.2, 810.92, "WeBank Co.,Ltd.")
        for page, top_, x, text in extra:
            if page == number:
                pdf.put(x, top_, text)
    pdf.doc.save(path)
    pdf.doc.close()
    return path


def _with(index: int, **cells: str) -> list[list[Part]]:
    """PAGES with cells of row ``index`` (0-based in printed order, page 1) replaced."""
    first = [dict(part) for part in PAGES[0]]
    for col, text in cells.items():
        if text:
            first[index][col] = text.split("|")
        else:
            first[index].pop(col, None)
    return [first, PAGES[1]]


def _parse(path: Path):
    return WeBankDebitProvider().parse(path)


class TestDetection:
    def test_detects_the_export_by_content(self, tmp_path: Path):
        path = write(tmp_path / "anything.pdf")
        assert WeBankDebitProvider.can_handle(path)
        assert isinstance(auto_detect_provider(path), WeBankDebitProvider)
        assert isinstance(get_provider("webank_debit"), WeBankDebitProvider)

    def test_asset_statement_is_not_claimed(self, tmp_path: Path):
        pdf = Pdf()
        pdf.put(40, 60, "微众银行App个人账户资产对账单（月报）- 2031年03月", 12)
        pdf.put(40, 90, "账号/卡号：")
        pdf.put(100, 90, "6200 0000 0000 0001 234")
        pdf.put(40, 110, "资产概览")
        pdf.put(40, 130, "截止日期：2031-03-31")
        pdf.put(40, 150, "交易日期")
        pdf.put(100, 150, "摘要/备注")
        path = tmp_path / "asset.pdf"
        pdf.doc.save(path)
        assert not WeBankDebitProvider.can_handle(path)
        assert auto_detect_provider(path) is None


class TestParse:
    def test_rows_oldest_first_with_signs_flipped(self, tmp_path: Path):
        txns = _parse(write(tmp_path / "x.pdf"))

        assert [t.date for t in txns] == [
            date(2031, 3, 2),
            date(2031, 3, 5),
            date(2031, 3, 5),
            date(2031, 3, 21),
            date(2031, 3, 28),
            date(2031, 3, 30),
        ]
        assert [t.amount for t in txns] == [
            Decimal("-4072.56"),
            Decimal("1836.29"),
            Decimal("-691.84"),
            Decimal("-31.86"),
            Decimal("78.94"),
            Decimal("1937.26"),
        ]
        assert [t.source_line for t in txns] == [6, 5, 4, 3, 2, 1]

    def test_row_fields(self, tmp_path: Path):
        r1, r2, r3, r4, r5, _ = _parse(write(tmp_path / "x.pdf"))

        assert r1.description == "转账汇款 | 备注甲"
        assert r1.payee == "测试用户乙"
        assert r1.time is None
        assert r1.order_id is None
        assert r1.currency == "CNY"
        assert r1.card_last4 == "8521"
        assert r1.provider == "webank_debit"
        assert r1.metadata == {
            "summary": "转账汇款",
            "remark": "备注甲",
            "balance": "4072.56",
            "counterparty_account": "6200000000003907",
            "counterparty_bank": "示例银行股份有限公司",
        }
        assert r2.payee == "示例户名丁-示例子户-示例产品丁"
        assert r2.metadata["counterparty_account"] == "10000000000000000000001"
        assert r4.payee is None
        assert r4.card_last4 == "8521"
        assert r4.metadata == {"summary": "入息", "balance": "2959.97"}
        assert r5.description == "财付通扣款 | 400000000000000000006"

    def test_row_split_by_the_page_break_is_joined(self, tmp_path: Path):
        r3 = _parse(write(tmp_path / "x.pdf"))[2]

        assert r3.description == "理财子转出"
        assert r3.payee == "示例户名丙-示例子户-示例产品丙"
        assert r3.metadata == {
            "summary": "理财子转出",
            "balance": "2928.11",
            "counterparty_account": "10000000000000000000002",
            "counterparty_bank": "示例银行股份有限公司",
        }

    def test_statement_period_is_the_printed_range(self, tmp_path: Path):
        txns = _parse(write(tmp_path / "x.pdf"))
        assert {t.statement_period for t in txns} == {
            (date(2031, 3, 1), date(2031, 3, 31))
        }

    def test_holder_never_reaches_the_rows(self, tmp_path: Path):
        txns = _parse(write(tmp_path / "x.pdf"))
        dumped = repr([t.model_dump() for t in txns])
        assert HOLDER not in dumped
        assert HOLDER_PINYIN not in dumped
        assert ACCOUNT not in dumped

    def test_zero_amount_row_is_dropped_after_the_balance_check(self, tmp_path: Path):
        zero = row("20310325", "入息", "0.00", "2959.97", card="")
        path = write(tmp_path / "x.pdf", [[R6, R5, zero, R4, head(R3)], PAGES[1]])
        assert len(_parse(path)) == 6

        broken = row("20310325", "入息", "0.00", "2959.98", card="")
        path = write(tmp_path / "y.pdf", [[R6, R5, broken, R4, head(R3)], PAGES[1]])
        _raises(path, "balance of row 2 .* does not follow from row 3")

    def test_one_page_without_rows(self, tmp_path: Path):
        provider = WeBankDebitProvider()
        path = write(tmp_path / "x.pdf", [[]])
        assert provider.parse(path) == []
        (coverage,) = provider.coverage(path, [])
        assert (coverage.account, coverage.start, coverage.end) == (
            "8521",
            date(2031, 3, 1),
            date(2031, 3, 31),
        )

    def test_row_split_across_two_page_breaks(self, tmp_path: Path):
        tall = row("20310305", "理财子转出", "691.84", "2928.11", "名甲", "100000000000", "示例银行")  # fmt: skip
        path = write(
            tmp_path / "x.pdf",
            [[R6, R5, R4, head(tall)], [{"counterparty": ["名乙"]}], [{"counterparty": ["名丙"], "card": ["00008521"]}, R2, R1]],
        )  # fmt: skip
        assert _parse(path)[2].payee == "名甲名乙名丙"

    def test_page_break_between_whole_rows(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", [[R6, R5], [R4, R3, R2, R1]])
        assert len(_parse(path)) == 6

    def test_interest_row_matches_the_ledger(self, tmp_path: Path):
        config = """
providers:
  webank_debit:
    accounts:
      "8521": Assets:Bank:WeBank
"""
        ledger = """
2031-01-01 open Assets:Bank:WeBank
2031-01-01 open Income:Bank:Interest

2031-03-21 * "interest"
  Assets:Bank:WeBank  31.86 CNY
  Income:Bank:Interest
"""
        result = run_full_reconcile(
            tmp_path, [write(tmp_path / "x.pdf")], config, ledger
        )
        assert len(result.matched) == 1
        assert len(result.missing) == 5
        assert result.extra == []


class TestCoverage:
    def test_covers_the_printed_range_with_the_rows(self, tmp_path: Path):
        provider = WeBankDebitProvider()
        path = write(tmp_path / "x.pdf")
        txns = provider.parse(path)

        (coverage,) = provider.coverage(path, txns)
        assert (coverage.account, coverage.start, coverage.end) == (
            "8521",
            date(2031, 3, 1),
            date(2031, 3, 31),
        )
        assert coverage.rows == txns
        assert coverage.source == "export"
        assert coverage.clip
        assert coverage.itemized

    def test_coverage_before_parse_raises(self, tmp_path: Path):
        with pytest.raises(RuntimeError, match="before parse"):
            WeBankDebitProvider().coverage(tmp_path / "x.pdf", [])

    def test_failed_parse_leaves_no_coverage(self, tmp_path: Path):
        provider = WeBankDebitProvider()
        path = write(tmp_path / "x.pdf")
        provider.parse(path)
        write(path, footers={2: None})
        with pytest.raises(ValueError):
            provider.parse(path)
        with pytest.raises(RuntimeError, match="before parse"):
            provider.coverage(path, [])

    @pytest.mark.parametrize("reverse", [False, True])
    def test_adjacent_exports_keep_every_row(self, tmp_path: Path, reverse: bool):
        early = Header(end=("2031年03月20日", "2031-03-20"))
        late = Header(start=("2031年03月21日", "2031-03-21"))
        paths = [
            write(tmp_path / "early.pdf", [[head(R3)], [tail(R3), R2, R1]], headers={1: early, 2: early}),
            write(tmp_path / "late.pdf", [[R6, R5, R4]], headers={1: late}),
        ]  # fmt: skip

        selection, kept = select_coverage(WeBankDebitProvider(), paths[::-1] if reverse else paths)  # fmt: skip

        assert len(kept) == 6
        assert selection.mismatches == []

    @pytest.mark.parametrize("reverse", [False, True])
    def test_overlapping_exports_keep_each_row_once(
        self, tmp_path: Path, reverse: bool
    ):
        whole = write(tmp_path / "whole.pdf")
        later = Header(start=("2031年03月20日", "2031-03-20"))
        tail_export = write(tmp_path / "tail.pdf", [[R6, R5, R4]], headers={1: later})

        paths = [tail_export, whole]
        selection, kept = select_coverage(WeBankDebitProvider(), paths[::-1] if reverse else paths)  # fmt: skip

        assert sorted(t.source_line for t in kept) == [1, 2, 3, 4, 5, 6]
        assert len(kept) == 6
        assert selection.mismatches == []


def _raises(path: Path, match: str) -> None:
    with pytest.raises(ValueError, match=match) as info:
        _parse(path)
    message = str(info.value)
    assert str(path) in message
    for private in (HOLDER, HOLDER_PINYIN, ACCOUNT):
        assert private not in message


class TestErrors:
    def test_dateless_band_on_the_first_page(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", [[tail(R3), R6]])
        _raises(path, "page 1 has a band of cells without a date")

    def test_dateless_band_mid_page(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", [[R6, tail(R3), R5]])
        _raises(path, "page 1 has a band of cells without a date")

    def test_fragment_holding_an_amount(self, tmp_path: Path):
        fragment = {**tail(R3), "amount": ["1.00"]}
        path = write(tmp_path / "x.pdf", [PAGES[0], [fragment, R2, R1]])
        _raises(path, "page 2 has a band of cells without a date")

    def test_fragment_after_a_page_without_rows(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", [[], [tail(R3), R2, R1]])
        _raises(path, "page 2 has a band of cells without a date")

    def test_two_dates_in_one_band(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", extra=[(1, 244.0, 37.2, "20310329")])
        _raises(path, "page 1 has a band of rows with 2 dates")

    def test_body_cell_outside_the_columns(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", extra=[(1, 239.12, 570.0, "9")])
        _raises(path, "page 1 has a body cell outside every column")

    def test_balance_off_by_one_cent(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", _with(1, balance="2881.04"))
        _raises(path, r"balance of row 1 \(page 1\) does not follow from row 2")

    def test_same_date_rows_in_the_wrong_order(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", [[R6, R5, R4], [R2, R3, R1]])
        _raises(path, "balance of row")

    def test_card_differs_from_the_header(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", _with(0, card="62000000000|00006140"))
        _raises(path, r"row 1 \(page 1\) names another 交易卡号")

    def test_row_outside_the_range(self, tmp_path: Path):
        later = Header(start=("2031年03月03日", "2031-03-03"))
        path = write(tmp_path / "x.pdf", headers={1: later, 2: later})
        _raises(path, r"row 6 \(page 2\) lies outside the printed range")

    def test_dates_increase(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", _with(0, date="20310301"))
        _raises(path, r"row 2 \(page 1\) is newer than the row above it")

    def test_page_prints_another_range(self, tmp_path: Path):
        other = Header(end=("2031年03月30日", "2031-03-30"))
        _raises(
            write(tmp_path / "x.pdf", headers={2: other}),
            "page 2 prints another account, currency or range",
        )

    def test_page_prints_another_account(self, tmp_path: Path):
        other = "6200000000000006140"
        path = write(tmp_path / "x.pdf", headers={2: Header(account=other)})
        _raises(path, "page 2 prints another account, currency or range")
        with pytest.raises(ValueError) as info:
            _parse(path)
        assert other not in str(info.value)

    def test_duplicated_page_number(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", extra=[(1, 700.0, 169.7, "第1页共2页")])
        _raises(path, "page 1 has no single page number")

    @pytest.mark.parametrize(
        "footer", [None, "第1页共2页", "第2页共3页", "第2页 共2页"]
    )
    def test_bad_page_number(self, tmp_path: Path, footer: str | None):
        path = write(tmp_path / "x.pdf", footers={2: footer})
        _raises(path, "page 2 (has no single page number|is numbered)")

    @pytest.mark.parametrize("amount", ["+691.84", "1,691.84", "691.8", "-"])
    def test_bad_amount(self, tmp_path: Path, amount: str):
        path = write(tmp_path / "x.pdf", _with(2, amount=amount))
        _raises(path, r"row 3 \(page 1\) has an unreadable 交易金额")

    @pytest.mark.parametrize("balance", ["-2959.97", "2,959.97", ""])
    def test_bad_balance(self, tmp_path: Path, balance: str):
        path = write(tmp_path / "x.pdf", _with(2, balance=balance))
        _raises(path, r"row 3 \(page 1\) has an unreadable 账户余额")

    @pytest.mark.parametrize("day", ["20310231", "2031032"])
    def test_bad_date(self, tmp_path: Path, day: str):
        path = write(tmp_path / "x.pdf", _with(2, date=day))
        _raises(path, r"row 3 \(page 1\) has an unreadable 交易日期")

    def test_missing_summary(self, tmp_path: Path):
        _raises(write(tmp_path / "x.pdf", _with(2, summary="")), "row 3 .* no 摘要")

    def test_unsupported_currency(self, tmp_path: Path):
        usd = Header(currency=("美元", "USD"))
        _raises(
            write(tmp_path / "x.pdf", headers={1: usd, 2: usd}),
            "page 1 prints an unsupported currency",
        )

    @pytest.mark.parametrize(
        "header",
        [
            Header(start=("2031年03月02日", "2031-03-01")),
            Header(start=("2031年04月01日", "2031-04-01")),
            Header(end=("2031年02月30日", "2031-02-30")),
            Header(end=("2031年03月31日", "2031/03/31")),
        ],
    )
    def test_unreadable_range(self, tmp_path: Path, header: Header):
        path = write(tmp_path / "x.pdf", headers={1: header})
        _raises(path, "page 1 has an unreadable range")

    @pytest.mark.parametrize("account", ["6200****00008521", "620000000000"])
    def test_unreadable_account(self, tmp_path: Path, account: str):
        path = write(tmp_path / "x.pdf", headers={1: Header(account=account)})
        _raises(path, "page 1 has an unreadable 账号/卡号")

    def test_missing_title(self, tmp_path: Path):
        path = write(tmp_path / "x.pdf", headers={2: Header(title="其他标题")})
        _raises(path, "page 2 has no title")

    def test_column_header_differs(self, tmp_path: Path):
        labels = [*LABELS[:4], "备注", "摘要", *LABELS[6:]]
        path = write(tmp_path / "x.pdf", headers={1: Header(labels=labels)})
        _raises(path, "page 1 has no column header")
