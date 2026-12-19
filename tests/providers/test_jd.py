from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve.providers.payment.jd import JDProvider


class TestJDProvider:
    def test_parse_basic(self, tmp_path: Path) -> None:
        sample_file = tmp_path / "jd_statement.csv"
        sample_content = """导出信息：
京东账号名：jd_test
申请时间：2026-02-08 16:47:11
日期区间：2026-01-08 至 2026-02-08
导出交易类型：全部
导出交易场景：全部
共：3笔记录
收入：0笔，0.00元
支出：2笔，200.00元
不计收支：1笔，100.00元

特别提示
1.本明细为每笔订单支付的明细，不包括已删除的记录；如需计算白条相关费用明细，请访问"白条-查账还款"进行查看；
2.个人资金互转、全额退款等记为【不计收支】类，部分退款的支出金额为剔除退款后的支付金额；
3.因系统原因或通讯故障等偶发因素导致本明细与实际交易结果不符时，以实际交易情况为准；
4.因统计逻辑不同，明细金额直接累加后，可能会和上方统计金额不一致，请以实际交易金额为准；
5.京东快捷支付等非余额支付方式可能既产生京东交易也同步产生银行交易，因此请勿使用本回单进行重复记账；
6.明细如经任何涂改、编造，均立即失去效力；
7.禁止将本回单用于非法用途；
8.本明细仅供个人对账使用。

交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注
2026-02-08 16:08:45\t,京东平台商户,办公用品购买,128.82,数字人民币-银行A钱包(1234),交易成功,支出,办公用品,100000001\t,200000001\t,
2026-01-23 23:19:28\t,京东平台商户,图书购买,71.18,数字人民币-银行B钱包(5678),交易成功,支出,图书音像,100000002\t,200000002\t,
2026-01-23 23:18:11\t,京东平台商户,退款-商品退货,100.00,某银行信用卡(9999),退款成功,不计收支,退款,100000003\t,200000003\t,
"""
        sample_file.write_text(sample_content, encoding="utf-8")

        provider = JDProvider()
        transactions = provider.parse(sample_file)

        # 2 支出 rows parse; the 不计收支 row is skipped
        assert len(transactions) == 2

        tx1 = transactions[0]
        assert tx1.amount == Decimal("128.82")
        assert tx1.currency == "CNY"
        assert tx1.description == "办公用品购买"
        assert tx1.payee == "京东平台商户"
        assert tx1.card_last4 == "1234"
        assert tx1.order_id == "100000001"
        assert tx1.date.year == 2026
        assert tx1.date.month == 2
        assert tx1.date.day == 8
        assert tx1.time is not None
        assert tx1.time.hour == 16
        assert tx1.time.minute == 8

        assert tx1.metadata["method"] == "数字人民币-银行A钱包(1234)"
        assert tx1.metadata["transaction_type"] == "支出"
        assert tx1.metadata["transaction_status"] == "交易成功"

        tx2 = transactions[1]
        assert tx2.amount == Decimal("71.18")
        assert tx2.card_last4 == "5678"

    def test_skip_non_payment_transactions(self, tmp_path: Path) -> None:
        sample_file = tmp_path / "jd_refund.csv"
        sample_content = """导出信息：
京东账号名：jd_test
申请时间：2026-02-08 16:47:11
日期区间：2026-01-08 至 2026-02-08
导出交易类型：全部
导出交易场景：全部
共：1笔记录
收入：0笔，0.00元
支出：0笔，0.00元
不计收支：1笔，100.00元

特别提示
1.本明细为每笔订单支付的明细，不包括已删除的记录；如需计算白条相关费用明细，请访问"白条-查账还款"进行查看；
2.个人资金互转、全额退款等记为【不计收支】类，部分退款的支出金额为剔除退款后的支付金额；
3.因系统原因或通讯故障等偶发因素导致本明细与实际交易结果不符时，以实际交易情况为准；
4.因统计逻辑不同，明细金额直接累加后，可能会和上方统计金额不一致，请以实际交易金额为准；
5.京东快捷支付等非余额支付方式可能既产生京东交易也同步产生银行交易，因此请勿使用本回单进行重复记账；
6.明细如经任何涂改、编造，均立即失去效力；
7.禁止将本回单用于非法用途；
8.本明细仅供个人对账使用。

交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注
2026-01-23 23:18:11\t,京东平台商户,退款-商品退货,100.00,某银行信用卡(9999),退款成功,不计收支,退款,100000003\t,200000003\t,
"""
        sample_file.write_text(sample_content, encoding="utf-8")

        provider = JDProvider()
        transactions = provider.parse(sample_file)

        assert len(transactions) == 0

    def test_extract_card_last4(self) -> None:
        provider = JDProvider()

        assert provider._extract_card_last4("数字人民币-某银行钱包(1234)") == "1234"

        assert provider._extract_card_last4("某银行信用卡(5678)") == "5678"

        assert provider._extract_card_last4("京东白条") is None

        assert provider._extract_card_last4("") is None

    def test_income_transaction(self, tmp_path: Path) -> None:
        sample_file = tmp_path / "jd_income.csv"
        sample_content = """导出信息：
京东账号名：jd_test
申请时间：2026-02-08 16:47:11
日期区间：2026-01-08 至 2026-02-08
导出交易类型：全部
导出交易场景：全部
共：1笔记录
收入：1笔，50.00元
支出：0笔，0.00元
不计收支：0笔，0.00元

特别提示
1.本明细为每笔订单支付的明细，不包括已删除的记录；如需计算白条相关费用明细，请访问"白条-查账还款"进行查看；
2.个人资金互转、全额退款等记为【不计收支】类，部分退款的支出金额为剔除退款后的支付金额；
3.因系统原因或通讯故障等偶发因素导致本明细与实际交易结果不符时，以实际交易情况为准；
4.因统计逻辑不同，明细金额直接累加后，可能会和上方统计金额不一致，请以实际交易金额为准；
5.京东快捷支付等非余额支付方式可能既产生京东交易也同步产生银行交易，因此请勿使用本回单进行重复记账；
6.明细如经任何涂改、编造，均立即失去效力；
7.禁止将本回单用于非法用途；
8.本明细仅供个人对账使用。

交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注
2026-02-08 10:00:00\t,京东平台商户,退款到账,50.00,京东余额,交易成功,收入,退款,100000004\t,200000004\t,
"""
        sample_file.write_text(sample_content, encoding="utf-8")

        provider = JDProvider()
        transactions = provider.parse(sample_file)

        assert len(transactions) == 1
        assert transactions[0].amount == Decimal("-50.00")

    def test_partial_refund(self, tmp_path: Path) -> None:
        sample_file = tmp_path / "jd_partial_refund.csv"
        sample_content = """导出信息：
京东账号名：jd_test
申请时间：2026-04-04 21:49:52
日期区间：2026-03-04 至 2026-04-04
导出交易类型：全部
导出交易场景：全部
共：3笔记录
收入：0笔，0.00元
支出：3笔(含2笔部分退款)，341.96元
不计收支：0笔，0.00元

特别提示
1.本明细为每笔订单支付的明细，不包括已删除的记录；如需计算白条相关费用明细，请访问"白条-查账还款"进行查看；
2.个人资金互转、全额退款等记为【不计收支】类，部分退款的支出金额为剔除退款后的支付金额；
3.因系统原因或通讯故障等偶发因素导致本明细与实际交易结果不符时，以实际交易情况为准；
4.因统计逻辑不同，明细金额直接累加后，可能会和上方统计金额不一致，请以实际交易金额为准；
5.京东快捷支付等非余额支付方式可能既产生京东交易也同步产生银行交易，因此请勿使用本回单进行重复记账；
6.明细如经任何涂改、编造，均立即失去效力；
7.禁止将本回单用于非法用途；
8.本明细仅供个人对账使用。

交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注
2026-03-26 08:25:19\t,京东平台商户,测试商品A等多件,1174.41(已退款903.43),京东白条,交易成功,支出,运动户外,100000005\t,200000005\t,
2026-03-25 17:04:08\t,京东平台商户,测试商品B等多件,976.76(已退款735.45),京东白条,交易成功,支出,家居家装,100000006\t,200000006\t,
2026-03-20 10:00:00\t,京东平台商户,测试商品C,200.00(已全额退款),京东白条,交易成功,支出,日用百货,100000007\t,200000007\t,
"""
        sample_file.write_text(sample_content, encoding="utf-8")

        provider = JDProvider()
        transactions = provider.parse(sample_file)

        # 2 partial refunds parse; the full refund (net 0) is skipped
        assert len(transactions) == 2

        # Partial refund: the net charge is the order amount minus the refunded part.
        tx1 = transactions[0]
        assert tx1.amount == Decimal("270.98")
        assert tx1.metadata["refund_amount"] == "903.43"

        # Partial refund: the net charge is the order amount minus the refunded part.
        tx2 = transactions[1]
        assert tx2.amount == Decimal("241.31")
        assert tx2.metadata["refund_amount"] == "735.45"

    def test_can_handle(self, tmp_path: Path) -> None:
        jd_file = tmp_path / "京东交易流水(申请时间2026年01月01日00时00分00秒).csv"
        jd_file.write_text("", encoding="utf-8")
        assert JDProvider.can_handle(jd_file)

        other_file = tmp_path / "other.csv"
        other_file.write_text("", encoding="utf-8")
        assert not JDProvider.can_handle(other_file)

        wrong_ext = tmp_path / "京东交易流水.txt"
        wrong_ext.write_text("", encoding="utf-8")
        assert not JDProvider.can_handle(wrong_ext)


