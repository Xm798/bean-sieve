from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve.core.metadata_keys import MATCH_GROUP, REBATE_TOPUP_MATCH
from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.payment.alipay import AlipayProvider
from tests.helpers import alipay_preamble, write_alipay_csv


@pytest.fixture
def alipay_csv_content():
    header_lines = "\n".join(
        [
            "------------------------------------------------------------------------------------",
            "导出信息：",
            "姓名：测试用户",
            "支付宝账户：test@example.com",
            "起始时间：[2025-01-01 00:00:00]    终止时间：[2025-01-31 23:59:59]",
            "导出交易类型：[全部]",
            "导出时间：[2025-02-01 10:00:00]",
            "共3笔记录",
            "收入：1笔 100.00元",
            "支出：2笔 50.00元",
            "不计收支：0笔 0.00元",
            "",
            "特别提示：",
            "1.测试提示1",
            "2.测试提示2",
            "3.测试提示3",
            "4.测试提示4",
            "5.测试提示5",
            "6.测试提示6",
            "7.测试提示7",
            "8.测试提示8",
            "9.测试提示9",
            "",
            "------------------------支付宝支付科技有限公司  电子客户回单------------------------",
        ]
    )

    data_header = "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注,"

    data_rows = [
        "2025-01-15 14:30:00,餐饮美食,瑞幸咖啡,luckincoffee@example.com,生椰拿铁,支出,9.90,招商银行信用卡(1234),交易成功,2025011514300001,M001,",
        "2025-01-15 12:00:00,餐饮美食,公司食堂,cafeteria@example.com,午餐,支出,15.00,支付宝余额,交易成功,2025011512000002,M002,",
        "2025-01-14 10:00:00,转账,张三,zhangsan@example.com,转账,收入,100.00,,交易成功,2025011410000003,,",
    ]

    return header_lines + "\n" + data_header + "\n" + "\n".join(data_rows)


@pytest.fixture
def alipay_csv_file(tmp_path, alipay_csv_content):
    file_path = tmp_path / "alipay_test.csv"
    file_path.write_text(alipay_csv_content, encoding="gbk")
    return file_path


