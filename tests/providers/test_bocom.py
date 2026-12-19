from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve.providers import get_provider
from bean_sieve.providers.banks.credit.bocom import BOCOMCreditProvider
from tests.helpers import create_bocom_eml


@pytest.fixture
def bocom_html_content():
    return """<html>
<head><title>交通银行信用卡电子账单</title></head>
<body>
<table>
    <tr><td>交通银行个人信用卡 622200******1234</td></tr>
    <tr><td>账单周期 2025/10/14-2025/11/13</td></tr>
</table>
<table>
    <tr><td>还款、退货、费用返还明细</td></tr>
    <tr>
        <td>
            <table>
                <tr>
                    <td></td>
                    <td>交易日期</td>
                    <td>记账日期</td>
                    <td>卡末四位</td>
                    <td>交易说明</td>
                    <td>交易金额</td>
                    <td>入账金额</td>
                </tr>
                <tr>
                    <td></td>
                    <td>11/04</td>
                    <td>11/04</td>
                    <td>1234</td>
                    <td>信用卡还款 转账还款-银联</td>
                    <td>CNY20000.00</td>
                    <td>CNY20000.00</td>
                </tr>
                <tr>
                    <td></td>
                    <td>11/12</td>
                    <td>11/12</td>
                    <td>1234</td>
                    <td>刷卡金返还 活动抵扣</td>
                    <td>CNY100.00</td>
                    <td>CNY100.00</td>
                </tr>
            </table>
        </td>
    </tr>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr>
        <td>
            <table>
                <tr>
                    <td></td>
                    <td>交易日期</td>
                    <td>记账日期</td>
                    <td>卡末四位</td>
                    <td>交易说明</td>
                    <td>交易金额</td>
                    <td>入账金额</td>
                </tr>
                <tr>
                    <td></td>
                    <td>10/22</td>
                    <td>10/22</td>
                    <td>1234</td>
                    <td>消费 支付宝-测试商户</td>
                    <td>CNY1234.56</td>
                    <td>CNY1234.56</td>
                </tr>
                <tr>
                    <td></td>
                    <td>11/01</td>
                    <td>11/01</td>
                    <td>1234</td>
                    <td>消费 财付通-餐饮店</td>
                    <td>CNY99.00</td>
                    <td>CNY99.00</td>
                </tr>
            </table>
        </td>
    </tr>
</table>
</body>
</html>"""


@pytest.fixture
def bocom_eml_file(tmp_path, bocom_html_content):
    file_path = tmp_path / "交通银行个人信用卡2025年11月电子账单.eml"
    eml_content = create_bocom_eml(bocom_html_content)
    file_path.write_text(eml_content, encoding="utf-8")
    return file_path


