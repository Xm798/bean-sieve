import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from bean_sieve.api import full_reconcile
from bean_sieve.core.types import Transaction
from bean_sieve.providers import get_provider
from bean_sieve.providers.banks.debit.zabank import ZABankProvider
from tests.helpers import write_zabank_pdf


class TestZABankProvider:
    def test_provider_registration(self):
        provider = get_provider("zabank_debit")
        assert isinstance(provider, ZABankProvider)
        assert provider.provider_id == "zabank_debit"
        assert provider.provider_name == "众安银行"
        assert ".pdf" in provider.supported_formats

    def test_can_handle_by_keyword(self):
        assert ZABankProvider.can_handle(Path("zabank_202603.pdf"))
        assert ZABankProvider.can_handle(Path("众安银行月结单.pdf"))
        assert ZABankProvider.can_handle(Path("ZA Bank Statement.pdf"))

    def test_cannot_handle_other(self):
        assert not ZABankProvider.can_handle(Path("statement.csv"))
        assert not ZABankProvider.can_handle(Path("other_bank.pdf"))
        # A generic "Statement_" name needs the ZABank keyword
        assert not ZABankProvider.can_handle(Path("Statement_202603.pdf"))


class TestZABankDateParsing:
    def test_parse_date_valid(self):
        assert ZABankProvider._parse_date("28 Mar 2026") == date(2026, 3, 28)
        assert ZABankProvider._parse_date("1 Jan 2026") == date(2026, 1, 1)
        assert ZABankProvider._parse_date("31 Dec 2025") == date(2025, 12, 31)

    def test_parse_date_invalid(self):
        assert ZABankProvider._parse_date("") is None
        assert ZABankProvider._parse_date("2026-03-28") is None
        assert ZABankProvider._parse_date("28 Xyz 2026") is None

    def test_parse_date_invalid_day(self):
        assert ZABankProvider._parse_date("32 Mar 2026") is None


class TestZABankAmountParsing:
    def test_withdrawal_positive(self):
        assert ZABankProvider._parse_amount("", "183.06") == Decimal("183.06")

    def test_deposit_negative(self):
        assert ZABankProvider._parse_amount("10,000.00", "") == Decimal("-10000.00")

    def test_no_amount(self):
        assert ZABankProvider._parse_amount("", "") is None

    def test_amount_with_comma(self):
        assert ZABankProvider._parse_amount("", "40,000.00") == Decimal("40000.00")
        assert ZABankProvider._parse_amount("1,766.31", "") == Decimal("-1766.31")

    def test_both_deposit_and_withdrawal(self):
        """When both are present, withdrawal takes precedence."""
        result = ZABankProvider._parse_amount("500.00", "200.00")
        assert result == Decimal("200.00")


class TestZABankDetailExtraction:
    def test_extract_order_id_next_line(self):
        lines = [
            "货币兑换",
            "sell卖出CNY100.00/buy买入HKD112.38",
            "Exchange rate汇率:1HKD=0.889792CNY",
            "Transaction number交易编号:",
            "20260101000000000000001",
        ]
        assert ZABankProvider._extract_order_id(lines) == "20260101000000000000001"

    def test_extract_order_id_same_line(self):
        lines = ["Transaction number交易编号:20260101000000000000001"]
        assert ZABankProvider._extract_order_id(lines) == "20260101000000000000001"

    def test_extract_order_id_none(self):
        lines = ["存入", "TEST USER 622***********1234"]
        assert ZABankProvider._extract_order_id(lines) is None

    def test_extract_order_id_empty_lines(self):
        assert ZABankProvider._extract_order_id([]) is None

    def test_extract_exchange_info(self):
        lines = [
            "货币兑换",
            "sell卖出CNY100.00/buy买入HKD112.38",
            "Exchange rate汇率:1HKD=0.889792CNY",
        ]
        result = ZABankProvider._extract_exchange_info(lines)
        assert result == "sell卖出CNY100.00/buy买入HKD112.38"

    def test_extract_counterparty_ascii(self):
        lines = ["存入", "TEST USER 622***********1234"]
        result = ZABankProvider._extract_counterparty(lines)
        assert result == "TEST USER 622***********1234"

    def test_extract_counterparty_chinese(self):
        lines = ["转出", "陈*明 613*****8888"]
        result = ZABankProvider._extract_counterparty(lines)
        assert result == "陈*明 613*****8888"

    def test_extract_counterparty_none_for_exchange(self):
        lines = [
            "货币兑换",
            "sell卖出CNY100.00/buy买入HKD112.38",
            "Exchange rate汇率:1HKD=0.889792CNY",
            "Transaction number交易编号:",
            "20260101000000000000001",
        ]
        assert ZABankProvider._extract_counterparty(lines) is None