class TestAlipayProvider:
    def test_provider_registration(self):
        provider = get_provider("alipay")
        assert isinstance(provider, AlipayProvider)
        assert provider.provider_id == "alipay"
        assert provider.provider_name == "支付宝"
        assert ".csv" in provider.supported_formats

    def test_can_handle(self):
        assert AlipayProvider.can_handle(Path("alipay_statement.csv"))
        assert AlipayProvider.can_handle(Path("支付宝账单.csv"))
        assert not AlipayProvider.can_handle(Path("alipay_statement.xlsx"))
        assert not AlipayProvider.can_handle(Path("statement.csv"))

    def test_parse_transactions(self, alipay_csv_file):
        provider = AlipayProvider()
        transactions = provider.parse(alipay_csv_file)

        assert len(transactions) == 3

        expense = transactions[0]
        assert expense.date == date(2025, 1, 15)
        assert expense.time == time(14, 30, 0)
        assert expense.amount == Decimal("9.90")
        assert expense.currency == "CNY"
        assert expense.payee == "瑞幸咖啡"
        assert expense.description == "生椰拿铁"
        assert expense.order_id == "2025011514300001"
        assert expense.provider == "alipay"
        assert expense.is_expense

        income = transactions[2]
        assert income.date == date(2025, 1, 14)
        assert income.amount == Decimal("-100.00")
        assert income.payee == "张三"
        assert income.is_income

    def test_metadata_extraction(self, alipay_csv_file):
        provider = AlipayProvider()
        transactions = provider.parse(alipay_csv_file)

        txn = transactions[0]
        assert txn.metadata["category"] == "餐饮美食"
        assert txn.metadata["method"] == "招商银行信用卡(1234)"
        assert txn.metadata["status"] == "交易成功"
        assert txn.metadata["tx_type"] == "支出"

    def test_statement_period_extraction(self, alipay_csv_file):
        provider = AlipayProvider()
        transactions = provider.parse(alipay_csv_file)

        for txn in transactions:
            assert txn.statement_period is not None
            assert txn.statement_period == (date(2025, 1, 1), date(2025, 1, 31))

    def test_empty_file(self, tmp_path):
        file_path = write_alipay_csv(tmp_path, [], filename="empty.csv")

        provider = AlipayProvider()
        transactions = provider.parse(file_path)
        assert transactions == []

    @pytest.mark.parametrize(
        "content",
        [
            "",
            "\n".join(["---"] * 24),
            "导出信息：\n说明：按交易时间倒序排列\n",
            "导出信息：\n说明：包含交易时间,金额等字段\n",
        ],
    )
    def test_missing_header_raises_value_error(self, tmp_path, content):
        file_path = tmp_path / "no_header.csv"
        file_path.write_text(content, encoding="gbk")

        with pytest.raises(ValueError, match="no_header.csv") as exc_info:
            AlipayProvider().parse(file_path)
        assert "交易时间" in str(exc_info.value)

    @pytest.mark.parametrize("delta", [-2, -1, 0, 1])
    def test_header_line_count_variants(self, tmp_path, delta):
        rows = [
            "2030-01-02 09:00:00,餐饮美食,shop-a,shop-a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
            "2030-01-03 12:00:00,日用百货,shop-b,shop-b@example.com,item-b,支出,20.00,余额,交易成功,ORD002,M002,",
            "2030-01-04 15:00:00,转账,friend-c,friend-c@example.com,转账,收入,30.00,余额,交易成功,ORD003,,",
        ]
        preamble = alipay_preamble(
            len(rows),
            period=(date(2030, 1, 1), date(2030, 1, 31)),
            tip_count=9 + delta,
        )
        file_path = write_alipay_csv(
            tmp_path,
            rows,
            filename=f"alipay_delta_{delta}.csv",
            preamble=preamble,
        )

        transactions = AlipayProvider().parse(file_path)

        assert [t.order_id for t in transactions] == ["ORD001", "ORD002", "ORD003"]
        assert [t.amount for t in transactions] == [
            Decimal("10.00"),
            Decimal("20.00"),
            Decimal("-30.00"),
        ]
        assert all(
            t.statement_period == (date(2030, 1, 1), date(2030, 1, 31))
            for t in transactions
        )
        assert transactions[0].source_line == len(preamble) + 2

    def test_preamble_midline_header_mention_is_skipped(self, tmp_path):
        preamble = [
            "说明：导出含交易时间,金额等字段",
            "起始时间：[2030-07-01 00:00:00]    终止时间：[2030-07-31 23:59:59]",
        ]
        rows = [
            "2030-07-05 10:00:00,餐饮美食,shop-a,shop-a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
        ]
        file_path = write_alipay_csv(
            tmp_path,
            rows,
            filename="alipay_midline_mention.csv",
            preamble=preamble,
        )

        (txn,) = AlipayProvider().parse(file_path)

        assert txn.order_id == "ORD001"
        assert txn.statement_period == (date(2030, 7, 1), date(2030, 7, 31))
        assert txn.source_line == len(preamble) + 2

    def test_statement_period_extracted_above_shifted_header(self, tmp_path):
        preamble = [
            *(f"说明{i}" for i in range(25)),
            "起始时间：[2030-06-01 00:00:00]    终止时间：[2030-06-30 23:59:59]",
        ]
        rows = [
            "2030-06-05 10:00:00,餐饮美食,shop-a,shop-a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
        ]
        file_path = write_alipay_csv(
            tmp_path,
            rows,
            filename="alipay_shifted_period.csv",
            preamble=preamble,
        )

        (txn,) = AlipayProvider().parse(file_path)

        assert txn.order_id == "ORD001"
        assert txn.statement_period == (date(2030, 6, 1), date(2030, 6, 30))


