"""Tests for the HSBC HK credit card monthly PDF statement.

Every value is synthetic: dates in 2030/2031, placeholder merchants and
masked card numbers. The builder lays pages out the way the statement does:
a monospaced table whose columns continuation pages shift left by 1.9pt.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.core.metadata_keys import IS_REFUND, STATEMENT_CYCLE
from bean_sieve.providers import auto_detect_provider
from bean_sieve.providers.banks.credit.hsbchk import HSBCHKCreditProvider
from tests.helpers import select_coverage
from tests.providers.test_hsbchk_credit import write_csv

HKD_CARD = "0000 1234 5678 8888"
RMB_CARD = "0000 1234 5678 5555"
CHAR = 4.8
PITCH = 8.4


@dataclass
class Row:
    post: str
    trans: str
    merchant: str
    amount: str
    credit: bool = False
    city: str | None = None
    country: str | None = None
    channel: str | None = None


@dataclass
class Block:
    card: str
    sub: str
    previous: str
    rows: list[Row] = field(default_factory=list)
    # Rows from this index on continue on the next page.
    split: int | None = None
    card_header: str | None = None
    statement_balance: str | None = None
    summary: bool | None = None
    purchases: str | None = None
    column_currency: str | None = None
    # Rows printed after the statement balance line.
    trailer: list[Row] = field(default_factory=list)


class Pdf:
    def __init__(self) -> None:
        self.doc = fitz.open()
        self.page = self.doc.new_page(width=595.44, height=841.68)

    def new_page(self) -> None:
        self.page = self.doc.new_page(width=595.44, height=841.68)

    def put(self, x: float, top: float, text: str, font: str = "cobo") -> None:
        size = 6.7 if font == "helv" else 8.0
        baseline = top + fitz.Font(font).ascender * size
        self.page.insert_text((x, baseline), text, fontname=font, fontsize=size)

    def words(self, x: float, top: float, text: str) -> None:
        """Draw a monospaced field word by word, as the statement does."""
        offset = 0
        for word in text.split(" "):
            if word:
                self.put(x + offset * CHAR, top, word)
            offset += len(word) + 1

    def right(self, x1: float, top: float, text: str) -> None:
        self.put(x1 - fitz.get_text_length(text, "cobo", 8.0), top, text)


def _total(rows: list[Row], credit: bool) -> Decimal:
    return sum(
        (Decimal(r.amount.replace(",", "")) for r in rows if r.credit == credit),
        Decimal(0),
    )


def _fmt(value: Decimal) -> str:
    return f"{value:,.2f}"


def _balance(block: Block) -> str:
    if block.statement_balance is not None:
        return block.statement_balance
    previous = Decimal(block.previous.replace(",", ""))
    return _fmt(previous + _total(block.rows, False) - _total(block.rows, True))


def draw_row(pdf: Pdf, row: Row, p: float, x1: float, y: float) -> float:
    pdf.put(p, y, row.post)
    if row.trans:
        pdf.put(p + 32.2, y, row.trans)
    pdf.words(p + 66.3, y, row.merchant)
    if row.city:
        pdf.put(p + 191.1, y, row.city)
    if row.country:
        pdf.put(p + 263.1, y, row.country)
    pdf.right(x1, y, row.amount)
    if row.credit:
        pdf.put(x1 + 0.7, y, "CR", "cour")
    y += PITCH
    if row.channel:
        pdf.words(p + 66.3, y, row.channel)
        y += PITCH
    return y


def write_statement(
    path: Path,
    blocks: list[Block],
    statement_date: str | None = "05 JAN 2031",
    title: str = "Statement of HSBC UnionPay Dual Currency Card",
) -> Path:
    pdf = Pdf()
    first = True
    for block in blocks:
        ccy = "HKD" if block.sub == "HKD" else "CNY"
        balance = _balance(block)
        pages = [block.rows]
        if block.split is not None:
            pages = [block.rows[: block.split], block.rows[block.split :]]
        for index, rows in enumerate(pages):
            if not first:
                pdf.new_page()
            first = False
            dx = 0.0 if index == 0 else -1.9
            pdf.put(64.3, 56.8, title, "helv")
            if index == 0:
                if statement_date:
                    pdf.put(300.0, 157.1, "FLAT 1 SAMPLE ROAD", "helv")
                    pdf.put(410.8, 157.1, "Statement Date", "helv")
                    pdf.put(64.3, 168.4, "SAMPLE DISTRICT", "helv")
                    for x, part in zip(
                        (420.0, 434.4, 453.6), statement_date.split(), strict=True
                    ):
                        pdf.put(x, 168.4, part)
                pdf.put(344.1, 179.6, "Account Number", "helv")
                pdf.put(474.7, 179.6, "Credit Limit", "helv")
            top = 236.0 if index == 0 else 145.3
            pdf.put(66.4 + dx, top, "Account number", "helv")
            pdf.words(158.6 + dx, top, block.card)
            pdf.put(254.6 + dx, top, block.sub, "helv")
            pdf.put(271.2 + dx, top, "Sub-account", "helv")
            pdf.put(360.7 + dx, top, "Statement", "helv")
            pdf.put(394.3 + dx, top, "balance", "helv")
            pdf.put(499.4 + dx, top, f"{ccy}{balance}")
            top = 261.4 if index == 0 else 170.2
            for x, label in (
                (65.7, "Post date"),
                (97.9, "Trans date"),
                (266.6, "Description of transaction"),
                (495.1, f"Amount ({block.column_currency or ccy})"),
            ):
                pdf.put(x + dx, top, label, "helv")
            y = top + 28.2
            p = 70.5 + dx
            x1 = 558.0 + dx
            if index == 0:
                pdf.words(p + 66.3, y, "PREVIOUS BALANCE")
                pdf.right(x1, y, block.previous)
                y += 2 * PITCH
                header = block.card_header
                if header is None and block.rows:
                    header = f"{block.card} CARDHOLDER A"
                if header:
                    pdf.words(p + 66.3, y, header)
                    y += PITCH
            for row in rows:
                y = draw_row(pdf, row, p, x1, y)
            if index == len(pages) - 1:
                y += PITCH
                if block.rows:
                    pdf.words(
                        p + 95.1, y, 'Note: "CR" means Credit transaction / balance'
                    )
                    y += 2 * PITCH
                pdf.words(
                    p + 66.3,
                    y,
                    f"**** REWARDCASH SUMMARY FOR CARD NUMBER {block.card.replace(' ', '')} ****",
                )
                y += PITCH
                pdf.words(p + 66.3, y, "REWARDCASH EARNED")
                pdf.put(p + 243.9, y, ":")
                pdf.put(p + 371.5, y, "7")
                y += 2 * PITCH
                pdf.words(p + 66.3, y, "STATEMENT BALANCE")
                pdf.right(x1, y, balance)
                y += PITCH
                for row in block.trailer:
                    y = draw_row(pdf, row, p, x1, y)
                if block.summary if block.summary is not None else bool(block.rows):
                    pdf.words(p + 152.7, y, "***** TRANSACTION SUMMARY *****")
                    for label, value in (
                        ("CREDIT/PAYMENT", _fmt(_total(block.rows, True)) + "CR"),
                        (
                            "PURCHASES AND INSTALMENTS",
                            block.purchases or _fmt(_total(block.rows, False)),
                        ),
                        ("TOTAL ACCOUNT BALANCE", balance),
                    ):
                        y += PITCH
                        pdf.words(p + 66.3, y, label)
                        pdf.put(p + 243.9, y, ":")
                        pdf.put(p + 344.7, y, value)
            if index == 0:
                pdf.put(88.0, 712.6, "Statement date", "helv")
                pdf.put(197.0, 712.6, "Statement balance", "helv")
                if statement_date:
                    pdf.words(101.0, 721.3, statement_date)
                pdf.put(232.5, 721.3, f"{ccy}{balance}")
                pdf.put(88.0, 740.0, "Please pay by", "helv")
                pdf.words(101.0, 750.0, "28 JAN 2031")
            pdf.put(562.0, 800.0, "9")
            if index == 0:
                pdf.new_page()
                pdf.put(
                    64.3,
                    56.8,
                    "Information about your statement of HSBC UnionPay Dual Currency card(s)",
                    "helv",
                )
                pdf.put(64.3, 140.0, "Payment methods", "helv")
                pdf.words(70.5, 150.0, "12JAN 01JAN")
    pdf.doc.save(path)
    return path


def hkd_block(**kwargs) -> Block:
    defaults = {
        "card": HKD_CARD,
        "sub": "HKD",
        "previous": "263.14",
        "rows": [
            Row("19DEC", "19DEC", "IFS PAYMENT - THANK YOU", "263.14", credit=True),
            Row(
                "03JAN",
                "30DEC",
                "CAFE-A",
                "128.59",
                city="HKG",
                country="HK",
                channel="APPLE PAY-MOBILE:4321",
            ),
        ],
    }
    return Block(**{**defaults, **kwargs})


def rmb_block(**kwargs) -> Block:
    defaults = {
        "card": RMB_CARD,
        "sub": "RMB",
        "previous": "471.23",
        "rows": [
            Row("09DEC", "08DEC", "IFS PAYMENT - THANK YOU", "471.23", credit=True),
            Row(
                "12DEC",
                "10DEC",
                "MERCHANT E",
                "1,318.67",
                city="CHN",
                country="CN",
                channel="UNIONPAY QR",
            ),
            Row(
                "22DEC",
                "21DEC",
                "SHOP-F",
                "64.82",
                city="CHN",
                country="CN",
                channel="REWARD+ QR",
            ),
            Row(
                "27DEC",
                "26DEC",
                "SHOP-F",
                "64.82",
                credit=True,
                city="CHN",
                country="CN",
                channel="REWARD+ QR",
            ),
            Row("02JAN", "31DEC", "MERCHANT G", "52.39", city="CHN", country="CN"),
        ],
        "split": 3,
    }
    return Block(**{**defaults, **kwargs})


@pytest.fixture
def statement(tmp_path: Path) -> Path:
    return write_statement(tmp_path / "statement.pdf", [hkd_block(), rmb_block()])


def test_detected_by_title_and_column_header(statement: Path) -> None:
    provider = auto_detect_provider(statement)
    assert provider is not None
    assert provider.provider_id == "hsbchk_credit"


def test_other_hsbc_pdfs_are_not_detected(tmp_path: Path) -> None:
    pdf = Pdf()
    pdf.put(64.3, 56.8, "The Hongkong and Shanghai Banking Corporation Limited", "helv")
    pdf.put(64.3, 80.0, "HSBC Premier Financial Overview", "helv")
    pdf.put(64.3, 100.0, "Credit Cards UnionPay Dual Currency Credit Limit", "helv")
    path = tmp_path / "integrated.pdf"
    pdf.doc.save(path)
    assert not HSBCHKCreditProvider.can_handle(path)


def test_parses_mock_statement(statement: Path) -> None:
    txns = HSBCHKCreditProvider().parse(statement)

    got = [
        (
            t.date,
            t.post_date,
            t.amount,
            t.currency,
            t.card_last4,
            t.description,
            t.payee,
            t.metadata["direction"],
            t.metadata.get("channel"),
            t.metadata.get(IS_REFUND),
        )
        for t in txns
    ]
    d = date
    assert got == [
        (d(2030, 12, 8), d(2030, 12, 9), Decimal("-471.23"), "CNY", "5555", "IFS PAYMENT - THANK YOU", None, "CREDIT", None, None),
        (d(2030, 12, 10), d(2030, 12, 12), Decimal("1318.67"), "CNY", "5555", "MERCHANT E CHN CN", "MERCHANT E", "DEBIT", "UNIONPAY QR", None),
        (d(2030, 12, 19), d(2030, 12, 19), Decimal("-263.14"), "HKD", "8888", "IFS PAYMENT - THANK YOU", None, "CREDIT", None, None),
        (d(2030, 12, 21), d(2030, 12, 22), Decimal("64.82"), "CNY", "5555", "SHOP-F CHN CN", "SHOP-F", "DEBIT", "REWARD+ QR", None),
        (d(2030, 12, 26), d(2030, 12, 27), Decimal("-64.82"), "CNY", "5555", "SHOP-F CHN CN", "SHOP-F", "CREDIT", "REWARD+ QR", True),
        (d(2030, 12, 31), d(2031, 1, 2), Decimal("52.39"), "CNY", "5555", "MERCHANT G CHN CN", "MERCHANT G", "DEBIT", None, None),
        (d(2030, 12, 30), d(2031, 1, 3), Decimal("128.59"), "HKD", "8888", "CAFE-A HKG HK", "CAFE-A", "DEBIT", "APPLE PAY-MOBILE:4321", None),
    ]  # fmt: skip
    assert all(t.provider == "hsbchk_credit" for t in txns)
    assert [t.source_line for t in txns] == [3, 4, 1, 5, 6, 7, 2]
    cycle = (date(2030, 12, 6), date(2031, 1, 5))
    assert all(t.metadata[STATEMENT_CYCLE] == cycle for t in txns)


def test_merchant_credit_is_a_refund_and_payment_is_not(statement: Path) -> None:
    provider = HSBCHKCreditProvider()
    txns = provider.parse(statement)
    assert [t.payee for t in txns if provider.is_refund(t)] == ["SHOP-F"]


def test_coverage_per_sub_account(statement: Path) -> None:
    provider = HSBCHKCreditProvider()
    txns = provider.parse(statement)
    coverages = provider.coverage(statement, txns)
    assert [(c.account, c.start, c.end, len(c.rows), c.source, c.clip) for c in coverages] == [
        ("8888", date(2030, 12, 6), date(2031, 1, 5), 2, "statement", False),
        ("5555", date(2030, 12, 6), date(2031, 1, 5), 5, "statement", False),
    ]  # fmt: skip


def test_quiet_sub_account_still_covers_its_cycle(tmp_path: Path) -> None:
    path = write_statement(
        tmp_path / "quiet.pdf",
        [hkd_block(previous="46.77", rows=[]), rmb_block()],
    )
    provider = HSBCHKCreditProvider()
    txns = provider.parse(path)
    assert {t.card_last4 for t in txns} == {"5555"}
    coverages = provider.coverage(path, txns)
    assert [(c.account, len(c.rows)) for c in coverages] == [("8888", 0), ("5555", 5)]


def test_coverage_before_parse_raises(statement: Path) -> None:
    with pytest.raises(RuntimeError):
        HSBCHKCreditProvider().coverage(statement, [])


def test_consecutive_statements_chain_their_cycles(tmp_path: Path) -> None:
    december = write_statement(
        tmp_path / "dec.pdf",
        [
            hkd_block(previous="25.24", rows=[Row("01DEC", "30NOV", "CAFE-A", "22.71", city="HKG", country="HK")]),
            rmb_block(previous="35.46", rows=[], split=None),
        ],
        statement_date="02 DEC 2030",
    )  # fmt: skip
    january = write_statement(tmp_path / "jan.pdf", [hkd_block(), rmb_block()])
    provider = HSBCHKCreditProvider()
    # Parsed out of order: the earlier statement still anchors the later one.
    jan_txns = provider.parse(january)
    dec_txns = provider.parse(december)
    jan_cov = provider.coverage(january, jan_txns)
    dec_cov = provider.coverage(december, dec_txns)
    assert {(c.start, c.end) for c in jan_cov} == {
        (date(2030, 12, 3), date(2031, 1, 5))
    }
    assert {(c.start, c.end) for c in dec_cov} == {
        (date(2030, 11, 3), date(2030, 12, 2))
    }


def test_coverage_reaches_back_to_rows_posted_before_the_estimated_cycle(
    tmp_path: Path,
) -> None:
    # The statement drifted from the previous month's closing day, so the
    # month_cycle estimate starts after the earliest posting.
    early = Row("01NOV", "01NOV", "CAFE-A", "22.71", city="HKG", country="HK")
    path = write_statement(
        tmp_path / "dec.pdf",
        [hkd_block(previous="25.24", rows=[early]), rmb_block(previous="35.46", rows=[], split=None)],
        statement_date="02 DEC 2030",
    )  # fmt: skip
    provider = HSBCHKCreditProvider()
    txns = provider.parse(path)
    coverages = provider.coverage(path, txns)
    assert {(c.account, c.start, c.end) for c in coverages} == {
        ("8888", date(2030, 11, 1), date(2030, 12, 2)),
        ("5555", date(2030, 11, 1), date(2030, 12, 2)),
    }

    csv = write_csv(
        tmp_path,
        [
            "01/11/2030,01/11/2030,CAFE-A                   HONG KONG    HK,"
            '"-22.71"\t,HKD,POSTED,cafe-a,HONG KONG,HKG,DEBIT'
        ],
        filename="TransactionHistory_8888.csv",
    )
    result, _ = reconcile(tmp_path, [path, csv])
    assert [t.source_file for t in result.match_result.missing] == [path]


def test_due_date_and_information_page_are_ignored(statement: Path) -> None:
    txns = HSBCHKCreditProvider().parse(statement)
    assert len(txns) == 7


@pytest.mark.parametrize(
    ("blocks", "statement_date", "message"),
    [
        pytest.param(
            [hkd_block(statement_balance="128.95"), rmb_block()],
            "05 JAN 2031",
            "do not add up",
            id="checksum",
        ),
        pytest.param(
            [hkd_block(card_header="0000 1234 5678 2222 CARDHOLDER B"), rmb_block()],
            "05 JAN 2031",
            "Card 2222 listed under sub-account 8888",
            id="supplementary-card",
        ),
        pytest.param(
            [hkd_block(), rmb_block()],
            None,
            "No statement date",
            id="no-statement-date",
        ),
        pytest.param(
            [hkd_block(rows=[Row("19DEC", "", "IFS PAYMENT - THANK YOU", "263.14", credit=True)]), rmb_block()],
            "05 JAN 2031",
            "Unrecognised row",
            id="no-trans-date",
        ),
        pytest.param(
            [hkd_block(rows=[Row("19DEC", "19DEC", "FEE", "3.5", city="HKG")]), rmb_block()],
            "05 JAN 2031",
            "Unrecognised row",
            id="bad-amount",
        ),
        pytest.param(
            [hkd_block(rows=[Row("20DEC", "21DEC", "CAFE-A", "263.14", credit=True)]), rmb_block()],
            "05 JAN 2031",
            "after post date",
            id="trans-after-post",
        ),
        pytest.param(
            [hkd_block(previous="22.71", rows=[Row("31FEB", "28FEB", "CAFE-A", "22.71", city="HKG", country="HK")])],
            "05 MAR 2031",
            "invalid month/day 02/31 in HKD row 1",
            id="impossible-row-date",
        ),
        pytest.param(
            [hkd_block()],
            "31 FEB 2031",
            "Invalid statement date",
            id="impossible-statement-date",
        ),
    ],
)  # fmt: skip
def test_rejects_unseen_layouts(
    tmp_path: Path, blocks: list[Block], statement_date: str | None, message: str
) -> None:
    path = write_statement(tmp_path / "bad.pdf", blocks, statement_date)
    with pytest.raises(ValueError, match=message) as err:
        HSBCHKCreditProvider().parse(path)
    assert "bad.pdf" in str(err.value)


def test_summary_total_mismatch_is_rejected(tmp_path: Path) -> None:
    path = write_statement(
        tmp_path / "bad.pdf", [hkd_block(), rmb_block(purchases="1,435.89")]
    )
    with pytest.raises(ValueError, match="PURCHASES AND INSTALMENTS total of CNY"):
        HSBCHKCreditProvider().parse(path)


def test_row_after_statement_balance_is_rejected(tmp_path: Path) -> None:
    late = Row("04JAN", "03JAN", "CAFE-A", "22.71", city="HKG", country="HK")
    path = write_statement(tmp_path / "bad.pdf", [hkd_block(trailer=[late])])
    with pytest.raises(ValueError, match="Row after the HKD statement balance"):
        HSBCHKCreditProvider().parse(path)


def test_column_header_currency_must_match(tmp_path: Path) -> None:
    path = write_statement(tmp_path / "bad.pdf", [hkd_block(column_currency="CNY")])
    with pytest.raises(ValueError, match="Column header of sub-account 8888"):
        HSBCHKCreditProvider().parse(path)


def test_statement_without_sub_account_is_rejected(tmp_path: Path) -> None:
    pdf = Pdf()
    pdf.put(64.3, 56.8, "Statement of HSBC UnionPay Credit Card", "helv")
    pdf.put(64.3, 100.0, "Post date Trans date Description of transaction", "helv")
    path = tmp_path / "bad.pdf"
    pdf.doc.save(path)
    assert HSBCHKCreditProvider.can_handle(path)
    with pytest.raises(ValueError, match="No sub-account found in .*bad.pdf"):
        HSBCHKCreditProvider().parse(path)


def test_conflicting_statement_dates_are_rejected(tmp_path: Path) -> None:
    hkd = write_statement(tmp_path / "hkd.pdf", [hkd_block()])
    rmb = write_statement(tmp_path / "rmb.pdf", [rmb_block()], "04 JAN 2031")
    merged = fitz.open(hkd)
    merged.insert_pdf(fitz.open(rmb))
    path = tmp_path / "merged.pdf"
    merged.save(path)
    with pytest.raises(ValueError, match="Conflicting statement dates"):
        HSBCHKCreditProvider().parse(path)


TWO_KEYS = """
providers:
  hsbchk_credit:
    accounts:
      "8888": Liabilities:CreditCard:HSBCHK
      "5555": Liabilities:CreditCard:HSBCHK