class TestZABankRowParsing:
    def setup_method(self):
        self.provider = ZABankProvider()
        self.file_path = Path("/tmp/test.pdf")
        self.period = (date(2026, 3, 1), date(2026, 3, 31))

    def test_parse_simple_withdrawal(self):
        row = ["28 Mar 2026", "WeChat Pay Hong Kong", "", "183.06", "448.45"]
        txn = self.provider._parse_row(row, 0, "HKD", self.file_path, self.period)

        assert txn is not None
        assert txn.date == date(2026, 3, 28)
        assert txn.amount == Decimal("183.06")
        assert txn.currency == "HKD"
        assert txn.description == "WeChat Pay Hong Kong"
        assert txn.statement_period == self.period

    def test_parse_deposit(self):
        row = [
            "27 Mar 2026",
            "Payment Connect inward transfer\n存入\nTEST USER 622***********1234",
            "10,000.00",
            "",
            "10,000.00",
        ]
        txn = self.provider._parse_row(row, 0, "CNY", self.file_path, self.period)

        assert txn is not None
        assert txn.amount == Decimal("-10000.00")
        assert txn.currency == "CNY"
        assert txn.description == "Payment Connect inward transfer"
        assert txn.payee == "TEST USER 622***********1234"

    def test_parse_currency_exchange(self):
        row = [
            "28 Mar 2026",
            "Currency Exchange\n货币兑换\n"
            "sell卖出CNY100.00/buy买入HKD112.38\n"
            "Exchange rate汇率:1HKD=0.889792CNY\n"
            "Transaction number交易编号:\n"
            "20260101000000000000001",
            "112.38",
            "",
            "199.30",
        ]
        txn = self.provider._parse_row(row, 0, "HKD", self.file_path, self.period)

        assert txn is not None
        assert txn.amount == Decimal("-112.38")
        assert txn.order_id == "20260101000000000000001"
        assert txn.metadata.get("exchange_info") == "sell卖出CNY100.00/buy买入HKD112.38"

    def test_skip_opening_balance(self):
        row = ["28 Feb 2026", "Opening balance 上期结余", "", "", "631.51"]
        txn = self.provider._parse_row(row, 0, "HKD", self.file_path, self.period)
        assert txn is None

    def test_skip_invalid_row(self):
        assert self.provider._parse_row([], 0, "HKD", self.file_path, None) is None
        assert (
            self.provider._parse_row(
                ["", "", "", "", ""], 0, "HKD", self.file_path, None
            )
            is None
        )
        assert (
            self.provider._parse_row(
                [None, None, None, None, None], 0, "HKD", self.file_path, None
            )
            is None
        )

    def test_skip_short_row(self):
        assert (
            self.provider._parse_row(
                ["28 Mar 2026", "desc", "100"], 0, "HKD", self.file_path, None
            )
            is None
        )

    def test_balance_in_metadata(self):
        row = ["28 Mar 2026", "WeChat Pay Hong Kong", "", "183.06", "448.45"]
        txn = self.provider._parse_row(row, 0, "HKD", self.file_path, self.period)
        assert txn is not None
        assert txn.metadata["balance"] == "448.45"