class TestAlipayRefundHandling:
    @pytest.fixture
    def alipay_with_refund(self, tmp_path):
        header_lines = "\n".join(["---"] * 23)
        header_lines += "\n------------------------分隔线------------------------"

        data_header = "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注,"

        data_rows = [
            "2025-01-15 10:00:00,日用百货,商家A,merchant@example.com,商品,支出,50.00,余额,交易成功,ORDER001,M001,",
            "2025-01-16 10:00:00,退款,商家A,merchant@example.com,退款-商品,不计收支,50.00,,退款成功,ORDER001_REFUND,M001,",
        ]

        content = header_lines + "\n" + data_header + "\n" + "\n".join(data_rows)
        file_path = tmp_path / "alipay_refund.csv"
        file_path.write_text(content, encoding="gbk")
        return file_path

    def test_refund_links_old_format(self, alipay_with_refund):
        """Refund order ID shaped ``{original}_{suffix}``."""
        provider = AlipayProvider()
        transactions = provider.parse(alipay_with_refund)

        assert len(transactions) == 2
        original, refund = transactions
        assert original.order_id == "ORDER001"
        assert original.links == ["ORDER001"]
        assert refund.links == ["ORDER001"]

    def test_refund_links_new_star_refund_format(self, tmp_path):
        """Refund order ID shaped ``{original}*REFUND_{suffix}`` (rolled out by
        Alipay in 2026): a ``*REFUND`` left in the link would give
        ``^ORDER001*REFUND``, which is not a valid Beancount link, and the original
        transaction would never get back-linked."""
        header_lines = "\n".join(["---"] * 23)
        header_lines += "\n------------------------分隔线------------------------"

        data_header = "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注,"

        data_rows = [
            "2030-01-02 10:00:00,日用百货,商家A,merchant@example.com,商品,支出,20.00,余额,交易成功,ORDER001,M001,",
            "2030-01-03 10:00:00,退款,商家A,merchant@example.com,退款-商品,不计收支,20.00,,退款成功,ORDER001*REFUND_P001R001,REFUND_P001R001,",
        ]

        content = header_lines + "\n" + data_header + "\n" + "\n".join(data_rows)
        file_path = tmp_path / "alipay_star_refund.csv"
        file_path.write_text(content, encoding="gbk")

        provider = AlipayProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 2
        original, refund = transactions
        assert original.order_id == "ORDER001"
        assert original.links == ["ORDER001"]
        assert refund.links == ["ORDER001"]

    def test_closed_transaction_filtered(self, tmp_path):
        header_lines = "\n".join(["---"] * 23)
        header_lines += "\n------------------------分隔线------------------------"

        data_header = "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注,"

        data_rows = [
            "2025-01-15 10:00:00,日用百货,商家,merchant@example.com,商品,支出,50.00,余额,交易成功,ORDER001,M001,",
            "2025-01-15 11:00:00,日用百货,商家,merchant@example.com,取消订单,不计收支,50.00,,交易关闭,ORDER002,M002,",
        ]

        content = header_lines + "\n" + data_header + "\n" + "\n".join(data_rows)
        file_path = tmp_path / "alipay_closed.csv"
        file_path.write_text(content, encoding="gbk")

        provider = AlipayProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].order_id == "ORDER001"

    def test_closed_income_without_refund_filtered(self, tmp_path):
        """闲鱼-style 收入+交易关闭 order: buyer cancelled, no money received and no
        paired 退款成功 line, so keeping it would book phantom income."""
        header_lines = "\n".join(["---"] * 23)
        header_lines += "\n------------------------分隔线------------------------"

        data_header = "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注,"

        data_rows = [
            "2030-01-02 10:00:00,二手交易,buyer-a,buyer@example.com,item-a,收入,99.00,,交易成功,ORDER001,M001,",
            "2030-01-02 11:00:00,二手交易,buyer-b,buyer@example.com,item-b,收入,10.00,,交易关闭,ORDER002,M002,",
        ]

        content = header_lines + "\n" + data_header + "\n" + "\n".join(data_rows)
        file_path = tmp_path / "alipay_closed_income.csv"
        file_path.write_text(content, encoding="gbk")

        transactions = AlipayProvider().parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].order_id == "ORDER001"

    def test_closed_with_paired_refund_kept(self, tmp_path):
        """A closed expense with a paired 退款成功 line (money moved, then was
        refunded) is kept so both sides link into a net-zero pair."""
        header_lines = "\n".join(["---"] * 23)
        header_lines += "\n------------------------分隔线------------------------"

        data_header = "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注,"

        data_rows = [
            "2030-01-02 10:00:00,日用百货,merchant-a,merchant@example.com,item-a,支出,20.00,余额,交易关闭,ORDER001,M001,",
            "2030-01-03 10:00:00,退款,merchant-a,merchant@example.com,退款-item-a,不计收支,20.00,,退款成功,ORDER001_REFUND,M001,",
        ]

        content = header_lines + "\n" + data_header + "\n" + "\n".join(data_rows)
        file_path = tmp_path / "alipay_closed_refunded.csv"
        file_path.write_text(content, encoding="gbk")

        transactions = AlipayProvider().parse(file_path)

        assert len(transactions) == 2
        assert all(t.links == ["ORDER001"] for t in transactions)

    def test_huabei_repayment_maps_to_huabei_and_flips_sign(self):
        """花呗主动还款 (信用借还) maps to the 花呗 account with a flipped sign so it
        matches the liability (花呗) leg of the ledger repayment entry instead of the
        bank leg, which would leave the 花呗 leg Extra."""
        from bean_sieve.config.schema import AccountMapping, Config
        from bean_sieve.core.rules import RulesEngine
        from bean_sieve.core.types import Transaction

        config = Config(
            account_mappings=[
                AccountMapping(pattern="花呗", account="Liabilities:Credit:Huabei")
            ]
        )
        engine = RulesEngine(config, preset_rules=AlipayProvider.get_preset_rules())
        txn = Transaction(
            date=date(2030, 1, 2),
            amount=Decimal("36.00"),  # 不计收支 → parsed as positive
            currency="CNY",
            description="花呗主动还款-2030年01月账单",
            payee="花呗",
            provider="alipay",
            metadata={
                "tx_type": "不计收支",
                "category": "信用借还",
                "method": "某银行储蓄卡(9999)",
                "status": "还款成功",
            },
        )

        result = engine.apply(txn)

        assert result.account == "Liabilities:Credit:Huabei"
        assert result.amount == Decimal("-36.00")

    def test_user_initiated_refund_keeps_expense_sign(self):
        """Alipay records a refund paid back to someone as tx_type=支出. Flipping its
        sign in the alipay_refund preset would turn the outflow into a phantom
        inflow and break reconciliation."""
        from bean_sieve.config.schema import Config
        from bean_sieve.core.rules import RulesEngine
        from bean_sieve.core.types import Transaction

        engine = RulesEngine(Config(), preset_rules=AlipayProvider.get_preset_rules())
        txn = Transaction(
            date=date(2030, 1, 2),
            amount=Decimal("10.00"),  # positive = expense (user paying out)
            currency="CNY",
            description="退款",
            payee="payee-a",
            provider="alipay",
            metadata={"tx_type": "支出", "method": "余额", "status": "交易成功"},
        )

        result = engine.apply(txn)

        assert result.amount == Decimal("10.00"), (
            "User-initiated refund (tx_type=支出) must stay positive; "
            f"got {result.amount} (sign was flipped)"
        )

    def test_received_refund_still_flipped_to_income(self):
        """Regression guard: a refund received from a merchant (tx_type=不计收支,
        description starting with 退款) is still flipped to negative so it
        reconciles against the original purchase as income."""
        from bean_sieve.config.schema import Config
        from bean_sieve.core.rules import RulesEngine
        from bean_sieve.core.types import Transaction

        engine = RulesEngine(Config(), preset_rules=AlipayProvider.get_preset_rules())
        txn = Transaction(
            date=date(2030, 1, 2),
            amount=Decimal("10.00"),
            currency="CNY",
            description="退款-商品",
            payee="merchant-a",
            provider="alipay",
            metadata={"tx_type": "不计收支", "method": "", "status": "退款成功"},
        )

        result = engine.apply(txn)

        assert result.amount == Decimal("-10.00")