"""
LEDGER = """
2030-01-01 open Liabilities:CreditCard:HSBCHK
2030-01-01 open Expenses:Food
"""
CSV_ROWS = [
    "30/12/2030,03/01/2031,CAFE-A                   HONG KONG    HK,"
    '"-128.59"\t,HKD,POSTED,cafe-a,HONG KONG,HKG,DEBIT',
    "08/01/2031,09/01/2031,MARKET-D                 HONG KONG    HK,"
    '"-88.63"\t,HKD,POSTED,market-d,HONG KONG,HKG,DEBIT',
]


def reconcile(tmp_path: Path, paths: list[Path], keep_overlap: bool = False):
    from bean_sieve.api import full_reconcile

    config = tmp_path / "bean-sieve.yaml"
    config.write_text(TWO_KEYS, encoding="utf-8")
    ledger = tmp_path / "main.bean"
    ledger.write_text(LEDGER, encoding="utf-8")
    output = tmp_path / ("kept.bean" if keep_overlap else "pending.bean")
    result = full_reconcile(
        paths, ledger, config, output_path=output, keep_overlap=keep_overlap
    )
    return result, output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "filename", ["TransactionHistory.csv", "TransactionHistory_8888.csv"]
)
def test_single_csv_output_is_unchanged_by_coverage(
    tmp_path: Path, filename: str
) -> None:
    csv = write_csv(tmp_path, CSV_ROWS, filename=filename)
    result, output = reconcile(tmp_path, [csv])
    _, without_coverage = reconcile(tmp_path, [csv], keep_overlap=True)

    assert result.coverage is not None
    assert result.coverage.drops == []
    assert output == without_coverage
    missing = result.match_result.missing
    assert [(t.date, t.amount) for t in missing] == [
        (date(2030, 12, 30), Decimal("128.59")),
        (date(2031, 1, 8), Decimal("88.63")),
    ]
    assert {t.account for t in result.processed} == {"Liabilities:CreditCard:HSBCHK"}


def test_unrenamed_csv_rows_take_the_account_both_keys_share(tmp_path: Path) -> None:
    csv = write_csv(tmp_path, CSV_ROWS)
    result, output = reconcile(tmp_path, [csv])
    assert "Assets:FIXME" not in output
    assert all(t.card_last4 is None for t in result.processed)
    assert {t.account for t in result.processed} == {"Liabilities:CreditCard:HSBCHK"}


def test_pdf_wins_its_cycle_over_a_renamed_csv(tmp_path: Path) -> None:
    pdf = write_statement(tmp_path / "statement.pdf", [hkd_block(), rmb_block()])
    csv = write_csv(tmp_path, CSV_ROWS, filename="TransactionHistory_8888.csv")
    provider = HSBCHKCreditProvider()
    # CSV first on the command line: the PDF still outranks it.
    selection, kept = select_coverage(provider, [csv, pdf])

    (drop,) = selection.drops
    assert drop.entry.path == csv
    assert [t.payee for t in drop.rows] == ["cafe-a"]
    assert selection.mismatches == []
    assert [t.source_file for t in kept].count(csv) == 1

    _, output = reconcile(tmp_path, [csv, pdf])
    assert output.count('"CAFE-A HKG HK"') == 1
    assert "CAFE-A HONG KONG HK" not in output
    assert "MARKET-D" in output


def test_pending_csv_row_on_the_closing_day_is_reported_unpaired(
    tmp_path: Path,
) -> None:
    # Traded on the statement date and not yet posted when downloaded: the
    # CSV books it inside the PDF's cycle, which does not list it, so it is
    # dropped and named.
    pdf = write_statement(tmp_path / "statement.pdf", [hkd_block()])
    csv = write_csv(
        tmp_path,
        [
            CSV_ROWS[0],
            "05/01/2031,,SHOP-Z                   HONG KONG    HK,"
            '"-77.70"\t,HKD,PENDING,shop-z,HONG KONG,HKG,DEBIT',
        ],
        filename="TransactionHistory_8888.csv",
    )

    selection, kept = select_coverage(HSBCHKCreditProvider(), [pdf, csv])

    assert all(t.payee != "shop-z" for t in kept)
    (drop,) = selection.drops
    assert [t.payee for t in drop.unpaired] == ["shop-z"]
    (mismatch,) = selection.mismatches
    assert (mismatch.winner_count, mismatch.loser_count) == (1, 2)


def test_overlapping_csvs_clip_the_later_one(tmp_path: Path) -> None:
    first_dir, second_dir = tmp_path / "a", tmp_path / "b"
    first_dir.mkdir()
    second_dir.mkdir()
    first = write_csv(first_dir, CSV_ROWS, filename="TransactionHistory_8888.csv")
    later = (
        "15/01/2031,16/01/2031,SHOP-B                   HONG KONG    HK,"
        '"-25.24"\t,HKD,POSTED,shop-b,HONG KONG,HKG,DEBIT'
    )
    second = write_csv(
        second_dir, [CSV_ROWS[0], later], filename="TransactionHistory_8888.csv"
    )

    selection, kept = select_coverage(HSBCHKCreditProvider(), [first, second])

    (drop,) = selection.drops
    assert drop.entry.path == second
    assert [t.payee for t in drop.rows] == ["cafe-a"]
    assert [t.payee for t in kept] == ["cafe-a", "market-d", "shop-b"]
