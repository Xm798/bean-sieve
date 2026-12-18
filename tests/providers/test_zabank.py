import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from bean_sieve.core.types import Transaction
from bean_sieve.providers import get_provider
from bean_sieve.providers._pdf import first_page_text, pdf_page_lines
from bean_sieve.providers.banks.debit.zabank import ZABankProvider
from tests.helpers import (
    ZABANK_FCY,
    ZABANK_PAGE_BREAK,
    reconcile_files,
    select_coverage,
    write_zabank_pdf,
)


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
        config = (
            "providers:\n"
            "  zabank_debit:\n"
            "    accounts:\n"
            "      HKD: Assets:Bank:ZABank\n"
            "      CNY: Assets:Bank:ZABank\n"
            "    balance: true\n"
        )
        ledger = "2030-01-01 open Assets:Bank:ZABank\n"

        result, output = reconcile_files(
            tmp_path,
            [statement],
            config,
            ledger,
            ledger_name="ledger.bean",
            output_name="out.bean",
        )

        assert len(result.processed) == 3
        assert re.findall(r"^.* balance .*$", output, re.M) == [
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


def _page_text(rows: int) -> str:
    """Page 1's text as PyMuPDF orders it: the body, then the header block."""
    body = (
        "Deposit Summary 存款摘要\nClosing Balance 本期结余\nHKD Equivalent\n港元等值\n"
        " HKD Savings 港元活期储蓄 (0.10%)\n1,000.00\n1,000.00\n"
        "Transaction History 交易历史\nHKD Savings 港元活期储蓄\n"
        "TEST USER\nFLAT A, 1 SAMPLE ROAD\nHONG KONG\n"
        "Date\n日期\nTransaction Details\n 收支详情\nDeposit\n 存入\n"
        "Withdrawal\n 支出\nBalance\n 结余\n"
        "01 Mar 2030\nOpening balance 上期结余\n1,000.00\n"
    )
    body += "".join(
        f"02 Mar 2030\nCard spending 消费\nSHOP*{i:02d}\n1.00\n{999 - i}.00\n"
        for i in range(rows)
    )
    header = (
        "CONSOLIDATED MONTHLY STATEMENT 综合月结单\n"
        "01 Mar 2030 - 31 Mar 2030\n"
        "Account Number 账户号码: 000000000\n"
        "Statement Date 结单日期: 31 Mar 2030\n"
        "ZA Bank Limited 众安银\u2f8f有限公司\n"
        "1 SAMPLE ROAD, HONG KONG\n"
        "香港样例道1号\n"
        "bank.za.group\n"
        "P.1 of 1\n"
    )
    return body + header


def _mock_pdf(text: str) -> MagicMock:
    page = MagicMock()
    page.get_text.return_value = text
    doc = MagicMock()
    doc.page_count = 1
    doc.needs_pass = 0
    doc.__getitem__ = MagicMock(return_value=page)
    doc.__enter__.return_value = doc
    return doc


class TestZABankStatementPeriod:
    def test_extract_period(self):
        provider = ZABankProvider()
        doc = _mock_pdf(
            "CONSOLIDATED MONTHLY STATEMENT 综合月结单\n01 Mar 2026 - 31 Mar 2026\n"
        )

        result = provider._extract_statement_period(doc)
        assert result == (date(2026, 3, 1), date(2026, 3, 31))

    def test_extract_period_after_the_rows(self):
        text = _page_text(rows=30)
        assert text.index("综合月结单") > 500

        result = ZABankProvider()._extract_statement_period(_mock_pdf(text))
        assert result == (date(2030, 3, 1), date(2030, 3, 31))

    def test_extract_period_no_match(self):
        provider = ZABankProvider()
        assert (
            provider._extract_statement_period(_mock_pdf("Some other content")) is None
        )


class TestZABankContentDetection:
    def test_match_content_zabank(self, tmp_path):
        with patch("pymupdf.open", return_value=_mock_pdf(_page_text(rows=2))):
            assert ZABankProvider._match_content(tmp_path / "test.pdf")

    def test_match_content_with_the_header_block_past_many_rows(self, tmp_path):
        text = _page_text(rows=30)
        assert text.index("综合月结单") > 500

        with patch("pymupdf.open", return_value=_mock_pdf(text)):
            assert ZABankProvider._match_content(tmp_path / "test.pdf")

    def test_no_match_other_bank(self, tmp_path):
        with patch("pymupdf.open", return_value=_mock_pdf("中国银行信用卡账单")):
            assert not ZABankProvider._match_content(tmp_path / "test.pdf")

    def test_no_match_for_a_transfer_naming_za_bank(self, tmp_path):
        text = (
            "Other Bank 综合月结单\n01 Mar 2030 - 31 Mar 2030\n"
            + "padding\n" * 80
            + "Transfer to ZA Bank Limited 众安银行\n"
        )
        with patch("pymupdf.open", return_value=_mock_pdf(text)):
            assert not ZABankProvider._match_content(tmp_path / "test.pdf")

    def test_neutral_file_name_detected_by_content(self, tmp_path: Path):
        rows = [
            [
                "02 Mar 2030",
                f"Card spending 消费\nSHOP*{i:02d}",
                "",
                "1.00",
                f"{999 - i}.00",
            ]
            for i in range(20)
        ]
        path = write_zabank_pdf(
            tmp_path / "Statement_203003.pdf",
            "01 Mar 2030 - 31 Mar 2030",
            [("HKD Savings 港元活期储蓄", [_OPENING, *rows])],
        )
        assert first_page_text(path).index("综合月结单") > 500

        assert ZABankProvider.can_handle(path)
        txns = ZABankProvider().parse(path)
        assert len(txns) == 20
        assert {t.statement_period for t in txns} == {MARCH}


_OPENING = ["28 Feb 2030", "Opening balance 上期结余", "", "", "1,000.00"]
MARCH = (date(2030, 3, 1), date(2030, 3, 31))
_LEDGER_CONFIG = (
    "providers:\n"
    "  zabank_debit:\n"
    "    accounts:\n"
    "      HKD: Assets:Bank:ZABank\n"
    "      CNY: Assets:Bank:ZABank\n"
)


def _quiet_statement(path: Path) -> Path:
    return write_zabank_pdf(
        path,
        "01 Mar 2030 - 31 Mar 2030",
        [
            ("HKD Savings 港元活期储蓄", [_OPENING]),
            (
                "CNY 人民币",
                [["28 Feb 2030", "Opening balance 上期结余", "", "", "0.00"]],
            ),
        ],
    )


def _busy_statement(path: Path) -> Path:
    return write_zabank_pdf(
        path,
        "01 Mar 2030 - 31 Mar 2030",
        [
            (
                "HKD Savings 港元活期储蓄",
                [
                    _OPENING,
                    [
                        "05 Mar 2030",
                        "Card spending 消费\nSHOP*A",
                        "",
                        "45.00",
                        "955.00",
                    ],
                    [
                        "09 Mar 2030",
                        "Transfer in 转入\nPAYER*B",
                        "65.00",
                        "",
                        "1,020.00",
                    ],
                ],
            ),
            (
                "CNY 人民币",
                [["28 Feb 2030", "Opening balance 上期结余", "", "", "0.00"]],
            ),
        ],
    )


class TestZABankCoverage:
    def test_quiet_statement_covers_each_section(self, tmp_path: Path):
        provider = ZABankProvider()
        path = _quiet_statement(tmp_path / "zabank_203003.pdf")

        txns = provider.parse(path)

        assert txns == []
        assert [
            (c.account, c.start, c.end, len(c.rows), c.source)
            for c in provider.coverage(path, txns)
        ] == [("HKD", *MARCH, 0, "statement"), ("CNY", *MARCH, 0, "statement")]

    def test_rows_go_to_their_section(self, tmp_path: Path):
        provider = ZABankProvider()
        path = _busy_statement(tmp_path / "zabank_203003.pdf")

        coverages = provider.coverage(path, provider.parse(path))

        assert [(c.account, len(c.rows)) for c in coverages] == [("HKD", 2), ("CNY", 0)]

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            ZABankProvider().coverage(tmp_path / "s.pdf", [])

    def test_quiet_statement_reports_in_period_posting_as_extra(self, tmp_path: Path):
        statement = _quiet_statement(tmp_path / "zabank_203003.pdf")
        ledger = (
            "2030-01-01 open Assets:Bank:ZABank\n"
            "2030-01-01 open Expenses:Food\n"
            '2030-03-12 * "SHOP"\n'
            "  Assets:Bank:ZABank  -25.00 HKD\n"
            "  Expenses:Food  25.00 HKD\n"
        )

        result, _ = reconcile_files(
            tmp_path, [statement], _LEDGER_CONFIG, ledger, output_name=None
        )

        assert [(e.txn.date, e.posting.account) for e in result.match_result.extra] == [
            (date(2030, 3, 12), "Assets:Bank:ZABank")
        ]

    def test_two_copies_of_a_month_list_each_row_once(self, tmp_path: Path):
        first = _busy_statement(tmp_path / "zabank_203003.pdf")
        second = _busy_statement(tmp_path / "zabank_203003_copy.pdf")

        selection, kept = select_coverage(ZABankProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 2
        assert len(selection.adopted) == 2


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
                    ["30 Apr 2031", "Opening balance 上期结余", "", "", "2,000.00"],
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
                    ["30 Apr 2031", "Opening balance 上期结余", "", "", "500.00"],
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


def _opening(balance: str) -> list[str]:
    return ["28 Feb 2030", "Opening balance 上期结余", "", "", balance]


def _march(path: Path, *sections) -> Path:
    return write_zabank_pdf(path, "01 Mar 2030 - 31 Mar 2030", sections)


_HKD = "HKD Savings 港元活期储蓄"


class TestZABankLayout:
    def test_section_continued_on_the_next_page_then_foreign_sections(
        self, tmp_path: Path
    ):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (
                _HKD,
                [
                    _opening("1,230.00"),
                    [
                        "03 Mar 2030",
                        "Card spending 消费\nSHOP*A",
                        "",
                        "130.00",
                        "1,100.00",
                    ],
                ],
            ),
            ZABANK_PAGE_BREAK,
            (
                None,
                [
                    [
                        "07 Mar 2030",
                        "Transfer in 转入\nPAYER*B  LTD",
                        "1,920.00",
                        "",
                        "3,020.00",
                    ]
                ],
            ),
            (
                "CNY 人民币",
                [
                    _opening("0.00"),
                    [
                        "10 Mar 2030",
                        "Transfer in 转入\nPAYER*C",
                        "240.00",
                        "",
                        "240.00",
                    ],
                ],
            ),
            (
                "USD 美元",
                [
                    _opening("70.00"),
                    ["12 Mar 2030", "Card spending 消费\nSHOP*D", "", "28.00", "42.00"],
                ],
            ),
        )
        provider = ZABankProvider()

        txns = provider.parse(path)

        assert [
            (t.date, t.currency, t.card_last4, t.amount, t.metadata["balance"])
            for t in txns
        ] == [
            (date(2030, 3, 3), "HKD", "HKD", Decimal("130.00"), "1100.00"),
            (date(2030, 3, 7), "HKD", "HKD", Decimal("-1920.00"), "3020.00"),
            (date(2030, 3, 10), "CNY", "CNY", Decimal("-240.00"), "240.00"),
            (date(2030, 3, 12), "USD", "USD", Decimal("28.00"), "42.00"),
        ]
        assert txns[1].description == "Transfer in 转入"
        assert txns[1].payee == "PAYER*B LTD"
        assert {t.statement_period for t in txns} == {MARCH}
        assert [
            (c.account, c.start, c.end, len(c.rows))
            for c in provider.coverage(path, txns)
        ] == [("HKD", *MARCH, 2), ("CNY", *MARCH, 1), ("USD", *MARCH, 1)]

    def test_group_heading_ends_a_page_its_sections_start_the_next(
        self, tmp_path: Path
    ):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (
                _HKD,
                [
                    _opening("1,230.00"),
                    [
                        "03 Mar 2030",
                        "Card spending 消费\nSHOP*A",
                        "",
                        "130.00",
                        "1,100.00",
                    ],
                ],
            ),
            ZABANK_FCY,
            ZABANK_PAGE_BREAK,
            (
                "CNY 人民币",
                [
                    _opening("0.00"),
                    [
                        "10 Mar 2030",
                        "Transfer in 转入\nPAYER*C",
                        "240.00",
                        "",
                        "240.00",
                    ],
                ],
            ),
        )
        page_1, page_2 = ([line[-1] for line in page] for page in pdf_page_lines(path))
        footer = page_1.index("ZA Bank Limited 众安银行有限公司")
        assert page_1[footer - 1] == ZABANK_FCY
        statement_date = next(i for i, t in enumerate(page_2) if "结单日期" in t)
        assert page_2[statement_date + 1] == "CNY 人民币"
        provider = ZABankProvider()

        txns = provider.parse(path)

        assert [(t.date, t.currency, t.amount) for t in txns] == [
            (date(2030, 3, 3), "HKD", Decimal("130.00")),
            (date(2030, 3, 10), "CNY", Decimal("-240.00")),
        ]
        assert [c.account for c in provider.coverage(path, txns)] == ["HKD", "CNY"]

    @pytest.mark.parametrize("page_break", [False, True])
    def test_counterparty_named_like_the_footer_stays_a_detail(
        self, tmp_path: Path, page_break: bool
    ):
        hkd = (
            _HKD,
            [
                _opening("140.00"),
                [
                    "02 Mar 2030",
                    "Transfer in\n转入\nZA Bank Limited 000*00",
                    "16.00",
                    "",
                    "156.00",
                ],
                ["03 Mar 2030", "Card spending\n消费\nSHOP*A", "", "7.00", "149.00"],
            ],
        )
        cny = ("CNY 人民币", [_opening("0.00")])
        sections = [hkd, ZABANK_PAGE_BREAK, cny] if page_break else [hkd, cny]
        path = _march(tmp_path / "zabank_203003.pdf", *sections)

        txns = ZABankProvider().parse(path)

        assert [(t.date, t.amount, t.payee) for t in txns] == [
            (date(2030, 3, 2), Decimal("-16.00"), "ZA Bank Limited 000*00"),
            (date(2030, 3, 3), Decimal("7.00"), "SHOP*A"),
        ]

    def test_type_printed_in_english_then_chinese_flags_a_refund(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (
                _HKD,
                [
                    _opening("140.00"),
                    [
                        "04 Mar 2030",
                        "Card spending\n消费\nSHOP*E",
                        "",
                        "33.00",
                        "107.00",
                    ],
                    [
                        "06 Mar 2030",
                        "Card spending reversal\n消费冲正\nSHOP*E",
                        "33.00",
                        "",
                        "140.00",
                    ],
                    [
                        "08 Mar 2030",
                        "Local transfer\n转入\nPAYER*F",
                        "21.00",
                        "",
                        "161.00",
                    ],
                ],
            ),
        )
        provider = ZABankProvider()

        txns = provider.parse(path)

        assert [(t.description, t.payee, provider.is_refund(t)) for t in txns] == [
            ("Card spending", "SHOP*E", False),
            ("Card spending reversal", "SHOP*E", True),
            ("Local transfer", "PAYER*F", False),
        ]

    def test_wrong_printed_balance_raises(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (
                _HKD,
                [
                    _opening("1,230.00"),
                    ["03 Mar 2030", "Card spending 消费", "", "130.00", "987.00"],
                ],
            ),
        )

        with pytest.raises(ValueError, match=r"HKD, page 1.*row 1 \(2030-03-03\)") as e:
            ZABankProvider().parse(path)
        assert "987" not in str(e.value)

    def test_unlisted_currency_section_is_read(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (_HKD, [_opening("0.00")]),
            (
                "AUD 澳元",
                [
                    _opening("61.00"),
                    ["04 Mar 2030", "Card spending 消费", "", "26.00", "35.00"],
                ],
            ),
        )

        txns = ZABankProvider().parse(path)

        assert [(t.currency, t.card_last4, t.amount) for t in txns] == [
            ("AUD", "AUD", Decimal("26.00"))
        ]

    def test_savings_pot_with_a_table_raises(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (_HKD, [_opening("0.00")]),
            ("HKD Savings Pot 港元钱罐", [_opening("40.00")]),
        )

        with pytest.raises(ValueError, match="unsupported section.*Pot"):
            ZABankProvider().parse(path)

    def test_savings_pot_without_a_table_is_skipped(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (_HKD, [_opening("0.00")]),
            "HKD Savings Pot 港元钱罐",
            ("CNY 人民币", [_opening("0.00")]),
        )
        provider = ZABankProvider()

        txns = provider.parse(path)

        assert txns == []
        assert [c.account for c in provider.coverage(path, txns)] == ["HKD", "CNY"]

    def test_dated_row_without_a_balance_raises(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (
                _HKD,
                [
                    _opening("1,230.00"),
                    ["03 Mar 2030", "Card spending 消费", "", "130.00", ""],
                ],
            ),
        )

        with pytest.raises(ValueError, match=r"row 1 \(2030-03-03\) prints no balance"):
            ZABankProvider().parse(path)

    def test_row_outside_the_printed_period_raises(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (
                _HKD,
                [
                    _opening("1,230.00"),
                    ["02 Apr 2030", "Card spending 消费", "", "130.00", "1,100.00"],
                ],
            ),
        )

        with pytest.raises(
            ValueError, match=r"row 1 \(2030-04-02\) outside the period"
        ):
            ZABankProvider().parse(path)

    def test_opening_dated_off_the_printed_period_raises(self, tmp_path: Path):
        path = _march(
            tmp_path / "zabank_203003.pdf",
            (_HKD, [["01 Mar 2030", "Opening balance 上期结余", "", "", "0.00"]]),
        )

        with pytest.raises(ValueError, match="from 2030-03-02.*prints 2030-03-01"):
            ZABankProvider().parse(path)