def test_card_last4_extracted_from_method_with_suffix():
    from bean_sieve.providers.payment.alipay import AlipayProvider

    provider = AlipayProvider()
    assert provider._extract_card_last4("华夏银行信用卡(1234)") == "1234"
    assert provider._extract_card_last4("浦发银行信用卡(5678)") == "5678"


def test_card_last4_none_when_no_suffix():
    from bean_sieve.providers.payment.alipay import AlipayProvider

    provider = AlipayProvider()
    assert provider._extract_card_last4("余额") is None
    assert provider._extract_card_last4("余额宝") is None
    assert provider._extract_card_last4("花呗") is None
    assert provider._extract_card_last4("") is None
    assert provider._extract_card_last4("随便一段话") is None


def test_card_last4_ignores_non_trailing_digits():
    from bean_sieve.providers.payment.alipay import AlipayProvider

    provider = AlipayProvider()
    assert provider._extract_card_last4("某卡(1234)额外文字") is None
    assert provider._extract_card_last4("某卡(12345)") is None


def _parse_rows(tmp_path: Path, rows: list[str]):
    return AlipayProvider().parse(write_alipay_csv(tmp_path, rows))


class TestAlipayCombinedMethod:
    def test_repayment_with_combined_method_is_flagged(self, tmp_path):
        (txn,) = _parse_rows(
            tmp_path,
            [
                "2030-01-06 10:00:00,信用借还,bank-a,,信用卡还款,不计收支,30.00,"
                "bank-a储蓄卡(1111)&红包,还款成功,ORDER0002,,",
            ],
        )

        assert txn.metadata["method"] == "bank-a储蓄卡(1111)"
        assert txn.metadata[REBATE_TOPUP_MATCH] is True
        assert txn.card_last4 == "1111"

    def test_purchase_with_combined_method_is_not_flagged(self, tmp_path):
        (txn,) = _parse_rows(
            tmp_path,
            [
                "2030-01-06 11:00:00,日用百货,merchant-a,,item-a,支出,30.00,"
                "bank-a储蓄卡(1111)&红包,交易成功,ORDER0003,,",
            ],
        )

        assert txn.metadata["method"] == "bank-a储蓄卡(1111)"
        assert REBATE_TOPUP_MATCH not in txn.metadata

    def test_repayment_with_single_method_is_not_flagged(self, tmp_path):
        (txn,) = _parse_rows(
            tmp_path,
            [
                "2030-01-06 12:00:00,信用借还,bank-a,,信用卡还款,不计收支,30.00,"
                "bank-a储蓄卡(1111),还款成功,ORDER0004,,",
            ],
        )

        assert txn.metadata["method"] == "bank-a储蓄卡(1111)"
        assert REBATE_TOPUP_MATCH not in txn.metadata

    def test_repayment_with_non_rebate_combined_method_is_not_flagged(self, tmp_path):
        (txn,) = _parse_rows(
            tmp_path,
            [
                "2030-01-06 13:00:00,信用借还,bank-a,,信用卡还款,不计收支,30.00,"
                "bank-a储蓄卡(1111)&余额,还款成功,ORDER0005,,",
            ],
        )

        assert txn.metadata["method"] == "bank-a储蓄卡(1111)"
        assert REBATE_TOPUP_MATCH not in txn.metadata


