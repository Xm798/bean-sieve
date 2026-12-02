from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from bean_sieve.providers import get_provider
from bean_sieve.providers.payment.wechat import WechatProvider
from tests.helpers import write_wechat_csv, write_wechat_xlsx


@pytest.fixture
def wechat_xlsx_file(tmp_path):
    wb = Workbook()
    ws = wb.active
    assert ws is not None

    # 17 rows of metadata
    header_data = [
        ("微信支付账单明细",),
        ("微信昵称：[测试用户]",),
        ("起始时间：[2025-01-01 00:00:00] 终止时间：[2025-01-31 23:59:59]",),
        ("导出类型：[全部]",),
        ("导出时间：[2025-02-01 10:00:00]",),
        (None,),
        ("共3笔记录",),
        ("收入：1笔 100.00元",),
        ("支出：2笔 50.00元",),
        ("中性交易：0笔 0.00元",),
        ("注：",),
        ("1. 测试提示1",),
        ("2. 测试提示2",),
        ("3. 测试提示3",),
        (None,),
        ("----------------------微信支付账单明细列表--------------------",),
        (
            "交易时间",
            "交易类型",
            "交易对方",
            "商品",
            "收/支",
            "金额(元)",
            "支付方式",
            "当前状态",
            "交易单号",
            "商户单号",
            "备注",
        ),
    ]

    data_rows = [
        (
            "2025-01-15 14:30:00",
            "商户消费",
            "瑞幸咖啡",
            "生椰拿铁",
            "支出",
            "¥9.90",
            "招商银行(1234)",
            "支付成功",
            "TX001",
            "M001",
            "/",
        ),
        (
            "2025-01-15 12:00:00",
            "商户消费",
            "公司食堂",
            "午餐",
            "支出",
            "¥15.00",
            "零钱",
            "支付成功",
            "TX002",
            "M002",
            "/",
        ),
        (
            "2025-01-14 10:00:00",
            "转账",
            "张三",
            "转账备注:感谢",
            "收入",
            "¥100.00",
            "/",
            "已收钱",
            "TX003",
            "/",
            "/",
        ),
    ]

    for row in header_data + data_rows:
        ws.append(row)

    file_path = tmp_path / "wechat_test.xlsx"
    wb.save(file_path)
    return file_path