class TestBOCOMCreditProvider:
    def test_provider_registration(self):
        provider = get_provider("bocom_credit")
        assert isinstance(provider, BOCOMCreditProvider)
        assert provider.provider_id == "bocom_credit"
        assert provider.provider_name == "交通银行信用卡"
        assert ".eml" in provider.supported_formats

    def test_can_handle(self):
        assert BOCOMCreditProvider.can_handle(
            Path("交通银行个人信用卡2025年11月电子账单.eml")
        )
        assert BOCOMCreditProvider.can_handle(
            Path("交通银行白金信用卡2026年01月电子账单.eml")
        )
        assert not BOCOMCreditProvider.can_handle(Path("bocom_statement.csv"))
        assert not BOCOMCreditProvider.can_handle(Path("statement.eml"))

    def test_parse_transactions(self, bocom_eml_file):
        provider = BOCOMCreditProvider()
        transactions = provider.parse(bocom_eml_file)

        assert len(transactions) == 4

        payment1 = transactions[0]
        assert payment1.date == date(2025, 11, 4)
        assert payment1.amount == Decimal("-20000.00")
        assert payment1.currency == "CNY"
        assert payment1.card_last4 == "1234"
        assert "还款" in payment1.description
        assert payment1.provider == "bocom_credit"
        assert payment1.is_income

        payment2 = transactions[1]
        assert payment2.date == date(2025, 11, 12)
        assert payment2.amount == Decimal("-100.00")
        assert "返还" in payment2.description

        spending1 = transactions[2]
        assert spending1.date == date(2025, 10, 22)
        assert spending1.amount == Decimal("1234.56")
        assert spending1.currency == "CNY"
        assert "支付宝" in spending1.description
        assert spending1.is_expense

        spending2 = transactions[3]
        assert spending2.date == date(2025, 11, 1)
        assert spending2.amount == Decimal("99.00")
        assert "财付通" in spending2.description

    def test_metadata_extraction(self, bocom_eml_file):
        provider = BOCOMCreditProvider()
        transactions = provider.parse(bocom_eml_file)

        txn = transactions[0]
        assert "section" in txn.metadata
        assert txn.metadata["section"] == "payment"

        spending_txn = transactions[2]
        assert spending_txn.metadata["section"] == "spending"
        assert "original_amount" not in spending_txn.metadata
        assert "original_currency" not in spending_txn.metadata

    def test_year_extraction_from_statement_cycle(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期 2026/01/14-2026/02/13</td></tr></table>
<table>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td>
        <table>
            <tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td><td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>
            <tr><td></td><td>01/15</td><td>01/15</td><td>1234</td><td>消费 测试</td><td>CNY100.00</td><td>CNY100.00</td></tr>
        </table>
    </td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡2026年02月电子账单.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        provider = BOCOMCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].date == date(2026, 1, 15)

    def test_row_before_a_same_year_period_takes_the_previous_year(self, tmp_path):
        """A December row on a February statement belongs to the previous year."""
        html = """<html>
<body>
<table><tr><td>账单周期 2030/01/14-2030/02/13</td></tr></table>
<table>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td>
        <table>
            <tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td><td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>
            <tr><td></td><td>12/28</td><td>01/16</td><td>0007</td><td>消费 商户甲</td><td>CNY60.00</td><td>CNY60.00</td></tr>
        </table>
    </td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡2030年02月电子账单.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        provider = BOCOMCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].date == date(2029, 12, 28)
        assert transactions[0].post_date == date(2030, 1, 16)

    def test_row_a_year_before_a_cross_year_period_takes_the_earlier_year(
        self, tmp_path
    ):
        """A November row on a December-to-January statement is last November."""
        html = """<html>
<body>
<table><tr><td>账单周期 2029/12/14-2030/01/13</td></tr></table>
<table>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td>
        <table>
            <tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td><td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>
            <tr><td></td><td>11/20</td><td>12/20</td><td>0007</td><td>消费 商户甲</td><td>CNY20.00</td><td>CNY20.00</td></tr>
        </table>
    </td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡2030年01月电子账单.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        provider = BOCOMCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].date == date(2029, 11, 20)
        assert transactions[0].post_date == date(2029, 12, 20)

    def test_feb_29_row_resolves_to_the_previous_leap_year(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期 2031/02/14-2031/03/13</td></tr></table>
<table>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td>
        <table>
            <tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td><td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>
            <tr><td></td><td>02/29</td><td>02/29</td><td>1234</td><td>消费 测试</td><td>CNY10.00</td><td>CNY10.00</td></tr>
        </table>
    </td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡2031年03月电子账单.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        transactions = BOCOMCreditProvider().parse(file_path)

        assert [t.date for t in transactions] == [date(2028, 2, 29)]

    def test_rows_without_a_printed_period_raise(self, tmp_path):
        html = """<html>
<body>
<table>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td>
        <table>
            <tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td><td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>
            <tr><td></td><td>01/15</td><td>01/15</td><td>1234</td><td>消费 测试</td><td>CNY10.00</td><td>CNY10.00</td></tr>
        </table>
    </td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡电子账单.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        with pytest.raises(ValueError, match="电子账单.eml"):
            BOCOMCreditProvider().parse(file_path)

    def test_empty_statement(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期 2025/10/14-2025/11/13</td></tr></table>
<table><tr><td>本期无交易记录</td></tr></table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡空账单.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        provider = BOCOMCreditProvider()
        transactions = provider.parse(file_path)

        assert transactions == []


class TestBOCOMAmountParsing:
    def test_amount_with_thousands_separator(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期 2025/10/14-2025/11/13</td></tr></table>
<table>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td>
        <table>
            <tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td><td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>
            <tr><td></td><td>10/22</td><td>10/22</td><td>1234</td><td>消费 大额</td><td>CNY12,345.67</td><td>CNY12,345.67</td></tr>
        </table>
    </td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        provider = BOCOMCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].amount == Decimal("12345.67")

    def test_foreign_transaction_takes_billed_amount(self, tmp_path):
        """The 入账金额 column is the amount; 交易金额 is kept as the original."""
        html = """<html>
<body>
<table><tr><td>账单周期 2025/10/14-2025/11/13</td></tr></table>
<table>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td>
        <table>
            <tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td><td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>
            <tr><td></td><td>10/22</td><td>10/22</td><td>1234</td><td>消费 海外</td><td>HKD41.00</td><td>CNY37.00</td></tr>
        </table>
    </td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "交通银行信用卡.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")

        provider = BOCOMCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        txn = transactions[0]
        assert txn.amount == Decimal("37.00")
        assert txn.currency == "CNY"
        assert txn.metadata["original_amount"] == Decimal("41.00")
        assert txn.metadata["original_currency"] == "HKD"