def _same_second(**overrides):
    from bean_sieve.core.types import Transaction

    base = {
        "date": date(2030, 3, 15),
        "time": time(10, 0, 0),
        "amount": Decimal("10.00"),
        "currency": "CNY",
        "description": "item-a",
        "payee": "shop-a",
        "card_last4": "1234",
        "provider": "alipay",
        "source_file": Path("a.csv"),
        "metadata": {"tx_type": "支出", "method": "bank-a信用卡(1234)"},
    }
    return Transaction(**{**base, **overrides})


class TestPreReconcileGroups:
    @staticmethod
    def _run(txns):
        from bean_sieve.core.types import ReconcileContext

        ctx = ReconcileContext(statement_paths=[])
        return AlipayProvider().pre_reconcile(txns, ctx)

    def test_same_second_purchases_are_tagged_not_merged(self):
        t1 = _same_second(source_line=5, description="item-a long description")
        t2 = _same_second(source_line=6, amount=Decimal("20.00"), order_id="o2")
        t3 = _same_second(time=time(10, 0, 1))
        out = self._run([t1, t2, t3])

        assert [t.amount for t in out] == [
            Decimal("10.00"),
            Decimal("20.00"),
            Decimal("10.00"),
        ]
        assert out[0].description == "item-a long description"
        assert out[1].order_id == "o2"
        assert out[0].metadata[MATCH_GROUP] == ("a.csv:5", 2)
        assert out[1].metadata[MATCH_GROUP] == ("a.csv:5", 2)
        assert MATCH_GROUP not in out[2].metadata

    def test_different_cards_are_not_grouped(self):
        t1 = _same_second(card_last4="1234")
        t2 = _same_second(card_last4="5678")
        assert all(MATCH_GROUP not in t.metadata for t in self._run([t1, t2]))

    def test_different_files_are_not_grouped(self):
        t1 = _same_second(source_file=Path("a.csv"))
        t2 = _same_second(source_file=Path("b.csv"))
        assert all(MATCH_GROUP not in t.metadata for t in self._run([t1, t2]))

    def test_different_methods_are_not_grouped(self):
        t1 = _same_second(
            card_last4=None, metadata={"tx_type": "支出", "method": "余额"}
        )
        t2 = _same_second(
            card_last4=None, metadata={"tx_type": "支出", "method": "花呗"}
        )
        assert all(MATCH_GROUP not in t.metadata for t in self._run([t1, t2]))

    def test_expense_and_income_are_not_grouped(self):
        t1 = _same_second()
        t2 = _same_second(
            amount=Decimal("-10.00"),
            metadata={"tx_type": "收入", "method": "bank-a信用卡(1234)"},
        )
        assert all(MATCH_GROUP not in t.metadata for t in self._run([t1, t2]))

    def test_income_rows_group_apart_from_expense_rows(self):
        income = {"tx_type": "收入", "method": "bank-a信用卡(1234)"}
        out = self._run(
            [
                _same_second(source_line=5, amount=Decimal("-10.00"), metadata=income),
                _same_second(source_line=6),
                _same_second(source_line=7, amount=Decimal("-20.00"), metadata=income),
            ]
        )

        assert out[0].metadata[MATCH_GROUP] == ("a.csv:5", 2)
        assert MATCH_GROUP not in out[1].metadata
        assert out[2].metadata[MATCH_GROUP] == ("a.csv:5", 2)

    def test_income_and_neutral_rows_are_not_grouped(self):
        t1 = _same_second(
            card_last4=None,
            amount=Decimal("-10.00"),
            metadata={"tx_type": "收入", "method": "余额"},
        )
        t2 = _same_second(
            card_last4=None, metadata={"tx_type": "不计收支", "method": "余额"}
        )
        assert all(MATCH_GROUP not in t.metadata for t in self._run([t1, t2]))

    def test_neutral_rows_are_not_grouped(self):
        neutral = {"tx_type": "不计收支", "method": "余额宝"}
        t1 = _same_second(card_last4=None, metadata=neutral)
        t2 = _same_second(card_last4=None, metadata=neutral)
        assert all(MATCH_GROUP not in t.metadata for t in self._run([t1, t2]))

    def test_rebate_topup_rows_are_not_grouped(self):
        flagged = {
            "tx_type": "支出",
            "method": "bank-a信用卡(1234)",
            REBATE_TOPUP_MATCH: True,
        }
        t1 = _same_second(metadata=flagged)
        t2 = _same_second(metadata=flagged)
        assert all(MATCH_GROUP not in t.metadata for t in self._run([t1, t2]))


