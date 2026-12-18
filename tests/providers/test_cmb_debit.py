from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.cmb import CMBDebitProvider

BOM = "\ufeff"


def create_cmb_debit_csv(
    tmp_path: Path,
    rows: list[dict],
    card_suffix: str = "4321",
    filename: str = "CMB_test.csv",
) -> Path:
    """Create a sample CMB debit card CSV file.

    Args:
        tmp_path: Temporary directory path
        rows: List of row dicts with keys: date, time, income, expense,
              balance, type, remark
        card_suffix: Last 4 digits of card number
        filename: Output filename
    """
    lines = [
        f'{BOM}"# 招商银行交易记录"',
        '"# 导出时间: [            2026-03-22 23:52:22]"',
        f'"# 账    号: [一卡通:6214********{card_suffix}   招商银行]"',
        '"# 币    种: [                         人民币]"',
        '"# 起始日期: [20260201]   终止日期: [20260331]"',
        '"# 过滤设置:  无"',
        "",
        '"交易日期","交易时间","收入","支出","余额","交易类型","交易备注"',
    ]

    for row in rows:
        income = row.get("income", "")
        expense = row.get("expense", "")
        balance = row.get("balance", "10000.00")
        fields = [
            f'"\t{row["date"]}"',
            f'"\t{row.get("time", "12:00:00")}"',
            f'"{income}"',
            f'"{expense}"',
            f'"{balance}"',
            f'"{row.get("type", "")}"',
            f'"\t{row.get("remark", "")}"',
        ]
        lines.append(",".join(fields))

    lines.append("")
    lines.append('"# 收入合计: 1 笔，共 100.00 元"')
    lines.append('"# 支出合计: 1 笔，共 100.00 元"')

    file_path = tmp_path / filename
    file_path.write_text("\n".join(lines), encoding="utf-8")
    return file_path


@pytest.fixture
def cmb_debit_csv(tmp_path: Path) -> Path:
    rows = [
        {
            "date": "20260115",
            "time": "10:30:00",
            "income": "2.50",
            "type": "账户结息",
            "remark": "结息：2.50扣税：0 ",
        },
        {
            "date": "20260112",
            "time": "18:45:20",
            "income": "5000.00",
            "type": "汇入汇款",
            "remark": " 张*三",
        },
        {
            "date": "20260108",
            "time": "09:15:30",
            "expense": "200.00",
            "type": "银联在线支付",
            "remark": "银联在线支付，某银行信用卡中心还款业务 ",
        },
        {
            "date": "20260103",
            "time": "14:20:00",
            "expense": "3000.00",
            "type": "转账汇款",
            "remark": "转账 李*四",
        },
    ]
    return create_cmb_debit_csv(tmp_path, rows)


class TestCMBDebitProvider:
    def test_provider_registration(self) -> None:
        provider = get_provider("cmb_debit")
        assert isinstance(provider, CMBDebitProvider)
        assert provider.provider_id == "cmb_debit"
        assert provider.provider_name == "招商银行借记卡"
        assert ".csv" in provider.supported_formats

    def test_can_handle(self, tmp_path: Path) -> None:
        csv_file = tmp_path / "CMB_6214_test.csv"
        csv_file.write_text(f'{BOM}"# 招商银行交易记录"\n', encoding="utf-8")

        assert CMBDebitProvider.can_handle(csv_file)
        assert not CMBDebitProvider.can_handle(Path("random_file.csv"))
        assert not CMBDebitProvider.can_handle(Path("CMB_test.xlsx"))

    def test_parse_transactions(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)
        assert [t.date for t in transactions] == [
            date(2026, 1, 3),
            date(2026, 1, 8),
            date(2026, 1, 12),
            date(2026, 1, 15),
        ]
        assert [t.source_line for t in transactions] == [12, 11, 10, 9]

    def test_same_day_csv_rows_come_out_in_booking_order(self, tmp_path: Path) -> None:
        file_path = create_cmb_debit_csv(
            tmp_path,
            [
                {"date": "20300109", "time": "10:00:00", "expense": "30.00", "balance": "940.00", "type": "快捷支付", "remark": "third"},
                {"date": "20300109", "time": "10:00:00", "expense": "20.00", "balance": "970.00", "type": "快捷支付", "remark": "second"},
                {"date": "20300109", "time": "09:00:00", "expense": "10.00", "balance": "990.00", "type": "快捷支付", "remark": "first"},
            ],
        )  # fmt: skip
        transactions = CMBDebitProvider().parse(file_path)
        assert [t.metadata["remark"] for t in transactions] == [
            "first",
            "second",
            "third",
        ]

    def test_income_transaction(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)
        txn = transactions[3]

        assert txn.date == date(2026, 1, 15)
        assert txn.time == time(10, 30, 0)
        assert txn.amount == Decimal("-2.50")
        assert txn.is_income
        assert "账户结息" in txn.description
        assert txn.provider == "cmb_debit"

    def test_expense_transaction(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)
        txn = transactions[1]

        assert txn.date == date(2026, 1, 8)
        assert txn.amount == Decimal("200.00")
        assert txn.is_expense
        assert "银联在线支付" in txn.description

    def test_transfer_expense(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)
        txn = transactions[0]

        assert txn.amount == Decimal("3000.00")
        assert "转账汇款" in txn.description

    def test_card_last4_extraction(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)

        for txn in transactions:
            assert txn.card_last4 == "4321"

    def test_source_info(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)

        assert transactions[0].source_file == cmb_debit_csv
        assert transactions[0].source_line is not None
        assert transactions[0].source_line > 0

    def test_time_parsing(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)

        assert transactions[2].time == time(18, 45, 20)

    def test_metadata_contains_type(self, cmb_debit_csv: Path) -> None:
        provider = CMBDebitProvider()
        transactions = provider.parse(cmb_debit_csv)

        assert transactions[3].metadata["type"] == "账户结息"
        assert transactions[1].metadata["type"] == "银联在线支付"