class TestBOCOMStatementPeriod:
    def test_statement_period(self, bocom_eml_file):
        provider = BOCOMCreditProvider()
        transactions = provider.parse(bocom_eml_file)

        assert transactions
        for txn in transactions:
            assert txn.statement_period == (date(2025, 10, 14), date(2025, 11, 13))


DETAIL_LAYOUT_HTML = """<html>
<head><title>交通银行信用卡电子账单</title></head>
<body>
<table><tr><td>
    <div>交通银行信用卡 卡号:622200******0009 账单周期：2030/01/05-2030/02/04</div>
    <div>本期账务明细</div>
    <div>以下是您的还款、退货及费用返还明细</div>
    <div><table>
        <thead><tr><th>交易日期</th><th>记账日期</th><th>交易说明</th><th>交易币种/金额</th><th>入账币种/金额</th></tr></thead>
        <tbody>
            <tr><td colspan="5">人民币账户明细</td></tr>
            <tr><td colspan="5">附属卡 卡号末四位 0008</td></tr>
            <tr><td>2030-01-10</td><td>2030-01-11</td><td>退货 商户甲</td><td>CNY 10.00</td><td>CNY 10.00</td></tr>
            <tr><td>2030-02-01</td><td>2030-02-01</td><td>信用卡还款 转账还款</td><td>CNY 1,000.00</td><td>CNY 1,000.00</td></tr>
        </tbody>
    </table></div>
    <div>以下是您的消费、取现及其他费用明细</div>
    <div><table>
        <thead><tr><th>交易日期</th><th>记账日期</th><th>交易说明</th><th>交易币种/金额</th><th>入账币种/金额</th></tr></thead>
        <tbody>
            <tr><td colspan="5">人民币账户明细</td></tr>
            <tr><td>2030-01-06</td><td>2030-01-07</td><td>消费 商户乙</td><td>CNY 20.00</td><td>CNY 20.00</td></tr>
            <tr><td>2030-01-08</td><td>2030-01-08</td><td>消费 商户丙</td><td>HKD 40.00</td><td>CNY 36.00</td></tr>
        </tbody>
    </table></div>
</td></tr></table>
</body>
</html>"""


class TestBOCOMDetailLayout:
    """The layout with YYYY-MM-DD dates and 卡号末四位 card rows."""

    @pytest.fixture
    def transactions(self, tmp_path):
        file_path = tmp_path / "交通银行信用卡2030年02月电子账单.eml"
        file_path.write_text(create_bocom_eml(DETAIL_LAYOUT_HTML), encoding="utf-8")
        return BOCOMCreditProvider().parse(file_path)

    def test_parses_rows_of_both_sections(self, transactions):
        assert [
            (t.date, t.post_date, t.amount, t.description) for t in transactions
        ] == [
            (date(2030, 1, 10), date(2030, 1, 11), Decimal("-10.00"), "退货 商户甲"),
            (
                date(2030, 2, 1),
                date(2030, 2, 1),
                Decimal("-1000.00"),
                "信用卡还款 转账还款",
            ),
            (date(2030, 1, 6), date(2030, 1, 7), Decimal("20.00"), "消费 商户乙"),
            (date(2030, 1, 8), date(2030, 1, 8), Decimal("36.00"), "消费 商户丙"),
        ]
        assert [t.metadata["section"] for t in transactions] == [
            "payment",
            "payment",
            "spending",
            "spending",
        ]

    def test_card_comes_from_card_row_else_statement_card(self, transactions):
        assert [t.card_last4 for t in transactions] == ["0008", "0008", "0009", "0009"]

    def test_foreign_transaction_keeps_original_amount(self, transactions):
        txn = transactions[3]
        assert txn.currency == "CNY"
        assert txn.metadata["original_amount"] == Decimal("40.00")
        assert txn.metadata["original_currency"] == "HKD"

    def test_statement_period(self, transactions):
        assert transactions
        for txn in transactions:
            assert txn.statement_period == (date(2030, 1, 5), date(2030, 2, 4))