YUEBAO_CONFIG = """\
defaults:
  currency: CNY
  date_tolerance: 0

account_mappings:
  - pattern: "余额宝"
    account: Assets:Alipay:Yuebao
  - pattern: "余额"
    account: Assets:Alipay:Balance
  - pattern: "bank-a信用卡"
    account: Liabilities:CreditCard:A
"""

YUEBAO_LEDGER = """\
2020-01-01 open Assets:Alipay:Yuebao CNY
2020-01-01 open Assets:Alipay:Balance CNY
2020-01-01 open Assets:Fund:A CNY
2020-01-01 open Liabilities:CreditCard:A CNY
2020-01-01 open Expenses:Shopping CNY
2020-01-01 open Income:Transfer CNY
"""


class TestGroupsEndToEnd:
    def test_same_second_redemptions_match_two_inflows(self, tmp_path):
        from tests.helpers import run_full_reconcile

        statement = write_alipay_csv(
            tmp_path,
            [
                "2030-03-15 10:00:00,投资理财,fund-a,,fund-a-卖出赎回,不计收支,"
                "10.00,余额宝,交易成功,ORD201,,",
                "2030-03-15 10:00:00,投资理财,fund-b,,fund-b-卖出赎回,不计收支,"
                "20.00,余额宝,交易成功,ORD202,,",
            ],
        )
        ledger = YUEBAO_LEDGER + "".join(
            f"""
2030-03-15 * "fund-{name}" "redeem"
    Assets:Alipay:Yuebao  {amount} CNY
    Assets:Fund:A  -{amount} CNY
"""
            for name, amount in (("a", "10.00"), ("b", "20.00"))
        )

        result = run_full_reconcile(tmp_path, [statement], YUEBAO_CONFIG, ledger)

        assert [t.amount for t, _ in result.matched] == [
            Decimal("-10.00"),
            Decimal("-20.00"),
        ]
        assert len({id(p) for _, p in result.matched}) == 2
        assert result.missing == []
        assert [e.posting.account for e in result.extra] == []

    def test_multi_item_purchase_matches_one_entry_at_the_sum(self, tmp_path):
        from tests.helpers import run_full_reconcile

        statement = write_alipay_csv(
            tmp_path,
            [
                "2030-03-16 10:00:00,日用百货,shop-a,,item-a,支出,10.00,"
                "bank-a信用卡(1234),交易成功,ORD301,,",
                "2030-03-16 10:00:00,日用百货,shop-a,,item-b,支出,20.00,"
                "bank-a信用卡(1234),交易成功,ORD302,,",
            ],
        )
        ledger = (
            YUEBAO_LEDGER
            + """
2030-03-16 * "shop-a" "item-a item-b"
    Liabilities:CreditCard:A  -30.00 CNY
    Expenses:Shopping  30.00 CNY
"""
        )

        result = run_full_reconcile(tmp_path, [statement], YUEBAO_CONFIG, ledger)

        assert len(result.matched) == 2
        assert result.matched[0][1] == result.matched[1][1]
        assert result.missing == []
        assert result.extra == []

    def test_transfer_to_yuebao_is_an_inflow(self, tmp_path):
        from tests.helpers import run_full_reconcile

        statement = write_alipay_csv(
            tmp_path,
            [
                "2030-03-17 10:00:00,投资理财,peer-a,,转账收款到余额宝,不计收支,"
                "50.00,余额,交易成功,ORD401,,",
            ],
        )
        ledger = (
            YUEBAO_LEDGER
            + """
2030-03-17 * "peer-a" "transfer"
    Assets:Alipay:Yuebao  50.00 CNY
    Income:Transfer  -50.00 CNY
"""
        )

        result = run_full_reconcile(tmp_path, [statement], YUEBAO_CONFIG, ledger)

        ((txn, posting),) = result.matched
        assert txn.amount == Decimal("-50.00")
        assert posting.posting.account == "Assets:Alipay:Yuebao"
        assert result.missing == []