class TestWechatProvider:
    def test_provider_registration(self):
        provider = get_provider("wechat")
        assert isinstance(provider, WechatProvider)
        assert provider.provider_id == "wechat"
        assert provider.provider_name == "微信支付"
        assert ".xlsx" in provider.supported_formats
        assert ".csv" in provider.supported_formats

    def test_can_handle(self):
        assert WechatProvider.can_handle(Path("wechat_statement.xlsx"))
        assert WechatProvider.can_handle(Path("微信账单.csv"))
        assert not WechatProvider.can_handle(Path("wechat_statement.eml"))
        assert not WechatProvider.can_handle(Path("statement.xlsx"))

    def test_parse_xlsx_transactions(self, wechat_xlsx_file):
        provider = WechatProvider()
        transactions = provider.parse(wechat_xlsx_file)

        assert len(transactions) == 3

        expense = transactions[0]
        assert expense.date == date(2025, 1, 15)
        assert expense.time == time(14, 30, 0)
        assert expense.amount == Decimal("9.90")
        assert expense.currency == "CNY"
        assert expense.payee == "瑞幸咖啡"
        assert expense.description == "生椰拿铁"
        assert expense.order_id == "TX001"
        assert expense.provider == "wechat"
        assert expense.is_expense

        income = transactions[2]
        assert income.date == date(2025, 1, 14)
        assert income.amount == Decimal("-100.00")
        assert income.payee == "张三"
        assert income.is_income

    @pytest.mark.parametrize(
        ("value", "expected"), [(2468.0, "2468.00"), (1357.07 + 0.1, "1357.17")]
    )
    def test_numeric_amount_cell_in_cents(self, wechat_xlsx_file, value, expected):
        wb = load_workbook(wechat_xlsx_file)
        ws = wb.active
        assert ws is not None
        row = next(r for r in ws.iter_rows() if r[8].value == "TX001")
        row[5].value = value
        wb.save(wechat_xlsx_file)

        txns = WechatProvider().parse(wechat_xlsx_file)
        (txn,) = [t for t in txns if t.order_id == "TX001"]
        assert str(txn.amount) == expected

    def test_metadata_extraction(self, wechat_xlsx_file):
        provider = WechatProvider()
        transactions = provider.parse(wechat_xlsx_file)

        txn = transactions[0]
        assert txn.metadata["tx_type"] == "商户消费"
        assert txn.metadata["method"] == "招商银行(1234)"
        assert txn.metadata["status"] == "支付成功"
        assert txn.metadata["order_type"] == "支出"

    def test_statement_period_extraction(self, wechat_xlsx_file):
        provider = WechatProvider()
        transactions = provider.parse(wechat_xlsx_file)

        for txn in transactions:
            assert txn.statement_period is not None
            assert txn.statement_period == (date(2025, 1, 1), date(2025, 1, 31))

    def test_neutral_transactions_filtered(self, tmp_path):
        wb = Workbook()
        ws = wb.active
        assert ws is not None

        for _ in range(16):
            ws.append((None,))

        ws.append(
            (
                "交易时间",
                "交易类型",
                "交易对方",
                "商品",
                "收/支",
                "金额(元)",
                "支付方式",
                "当前状态",
                "交易单号",
                "商户单号",
                "备注",
            )
        )

        ws.append(
            (
                "2025-01-15 10:00:00",
                "商户消费",
                "商家",
                "商品",
                "支出",
                "¥50.00",
                "余额",
                "成功",
                "TX001",
                "M001",
                "/",
            )
        )
        ws.append(
            (
                "2025-01-15 11:00:00",
                "其他",
                "银行卡",
                "充值",
                "/",
                "¥100.00",
                "银行卡",
                "成功",
                "TX002",
                "/",
                "/",
            )
        )

        file_path = tmp_path / "wechat_neutral.xlsx"
        wb.save(file_path)

        provider = WechatProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].order_id == "TX001"

    @pytest.mark.parametrize("fmt", ["csv", "xlsx"])
    @pytest.mark.parametrize("delta", [-1, 0, 1])
    def test_header_line_count_variants(self, tmp_path, fmt, delta):
        preamble = [
            "微信支付账单明细",
            "微信昵称：[测试用户]",
            "起始时间：[2030-05-01 00:00:00] 终止时间：[2030-05-31 23:59:59]",
            "导出类型：[全部]",
            "导出时间：[2030-06-01 09:00:00]",
            "",
            "共3笔记录",
            "收入：1笔 30.00元",
            "支出：2笔 30.00元",
            "中性交易：0笔 0.00元",
            "注：",
            *(f"{i}. 提示{i}" for i in range(1, 4 + delta)),
            "",
            "----------------------微信支付账单明细列表--------------------",
        ]
        rows = [
            (
                "2030-05-02 09:00:00",
                "商户消费",
                "shop-a",
                "item-a",
                "支出",
                "¥10.00",
                "零钱",
                "支付成功",
                "TX001",
                "M001",
                "/",
            ),
            (
                "2030-05-03 12:00:00",
                "商户消费",
                "shop-b",
                "item-b",
                "支出",
                "¥20.00",
                "零钱",
                "支付成功",
                "TX002",
                "M002",
                "/",
            ),
            (
                "2030-05-04 15:00:00",
                "转账",
                "friend-c",
                "/",
                "收入",
                "¥30.00",
                "/",
                "已收钱",
                "TX003",
                "/",
                "/",
            ),
        ]
        if fmt == "csv":
            file_path = write_wechat_csv(
                tmp_path,
                rows,
                preamble=[f"{line},,,,,,,,,," for line in preamble],
                filename=f"wechat_delta_{delta}.csv",
            )
        else:
            file_path = write_wechat_xlsx(
                tmp_path,
                rows,
                preamble=preamble,
                filename=f"wechat_delta_{delta}.xlsx",
            )

        transactions = WechatProvider().parse(file_path)

        assert [t.order_id for t in transactions] == ["TX001", "TX002", "TX003"]
        assert [t.amount for t in transactions] == [
            Decimal("10.00"),
            Decimal("20.00"),
            Decimal("-30.00"),
        ]
        assert all(
            t.statement_period == (date(2030, 5, 1), date(2030, 5, 31))
            for t in transactions
        )
        assert transactions[0].source_line == len(preamble) + 2


class TestWechatCommissionHandling:
    def test_commission_extracted(self, tmp_path):
        wb = Workbook()
        ws = wb.active
        assert ws is not None

        for _ in range(16):
            ws.append((None,))

        ws.append(
            (
                "交易时间",
                "交易类型",
                "交易对方",
                "商品",
                "收/支",
                "金额(元)",
                "支付方式",
                "当前状态",
                "交易单号",
                "商户单号",
                "备注",
            )
        )

        ws.append(
            (
                "2025-01-15 10:00:00",
                "二维码收款",
                "客户",
                "收款",
                "收入",
                "¥100.00",
                "零钱",
                "已收钱",
                "TX001",
                "/",
                "服务费¥0.10",
            )
        )

        file_path = tmp_path / "wechat_commission.xlsx"
        wb.save(file_path)

        provider = WechatProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        txn = transactions[0]
        # The wallet receives the amount net of the fee.
        assert txn.amount == Decimal("-99.90")
        assert txn.fee == Decimal("0.10")
        assert txn.metadata["commission"] == "0.10"

    def test_withdraw_fee_leaves_the_wallet_on_top_of_the_amount(self, tmp_path):
        file_path = write_wechat_xlsx(
            tmp_path,
            [
                [
                    "2030-01-02 10:00:00",
                    "零钱提现",
                    "测试银行(0001)",
                    "/",
                    "/",
                    "¥50.00",
                    "测试银行(0001)",
                    "提现已到账",
                    "TX001",
                    "/",
                    "服务费¥0.05",
                ]
            ],
        )

        (txn,) = WechatProvider().parse(file_path)

        assert txn.amount == Decimal("50.00")
        assert txn.fee == Decimal("0.05")