JD_COLUMNS = "交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注"


def _jd_row(day: str, title: str = "item-a", amount: str = "10.00") -> str:
    return (
        f"2030-01-{day} 10:00:00\t,payee-a,{title},{amount},京东白条,"
        "交易成功,支出,cat-a,100\t,200\t,\n"
    )


def _write_jd(tmp_path: Path, preamble_lines: int, rows: str) -> Path:
    path = tmp_path / "jd.csv"
    preamble = "".join(f"info line {i}\n" for i in range(preamble_lines))
    path.write_text(preamble + JD_COLUMNS + "\n" + rows, encoding="utf-8")
    return path


class TestJDHeaderSearch:
    @pytest.mark.parametrize("preamble_lines", [3, 21, 25])
    def test_any_preamble_length(self, tmp_path: Path, preamble_lines: int) -> None:
        rows = _jd_row("02") + _jd_row("03") + _jd_row("04")
        provider = JDProvider()
        txns = provider.parse(_write_jd(tmp_path, preamble_lines, rows))

        assert [t.date.day for t in txns] == [2, 3, 4]
        first_data_line = preamble_lines + 2
        assert [t.source_line for t in txns] == list(
            range(first_data_line, first_data_line + 3)
        )

    def test_drop_source_line_follows_header(self, tmp_path: Path) -> None:
        rows = _jd_row("02") + "2030-01-03 10:00:00\t,payee-a,item-b\n"
        provider = JDProvider()
        provider.parse(_write_jd(tmp_path, 5, rows))

        (drop,) = provider.dropped_rows
        assert drop.source_line == 8

    def test_quoted_field_with_comma(self, tmp_path: Path) -> None:
        rows = (
            '2030-01-02 10:00:00\t,"payee-a, branch",item-a,10.00,京东白条,'
            "交易成功,支出,cat-a,100\t,200\t,\n"
        )
        txns = JDProvider().parse(_write_jd(tmp_path, 4, rows))

        assert len(txns) == 1
        assert txns[0].payee == "payee-a, branch"
        assert txns[0].amount == Decimal("10.00")
        assert txns[0].order_id == "100"

    def test_missing_header_raises(self, tmp_path: Path) -> None:
        path = tmp_path / "jd.csv"
        path.write_text("info line\nanother line\n", encoding="utf-8")

        with pytest.raises(ValueError, match="jd.csv"):
            JDProvider().parse(path)