class TestCMBDebitEdgeCases:
    def test_empty_statement(self, tmp_path: Path) -> None:
        file_path = create_cmb_debit_csv(tmp_path, [])
        provider = CMBDebitProvider()
        transactions = provider.parse(file_path)
        assert transactions == []

    def test_footer_lines_skipped(self, tmp_path: Path) -> None:
        rows = [
            {
                "date": "20260101",
                "expense": "100.00",
                "type": "消费",
                "remark": "test",
            },
        ]
        file_path = create_cmb_debit_csv(tmp_path, rows)
        provider = CMBDebitProvider()
        transactions = provider.parse(file_path)
        assert len(transactions) == 1

    def test_description_building(self, tmp_path: Path) -> None:
        rows = [
            {
                "date": "20260101",
                "expense": "50.00",
                "type": "网联协议支付",
                "remark": "财付通-微信支付-企业微信红包 ",
            },
        ]
        file_path = create_cmb_debit_csv(tmp_path, rows)
        provider = CMBDebitProvider()
        transactions = provider.parse(file_path)

        desc = transactions[0].description
        assert "网联协议支付" in desc
        assert "财付通-微信支付-企业微信红包" in desc

    def test_gbk_encoding_fallback(self, tmp_path: Path) -> None:
        content = "\n".join(
            [
                '"# 招商银行交易记录"',
                '"# 导出时间: [            2026-03-22 23:52:22]"',
                '"# 账    号: [一卡通:6214********1234   招商银行]"',
                '"# 币    种: [                         人民币]"',
                '"# 起始日期: [20260201]   终止日期: [20260331]"',
                '"# 过滤设置:  无"',
                "",
                '"交易日期","交易时间","收入","支出","余额","交易类型","交易备注"',
                '"\t20260101","\t12:00:00","","100.00","10000.00","消费","\t测试"',
            ]
        )
        file_path = tmp_path / "CMB_gbk_test.csv"
        file_path.write_bytes(content.encode("gbk"))

        provider = CMBDebitProvider()
        transactions = provider.parse(file_path)
        assert len(transactions) == 1
        assert transactions[0].amount == Decimal("100.00")


_PDF_COLUMN_X = (36.0, 99.0, 156.0, 235.0, 308.0, 418.0)
_PDF_LINE = 12.0


def create_cmb_debit_pdf(
    path: Path,
    pages: list[list[tuple[str, ...]]],
    period: str | None = "2030-01-01 -- 2030-01-31",
) -> Path:
    """Write a synthetic 招商银行交易流水 PDF, one row list per page.

    A row is (date, currency, amount, balance, type, counterparty); a newline
    in a cell wraps it onto lines centred on the row, as the bank prints them.
    """
    doc = pymupdf.open()
    for number, rows in enumerate(pages, start=1):
        page = doc.new_page(width=595, height=842)

        def put(x: float, y: float, text: str, page=page) -> None:
            page.insert_text((x, y), text, fontsize=6, fontname="china-s")

        y = 60.0
        if number == 1:
            put(258, 60, "招商银行交易流水")
            put(188, 78, "Transaction Statement of China Merchants Bank")
            if period:
                put(239, 96, period)
            put(36, 134, "户  名：测试用户")
            put(261, 134, "账号：6214000000001234")
            y = 250.0
        for x, label in zip(
            _PDF_COLUMN_X,
            ("记账日期", "货币", "交易金额", "联机余额", "交易摘要", "对手信息"),
            strict=True,
        ):
            put(x, y, label)
        for x, label in zip(
            _PDF_COLUMN_X,
            ("Date", "Currency", "Transaction", "Balance", "Transaction Type"),
            strict=False,
        ):
            put(x, y + 23, label)
        put(_PDF_COLUMN_X[2], y + 35, "Amount")
        put(_PDF_COLUMN_X[5], y + 23, "Counter Party")

        y += 60
        for row in rows:
            for x, cell in zip(_PDF_COLUMN_X, row, strict=True):
                lines = cell.split("\n")
                top = y - (len(lines) - 1) * _PDF_LINE / 2
                for i, line in enumerate(lines):
                    put(x, top + i * _PDF_LINE, line)
            y += 33
        put(540, 806, f"{number}/{len(pages)}")
    doc.save(path)
    doc.close()
    return path


