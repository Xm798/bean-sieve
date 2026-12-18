"""Tests for Shanghai Pudong Development Bank (浦发银行) debit card provider.

All sample data is synthetic: future dates (2030), round amounts, and
placeholder names and accounts. Nothing is copied from real statements.
"""

from datetime import date, time
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

import pytest

from bean_sieve.providers import get_provider
from bean_sieve.providers.banks.debit.spdb import SPDBDebitProvider
from tests.helpers import run_full_reconcile

# Columns of the ruled transaction table: 交易日期 | 交易时间 | 交易账号 |
# 交易名称 | 交易金额 | 账户余额 | 对手姓名 | 对手账号 | 交易摘要.
_COL_WIDTH = 55
_HEADER_CELLS = [
    "交易日期\nDate",
    "交易时间\nTime",
    "交易账号\nTransaction\nAccount",
    "交易名称\nTransaction\nName",
    "交易金额\nTransaction\nAmount",
    "账户余额\nBalance",
    "对手姓名\nCounter\nParty",
    "对手账号\nOpponent\nAccount",
    "交易摘要\nSummary",
]
_LINE_HEIGHT = 9
_ACCOUNT = "6200000000001234"

# Cells wrap at the column width, so a long value spans several lines.
INCOME = [
    "20300105",
    "093000",
    "62000000000\n01234",
    "测试汇入\n30010500000\n001",
    "110.00",
    "110.00",
    "测试用户",
    "620000000\n0005678",
    "摘要甲",
]
EXPENSE = [
    "20300110",
    "120500",
    "62000000000\n01234",
    "测试支付-渠\n道",
    "-20.00",
    "90.00",
    "商户甲有限\n公司",
    "100000001",
    "",
]
REFUND = [
    "20300112",
    "081500",
    "62000000000\n01234",
    "测试支付-渠\n道退款",
    "5.00",
    "95.00",
    "商户甲有限\n公司",
    "100000001",
    "",
]
TRANSFER = [
    "20300120",
    "200000",
    "62000000000\n01234",
    "测试还款\n5678",
    "-30.00",
    "65.00",
    "测试用户",
    "400000000\n0005678",
    "",
]


def _build_statement(
    path: Path,
    pages: list[list[list[str]]],
    period: str = "20300101-20300131",
    header: list[str] = _HEADER_CELLS,
    title: bool = True,
    border: bool = False,
    centred: bool = False,
    unframed_header: tuple[int, ...] = (),
) -> Path:
    """Write a synthetic SPDB transaction-statement PDF, one row list per page.

    Each row lists its cells in the order of ``header``. ``border`` draws a
    frame around each page's table before its cells, ``centred`` centres a
    cell's lines vertically in its row, and the header cells at the
    ``unframed_header`` indexes get no rectangle of their own.
    """
    import pymupdf

    doc = pymupdf.open()
    for page_num, rows in enumerate(pages):
        page = doc.new_page(width=595, height=842)

        def put(x: float, y: float, text: str, page=page) -> None:
            page.insert_text((x, y), text, fontsize=5, fontname="china-s")

        y = 60.0
        if page_num == 0:
            if title:
                put(138, 50, "上海浦东发展银行个人客户交易流水专用回单")
            put(126, 70, "Transaction Statement of Shanghai Pudong Development Bank")
            put(90, 92, f"户名: 测试用户  账号: {_ACCOUNT}  起止日期: {period}")
            put(90, 112, "Name: TEST USER  Account No:  Start & End Date")
            put(90, 132, "币种: 人民币  钞汇标志: 钞户  交易类型: 全部")
            put(90, 152, "Currency: CNY  Cash/Exchange: Cash  Transaction Type: ALL")
            y = 161.0
            table_rows = [header, *rows]
        else:
            table_rows = rows

        col_x = [20 + _COL_WIDTH * i for i in range(len(header) + 1)]
        line_counts = [max(c.count("\n") + 1 for c in cells) for cells in table_rows]
        if border:
            height = sum(_LINE_HEIGHT * n + 6 for n in line_counts)
            page.draw_rect(pymupdf.Rect(col_x[0], y, col_x[-1], y + height), width=1)
        for row_index, (cells, count) in enumerate(
            zip(table_rows, line_counts, strict=True)
        ):
            height = _LINE_HEIGHT * count + 6
            is_header = page_num == 0 and row_index == 0
            for col, ((left, right), cell) in enumerate(
                zip(pairwise(col_x), cells, strict=True)
            ):
                if not (is_header and col in unframed_header):
                    rect = pymupdf.Rect(left, y, right, y + height)
                    page.draw_rect(rect, width=0.5)
                lines = cell.split("\n")
                offset = (count - len(lines)) * _LINE_HEIGHT / 2 if centred else 0
                for i, line in enumerate(lines):
                    put(left + 2, y + 9 + offset + i * _LINE_HEIGHT, line)
            y += height
        put(250, 800, f"第{page_num + 1}页/共{len(pages)}页，Page 1 of 1")

    doc.save(path)
    doc.close()
    return path