SLASH_DATE_ROW_HEADER = (
    "<tr><td></td><td>交易日期</td><td>记账日期</td><td>卡末四位</td>"
    "<td>交易说明</td><td>交易金额</td><td>入账金额</td></tr>"
)

SLASH_DATE_LAYOUT_HTML = f"""<html>
<head><title>交通银行信用卡电子账单</title></head>
<body>
<table><tr><td>交通银行信用卡 卡号:622200******0009 账单周期 2030/01/05-2030/02/04</td></tr></table>
<table>
    <tr><td>还款、退货、费用返还明细</td></tr>
    <tr><td><table>
        {SLASH_DATE_ROW_HEADER}
        <tr><td></td><td>2030/02/01</td><td>2030/02/01</td><td>0009</td><td>信用卡还款 转账还款</td><td>CNY 1,111.11</td><td>CNY 1,111.11</td></tr>
    </table></td></tr>
    <tr><td>消费、取现、其他费用明细</td></tr>
    <tr><td><table>
        {SLASH_DATE_ROW_HEADER}
        <tr><td></td><td>2029/12/30</td><td>2030/01/06</td><td>0009</td><td>消费 商户甲</td><td>CNY 24.68</td><td>CNY 24.68</td></tr>
        <tr><td></td><td>2030/01/08</td><td>2030/01/08</td><td>0008</td><td>消费 商户乙</td><td>HKD 86.42</td><td>CNY 77.07(含手续费39.97)</td></tr>
    </table></td></tr>
</table>
</body>
</html>"""

IN_TABLE_HEADING_ROW_HEADER = (
    "<tr><td></td><td>交易日期</td><td>记账日期</td><td>卡号末四位</td>"
    "<td>交易说明</td><td>交易币种／金额</td><td>入账币种／金额</td></tr>"
)

IN_TABLE_HEADING_LAYOUT_HTML = f"""<html>
<head><title>交通银行信用卡电子账单</title></head>
<body>
<table><tr><td>交通银行信用卡 卡号:622200******0009 账单周期 2030/01/05-2030/02/04</td></tr></table>
<table>
    <tr><td>以下是您的还款／退货／费用返还明细</td></tr>
    {IN_TABLE_HEADING_ROW_HEADER}
    <tr><td></td><td>2030/02/01</td><td>2030/02/01</td><td>0009</td><td>信用卡还款 转账还款</td><td>CNY 555.51</td><td>CNY 555.51</td></tr>
</table>
<table>
    <tr><td>以下是您的消费/取现/其他费用明细</td></tr>
    {IN_TABLE_HEADING_ROW_HEADER}
    <tr><td></td><td>2030/01/10</td><td>2030/01/10</td><td>0009</td><td>消费 商户甲</td><td>CNY 33.31</td><td>CNY 33.31</td></tr>
</table>
<table>
    <tr><td>以下是您的消费信贷分期交易明细</td></tr>
    {IN_TABLE_HEADING_ROW_HEADER}
    <tr><td></td><td>2030/01/20</td><td>2030/01/20</td><td>0009</td><td>分期付款 商户乙 &lt;02/12&gt;</td><td>CNY 66.61</td><td>CNY 66.61</td></tr>
</table>
</body>
</html>"""

NO_CARD_COLUMN_ROW_HEADER = (
    "<tr><td>交易日期</td><td>记账日期</td><td>交易说明</td>"
    "<td>交易币种/金额</td><td>入账币种/金额</td></tr>"
)