class TestWechatCashWithdraw:
    def test_cash_withdraw_treated_as_income(self, tmp_path):
        wb = Workbook()
        ws = wb.active
        assert ws is not None

        for _ in range(16):
            ws.append((None,))

        ws.append(
            (
                "交易时间",
                "交易类型",
                "交易对方",
                "商品",
                "收/支",
                "金额(元)",
                "支付方式",
                "当前状态",
                "交易单号",
                "商户单号",
                "备注",
            )
        )

        ws.append(
            (
                "2025-01-15 10:00:00",
                "零钱提现",
                "银行卡",
                "提现",
                "/",
                "¥100.00",
                "零钱",
                "已转账",
                "TX001",
                "/",
                "/",
            )
        )

        file_path = tmp_path / "wechat_withdraw.xlsx"
        wb.save(file_path)

        provider = WechatProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        txn = transactions[0]
        # A withdrawal is an expense: money leaves the account.
        assert txn.amount == Decimal("100.00")
        assert txn.is_expense

    def test_cash_withdraw_method_override(self, tmp_path):
        wb = Workbook()
        ws = wb.active
        assert ws is not None

        for _ in range(16):
            ws.append((None,))
        ws.append(
            (
                "交易时间",
                "交易类型",
                "交易对方",
                "商品",
                "收/支",
                "金额(元)",
                "支付方式",
                "当前状态",
                "交易单号",
                "商户单号",
                "备注",
            ),
        )

        ws.append(
            (
                "2025-06-15 10:30:00",
                "零钱提现",
                "测试银行(0001)",
                "提现",
                "/",
                "¥200.00",
                "测试银行(0001)",
                "已转账",
                "TX001",
                "/",
                "/",
            ),
        )

        file_path = tmp_path / "wechat_withdraw_bank.xlsx"
        wb.save(file_path)

        provider = WechatProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        txn = transactions[0]
        assert txn.metadata["method"] == "零钱"
        assert txn.metadata["_withdrawal_target"] == "测试银行(0001)"
        assert txn.amount == Decimal("200.00")

    def test_merchant_withdraw_method_override(self, tmp_path):
        wb = Workbook()
        ws = wb.active
        assert ws is not None

        for _ in range(16):
            ws.append((None,))
        ws.append(
            (
                "交易时间",
                "交易类型",
                "交易对方",
                "商品",
                "收/支",
                "金额(元)",
                "支付方式",
                "当前状态",
                "交易单号",
                "商户单号",
                "备注",
            ),
        )

        ws.append(
            (
                "2025-06-20 14:00:00",
                "经营账户提现",
                "示例银行(0002)",
                "提现",
                "/",
                "¥500.00",
                "示例银行(0002)",
                "已转账",
                "TX002",
                "/",
                "/",
            ),
        )

        file_path = tmp_path / "wechat_merchant_withdraw.xlsx"
        wb.save(file_path)

        provider = WechatProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        txn = transactions[0]
        assert txn.metadata["method"] == "经营账户"
        assert txn.metadata["_withdrawal_target"] == "示例银行(0002)"
        assert txn.amount == Decimal("500.00")