class TestZABankExchangeMerge:
    def test_merge_exchange_pairs(self):
        sell = Transaction(
            date=date(2026, 3, 31),
            amount=Decimal("1766.31"),
            currency="CNY",
            description="Currency exchange",
            order_id="20260101000000000000001",
            card_last4="CNY",
            provider="zabank_debit",
            metadata={"exchange_info": "sell卖出CNY1,766.31/buy买入HKD2,000.00"},
        )
        buy = Transaction(
            date=date(2026, 3, 31),
            amount=Decimal("-2000.00"),
            currency="HKD",
            description="Currency Exchange",
            order_id="20260101000000000000001",
            card_last4="HKD",
            provider="zabank_debit",
            metadata={"exchange_info": "sell卖出CNY1,766.31/buy买入HKD2,000.00"},
        )
        normal = Transaction(
            date=date(2026, 3, 28),
            amount=Decimal("183.06"),
            currency="HKD",
            description="WeChat Pay Hong Kong",
            card_last4="HKD",
            provider="zabank_debit",
        )

        result = ZABankProvider._merge_exchange_pairs([normal, sell, buy])

        assert len(result) == 2
        assert result[0].description == "WeChat Pay Hong Kong"
        # Merged exchange: sell side kept with price from buy side
        merged = result[1]
        assert merged.amount == Decimal("1766.31")
        assert merged.currency == "CNY"
        assert merged.price_amount == Decimal("2000.00")
        assert merged.price_currency == "HKD"
        assert "CNY→HKD" in merged.description

    def test_balance_of_the_bought_section_survives_the_merge(self, tmp_path: Path):
        """The exchange is the CNY section's last row; the merge keeps its HKD row."""
        statement = _write_exchange_pdf(tmp_path / "zabank_203105.pdf")
        config = tmp_path / "bean-sieve.yaml"
        config.write_text(
            "providers:\n"
            "  zabank_debit:\n"
            "    accounts:\n"
            "      HKD: Assets:Bank:ZABank\n"
            "      CNY: Assets:Bank:ZABank\n"
            "    balance: true\n",
            encoding="utf-8",
        )
        ledger = tmp_path / "ledger.bean"
        ledger.write_text("2030-01-01 open Assets:Bank:ZABank\n", encoding="utf-8")
        out = tmp_path / "out.bean"

        result = full_reconcile(
            [statement], ledger, config_path=config, output_path=out
        )

        assert len(result.processed) == 3
        assert re.findall(r"^.* balance .*$", out.read_text(), re.M) == [
            "2031-06-01 balance Assets:Bank:ZABank  700.00 CNY",
            "2031-06-01 balance Assets:Bank:ZABank  1587.00 HKD",
        ]

    def test_unpaired_exchange_kept(self):
        lone = Transaction(
            date=date(2026, 3, 31),
            amount=Decimal("100.00"),
            currency="CNY",
            description="Currency exchange",
            order_id="20260101000000000000002",
            card_last4="CNY",
            provider="zabank_debit",
        )
        result = ZABankProvider._merge_exchange_pairs([lone])
        assert len(result) == 1
        assert result[0].price_amount is None


class TestZABankSectionDetection:
    def test_is_summary_table(self):
        mock_table = MagicMock()
        mock_table.extract.return_value = [
            ["", "HKD Savings 港元活期储蓄 (0.20%)", "18.55"]
        ]
        assert ZABankProvider._is_summary_table(mock_table)

    def test_is_not_summary_table(self):
        mock_table = MagicMock()
        mock_table.extract.return_value = [
            ["28 Mar 2026", "WeChat Pay Hong Kong", "", "183.06", "448.45"]
        ]
        assert not ZABankProvider._is_summary_table(mock_table)

    def test_is_not_summary_table_savings_in_description(self):
        mock_table = MagicMock()
        mock_table.extract.return_value = [
            ["28 Mar 2026", "HKD Savings Interest", "0.01", "", "631.52"]
        ]
        assert not ZABankProvider._is_summary_table(mock_table)

    def test_get_currency_for_position(self):
        positions = [(100.0, "HKD"), (400.0, "CNY"), (700.0, "USD")]

        assert ZABankProvider._get_currency_for_position(50.0, positions) is None
        assert ZABankProvider._get_currency_for_position(200.0, positions) == "HKD"
        assert ZABankProvider._get_currency_for_position(500.0, positions) == "CNY"
        assert ZABankProvider._get_currency_for_position(800.0, positions) == "USD"

    def test_get_currency_empty_positions(self):
        assert ZABankProvider._get_currency_for_position(100.0, []) is None