NO_CARD_COLUMN_LAYOUT_HTML = f"""<html>
<head><title>交通银行信用卡电子账单</title></head>
<body>
<table><tr><td>交通银行信用卡 卡号:622200******0009 账单周期 2030/01/05-2030/02/04</td></tr></table>
<div>以下是您的还款、退货及费用返还明细</div>
<table>
    {NO_CARD_COLUMN_ROW_HEADER}
    <tr><td>2030/02/01</td><td>2030/02/01</td><td>信用卡还款 转账还款</td><td>CNY 45.06</td><td>CNY 45.06</td></tr>
</table>
<div>以下是您的消费、取现及其他费用明细</div>
<table>
    {NO_CARD_COLUMN_ROW_HEADER}
    <tr><td>2030/01/12</td><td>2030/01/13</td><td>消费 商户甲</td><td>CNY 24.68</td><td>CNY 24.68</td></tr>
</table>
</body>
</html>"""


class TestBOCOMSlashDateLayouts:
    """The 2017–2021 layouts with YYYY/MM/DD row dates."""

    @staticmethod
    def path(tmp_path):
        return tmp_path / "交通银行信用卡2030年02月电子账单.eml"

    @classmethod
    def parse(cls, tmp_path, html):
        file_path = cls.path(tmp_path)
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")
        return BOCOMCreditProvider().parse(file_path)

    def test_card_column_rows(self, tmp_path):
        transactions = self.parse(tmp_path, SLASH_DATE_LAYOUT_HTML)
        assert [
            (t.date, t.post_date, t.card_last4, t.amount, t.metadata["section"])
            for t in transactions
        ] == [
            (
                date(2030, 2, 1),
                date(2030, 2, 1),
                "0009",
                Decimal("-1111.11"),
                "payment",
            ),
            (
                date(2029, 12, 30),
                date(2030, 1, 6),
                "0009",
                Decimal("24.68"),
                "spending",
            ),
            (date(2030, 1, 8), date(2030, 1, 8), "0008", Decimal("77.07"), "spending"),
        ]
        assert transactions[2].metadata["original_amount"] == Decimal("86.42")
        assert transactions[2].metadata["original_currency"] == "HKD"

    def test_heading_inside_the_table_sets_the_section(self, tmp_path):
        transactions = self.parse(tmp_path, IN_TABLE_HEADING_LAYOUT_HTML)
        assert [(t.amount, t.metadata["section"]) for t in transactions] == [
            (Decimal("-555.51"), "payment"),
            (Decimal("33.31"), "spending"),
            (Decimal("66.61"), "spending"),
        ]

    def test_rows_without_card_column_take_the_statement_card(self, tmp_path):
        transactions = self.parse(tmp_path, NO_CARD_COLUMN_LAYOUT_HTML)
        assert [
            (t.date, t.post_date, t.card_last4, t.amount) for t in transactions
        ] == [
            (date(2030, 2, 1), date(2030, 2, 1), "0009", Decimal("-45.06")),
            (date(2030, 1, 12), date(2030, 1, 13), "0009", Decimal("24.68")),
        ]

    @pytest.mark.parametrize(
        "html", [IN_TABLE_HEADING_LAYOUT_HTML, NO_CARD_COLUMN_LAYOUT_HTML]
    )
    def test_coverage_spans_the_printed_cycle(self, tmp_path, html):
        provider = BOCOMCreditProvider()
        transactions = self.parse(tmp_path, html)
        coverages = provider.coverage(self.path(tmp_path), transactions)
        assert [(c.account, c.start, c.end, len(c.rows)) for c in coverages] == [
            ("0009", date(2030, 1, 5), date(2030, 2, 4), len(transactions))
        ]

    def test_rmb_amounts_are_cny(self, tmp_path):
        html = SLASH_DATE_LAYOUT_HTML.replace("CNY 24.68", "RMB 24.68")
        transactions = self.parse(tmp_path, html)
        assert transactions[1].currency == "CNY"
        assert "original_currency" not in transactions[1].metadata

    def test_row_without_a_post_date_keeps_its_trans_date(self, tmp_path):
        html = SLASH_DATE_LAYOUT_HTML.replace(
            "<td>2029/12/30</td><td>2030/01/06</td>", "<td>2029/12/30</td><td>7</td>"
        )
        transactions = self.parse(tmp_path, html)
        assert len(transactions) == 3
        assert transactions[1].date == date(2029, 12, 30)
        assert transactions[1].post_date is None