class TestWechatWalletTransfers:
    """Neutral rows that move money between WeChat wallets or out to a bank."""

    @staticmethod
    def _row(tx_type: str, amount: str, method: str, status: str) -> list[str]:
        return [
            "2030-01-03 10:00:00",
            tx_type,
            "/",
            "/",
            "/",
            amount,
            method,
            status,
            "T0001",
            "M0001",
            "/",
        ]

    def test_merchant_top_up_moves_balance_to_merchant_account(self):
        row = self._row("经营账户充值", "10.00", "零钱", "已转入")
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.amount == Decimal("10.00")
        assert txn.metadata["method"] == "零钱"
        assert txn.metadata["_withdrawal_target"] == "经营账户"
        assert txn.card_last4 is None
        assert txn.description == "经营账户充值"

    def test_lingqiantong_out_to_bank(self):
        row = self._row("零钱通转出-到某银行(1111)", "20.00", "零钱通", "资金已到账")
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.amount == Decimal("20.00")
        assert txn.metadata["method"] == "零钱通"
        assert txn.metadata["_withdrawal_target"] == "某银行(1111)"
        assert txn.card_last4 is None
        assert txn.description == "零钱通转出-到某银行(1111)"

    def test_lingqiantong_out_to_balance(self):
        row = self._row("零钱通转出-到零钱", "30.00", "零钱通", "资金已到账")
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.amount == Decimal("30.00")
        assert txn.metadata["method"] == "零钱通"
        assert txn.metadata["_withdrawal_target"] == "零钱"

    def test_neutral_row_with_unrelated_status_is_dropped(self, caplog):
        row = self._row("其他", "40.00", "零钱", "状态-x")
        assert WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1) is None
        assert "其他" in caplog.text

    def test_cash_top_up_from_bank(self):
        row = self._row("零钱充值", "15.00", "某银行储蓄卡(1111)", "充值完成")
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.amount == Decimal("-15.00")
        assert txn.metadata["method"] == "零钱"
        assert txn.metadata["_withdrawal_target"] == "某银行储蓄卡(1111)"
        assert txn.card_last4 is None
        assert txn.description == "零钱充值"

    def test_lingqiantong_in_from_bank(self):
        row = self._row(
            "转入零钱通-来自某银行(1111)", "25.00", "某银行储蓄卡(1111)", "支付成功"
        )
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.amount == Decimal("-25.00")
        assert txn.metadata["method"] == "零钱通"
        assert txn.metadata["_withdrawal_target"] == "某银行储蓄卡(1111)"
        assert txn.card_last4 is None

    def test_lingqiantong_in_from_balance(self):
        row = self._row("转入零钱通-来自零钱", "35.00", "零钱", "支付成功")
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.amount == Decimal("-35.00")
        assert txn.metadata["method"] == "零钱通"
        assert txn.metadata["_withdrawal_target"] == "零钱"

    def test_lingqiantong_in_source_from_tx_type_without_method(self):
        row = self._row("转入零钱通-来自某银行(1111)", "25.00", "/", "支付成功")
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.metadata["_withdrawal_target"] == "某银行(1111)"

    @pytest.mark.parametrize(
        ("method", "card_last4"), [("零钱", None), ("某银行储蓄卡(2222)", "2222")]
    )
    def test_credit_card_repay(self, method, card_last4):
        row = self._row("信用卡还款", "45.00", method, "支付成功")
        row[2] = "某银行信用卡还款"
        txn = WechatProvider()._parse_row(row, Path("wechat.xlsx"), 1)

        assert txn is not None
        assert txn.amount == Decimal("45.00")
        assert txn.metadata["method"] == method
        assert txn.metadata["_withdrawal_target"] == "某银行信用卡"
        assert txn.card_last4 == card_last4

    @pytest.mark.parametrize("preamble", [15, 16, 17])
    def test_header_row_located_by_content(self, tmp_path, caplog, preamble):
        file_path = write_wechat_xlsx(
            tmp_path,
            [self._row("零钱充值", "15.00", "某银行储蓄卡(1111)", "充值完成")],
            preamble=preamble,
        )

        transactions = WechatProvider().parse(file_path)

        assert [t.order_id for t in transactions] == ["T0001"]
        assert caplog.text == ""

    def test_parsed_from_xlsx(self, tmp_path):
        file_path = write_wechat_xlsx(
            tmp_path,
            [
                self._row("经营账户充值", "10.00", "零钱", "已转入"),
                self._row("零钱通转出-到某银行(1111)", "20.00", "零钱通", "资金已到账"),
            ],
        )

        transactions = WechatProvider().parse(file_path)

        assert [t.metadata["_withdrawal_target"] for t in transactions] == [
            "经营账户",
            "某银行(1111)",
        ]
        assert all(t.amount > 0 for t in transactions)


def test_card_last4_extracted_from_method_with_suffix():
    from bean_sieve.providers.payment.wechat import WechatProvider

    provider = WechatProvider()
    assert provider._extract_card_last4("招商银行信用卡(2046)") == "2046"
    assert provider._extract_card_last4("建设银行信用卡(4680)") == "4680"


def test_card_last4_none_for_wallet_methods():
    from bean_sieve.providers.payment.wechat import WechatProvider

    provider = WechatProvider()
    assert provider._extract_card_last4("零钱") is None
    assert provider._extract_card_last4("零钱通") is None
    assert provider._extract_card_last4("经营账户") is None
    assert provider._extract_card_last4("") is None
    assert provider._extract_card_last4(None) is None