class TestZABankStatementPeriod:
    def test_extract_period(self):
        provider = ZABankProvider()
        mock_page = MagicMock()
        mock_page.get_text.return_value = (
            "CONSOLIDATED MONTHLY STATEMENT 综合月结单\n01 Mar 2026 - 31 Mar 2026\n"
        )
        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.__getitem__ = MagicMock(return_value=mock_page)

        result = provider._extract_statement_period(mock_doc)
        assert result == (date(2026, 3, 1), date(2026, 3, 31))

    def test_extract_period_no_match(self):
        provider = ZABankProvider()
        mock_page = MagicMock()
        mock_page.get_text.return_value = "Some other content"
        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.__getitem__ = MagicMock(return_value=mock_page)

        assert provider._extract_statement_period(mock_doc) is None


class TestZABankContentDetection:
    def test_match_content_zabank(self, tmp_path):
        mock_page = MagicMock()
        mock_page.get_text.return_value = "ZA Bank Limited 众安银行有限公司\nCONSOLIDATED MONTHLY STATEMENT 综合月结单\n"
        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.needs_pass = 0
        mock_doc.__getitem__ = MagicMock(return_value=mock_page)
        mock_doc.__enter__.return_value = mock_doc

        with patch("fitz.open", return_value=mock_doc):
            assert ZABankProvider._match_content(tmp_path / "test.pdf")

    def test_no_match_other_bank(self, tmp_path):
        mock_page = MagicMock()
        mock_page.get_text.return_value = "中国银行信用卡账单"
        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.needs_pass = 0
        mock_doc.__getitem__ = MagicMock(return_value=mock_page)
        mock_doc.__enter__.return_value = mock_doc

        with patch("fitz.open", return_value=mock_doc):
            assert not ZABankProvider._match_content(tmp_path / "test.pdf")

    def test_no_match_for_a_transfer_naming_za_bank(self, tmp_path):
        mock_page = MagicMock()
        mock_page.get_text.return_value = (
            "Other Bank 综合月结单\n01 Mar 2030 - 31 Mar 2030\n"
            + "padding\n" * 80
            + "Transfer to ZA Bank 众安银行\n"
        )
        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.needs_pass = 0
        mock_doc.__getitem__ = MagicMock(return_value=mock_page)
        mock_doc.__enter__.return_value = mock_doc

        with patch("fitz.open", return_value=mock_doc):
            assert not ZABankProvider._match_content(tmp_path / "test.pdf")


def _write_exchange_pdf(path: Path) -> Path:
    """One exchange of 713.00 HKD for 600.00 CNY, the CNY section's last row."""
    exchange = (
        "Currency exchange 货币兑换\n"
        "sell卖出 HKD 713.00 buy买入 CNY 600.00\n"
        "Transaction number 交易编号: 310510000001"
    )
    return write_zabank_pdf(
        path,
        "01 May 2031 - 31 May 2031",
        [
            (
                "HKD Savings 港元活期储蓄",
                [
                    ["01 May 2031", "Opening balance 上期结余", "", "", "2,000.00"],
                    ["12 May 2031", exchange, "", "713.00", "1,287.00"],
                    [
                        "20 May 2031",
                        "Transfer in 转入\nPAYER*A",
                        "300.00",
                        "",
                        "1,587.00",
                    ],
                ],
            ),
            (
                "CNY 人民币",
                [
                    ["01 May 2031", "Opening balance 上期结余", "", "", "500.00"],
                    [
                        "05 May 2031",
                        "Card spending 消费\nSHOP*B",
                        "",
                        "400.00",
                        "100.00",
                    ],
                    ["12 May 2031", exchange, "600.00", "", "700.00"],
                ],
            ),
        ],
    )