class TestDetection:
    def test_provider_registration(self):
        provider = get_provider("spdb_debit")
        assert isinstance(provider, SPDBDebitProvider)
        assert provider.provider_name == "浦发银行借记卡"
        assert provider.supported_formats == [".pdf"]

    def test_detects_statement_by_content(self, tmp_path: Path):
        path = _build_statement(tmp_path / "statement.pdf", [[INCOME]])
        assert SPDBDebitProvider.can_handle(path)

    def test_rejects_other_pdf(self, tmp_path: Path):
        import pymupdf

        path = tmp_path / "statement.pdf"
        doc = pymupdf.open()
        doc.new_page().insert_text((50, 50), "Monthly Statement")
        doc.save(path)
        doc.close()
        assert not SPDBDebitProvider.can_handle(path)

    def test_rejects_other_formats(self, tmp_path: Path):
        path = tmp_path / "statement.xls"
        path.write_bytes(b"")
        assert not SPDBDebitProvider.can_handle(path)


class TestParse:
    def test_amount_signs(self, tmp_path: Path):
        path = _build_statement(
            tmp_path / "statement.pdf", [[INCOME, EXPENSE, REFUND, TRANSFER]]
        )
        txns = SPDBDebitProvider().parse(path)
        assert [t.amount for t in txns] == [
            Decimal("-110.00"),
            Decimal("20.00"),
            Decimal("-5.00"),
            Decimal("30.00"),
        ]
        assert all(t.currency == "CNY" for t in txns)
        assert all(t.card_last4 == "1234" for t in txns)

    def test_row_fields(self, tmp_path: Path):
        path = _build_statement(tmp_path / "statement.pdf", [[INCOME, EXPENSE]])
        income, expense = SPDBDebitProvider().parse(path)

        assert income.date == date(2030, 1, 5)
        assert income.time == time(9, 30, 0)
        assert income.description == "测试汇入"
        assert income.payee == "测试用户"
        assert income.metadata == {
            "balance": "110.00",
            "counterparty_account": "6200000000005678",
            "reference": "30010500000001",
            "summary": "摘要甲",
        }

        assert expense.description == "测试支付-渠道"
        assert expense.payee == "商户甲有限公司"
        assert expense.metadata == {
            "balance": "90.00",
            "counterparty_account": "100000001",
        }

    def test_card_suffix_in_name_is_reference(self, tmp_path: Path):
        path = _build_statement(tmp_path / "statement.pdf", [[TRANSFER]])
        (txn,) = SPDBDebitProvider().parse(path)
        assert txn.description == "测试还款"
        assert txn.metadata["reference"] == "5678"

    def test_rows_continue_on_later_pages(self, tmp_path: Path):
        path = _build_statement(
            tmp_path / "statement.pdf", [[INCOME, EXPENSE], [REFUND, TRANSFER]]
        )
        txns = SPDBDebitProvider().parse(path)
        assert [t.date.day for t in txns] == [5, 10, 12, 20]
        assert len({t.source_line for t in txns}) == 4

    @pytest.mark.parametrize("centred", [False, True])
    def test_wrapped_cell_continues_on_next_page(self, tmp_path: Path, centred):
        continued = ["", "", "", "续行", "", "", "公司续行", "", ""]
        path = _build_statement(
            tmp_path / "statement.pdf",
            [[INCOME, EXPENSE], [continued, REFUND]],
            centred=centred,
        )
        _, expense, refund = SPDBDebitProvider().parse(path)
        assert expense.description == "测试支付-渠道续行"
        assert expense.payee == "商户甲有限公司公司续行"
        assert refund.description == "测试支付-渠道退款"

    def test_columns_follow_header_labels(self, tmp_path: Path):
        # Swap 交易金额 and 账户余额 and add a column the parser does not read.
        order = [0, 1, 2, 3, 5, 4, 6, 7, 8]
        header = [_HEADER_CELLS[i] for i in order] + ["备注\nRemark"]
        rows = [[row[i] for i in order] + ["备注甲"] for row in (INCOME, EXPENSE)]
        path = _build_statement(tmp_path / "statement.pdf", [rows], header=header)
        income, expense = SPDBDebitProvider().parse(path)
        assert [income.amount, expense.amount] == [Decimal("-110.00"), Decimal("20.00")]
        assert [income.metadata["balance"], expense.metadata["balance"]] == [
            "110.00",
            "90.00",
        ]
        assert expense.payee == "商户甲有限公司"

    def test_table_border_leaves_columns_to_their_cells(self, tmp_path: Path):
        path = _build_statement(
            tmp_path / "statement.pdf", [[INCOME, EXPENSE], [REFUND]], border=True
        )
        txns = SPDBDebitProvider().parse(path)
        assert [t.amount for t in txns] == [
            Decimal("-110.00"),
            Decimal("20.00"),
            Decimal("-5.00"),
        ]
        assert txns[1].payee == "商户甲有限公司"

    def test_overlapping_column_cells_raise(self, tmp_path: Path):
        # Without a cell of its own, 交易金额 spans the whole table border.
        path = _build_statement(
            tmp_path / "statement.pdf",
            [[INCOME]],
            border=True,
            unframed_header=(4,),
        )
        with pytest.raises(ValueError, match="column cells overlap") as excinfo:
            SPDBDebitProvider().parse(path)
        assert str(path) in str(excinfo.value)

    def test_centred_cells_stay_in_their_row(self, tmp_path: Path):
        # The name's first line prints above the line carrying the date.
        expense = [*EXPENSE[:3], "测试支付-渠\n道\n二", *EXPENSE[4:]]
        path = _build_statement(
            tmp_path / "statement.pdf", [[INCOME, expense, REFUND]], centred=True
        )
        income, expense_txn, refund = SPDBDebitProvider().parse(path)
        assert income.description == "测试汇入"
        assert income.metadata["reference"] == "30010500000001"
        assert expense_txn.description == "测试支付-渠道二"
        assert expense_txn.payee == "商户甲有限公司"
        assert refund.description == "测试支付-渠道退款"

    def test_wrapped_latin_word_joins_without_space(self, tmp_path: Path):
        expense = [*EXPENSE[:6], "paye\ne-a", *EXPENSE[7:]]
        path = _build_statement(tmp_path / "statement.pdf", [[expense]])
        (txn,) = SPDBDebitProvider().parse(path)
        assert txn.payee == "payee-a"

    def test_undated_row_raises(self, tmp_path: Path):
        totals = ["", "", "", "", "90.00", "", "", "", ""]
        path = _build_statement(tmp_path / "statement.pdf", [[INCOME, totals]])
        with pytest.raises(ValueError, match="交易金额 cell lies outside") as excinfo:
            SPDBDebitProvider().parse(path)
        assert str(path) in str(excinfo.value)

    def test_renamed_optional_header_raises(self, tmp_path: Path):
        header = [*_HEADER_CELLS[:6], "交易对手\nCounter\nParty", *_HEADER_CELLS[7:]]
        path = _build_statement(tmp_path / "statement.pdf", [[INCOME]], header=header)
        with pytest.raises(ValueError, match="no 对手姓名 column header") as excinfo:
            SPDBDebitProvider().parse(path)
        assert str(path) in str(excinfo.value)

    def test_missing_required_header_raises(self, tmp_path: Path):
        header = [_HEADER_CELLS[i] for i in range(9) if i != 4]
        rows = [[cell for i, cell in enumerate(INCOME) if i != 4]]
        path = _build_statement(tmp_path / "statement.pdf", [rows], header=header)
        with pytest.raises(ValueError, match="no 交易金额 column header") as excinfo:
            SPDBDebitProvider().parse(path)
        assert str(path) in str(excinfo.value)

    def test_missing_title_raises(self, tmp_path: Path):
        path = _build_statement(tmp_path / "statement.pdf", [[INCOME]], title=False)
        with pytest.raises(ValueError, match="no SPDB statement title") as excinfo:
            SPDBDebitProvider().parse(path)
        assert str(path) in str(excinfo.value)

    def test_unreadable_amount_raises(self, tmp_path: Path):
        row = [*INCOME[:4], "amount-x", *INCOME[5:]]
        path = _build_statement(tmp_path / "statement.pdf", [[row]])
        with pytest.raises(ValueError, match="row 1: unreadable 交易金额"):
            SPDBDebitProvider().parse(path)

    def test_statement_period_from_header(self, tmp_path: Path):
        path = _build_statement(
            tmp_path / "statement.pdf", [[INCOME, EXPENSE]], period="20300101-20300131"
        )
        txns = SPDBDebitProvider().parse(path)
        assert {t.statement_period for t in txns} == {
            (date(2030, 1, 1), date(2030, 1, 31))
        }