def _summary_statement(summary: str, payments, spending) -> str:
    """A statement in the no-card-column layout with the given 本期账务说明."""

    def rows(items):
        return "\n".join(
            f"<tr><td>{d}</td><td>{d}</td><td>{desc}</td>"
            f"<td>{amount}</td><td>{amount}</td></tr>"
            for d, desc, amount in items
        )

    return f"""<html>
<head><title>交通银行信用卡电子账单</title></head>
<body>
<table><tr><td>交通银行信用卡 卡号:622200******0009 账单周期 2030/01/05-2030/02/04</td></tr></table>
{summary}
<div>以下是您的还款、退货及费用返还明细</div>
<table>
    {NO_CARD_COLUMN_ROW_HEADER}
    {rows(payments)}
</table>
<div>以下是您的消费、取现及其他费用明细</div>
<table>
    {NO_CARD_COLUMN_ROW_HEADER}
    {rows(spending)}
</table>
</body>
</html>"""


def _label_summary(formula: str, cny: list[str], usd: list[str]) -> str:
    """Account rows labelled 人民币账户 / 美元账户, as supplements print them."""

    def cells(values):
        return "".join(f"<td>{v}</td>" for v in values)

    return f"""<table>
    <tr><td>本期账务说明</td></tr>
    <tr><td>本期应还款额</td><td>￥ {cny[0]}</td><td>$ {usd[0]}</td></tr>
    <tr>{formula}</tr>
    <tr><td>人民币账户</td>{cells(cny)}</tr>
    <tr><td>美元账户</td>{cells(usd)}</tr>
    <tr><td>本期账务明细</td></tr>
</table>"""


def _symbol_summary(formula: str, cny: list[str], usd: list[str]) -> str:
    """Values marked ¥ / $, one row per currency, as statements print them."""

    def cells(symbol, values):
        return "<td></td>".join(f"<td>{symbol}{v}</td>" for v in values)

    return f"""<table>
    <tr><td>本期账务说明</td></tr>
    <tr>{formula}</tr>
    <tr>{cells("&yen;", cny)}</tr>
    <tr>{cells("$", usd)}</tr>
</table>"""


FOUR_TERM_LABEL_FORMULA = (
    "<td>本期账单应还款额  =</td><td>上期账单应还款额  -</td>"
    "<td>还款/退货/费用返还  +</td><td>消费/取现/其他费用</td>"
)
SIX_TERM_LABEL_FORMULA = (
    "<td>本期账单</td><td>应还款额</td><td>=</td><td>上期账单</td><td>应还款额</td>"
    "<td>-</td><td>还款/退货/</td><td>费用返还</td><td>+</td><td>本期本金</td>"
    "<td>+</td><td>本期费用</td><td>+</td><td>本期利息</td>"
)
FOUR_TERM_SYMBOL_FORMULA = (
    "<td>本期应还款</td><td>=</td><td>上期应还款</td><td>-</td>"
    "<td>还款、退货、费用返还</td><td>+</td><td>消费、取现、其他费用</td>"
)
SIX_TERM_SYMBOL_FORMULA = (
    "<td>本期应还款</td><td>=</td><td>上期应还款</td><td>-</td>"
    "<td>还款、退货、费用返还</td><td>+</td><td>消费、取现</td><td>+</td>"
    "<td>费用</td><td>+</td><td>利息</td>"
)

SUMMARY_PAYMENTS = [
    ("2030/01/20", "信用卡还款 转账还款", "CNY 300.00"),
    ("2030/01/22", "退货 商户甲", "CNY 20.00"),
]
SUMMARY_SPENDING = [
    ("2030/01/10", "消费 商户甲", "CNY 20.00"),
    ("2030/01/12", "消费 商户乙", "CNY 150.00"),
    ("2030/02/04", "利息", "CNY 1.50"),
]
# 本期 = 上期 - 还款 + charges: 51.50 = 200.00 - 320.00 + 171.50.
CNY_FOUR = ["51.50", "200.00", "320.00", "171.50"]
CNY_SIX = ["51.50", "200.00", "320.00", "170.00", "0.00", "1.50"]