WEB_HEADER = (
    "交易号,商家订单号,交易创建时间,付款时间,最近修改时间,交易来源地,类型,"
    "交易对方,商品名称,金额（元）,收/支,交易状态,服务费（元）,成功退款（元）,"
    "备注,资金状态"
)


def _write_web_csv(tmp_path: Path, rows: list[str], name: str = "web.csv") -> Path:
    path = tmp_path / name
    path.write_text("\n".join([WEB_HEADER, *rows]) + "\n", encoding="utf-8-sig")
    return path


class TestAlipayWebExport:
    def test_parses_web_row(self, tmp_path):
        path = _write_web_csv(
            tmp_path,
            [
                "W0001,M0001,2030-01-02 08:00:00,2030-01-02 08:01:00,"
                "2030-01-03 09:00:00,淘宝,支付宝担保交易,shop-a,item-a,"
                "20.00,支出,交易成功,0.00,0.00,note-a,已支出",
            ],
        )

        (txn,) = AlipayProvider().parse(path)

        assert txn.date == date(2030, 1, 2)
        assert txn.time == time(8, 1)
        assert txn.amount == Decimal("20.00")
        assert txn.fee is None
        assert txn.payee == "shop-a"
        assert txn.description == "item-a"
        assert txn.order_id == "W0001"
        assert txn.card_last4 is None
        assert txn.statement_period is None
        assert txn.metadata["merchant_id"] == "M0001"
        assert txn.metadata["remarks"] == "note-a"
        assert txn.metadata["trade_type"] == "支付宝担保交易"
        assert txn.metadata["trade_source"] == "淘宝"
        assert txn.metadata["fund_status"] == "已支出"

    def test_unpaid_row_uses_creation_time(self, tmp_path):
        path = _write_web_csv(
            tmp_path,
            [
                "W0002,,2030-01-04 10:00:00,,2030-01-04 11:00:00,支付宝网站,"
                "即时到账交易,peer-b,item-b,30.00,收入,交易成功,0.00,0.00,,已收入",
            ],
        )

        (txn,) = AlipayProvider().parse(path)

        assert (txn.date, txn.time) == (date(2030, 1, 4), time(10, 0))
        assert txn.amount == Decimal("-30.00")

    def test_service_fee_adds_to_outflow(self, tmp_path):
        path = _write_web_csv(
            tmp_path,
            [
                "W0003,,2030-01-05 10:00:00,2030-01-05 10:00:00,"
                "2030-01-05 10:00:00,支付宝网站,即时到账交易,bank-c,提现-快速提现,"
                "100.00,不计收支,交易成功,1.00,0.00,,资金转移",
            ],
        )

        (txn,) = AlipayProvider().parse(path)

        assert txn.amount == Decimal("101.00")
        assert txn.fee == Decimal("1.00")

    def test_closed_order_without_refund_is_dropped(self, tmp_path):
        path = _write_web_csv(
            tmp_path,
            [
                "W0004,,2030-01-06 10:00:00,,2030-01-06 12:00:00,淘宝,"
                "支付宝担保交易,shop-d,item-d,40.00,不计收支,交易关闭,0.00,0.00,,",
            ],
        )

        provider = AlipayProvider()

        assert provider.parse(path) == []
        assert [d.reason.value for d in provider.dropped_rows] == ["status_filter"]

    def test_refund_links_original_order(self, tmp_path):
        path = _write_web_csv(
            tmp_path,
            [
                "W0005,,2030-01-07 10:00:00,2030-01-07 10:00:00,2030-01-08 10:00:00,"
                "淘宝,支付宝担保交易,shop-e,item-e,50.00,支出,交易关闭,0.00,50.00,,已支出",
                "W0005_R1,,2030-01-08 10:00:00,2030-01-08 10:00:00,"
                "2030-01-08 10:00:00,淘宝,支付宝担保交易,shop-e,退款-item-e,"
                "50.00,不计收支,退款成功,0.00,0.00,,已收入",
            ],
        )

        purchase, refund = AlipayProvider().parse(path)

        assert purchase.links == ["W0005"]
        assert refund.links == ["W0005"]

    def test_detected_by_content(self, tmp_path):
        path = _write_web_csv(
            tmp_path,
            [
                "W0006,,2030-01-09 10:00:00,2030-01-09 10:00:00,2030-01-09 10:00:00,"
                "淘宝,即时到账交易,shop-f,item-f,10.00,支出,交易成功,0.00,0.00,,已支出",
            ],
            name="records.csv",
        )

        detected = auto_detect_provider(path)
        assert detected is not None
        assert detected.provider_id == "alipay"

    def test_failed_repayment_is_dropped(self, tmp_path):
        path = _write_web_csv(
            tmp_path,
            [
                "W0007,,2030-01-10 10:00:00,,2030-01-10 10:00:00,支付宝网站,"
                "即时到账交易,花呗,花呗自动还款,60.00,不计收支,还款失败,0.00,0.00,,",
            ],
        )

        provider = AlipayProvider()

        assert provider.parse(path) == []
        assert [d.detail for d in provider.dropped_rows] == ["还款失败"]