CONFIG = """
defaults:
  currency: CNY
  date_tolerance: 0

providers:
  spdb_debit:
    accounts:
      "1234": Assets:Bank:SPDB:1234
"""

LEDGER = """
2029-01-01 open Assets:Bank:SPDB:1234
2029-01-01 open Expenses:Food
2029-01-01 open Expenses:Misc

2029-12-28 * "payee-before-period" "previous period"
  Assets:Bank:SPDB:1234  -6.00 CNY
  Expenses:Misc

2030-01-10 * "商户甲有限公司" "测试支付-渠道"
  Assets:Bank:SPDB:1234  -20.00 CNY
  Expenses:Food

2030-01-25 * "payee-in-period" "not on statement"
  Assets:Bank:SPDB:1234  -7.00 CNY
  Expenses:Misc

2030-02-03 * "payee-after-period" "next period"
  Assets:Bank:SPDB:1234  -8.00 CNY
  Expenses:Misc
"""


def test_reconcile_follows_statement_period(tmp_path: Path):
    statement = _build_statement(tmp_path / "statement.pdf", [[INCOME, EXPENSE]])
    result = run_full_reconcile(tmp_path, [statement], CONFIG, LEDGER)

    assert [txn.amount for txn, _ in result.matched] == [Decimal("20.00")]
    assert [t.amount for t in result.missing] == [Decimal("-110.00")]
    # Inside the printed period but past the last row: still Extra.
    assert [e.txn.date for e in result.extra] == [date(2030, 1, 25)]
