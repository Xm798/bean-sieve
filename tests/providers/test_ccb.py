import base64
import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.api import _provider_account, full_reconcile
from bean_sieve.config.schema import Config
from bean_sieve.core.metadata_keys import (
    ORIGINAL_AMOUNT,
    ORIGINAL_CURRENCY,
    STATEMENT_CYCLE,
)
from bean_sieve.providers import PROVIDERS, get_provider
from bean_sieve.providers.banks.credit.ccb import CCBCreditProvider
from tests.helpers import select_coverage

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def create_ccb_eml(html_content: str) -> str:
    encoded = base64.b64encode(html_content.encode("utf-8")).decode("ascii")
    return f"""From: service@vip.ccb.com
Subject: =?utf-8?B?5Lit5Zu95bu66K6+6ZO26KGM5L+h55So5Y2h55S15a2Q6LSm5Y2V?=
To: test@example.com
MIME-Version: 1.0
Content-Type: text/html; charset="utf-8"
Content-Transfer-Encoding: base64

{encoded}
"""


@pytest.fixture
def ccb_html_content():
    return """<html>
<head><title>龙卡信用卡对账单</title></head>
<body>
<table>
    <tr><td>账单周期Statement Cycle</td><td>2025/11/24-2025/12/23</td></tr>
</table>
<table>
    <tr><td>【交易明细】</td></tr>
    <tr>
        <td>交易日</td>
        <td>银行记账日</td>
        <td>卡号后四位</td>
        <td>交易描述</td>
        <td>交易币/金额</td>
        <td>结算币/金额</td>
    </tr>
    <tr>
        <td>[人民币账户] RMB Account</td>
        <td>上期账单余额(Previous Balance)</td>
        <td>14,052.90</td>
    </tr>
    <tr>
        <td>2025-11-25</td>
        <td>2025-11-25</td>
        <td>4680</td>
        <td>支付宝-测试商户</td>
        <td>CNY</td>
        <td>3,874.90</td>
        <td>CNY</td>
        <td>3,874.90</td>
    </tr>
    <tr>
        <td>2025-11-27</td>
        <td>2025-11-27</td>
        <td>4680</td>
        <td>积分兑换年费</td>
        <td>CNY</td>
        <td>-1,800.00</td>
        <td>CNY</td>
        <td>-1,800.00</td>
    </tr>
    <tr>
        <td>2025-12-04</td>
        <td>2025-12-05</td>
        <td>4680</td>
        <td>银联入账 还款</td>
        <td>CNY</td>
        <td>-12,252.90</td>
        <td>CNY</td>
        <td>-12,252.90</td>
    </tr>
    <tr>
        <td>2025-12-09</td>
        <td>2025-12-09</td>
        <td>4680</td>
        <td>财付通-餐饮消费</td>
        <td>CNY</td>
        <td>99.00</td>
        <td>CNY</td>
        <td>99.00</td>
    </tr>
</table>
</body>
</html>"""


@pytest.fixture
def ccb_eml_file(tmp_path, ccb_html_content):
    file_path = tmp_path / "中国建设银行信用卡电子账单.eml"
    eml_content = create_ccb_eml(ccb_html_content)
    file_path.write_text(eml_content, encoding="utf-8")
    return file_path