_PDF_INCOME = (
    "2030-01-02",
    "CNY",
    "1,000.00",
    "1,000.00",
    "汇入汇款",
    "payer-a 6222000000000001",
)
_PDF_WRAPPED = (
    "2030-01-03",
    "CNY",
    "-20.00",
    "980.00",
    "长摘要-第一行内容\n第二行（测试）",
    "merchant-b-网络技术有限公\n司 2088000000000001",
)
_PDF_SPACE_WRAP = (
    "2030-01-05",
    "CNY",
    "-30.00",
    "950.00",
    "快捷支付",
    "payee-c-测试专户（对私） \n910000000000000001",
)
_PDF_HKD = ("2030-01-20", "HKD", "50.00", "50.00", "汇入汇款", "PAYER C 600000000001")
_PDF_NO_COUNTERPARTY = ("2030-01-21", "CNY", "0.40", "950.40", "账户结息", "")


class TestCMBDebitPdf:
    def test_detects_by_content(self, tmp_path: Path) -> None:
        path = create_cmb_debit_pdf(tmp_path / "statement.pdf", [[_PDF_INCOME]])
        detected = auto_detect_provider(path)
        assert detected is not None
        assert detected.provider_id == "cmb_debit"

    def test_parses_rows_across_pages(self, tmp_path: Path) -> None:
        path = create_cmb_debit_pdf(
            tmp_path / "CMB_1234.pdf",
            [
                [_PDF_INCOME, _PDF_WRAPPED, _PDF_SPACE_WRAP],
                [_PDF_HKD, _PDF_NO_COUNTERPARTY],
            ],
        )
        transactions = CMBDebitProvider().parse(path)

        assert [t.date for t in transactions] == [
            date(2030, 1, 2),
            date(2030, 1, 3),
            date(2030, 1, 5),
            date(2030, 1, 20),
            date(2030, 1, 21),
        ]
        assert [t.amount for t in transactions] == [
            Decimal("-1000.00"),
            Decimal("20.00"),
            Decimal("30.00"),
            Decimal("-50.00"),
            Decimal("-0.40"),
        ]
        assert [t.currency for t in transactions] == ["CNY", "CNY", "CNY", "HKD", "CNY"]
        assert [t.source_line for t in transactions] == [1, 1, 1, 2, 2]
        assert {t.card_last4 for t in transactions} == {"1234"}
        assert all(t.time is None for t in transactions)

    def test_reads_counterparty_and_type(self, tmp_path: Path) -> None:
        path = create_cmb_debit_pdf(
            tmp_path / "CMB_1234.pdf",
            [
                [
                    _PDF_INCOME,
                    _PDF_WRAPPED,
                    _PDF_SPACE_WRAP,
                    _PDF_HKD,
                    _PDF_NO_COUNTERPARTY,
                ]
            ],
        )
        income, wrapped, space_wrap, hkd, interest = CMBDebitProvider().parse(path)

        assert income.payee == "payer-a"
        assert income.metadata == {
            "type": "汇入汇款",
            "balance": "1000.00",
            "counterparty_account": "6222000000000001",
        }
        assert wrapped.description == "长摘要-第一行内容第二行（测试）"
        assert wrapped.payee == "merchant-b-网络技术有限公司"
        assert wrapped.metadata["counterparty_account"] == "2088000000000001"
        assert space_wrap.payee == "payee-c-测试专户（对私）"
        assert space_wrap.metadata["counterparty_account"] == "910000000000000001"
        assert hkd.payee == "PAYER C"
        assert hkd.metadata["balance"] == "50.00"
        assert interest.payee is None
        assert interest.metadata == {"type": "账户结息", "balance": "950.40"}

    def test_statement_period_is_printed_period(self, tmp_path: Path) -> None:
        path = create_cmb_debit_pdf(tmp_path / "CMB_1234.pdf", [[_PDF_WRAPPED]])
        (txn,) = CMBDebitProvider().parse(path)
        assert txn.statement_period == (date(2030, 1, 1), date(2030, 1, 31))

    def test_missing_period_raises(self, tmp_path: Path) -> None:
        path = create_cmb_debit_pdf(
            tmp_path / "CMB_1234.pdf", [[_PDF_INCOME]], period=None
        )
        with pytest.raises(ValueError, match="statement period"):
            CMBDebitProvider().parse(path)