class TestBOCOMSummaryCheck:
    """The parsed rows are checked against the printed 本期账务说明."""

    @staticmethod
    def parse(tmp_path, html):
        file_path = tmp_path / "交通银行信用卡2030年02月电子账单.eml"
        file_path.write_text(create_bocom_eml(html), encoding="utf-8")
        return BOCOMCreditProvider().parse(file_path)

    @pytest.mark.parametrize(
        "summary",
        [
            _label_summary(FOUR_TERM_LABEL_FORMULA, CNY_FOUR, ["0.00"] * 4),
            _label_summary(SIX_TERM_LABEL_FORMULA, CNY_SIX, ["---"] * 6),
            _symbol_summary(FOUR_TERM_SYMBOL_FORMULA, CNY_FOUR, ["---"] * 4),
            _symbol_summary(SIX_TERM_SYMBOL_FORMULA, CNY_SIX, ["0.00"] * 6),
        ],
        ids=["label-4", "label-6", "symbol-4", "symbol-6"],
    )
    def test_balanced_statement_parses(self, tmp_path, summary):
        html = _summary_statement(summary, SUMMARY_PAYMENTS, SUMMARY_SPENDING)
        assert len(self.parse(tmp_path, html)) == 5

    @pytest.mark.parametrize(
        "summary",
        [
            _label_summary(FOUR_TERM_LABEL_FORMULA, CNY_FOUR, ["0.00"] * 4),
            _symbol_summary(SIX_TERM_SYMBOL_FORMULA, CNY_SIX, ["0.00"] * 6),
        ],
        ids=["label", "symbol"],
    )
    def test_dropped_row_raises(self, tmp_path, summary):
        html = _summary_statement(summary, SUMMARY_PAYMENTS, SUMMARY_SPENDING[1:])
        with pytest.raises(ValueError, match="CNY rows do not add up"):
            self.parse(tmp_path, html)

    def test_negative_charge_row_raises(self, tmp_path):
        spending = [*SUMMARY_SPENDING[:2], ("2030/02/04", "利息", "CNY -1.50")]
        summary = _symbol_summary(SIX_TERM_SYMBOL_FORMULA, CNY_SIX, ["0.00"] * 6)
        with pytest.raises(ValueError, match="CNY rows do not add up"):
            self.parse(
                tmp_path, _summary_statement(summary, SUMMARY_PAYMENTS, spending)
            )

    def test_summary_that_does_not_add_up_raises(self, tmp_path):
        cny = ["51.50", "200.00", "320.00", "170.00"]
        summary = _symbol_summary(FOUR_TERM_SYMBOL_FORMULA, cny, ["0.00"] * 4)
        html = _summary_statement(summary, SUMMARY_PAYMENTS, SUMMARY_SPENDING)
        with pytest.raises(ValueError, match="CNY account summary does not add up"):
            self.parse(tmp_path, html)

    def test_multi_currency_statement_checks_each_currency(self, tmp_path):
        spending = [*SUMMARY_SPENDING, ("2030/01/15", "消费 shop-c", "USD 30.00")]
        usd = ["40.00", "10.00", "0.00", "30.00"]
        summary = _label_summary(FOUR_TERM_LABEL_FORMULA, CNY_FOUR, usd)
        transactions = self.parse(
            tmp_path, _summary_statement(summary, SUMMARY_PAYMENTS, spending)
        )
        assert [t.currency for t in transactions].count("USD") == 1

        usd = ["30.00", "10.00", "10.00", "30.00"]
        summary = _label_summary(FOUR_TERM_LABEL_FORMULA, CNY_FOUR, usd)
        html = _summary_statement(summary, SUMMARY_PAYMENTS, spending)
        with pytest.raises(ValueError, match="USD rows do not add up"):
            self.parse(tmp_path, html)

    def test_rows_of_an_unused_account_raise(self, tmp_path):
        spending = [*SUMMARY_SPENDING, ("2030/01/15", "消费 shop-c", "USD 30.00")]
        summary = _symbol_summary(FOUR_TERM_SYMBOL_FORMULA, CNY_FOUR, ["---"] * 4)
        html = _summary_statement(summary, SUMMARY_PAYMENTS, spending)
        with pytest.raises(ValueError, match="USD rows have no account summary"):
            self.parse(tmp_path, html)

    def test_overpaid_balance_prints_negative(self, tmp_path):
        payments = [("2030/01/20", "信用卡还款 转账还款", "CNY 400.00")]
        cny = ["-28.50", "200.00", "400.00", "171.50"]
        summary = _symbol_summary(FOUR_TERM_SYMBOL_FORMULA, cny, ["---"] * 4)
        html = _summary_statement(summary, payments, SUMMARY_SPENDING)
        assert len(self.parse(tmp_path, html)) == 4

    def test_summary_without_values_raises(self, tmp_path):
        summary = _symbol_summary(FOUR_TERM_SYMBOL_FORMULA, [], [])
        html = _summary_statement(summary, SUMMARY_PAYMENTS, SUMMARY_SPENDING)
        with pytest.raises(ValueError, match="account summary cannot be read"):
            self.parse(tmp_path, html)

    def test_short_currency_summary_raises(self, tmp_path):
        summary = _symbol_summary(SIX_TERM_SYMBOL_FORMULA, CNY_FOUR, ["0.00"] * 6)
        html = _summary_statement(summary, SUMMARY_PAYMENTS, SUMMARY_SPENDING)
        with pytest.raises(ValueError, match="CNY account summary cannot be read"):
            self.parse(tmp_path, html)

    def test_statement_without_summary_warns_and_is_not_checked(self, tmp_path, caplog):
        html = _summary_statement("", SUMMARY_PAYMENTS, SUMMARY_SPENDING[1:])
        with caplog.at_level("WARNING"):
            assert len(self.parse(tmp_path, html)) == 4
        assert "bocom_credit found no account summary" in caplog.text
        assert "电子账单.eml" in caplog.text

    def test_layout_printing_no_summary_does_not_warn(self, tmp_path, caplog):
        with caplog.at_level("WARNING"):
            assert len(self.parse(tmp_path, IN_TABLE_HEADING_LAYOUT_HTML)) == 3
        assert caplog.text == ""

    @pytest.mark.parametrize(
        "description",
        ["消费 商户分期-支付宝-shop-d-分6期", "商户分期 消费 shop-d &lt;00/12&gt;"],
    )
    def test_purchase_converted_at_the_till_is_not_emitted(
        self, tmp_path, caplog, description
    ):
        spending = [
            *SUMMARY_SPENDING,
            ("2030/01/14", description, "CNY 600.00"),
            ("2030/02/04", "分期扣款 1/6期-商户分期-支付宝-shop-d-分6期", "CNY 100.00"),
        ]
        cny = ["151.50", "200.00", "320.00", "271.50"]
        summary = _symbol_summary(FOUR_TERM_SYMBOL_FORMULA, cny, ["---"] * 4)
        html = _summary_statement(summary, SUMMARY_PAYMENTS, spending)
        with caplog.at_level("WARNING"):
            transactions = self.parse(tmp_path, html)
        assert len(transactions) == 6
        assert all(t.amount != Decimal("600.00") for t in transactions)
        assert any(t.description.startswith("分期扣款") for t in transactions)
        assert "Skipping unbilled installment purchase" in caplog.text
        assert "电子账单.eml" in caplog.text
        assert "600" not in caplog.text

    def test_instalment_conversion_under_spending_is_a_credit(self, tmp_path):
        spending = [
            *SUMMARY_SPENDING,
            ("2030/01/14", "消费 shop-d", "CNY 600.00"),
            ("2030/01/15", "天使贷转分期 12 期", "CNY 600.00"),
            ("2030/02/04", "分期当月扣款 shop-d &lt;01/12&gt;", "CNY 50.00"),
        ]
        # The conversion counts as a 还款 credit beside the payment rows.
        cny = ["101.50", "200.00", "920.00", "821.50"]
        summary = _label_summary(FOUR_TERM_LABEL_FORMULA, cny, ["0.00"] * 4)
        html = _summary_statement(summary, SUMMARY_PAYMENTS, spending)
        transactions = self.parse(tmp_path, html)
        conversion = next(t for t in transactions if "转分期" in t.description)
        assert conversion.amount == Decimal("-600.00")
        assert conversion.metadata["section"] == "spending"