class TestCCBCreditProvider:
    def test_provider_registration(self):
        provider = get_provider("ccb_credit")
        assert isinstance(provider, CCBCreditProvider)
        assert provider.provider_id == "ccb_credit"
        assert provider.provider_name == "建设银行信用卡"
        assert ".eml" in provider.supported_formats

    def test_can_handle(self):
        assert CCBCreditProvider.can_handle(Path("中国建设银行信用卡电子账单.eml"))
        assert CCBCreditProvider.can_handle(Path("建设银行信用卡账单.eml"))
        assert not CCBCreditProvider.can_handle(Path("ccb_statement.csv"))
        assert not CCBCreditProvider.can_handle(Path("statement.eml"))

    def test_per_card_statement(self):
        provider = CCBCreditProvider()
        assert provider.per_card_statement is True

    def test_parse_transactions(self, ccb_eml_file):
        provider = CCBCreditProvider()
        transactions = provider.parse(ccb_eml_file)

        assert len(transactions) == 4

        txn1 = transactions[0]
        assert txn1.date == date(2025, 11, 25)
        assert txn1.post_date == date(2025, 11, 25)
        assert txn1.amount == Decimal("3874.90")
        assert txn1.currency == "CNY"
        assert txn1.card_last4 == "4680"
        assert "支付宝" in txn1.description
        assert txn1.provider == "ccb_credit"
        assert txn1.is_expense

        txn2 = transactions[1]
        assert txn2.date == date(2025, 11, 27)
        assert txn2.amount == Decimal("-1800.00")
        assert "年费" in txn2.description
        assert txn2.is_income

        txn3 = transactions[2]
        assert txn3.date == date(2025, 12, 4)
        assert txn3.post_date == date(2025, 12, 5)
        assert txn3.amount == Decimal("-12252.90")
        assert "还款" in txn3.description
        assert txn3.is_income

        txn4 = transactions[3]
        assert txn4.date == date(2025, 12, 9)
        assert txn4.amount == Decimal("99.00")
        assert "财付通" in txn4.description

    def test_statement_period_extraction(self, ccb_eml_file):
        provider = CCBCreditProvider()
        transactions = provider.parse(ccb_eml_file)

        assert len(transactions) > 0
        txn = transactions[0]
        assert txn.statement_period is not None
        assert txn.statement_period[0] == date(2025, 11, 24)
        assert txn.statement_period[1] == date(2025, 12, 23)

    def test_empty_statement(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期Statement Cycle</td><td>2025/11/24-2025/12/23</td></tr></table>
<table>
    <tr><td>【交易明细】</td></tr>
    <tr><td>本期无交易记录</td></tr>
</table>
</body></html>"""
        file_path = tmp_path / "中国建设银行信用卡电子账单.eml"
        file_path.write_text(create_ccb_eml(html), encoding="utf-8")

        provider = CCBCreditProvider()
        transactions = provider.parse(file_path)

        assert transactions == []


class TestCCBAmountParsing:
    def test_amount_with_thousands_separator(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期Statement Cycle</td><td>2025/11/24-2025/12/23</td></tr></table>
<table>
    <tr><td>【交易明细】</td></tr>
    <tr>
        <td>2025-11-25</td>
        <td>2025-11-25</td>
        <td>4680</td>
        <td>大额消费</td>
        <td>CNY</td>
        <td>12,345.67</td>
        <td>CNY</td>
        <td>12,345.67</td>
    </tr>
</table>
</body></html>"""
        file_path = tmp_path / "中国建设银行信用卡电子账单.eml"
        file_path.write_text(create_ccb_eml(html), encoding="utf-8")

        provider = CCBCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 1
        assert transactions[0].amount == Decimal("12345.67")

    def test_cross_year_statement_period(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期Statement Cycle</td><td>2025/12/24-2026/01/23</td></tr></table>
<table>
    <tr><td>【交易明细】</td></tr>
    <tr>
        <td>2025-12-26</td>
        <td>2025-12-26</td>
        <td>4680</td>
        <td>消费测试</td>
        <td>CNY</td>
        <td>100.00</td>
        <td>CNY</td>
        <td>100.00</td>
    </tr>
    <tr>
        <td>2026-01-06</td>
        <td>2026-01-07</td>
        <td>4680</td>
        <td>还款测试</td>
        <td>CNY</td>
        <td>-500.00</td>
        <td>CNY</td>
        <td>-500.00</td>
    </tr>
</table>
</body></html>"""
        file_path = tmp_path / "中国建设银行信用卡电子账单.eml"
        file_path.write_text(create_ccb_eml(html), encoding="utf-8")

        provider = CCBCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 2
        assert transactions[0].date == date(2025, 12, 26)
        assert transactions[1].date == date(2026, 1, 6)
        assert transactions[0].statement_period == (
            date(2025, 12, 24),
            date(2026, 1, 23),
        )


class TestCCBCrossYearDates:
    def test_dates_parsed_correctly(self, tmp_path):
        html = """<html>
<body>
<table><tr><td>账单周期Statement Cycle</td><td>2025/12/24-2026/01/23</td></tr></table>
<table>
    <tr><td>【交易明细】</td></tr>
    <tr>
        <td>2025-12-31</td>
        <td>2025-12-31</td>
        <td>4680</td>
        <td>跨年消费</td>
        <td>CNY</td>
        <td>888.00</td>
        <td>CNY</td>
        <td>888.00</td>
    </tr>
    <tr>
        <td>2026-01-01</td>
        <td>2026-01-01</td>
        <td>4680</td>
        <td>新年消费</td>
        <td>CNY</td>
        <td>666.00</td>
        <td>CNY</td>
        <td>666.00</td>
    </tr>
</table>
</body></html>"""
        file_path = tmp_path / "中国建设银行信用卡电子账单.eml"
        file_path.write_text(create_ccb_eml(html), encoding="utf-8")

        provider = CCBCreditProvider()
        transactions = provider.parse(file_path)

        assert len(transactions) == 2
        assert transactions[0].date == date(2025, 12, 31)
        assert transactions[1].date == date(2026, 1, 1)


class TestCCBStatementPeriod:
    def test_cycle_bounds_a_row_dated_outside_it(self, tmp_path):
        html = """<html>
<body>
<table>
    <tr><td>账单周期Statement Cycle</td><td>2030/03/01-2030/03/31</td></tr>
</table>
<table>
    <tr><td>【交易明细】</td></tr>
    <tr>
        <td>2030-02-27</td>
        <td>2030-03-02</td>
        <td>4680</td>
        <td>merchant-a</td>
        <td>CNY</td>
        <td>10.00</td>
        <td>CNY</td>
        <td>10.00</td>
    </tr>
    <tr>
        <td>2030-03-10</td>
        <td>2030-03-10</td>
        <td>4680</td>
        <td>merchant-b</td>
        <td>CNY</td>
        <td>20.00</td>
        <td>CNY</td>
        <td>20.00</td>
    </tr>
</table>
</body>
</html>"""
        file_path = tmp_path / "中国建设银行信用卡电子账单.eml"
        file_path.write_text(create_ccb_eml(html), encoding="utf-8")

        transactions = CCBCreditProvider().parse(file_path)

        assert len(transactions) == 2
        for txn in transactions:
            assert txn.statement_period == (date(2030, 3, 1), date(2030, 3, 31))


# x of each cell in the reissued PDF, spaced so every cell stays a span of its own.
_PDF_XS = [30, 85, 153, 192, 400, 430, 495, 525]

# (trans date, post date, card, description, currency, amount, currency, amount)
PdfRow = tuple[str, str, str, str, str, str, str, str]


def _row(trade: str, desc: str, amount: str) -> PdfRow:
    return (trade, trade, "4680", desc, "CNY", amount, "CNY", amount)


ROWS: list[PdfRow] = [
    _row("2030-03-02", "支付宝-payee-a", "51.00"),
    ("2030-03-05", "2030-03-06", "4680", "shop-b", "HKD", "62.00", "CNY", "57.00"),
    (
        "2030-03-08",
        "2030-03-08",
        "4680/扫码",
        "payee-c",
        "CNY",
        "64.00",
        "CNY",
        "64.00",
    ),
    _row("2030-03-12", "退货-shop-b", "-57.00"),
    (
        "2030-03-20",
        "2030-03-21",
        "4680",
        "银联入账 还款",
        "CNY",
        "-1,130.00",
        "CNY",
        "-1,130.00",
    ),
]


def write_ccb_eml(path: Path, rows: list[PdfRow], cycle: str) -> Path:
    body = "\n".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    html = f"""<html><body>
<table><tr><td>账单周期Statement Cycle</td><td>{cycle}</td></tr></table>
<table>
<tr><td>【交易明细】</td></tr>
<tr><td>[人民币账户] RMB Account</td><td>上期账单余额(Previous Balance)</td><td>0.00</td></tr>
{body}
</table></body></html>"""
    path.write_text(create_ccb_eml(html), encoding="utf-8")
    return path


def write_ccb_pdf(
    path: Path, rows: list[PdfRow], cycle: str, rows_per_page: int = 30
) -> Path:
    """Draw a reissued CCB statement: summary page, then the detail table."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)

    def put(x: float, y: float, text: str) -> None:
        page.insert_text((x, y), text, fontname="china-s", fontsize=8)

    # The notes name the previous cycle with Chinese dates; the summary
    # prints the cycle as a cell under a row of headers.
    put(332, 158, "我们已收到您上一账单周期（2030年01月01日-2030年01月31日）的还款。")
    put(38, 224, "龙卡信用卡对账单")
    put(41, 383, "本期账单日")
    put(245, 383, "账单周期")
    put(423, 383, "本期到期还款日")
    put(141, 387.5, "2030-03-31")
    put(310, 387.5, cycle)
    put(512, 387.5, "2030/04/20")
    for start in range(0, len(rows), rows_per_page):
        page = doc.new_page(width=595, height=842)
        put(27, 104, "【交易明细】")
        for x, label in zip(
            [40, 87, 142, 281, 427, 512],
            [
                "交易日",
                "银行记账日",
                "卡号后四位",
                "交易描述",
                "交易币/金额",
                "结算币/金额",
            ],
            strict=True,
        ):
            put(x, 117, label)
        put(27, 139, "[人民币账户] RMB Account")
        put(537, 139, "0.00")
        y = 151.0
        for row in rows[start : start + rows_per_page]:
            for x, cell in zip(_PDF_XS, row, strict=True):
                if cell:
                    put(x, y, cell)
            y += 12
        put(252, y, "***　结束　The　End　***")
        put(551, 785, "0001")
    doc.save(path)
    doc.close()
    return path


def shape(txns):
    return [
        (
            t.date,
            t.post_date,
            t.amount,
            t.currency,
            t.description,
            t.card_last4,
            t.statement_period,
            t.metadata,
        )
        for t in txns
    ]


class TestCCBReissue:
    def test_rows(self, tmp_path):
        txns = CCBCreditProvider().parse(
            write_ccb_pdf(tmp_path / "r.pdf", ROWS, "2030/03/01-2030/03/31")
        )

        assert [(t.date, t.amount, t.card_last4) for t in txns] == [
            (date(2030, 3, 2), Decimal("51.00"), "4680"),
            (date(2030, 3, 5), Decimal("57.00"), "4680"),
            (date(2030, 3, 8), Decimal("64.00"), "4680"),
            (date(2030, 3, 12), Decimal("-57.00"), "4680"),
            (date(2030, 3, 20), Decimal("-1130.00"), "4680"),
        ]
        assert txns[1].post_date == date(2030, 3, 6)
        assert txns[4].description == "银联入账 还款"
        assert txns[0].statement_period == (date(2030, 3, 1), date(2030, 3, 31))
        assert txns[0].metadata[STATEMENT_CYCLE] == (
            date(2030, 3, 1),
            date(2030, 3, 31),
        )

    def test_cycle_is_the_cell_under_its_header(self, tmp_path):
        provider = CCBCreditProvider()
        pdf = write_ccb_pdf(tmp_path / "r.pdf", ROWS[:1], "2030/03/01-2030/03/31")

        txns = provider.parse(pdf)

        assert txns[0].statement_period == (date(2030, 3, 1), date(2030, 3, 31))
        [cov] = provider.coverage(pdf, txns)
        assert (cov.account, cov.start, cov.end) == (
            "4680",
            date(2030, 3, 1),
            date(2030, 3, 31),
        )

    def test_same_transactions_as_mail(self, tmp_path):
        cycle = "2030/03/01-2030/03/31"
        pdf = write_ccb_pdf(tmp_path / "r.pdf", ROWS, cycle)
        eml = write_ccb_eml(tmp_path / "s.eml", ROWS, cycle)

        provider = CCBCreditProvider()
        assert shape(provider.parse(pdf)) == shape(provider.parse(eml))

    def test_foreign_currency_books_the_settlement_amount(self, tmp_path):
        for path in (
            write_ccb_pdf(tmp_path / "r.pdf", ROWS, "2030/03/01-2030/03/31"),
            write_ccb_eml(tmp_path / "s.eml", ROWS, "2030/03/01-2030/03/31"),
        ):
            txn = CCBCreditProvider().parse(path)[1]
            assert (txn.amount, txn.currency) == (Decimal("57.00"), "CNY")
            assert txn.metadata[ORIGINAL_AMOUNT] == Decimal("62.00")
            assert txn.metadata[ORIGINAL_CURRENCY] == "HKD"

    def test_rows_across_pages(self, tmp_path):
        pdf = write_ccb_pdf(
            tmp_path / "r.pdf", ROWS, "2030/03/01-2030/03/31", rows_per_page=2
        )
        assert len(CCBCreditProvider().parse(pdf)) == len(ROWS)

    def test_only_this_provider_claims_it(self, tmp_path):
        pdf = write_ccb_pdf(tmp_path / "statement.pdf", ROWS, "2030/03/01-2030/03/31")
        assert [p for p, c in PROVIDERS.items() if c.can_handle(pdf)] == ["ccb_credit"]

    def test_claims_no_other_example_statement(self):
        for path in sorted(EXAMPLES.glob("*/*")):
            if path.parent.name != "ccb_credit":
                assert not CCBCreditProvider.can_handle(path), path


class TestCCBCoverage:
    def test_one_entry_per_card_for_the_printed_cycle(self, tmp_path):
        provider = CCBCreditProvider()
        for path, source in (
            (
                write_ccb_pdf(tmp_path / "r.pdf", ROWS, "2030/03/01-2030/03/31"),
                "reissue",
            ),
            (
                write_ccb_eml(tmp_path / "s.eml", ROWS, "2030/03/01-2030/03/31"),
                "statement",
            ),
        ):
            covs = provider.coverage(path, provider.parse(path))
            assert [
                (c.account, c.start, c.end, len(c.rows), c.source) for c in covs
            ] == [
                ("4680", date(2030, 3, 1), date(2030, 3, 31), 5, source),
            ]

    @pytest.mark.parametrize("reverse", [False, True])
    def test_mail_outranks_its_reissue(self, tmp_path, reverse):
        provider = CCBCreditProvider()
        paths = [
            write_ccb_pdf(tmp_path / "r.pdf", ROWS, "2030/03/01-2030/03/31"),
            write_ccb_eml(tmp_path / "s.eml", ROWS, "2030/03/01-2030/03/31"),
            write_ccb_pdf(tmp_path / "next.pdf", ROWS[:1], "2030/04/01-2030/04/30"),
        ]
        if reverse:
            paths.reverse()
        _, kept = select_coverage(provider, paths)
        by_file = {
            path.name: sum(t.source_file == path for t in kept) for path in paths
        }
        assert by_file == {"s.eml": 5, "r.pdf": 0, "next.pdf": 1}


class TestCCBCardCell:
    """A card cell can add a second suffix or a channel to the card's suffix."""

    CELL_ROWS: list[PdfRow] = [
        ("2030-03-03", "2030-03-03", "1234", "payee-a", "CNY", "36.70", "CNY", "36.70"),
        (
            "2030-03-04",
            "2030-03-04",
            "1234/扫码",
            "payee-b",
            "CNY",
            "47.00",
            "CNY",
            "47.00",
        ),
        (
            "2030-03-05",
            "2030-03-05",
            "1234/5678",
            "payee-c",
            "CNY",
            "58.30",
            "CNY",
            "58.30",
        ),
    ]

    @pytest.mark.parametrize(
        ("writer", "name"), [(write_ccb_pdf, "r.pdf"), (write_ccb_eml, "s.eml")]
    )
    def test_rows_take_the_suffix_and_keep_the_cell(self, tmp_path, writer, name):
        path = writer(tmp_path / name, self.CELL_ROWS, "2030/03/01-2030/03/31")
        provider = CCBCreditProvider()

        txns = provider.parse(path)

        assert [(t.card_last4, t.metadata.get("card_cell")) for t in txns] == [
            ("1234", None),
            ("1234", "1234/扫码"),
            ("1234", "1234/5678"),
        ]
        [cov] = provider.coverage(path, txns)
        assert (cov.account, len(cov.rows)) == ("1234", 3)
        config = Config.from_dict(
            {"providers": {"ccb_credit": {"accounts": {"1234": "Liabilities:CCB"}}}}
        )
        assert {_provider_account(t, config, {}) for t in txns} == {"Liabilities:CCB"}


CSV_HEADER = (
    "  交易日,  入账日,  信用卡卡号,      类型,    入账币种,  入账金额,交易描述"
)
CARD_A = "6200000000001111"
CARD_B = "6200000000002222"


def csv_row(
    trade: str,
    booked: str,
    card: str,
    kind: str,
    amount: str,
    description: str,
    currency: str = "人民币",
) -> str:
    return (
        f"  {trade},  {booked},  '{card},  {kind:<6},    {currency},"
        f"  {amount:>10},{description}"
    )


def write_ccb_csv(path: Path, rows: list[str]) -> Path:
    """Write an online-banking export: GB18030, CRLF, a blank line after each row."""
    preamble = [
        *[""] * 5,
        " ",
        "",
        " " * 13 + "中国建设银行",
        "",
        "   中国建设银行信用卡交易明细",
        "",
        "  客户姓名 :测试用户",
        "",
    ]
    lines = [*preamble, CSV_HEADER, ""]
    for row in rows:
        lines += [row, ""]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("gb18030"))
    return path


# Newest first, as the bank lists them; two rows share a trade date but were
# booked in the opposite order, and one was booked well after it was traded.
EXPORT_ROWS = [
    csv_row("20300320", "20300322", CARD_A, "消费", "30.00", "payee-c"),
    csv_row("20300320", "20300321", CARD_B, "消费", "40.00", "payee-d"),
    csv_row("20300320", "20300320", CARD_A, "存入", "-50.00", "还款"),
    csv_row("20300310", "20300311", CARD_A, "消费", "10.00", "payee-a"),
    csv_row("20290610", "20300312", CARD_A, "费用", "-20.00", "费用返还"),
]


class TestCCBExport:
    def test_detected_under_a_generic_name(self, tmp_path):
        path = write_ccb_csv(tmp_path / "downfile.csv", EXPORT_ROWS)
        assert [p for p, c in PROVIDERS.items() if c.can_handle(path)] == ["ccb_credit"]

    def test_rows_in_booking_order(self, tmp_path):
        txns = CCBCreditProvider().parse(
            write_ccb_csv(tmp_path / "downfile.csv", EXPORT_ROWS)
        )

        assert [
            (t.date, t.post_date, t.card_last4, t.amount, t.description) for t in txns
        ] == [
            (date(2030, 3, 10), date(2030, 3, 11), "1111", Decimal("10.00"), "payee-a"),
            (
                date(2029, 6, 10),
                date(2030, 3, 12),
                "1111",
                Decimal("-20.00"),
                "费用返还",
            ),
            (date(2030, 3, 20), date(2030, 3, 20), "1111", Decimal("-50.00"), "还款"),
            (date(2030, 3, 20), date(2030, 3, 21), "2222", Decimal("40.00"), "payee-d"),
            (date(2030, 3, 20), date(2030, 3, 22), "1111", Decimal("30.00"), "payee-c"),
        ]
        assert all(t.currency == "CNY" for t in txns)

    def test_rows_booked_on_one_day_reverse_the_file_order(self, tmp_path):
        rows = [
            csv_row("20300305", "20300305", CARD_A, "消费", "20.00", "later"),
            csv_row("20300305", "20300305", CARD_A, "消费", "10.00", "earlier"),
        ]
        txns = CCBCreditProvider().parse(write_ccb_csv(tmp_path / "a.csv", rows))
        assert [t.description for t in txns] == ["earlier", "later"]

    def test_type_is_metadata_and_only_the_card_suffix_is_kept(self, tmp_path):
        txns = CCBCreditProvider().parse(
            write_ccb_csv(tmp_path / "downfile.csv", EXPORT_ROWS)
        )

        assert [t.metadata for t in txns] == [
            {"transaction_type": kind}
            for kind in ("消费", "费用", "存入", "消费", "消费")
        ]
        for txn in txns:
            assert CARD_A not in repr(txn) and CARD_B not in repr(txn)

    def test_installment_total_is_skipped(self, tmp_path, caplog):
        rows = [
            csv_row(
                "20300316", "20300316", CARD_A, "分期", "10.00", "商户分期1/3:payee-e"
            ),
            " "
            + csv_row(
                "*20300316",
                "20300316",
                CARD_A,
                "分期",
                "30.00",
                "分期总额(不计入账单)payee-e",
            )[2:],
        ]
        with caplog.at_level(logging.DEBUG):
            txns = CCBCreditProvider().parse(write_ccb_csv(tmp_path / "a.csv", rows))
        assert [t.amount for t in txns] == [Decimal("10.00")]
        assert "installment total" in caplog.text

    def test_description_keeps_its_commas(self, tmp_path):
        rows = [
            csv_row("20300305", "20300305", CARD_A, "消费", "10.00", "payee-a, loc-b")
        ]
        [txn] = CCBCreditProvider().parse(write_ccb_csv(tmp_path / "a.csv", rows))
        assert txn.description == "payee-a, loc-b"

    def test_unknown_currency_is_skipped(self, tmp_path, caplog):
        rows = [
            csv_row("20300305", "20300305", CARD_A, "消费", "10.00", "payee-a"),
            csv_row("20300306", "20300306", CARD_A, "消费", "20.00", "payee-b", "金币"),
        ]
        txns = CCBCreditProvider().parse(write_ccb_csv(tmp_path / "a.csv", rows))
        assert [t.description for t in txns] == ["payee-a"]
        assert "unknown currency" in caplog.text

    def test_period_is_each_cards_booked_span(self, tmp_path):
        txns = CCBCreditProvider().parse(
            write_ccb_csv(tmp_path / "downfile.csv", EXPORT_ROWS)
        )

        periods = {t.card_last4: t.statement_period for t in txns}
        # The fee reversal traded in 2029 leaves card 1111's period in March.
        assert periods == {
            "1111": (date(2030, 3, 11), date(2030, 3, 22)),
            "2222": (date(2030, 3, 21), date(2030, 3, 21)),
        }
        assert all(STATEMENT_CYCLE not in t.metadata for t in txns)

    def test_one_clipping_export_coverage_per_card(self, tmp_path):
        provider = CCBCreditProvider()
        path = write_ccb_csv(tmp_path / "downfile.csv", EXPORT_ROWS)

        covs = provider.coverage(path, provider.parse(path))

        assert [
            (c.account, c.start, c.end, len(c.rows), c.source, c.clip) for c in covs
        ] == [
            ("1111", date(2030, 3, 11), date(2030, 3, 22), 4, "export", True),
            ("2222", date(2030, 3, 21), date(2030, 3, 21), 1, "export", True),
        ]

    @pytest.mark.parametrize("reverse", [False, True])
    def test_earlier_export_wins_the_overlap(self, tmp_path, reverse):
        provider = CCBCreditProvider()
        first = write_ccb_csv(
            tmp_path / "first.csv",
            [
                csv_row("20300315", "20300315", CARD_A, "消费", "20.00", "payee-b"),
                csv_row("20300301", "20300301", CARD_A, "消费", "10.00", "payee-a"),
            ],
        )
        second = write_ccb_csv(
            tmp_path / "second.csv",
            [
                csv_row("20300325", "20300325", CARD_A, "消费", "30.00", "payee-c"),
                csv_row("20300315", "20300315", CARD_A, "消费", "20.00", "payee-b"),
            ],
        )
        paths = [second, first] if reverse else [first, second]
        _, kept = select_coverage(provider, paths)

        assert sorted(t.description for t in kept) == ["payee-a", "payee-b", "payee-c"]
        payee_b = next(t for t in kept if t.description == "payee-b")
        assert payee_b.source_file == paths[0]

    def test_mail_without_a_cycle_keeps_its_trade_date_span(self, tmp_path):
        rows: list[PdfRow] = [
            (
                "2030-03-02",
                "2030-03-04",
                "1111",
                "payee-a",
                "CNY",
                "10.00",
                "CNY",
                "10.00",
            ),
            (
                "2030-03-08",
                "2030-03-09",
                "1111",
                "payee-b",
                "CNY",
                "20.00",
                "CNY",
                "20.00",
            ),
        ]
        provider = CCBCreditProvider()
        path = write_ccb_eml(tmp_path / "s.eml", rows, "no cycle printed")

        txns = provider.parse(path)

        assert [t.statement_period for t in txns] == [
            (date(2030, 3, 2), date(2030, 3, 8))
        ] * 2
        assert provider.coverage(path, txns) == []


RECONCILE_CONFIG = """
providers:
  ccb_credit:
    accounts:
      "1111": Liabilities:CCB:1111
"""

RECONCILE_LEDGER = """
2030-01-01 open Liabilities:CCB:1111 CNY
2030-01-01 open Expenses:Misc CNY
"""


def test_mail_wins_its_cycle_and_the_export_fills_the_rest(tmp_path):
    mail_rows: list[PdfRow] = [
        ("2030-03-05", "2030-03-05", "1111", "payee-a", "CNY", "10.00", "CNY", "10.00"),
        ("2030-03-20", "2030-03-21", "1111", "payee-b", "CNY", "20.00", "CNY", "20.00"),
    ]
    mail = write_ccb_eml(tmp_path / "s.eml", mail_rows, "2030/03/01-2030/03/31")
    # The export prints the mail's rows with its own description spelling, so
    # an adopted copy would show up twice; its April rows lie past the cycle.
    export = write_ccb_csv(
        tmp_path / "downfile.csv",
        [
            csv_row("20300405", "20300406", CARD_A, "消费", "40.00", "payee-d"),
            csv_row("20300331", "20300401", CARD_A, "消费", "30.00", "payee-c"),
            csv_row("20300320", "20300321", CARD_A, "消费", "20.00", "payee-b-export"),
            csv_row("20300305", "20300305", CARD_A, "消费", "10.00", "payee-a-export"),
        ],
    )
    (tmp_path / "bean-sieve.yaml").write_text(RECONCILE_CONFIG, encoding="utf-8")
    (tmp_path / "main.bean").write_text(RECONCILE_LEDGER, encoding="utf-8")

    for paths in ([mail, export], [export, mail]):
        result = full_reconcile(
            paths,
            tmp_path / "main.bean",
            config_path=tmp_path / "bean-sieve.yaml",
        )
        assert sorted(
            (t.booked_date, t.description) for t in result.match_result.missing
        ) == [
            (date(2030, 3, 5), "payee-a"),
            (date(2030, 3, 21), "payee-b"),
            (date(2030, 4, 1), "payee-c"),
            (date(2030, 4, 6), "payee-d"),
        ]
        assert result.coverage is not None
        assert [d.entry.path for d in result.coverage.drops] == [export]


# 分期退货 and the memo row stay outside the balance; every other row counts.
UNBILLED_REFUND_ROWS: list[PdfRow] = [
    _row("2030-03-02", "分期退货银联-payee-x", "-30.00"),
    _row("*2030-03-02", "分期总额(不计入账单)payee-x", "90.00"),
    _row("2030-03-03", "跨行退货银联-payee-y", "-10.00"),
    _row("2030-03-04", "转分期付款", "-20.00"),
    _row("2030-03-05", "冲减年费", "-40.00"),
    _row("2030-03-06", "商户分期1/3:payee-x", "30.00"),
    _row("2030-03-07", "分期利息（payee-x）", "5.00"),
]
BILLED_DESCRIPTIONS = [
    "跨行退货银联-payee-y",
    "转分期付款",
    "冲减年费",
    "商户分期1/3:payee-x",
    "分期利息（payee-x）",
]


class TestCCBUnbilledInstallmentRefund:
    cycle = "2030/03/01-2030/03/31"

    def test_mail_skips_the_refund_and_the_memo_row(self, tmp_path, caplog):
        eml = write_ccb_eml(tmp_path / "s.eml", UNBILLED_REFUND_ROWS, self.cycle)

        with caplog.at_level(logging.DEBUG):
            txns = CCBCreditProvider().parse(eml)

        descriptions = [t.description for t in txns]
        assert not any(d.startswith(("分期退货", "分期总额")) for d in descriptions)
        assert "installment refund" in caplog.text

    def test_mail_keeps_the_look_alikes(self, tmp_path):
        eml = write_ccb_eml(tmp_path / "s.eml", UNBILLED_REFUND_ROWS, self.cycle)

        txns = CCBCreditProvider().parse(eml)

        assert [t.description for t in txns] == BILLED_DESCRIPTIONS
        assert txns[1].amount == Decimal("-20.00")

    def test_reissue_matches_the_mail(self, tmp_path):
        pdf = write_ccb_pdf(tmp_path / "r.pdf", UNBILLED_REFUND_ROWS, self.cycle)
        eml = write_ccb_eml(tmp_path / "s.eml", UNBILLED_REFUND_ROWS, self.cycle)

        provider = CCBCreditProvider()
        assert [t.description for t in provider.parse(pdf)] == BILLED_DESCRIPTIONS
        assert shape(provider.parse(pdf)) == shape(provider.parse(eml))

    def test_export_skips_the_refund_and_the_memo_row(self, tmp_path, caplog):
        rows = [
            csv_row("20300307", "20300307", CARD_A, "分期", "5.00", "分期利息（p-x）"),
            csv_row("20300305", "20300305", CARD_A, "退货退税", "-15.00", "退税-p-y"),
            csv_row("20300304", "20300304", CARD_A, "分期", "-20.00", "转分期付款"),
            csv_row(
                "20300302", "20300302", CARD_A, "分期", "-30.00", "分期退货银联-p-x"
            ),
            " "
            + csv_row(
                "*20300302",
                "20300302",
                CARD_A,
                "分期",
                "90.00",
                "分期总额(不计入账单)p-x",
            )[2:],
        ]

        with caplog.at_level(logging.DEBUG):
            txns = CCBCreditProvider().parse(write_ccb_csv(tmp_path / "a.csv", rows))

        assert [t.description for t in txns] == [
            "转分期付款",
            "退税-p-y",
            "分期利息（p-x）",
        ]
        assert "installment refund" in caplog.text
