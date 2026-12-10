"""Tests for the China Construction Bank (Asia) credit card statement provider.

All sample data is synthetic: dates in 2030, invented amounts, placeholder
merchants, a zero-patterned card number.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.core.metadata_keys import ORIGINAL_AMOUNT, ORIGINAL_CURRENCY, REFERENCE
from bean_sieve.providers import PROVIDERS, auto_detect_provider, get_provider
from bean_sieve.providers.banks.credit.ccbasia import CCBAsiaCreditProvider
from bean_sieve.providers.banks.debit.ccbasia import CCBAsiaDebitProvider
from tests.helpers import select_coverage
from tests.website_exporter import load_exporter

layout = load_exporter()

CARD = "0000 0000 0000 0386"
OTHER_CARD = "0000 0000 0000 0514"
HOLDER = "CARDHOLDER A"
PRODUCT = "TRAVO World Mastercard"
MARKERS = (
    "Credit Card Statement 信用卡月結單",
    "Statement Date 月結單截數日",
    "Combined Credit Limit綜合信用額",
    "閣下之信用卡進支記錄",
)
BANK_NOTICE = "Please read the CCB (Asia) Credit Card cardmember agreement."


@dataclass(frozen=True)
class Put:
    x: float
    text: str
    size: float = 7.0
    centre: bool = False


Line = list[Put]


def activity(merchant: str, city: str, country: str) -> str:
    return f"{merchant:<25}{city:<13}{country}"


def main(trans: str, post: str, text: str, ref: str, amount: str) -> Line:
    return [Put(63, trans), Put(120, post), Put(176, text), Put(384, ref), Put(487, amount)]  # fmt: skip


def foreign(amount: str) -> Line:
    return [Put(176, "FOREIGN CURRENCY AMOUNT"), Put(384, amount)]


def rate(value: str = "1.1521") -> Line:
    return [Put(176, f"EXCHANGE RATE *(INCL. FEES): {value}")]


def triplet(
    trans: str, post: str, text: str, ref: str, amount: str, fx: str, fx_rate: str = "1.1521"
) -> list[Line]:  # fmt: skip
    return [main(trans, post, text, ref, amount), foreign(fx), rate(fx_rate)]


def ref(n: int) -> str:
    return str(n) * 23


ACTIVITY_1 = activity("MERCHANT-A", "CITY-X", "CN")


def first_row(trans: str = "Mar 03,2030", post: str = "Mar 05,2030", text: str = ACTIVITY_1) -> list[Line]:  # fmt: skip
    return triplet(trans, post, text, ref(1), "HKD 73.84", "CNY 64.09")


ROW_1 = first_row()
ROW_2 = triplet("Mar 08,2030", "Mar 09,2030", activity("SHOP B", "City-Y", "CN"), ref(2), "HKD 2,317.46", "CNY 2,011.51")  # fmt: skip
ROW_3 = triplet("Mar 11,2030", "Mar 12,2030", activity("REBATE-C", "CITY-Z", "HK"), ref(3), "HKD 12.67 CR", "CNY 11.03 CR", "1.1487")  # fmt: skip
ROWS = [*ROW_1, *ROW_2, *ROW_3]

HEADER_EN: Line = [Put(67.4, "Trans Date"), Put(125.3, "Post Date"), Put(253.7, "New Activity"), Put(406.7, "Reference No."), Put(500.5, "Amount(HKD)")]  # fmt: skip
HEADER_ZH: Line = [Put(71.5, "交易日期"), Put(128.5, "過賬日期"), Put(257.5, "本月之賬項"), Put(416.5, "參考編號"), Put(503.5, "金額（港幣）")]  # fmt: skip
NOTICES: list[Line] = [[Put(57, "A cross-border handling fee notice.")], [Put(57, BANK_NOTICE)]]  # fmt: skip
SUMMARY_HEADER: list[Line] = [
    [Put(217, "Purchase/ Other"), Put(504, "BALANCE  TO BE")],
    [Put(58.5, "Previous Balance"), Put(137.8, "Payment/Credit"), Put(297.4, "Cash Advance"), Put(367.4, "Finance Charges"), Put(446.8, "New Balance")],
    [Put(123, "-"), Put(201.9, "+"), Put(230.7, "Charges"), Put(281.9, "+"), Put(354.9, "+"), Put(429.9, "="), Put(523.5, "PAID")],
    [Put(62.5, "上次月結單結欠"), Put(138.5, "已繳付款額/進賬"), Put(307, "現金透支"), Put(381, "財務費用"), Put(454.5, "本月結餘")],
    [Put(222, "消費/其他費用"), Put(518, "應付結欠")],
]  # fmt: skip
CENTRES = (87.0, 164.5, 244.5, 321.0, 395.0, 468.5, 532.0)
VALUES = ("0.00", "12.67", "2,391.30", "0.00", "0.00", "2,378.63", "2,378.63")


def summary_title(card: str = CARD) -> Line:
    return [Put(57, f"Transaction Summary 交易摘要   {card}", 8)]


def summary_values(values: tuple[str, ...] = VALUES) -> Line:
    return [Put(c, v, centre=True) for c, v in zip(CENTRES, values, strict=True)]


def summary(values: tuple[str, ...] = VALUES) -> list[Line]:
    return [
        summary_title(),
        *SUMMARY_HEADER,
        summary_values(values),
        [
            Put(
                57,
                f"Fees & Charges, Finance Charges Summary 收費及費用、財務費用摘要   {CARD}",
                7,
            )
        ],  # fmt: skip
        [Put(73.5, "Standard"), Put(195.4, "HKD 2,378.63")],
        [Put(57, "*** End of Statement***")],
        [Put(57, BANK_NOTICE)],
    ]


def header(
    *,
    statement_date: str = "Mar 17,2030",
    outstanding: str = "HKD 2,378.63",
    rmb: str = "RMB 0.00",
    balance: str = "2,378.63",
    entries: int = 1,
    product: str = PRODUCT,
) -> list[Line]:
    entry: list[Line] = [
        [Put(62, product)],
        [
            Put(174, "HKD"),
            Put(217, balance),
            Put(288, balance),
            Put(359, "147.29"),
            Put(430, "0.00"),
            Put(501, "Apr 06,2030"),
        ],  # fmt: skip
        [Put(62, CARD.replace(" ", "-"))],
    ]
    return [
        [Put(494, "000000000000000000")],
        [Put(57, "Credit Card Statement 信用卡月結單", 8)],
        [Put(327, f"Statement Date 月結單截數日：{statement_date}")],
        [
            Put(66, HOLDER),
            Put(240, "Combined Credit Limit綜合信用額*："),
            Put(452, "HKD 9,300.00"),
        ],  # fmt: skip
        [Put(240, "Available Credit Limit尚餘信用額："), Put(452, "HKD 6,921.37")],
        [
            Put(66, "ADDRESS LINE 1"),
            Put(240, "Total Outstanding Balance總結欠："),
            Put(452, outstanding),
        ],  # fmt: skip
        [Put(452, rmb)],
        [Put(240, "Overlimit Amount超額部份"), Put(452, "HKD 0.00")],
        [Put(57, "A payment notice.")],
        [Put(57, "Summary of Your Credit Card Account (s) 閣下之信用卡戶口總覽", 8)],
        [
            Put(90.7, "Card Account"),
            Put(176.9, "Account"),
            Put(216.9, "Statement Balance"),
        ],
        [Put(95.5, "信用卡戶口"), Put(175.8, "Currency")],
        [Put(176.5, "戶口幣種")],
        *(entry * entries),
        [Put(57, "Summary of Your Consolidated Bonus Points 閣下之綜合積分總覽", 8)],
        [Put(65, "0"), Put(150, "0"), Put(490, "Dec 31,2030")],
        [Put(62, "Your Card Activities  閣下之信用卡進支記錄", 8)],
    ]


def activities_head(caption: bool = True) -> list[Line]:
    return [
        *([[Put(379, f"7-11(CMC){CARD} 000")]] if caption else []),
        [Put(62, f"{PRODUCT}  {CARD}")],
        HEADER_EN,
        HEADER_ZH,
        [Put(176, f"{CARD} {HOLDER}")],
    ]


def default_pages() -> list[list[Line]]:
    """The page break falls between the second row's main line and its sub-lines."""
    return [
        [*header(), *activities_head(), *ROW_1, ROW_2[0]],
        [HEADER_EN, HEADER_ZH, *ROW_2[1:], *ROW_3, *NOTICES, *summary()],
    ]


def _font(text: str) -> str:
    return "helv" if text.isascii() else "china-t"


def write_pdf(
    path: Path,
    pages: list[list[Line]],
    *,
    marker: Callable[[int, int], str] = lambda n, m: f"Page  {n}  of  {m}",
    edit: Callable[[str], str] = lambda text: text,
) -> Path:
    """Draw a page marker, then each line 12 pt below the previous one."""
    doc = fitz.open()
    for number, lines in enumerate(pages, start=1):
        page = doc.new_page(width=595, height=842)
        for i, line in enumerate([[Put(517.8, marker(number, len(pages)))], *lines]):
            for cell in line:
                text = edit(cell.text)
                font = _font(text)
                x = cell.x
                if cell.centre:
                    x -= fitz.get_text_length(text, fontname=font, fontsize=cell.size) / 2  # fmt: skip
                page.insert_text((x, 20 + 12 * i), text, fontname=font, fontsize=cell.size)  # fmt: skip
    doc.save(path)
    doc.close()
    return path


def parse(path: Path):
    return CCBAsiaCreditProvider().parse(path)


@pytest.fixture
def statement(tmp_path: Path) -> Path:
    return write_pdf(tmp_path / "2030-03_statement.pdf", default_pages())


class TestDetection:
    def test_registration(self):
        provider = get_provider("ccbasia_credit")
        assert isinstance(provider, CCBAsiaCreditProvider)
        assert provider.supported_formats == [".pdf"]
        assert provider.filename_keywords == []

    def test_detects_statement_by_content(self, statement: Path):
        detected = auto_detect_provider(statement)
        assert detected is not None and detected.provider_id == "ccbasia_credit"
        others = [
            pid
            for pid, cls in PROVIDERS.items()
            if pid != "ccbasia_credit" and cls.can_handle(statement)
        ]
        assert others == []

    @pytest.mark.parametrize("missing", MARKERS)
    def test_requires_every_first_page_marker(self, tmp_path: Path, missing: str):
        path = write_pdf(
            tmp_path / "s.pdf", default_pages(), edit=lambda t: t.replace(missing, "")
        )
        assert not CCBAsiaCreditProvider.can_handle(path)

    def test_requires_the_bank_name(self, tmp_path: Path):
        path = write_pdf(
            tmp_path / "s.pdf",
            default_pages(),
            edit=lambda t: t.replace("CCB (Asia) Credit Card", "credit card"),
        )
        assert not CCBAsiaCreditProvider.can_handle(path)

    def test_debit_provider_does_not_claim_it(self, statement: Path):
        assert not CCBAsiaDebitProvider.can_handle(statement)

    def test_debit_statement_not_claimed(self, tmp_path: Path):
        path = tmp_path / "account.pdf"
        doc = fitz.open()
        page = doc.new_page()
        for i, text in enumerate(("財務總結(港元等值)", "Financial Summary(HKD Equiv.)", "戶口結餘綜合概況", "Statement Date")):  # fmt: skip
            page.insert_text((60, 60 + 20 * i), text, fontname=_font(text), fontsize=8)
        doc.new_page().insert_text((60, 60), BANK_NOTICE, fontname="helv")
        doc.save(path)
        doc.close()
        assert not CCBAsiaCreditProvider.can_handle(path)

    def test_example_statements_claimed_by_their_own_provider_only(self):
        claims = {
            (example.name, path.name): sorted(
                pid for pid, cls in PROVIDERS.items() if cls.can_handle(path)
            )
            for example in sorted(layout.EXAMPLES_DIR.iterdir())
            for path in layout.statement_paths(example)
        }
        own = {key: ids for key, ids in claims.items() if key[0] == "ccbasia_credit"}

        assert own and all(ids == ["ccbasia_credit"] for ids in own.values())
        assert [key for key, ids in claims.items() if key[0] != "ccbasia_credit" and "ccbasia_credit" in ids] == []  # fmt: skip

    def test_scanned_pdf_not_claimed(self, tmp_path: Path):
        path = tmp_path / "advice.pdf"
        doc = fitz.open()
        page = doc.new_page()
        pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 4, 4), False)
        page.insert_image(fitz.Rect(50, 50, 250, 250), pixmap=pixmap)
        doc.save(path)
        doc.close()
        assert not CCBAsiaCreditProvider.can_handle(path)


class TestParse:
    def test_rows(self, statement: Path):
        txns = parse(statement)

        assert [
            (t.date, t.post_date, t.amount, t.currency, t.payee, t.description, t.card_last4)
            for t in txns
        ] == [
            (date(2030, 3, 3), date(2030, 3, 5), Decimal("73.84"), "HKD", "MERCHANT-A", "MERCHANT-A CITY-X CN", "0386"),
            (date(2030, 3, 8), date(2030, 3, 9), Decimal("2317.46"), "HKD", "SHOP B", "SHOP B City-Y CN", "0386"),
            (date(2030, 3, 11), date(2030, 3, 12), Decimal("-12.67"), "HKD", "REBATE-C", "REBATE-C CITY-Z HK", "0386"),
        ]  # fmt: skip
        assert [
            (t.metadata[REFERENCE], t.metadata["country"], t.metadata[ORIGINAL_AMOUNT],
             t.metadata[ORIGINAL_CURRENCY], t.metadata["exchange_rate"])
            for t in txns
        ] == [
            (ref(1), "CN", Decimal("64.09"), "CNY", "1.1521"),
            (ref(2), "CN", Decimal("2011.51"), "CNY", "1.1521"),
            (ref(3), "HK", Decimal("11.03"), "CNY", "1.1487"),
        ]  # fmt: skip

    def test_row_bookkeeping_fields(self, statement: Path):
        txns = parse(statement)

        assert [t.source_line for t in txns] == [1, 2, 3]
        assert {t.source_file for t in txns} == {statement}
        assert {t.provider for t in txns} == {"ccbasia_credit"}
        assert {t.statement_period for t in txns} == {(date(2030, 2, 18), date(2030, 3, 17))}  # fmt: skip
        assert all(t.order_id is None and t.fee is None and t.price_amount is None for t in txns)  # fmt: skip

    def test_rows_sorted_by_post_date(self, tmp_path: Path):
        late = first_row("Mar 01,2030", "Mar 10,2030")
        pages = [[*header(), *activities_head(), *late, *ROW_2, *ROW_3, *NOTICES, *summary()]]  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [(t.source_line, t.post_date) for t in txns] == [
            (2, date(2030, 3, 9)),
            (1, date(2030, 3, 10)),
            (3, date(2030, 3, 12)),
        ]

    def test_summary_repeated_on_the_next_page(self, tmp_path: Path):
        rest = summary()
        pages = [
            [*header(), *activities_head(), *ROW_1, ROW_2[0]],
            [
                HEADER_EN,
                HEADER_ZH,
                *ROW_2[1:],
                *ROW_3,
                *NOTICES,
                summary_title(),
                *SUMMARY_HEADER,
            ],  # fmt: skip
            rest,
        ]
        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 3

    def test_row_split_over_two_page_breaks(self, tmp_path: Path):
        pages = [
            [*header(), *activities_head(), *ROW_1, *ROW_2, ROW_3[0]],
            [HEADER_EN, HEADER_ZH, ROW_3[1]],
            [HEADER_EN, HEADER_ZH, ROW_3[2], *NOTICES, *summary()],
        ]
        txns = parse(write_pdf(tmp_path / "s.pdf", pages))

        assert [(t.source_line, t.amount, t.metadata["exchange_rate"]) for t in txns][-1] == (3, Decimal("-12.67"), "1.1487")  # fmt: skip

    def test_merchant_and_city_filling_their_fields(self, tmp_path: Path):
        full = first_row(text=activity("M" * 25, "C" * 13, "CN"))
        no_city = triplet("Mar 08,2030", "Mar 09,2030", activity("SHOP B", "", "CN"), ref(2), "HKD 2,317.46", "CNY 2,011.51")  # fmt: skip
        txns = parse(write_pdf(tmp_path / "s.pdf", _single(*full, *no_city, *ROW_3)))

        assert [(t.payee, t.description) for t in txns[:2]] == [
            ("M" * 25, f"{'M' * 25} {'C' * 13} CN"),
            ("SHOP B", "SHOP B CN"),
        ]

    def test_without_payment_slip_caption(self, tmp_path: Path):
        pages = [[*header(), *activities_head(caption=False), *ROWS, *summary()]]
        assert len(parse(write_pdf(tmp_path / "s.pdf", pages))) == 3

    def test_padded_labels(self, tmp_path: Path):
        # Labels keep the bank's runs of spaces inside one cell.
        path = write_pdf(
            tmp_path / "s.pdf",
            default_pages(),
            edit=lambda t: t.replace("Statement Date 月", "Statement  Date  月"),
        )
        assert len(parse(path)) == 3


class TestCoverage:
    def test_one_coverage_for_the_cycle(self, statement: Path):
        provider = CCBAsiaCreditProvider()
        txns = provider.parse(statement)
        (cov,) = provider.coverage(statement, txns)

        assert (cov.account, cov.start, cov.end, cov.source, cov.clip) == (
            "0386", date(2030, 2, 18), date(2030, 3, 17), "statement", False,
        )  # fmt: skip
        assert cov.rows == txns

    def test_row_posted_before_the_cycle_moves_the_start(self, tmp_path: Path):
        early = first_row("Feb 10,2030", "Feb 12,2030")
        pages = [[*header(), *activities_head(), *early, *ROW_2, *ROW_3, *summary()]]
        path = write_pdf(tmp_path / "s.pdf", pages)
        provider = CCBAsiaCreditProvider()
        (cov,) = provider.coverage(path, provider.parse(path))

        assert (cov.start, cov.end) == (date(2030, 2, 12), date(2030, 3, 17))

    @pytest.mark.parametrize("reverse", [False, True])
    def test_consecutive_statements(self, tmp_path: Path, reverse: bool):
        def month(name: str, closing: str, trans: str, post: str) -> Path:
            row = triplet(trans, post, ACTIVITY_1, ref(1), "HKD 14.00", "CNY 12.16")
            values = ("0.00", "0.00", "14.00", "0.00", "0.00", "14.00", "14.00")
            head = header(statement_date=closing, outstanding="HKD 14.00", balance="14.00")  # fmt: skip
            return write_pdf(tmp_path / name, _single(*row, head=head, tail=summary(values)))  # fmt: skip

        feb = month("feb.pdf", "Feb 14,2030", "Feb 01,2030", "Feb 02,2030")
        mar = month("mar.pdf", "Mar 17,2030", "Mar 03,2030", "Mar 05,2030")
        paths = [mar, feb] if reverse else [feb, mar]
        provider = CCBAsiaCreditProvider()
        parsed = {path: provider.parse(path) for path in paths}
        spans = {
            path.name: [(c.start, c.end) for c in provider.coverage(path, parsed[path])]
            for path in paths
        }

        assert spans == {
            "feb.pdf": [(date(2030, 1, 15), date(2030, 2, 14))],
            "mar.pdf": [(date(2030, 2, 15), date(2030, 3, 17))],
        }
        assert parsed[mar][0].statement_period == (date(2030, 2, 15), date(2030, 3, 17))  # fmt: skip
        _, kept = select_coverage(CCBAsiaCreditProvider(), paths)
        assert len(kept) == 2

    def test_requires_parse(self, statement: Path):
        with pytest.raises(RuntimeError):
            CCBAsiaCreditProvider().coverage(statement, [])

    def test_duplicate_statement_dropped(self, statement: Path, tmp_path: Path):
        copy = tmp_path / "copy.pdf"
        copy.write_bytes(statement.read_bytes())
        selection, kept = select_coverage(CCBAsiaCreditProvider(), [statement, copy])

        assert [t.source_file for t in kept] == [statement] * 3
        assert len(selection.adopted) == 1


def _error(tmp_path: Path, pages: list[list[Line]], match: str, **kwargs) -> None:
    path = write_pdf(tmp_path / "bad.pdf", pages, **kwargs)
    with pytest.raises(ValueError, match=match) as info:
        parse(path)
    message = str(info.value)
    assert str(path) in message
    assert CARD not in message and CARD[-4:] not in message.replace(str(path), "")
    assert HOLDER not in message


def _single(*lines: Line, head: list[Line] | None = None, tail: list[Line] | None = None) -> list[list[Line]]:  # fmt: skip
    return [[*(head or header()), *activities_head(), *lines, *(tail or summary())]]


class TestErrors:
    def test_row_without_foreign_lines(self, tmp_path: Path):
        _error(
            tmp_path,
            _single(*ROW_1, ROW_2[0], *ROW_3),
            "row 2: a transaction row without foreign-currency lines is not a layout this parser has seen",
        )

    def test_last_row_without_foreign_lines(self, tmp_path: Path):
        _error(tmp_path, _single(*ROW_1, *ROW_2, ROW_3[0], *NOTICES), "without foreign-currency lines")  # fmt: skip

    def test_row_without_rate_line(self, tmp_path: Path):
        _error(tmp_path, _single(*ROW_1, *ROW_2[:2], *ROW_3), "row 2 has no exchange-rate line")  # fmt: skip

    def test_second_cardholder_line(self, tmp_path: Path):
        _error(
            tmp_path,
            _single(*ROW_1, [Put(176, f"{OTHER_CARD} CARDHOLDER B")], *ROW_2, *ROW_3),
            "second cardholder line",
        )

    def test_cr_mismatch(self, tmp_path: Path):
        row = [ROW_3[0], foreign("CNY 11.03"), ROW_3[2]]
        _error(tmp_path, _single(*ROW_1, *ROW_2, *row), "row 3: CR on the HKD amount")

    def test_hkd_foreign_amount(self, tmp_path: Path):
        row = [ROW_3[0], foreign("HKD 12.67 CR"), ROW_3[2]]
        _error(tmp_path, _single(*ROW_1, *ROW_2, *row), "HKD foreign-currency amount")

    def test_cash_advance(self, tmp_path: Path):
        values = ("0.00", "12.67", "2,391.30", "2.00", "0.00", "2,380.63", "2,380.63")
        _error(tmp_path, _single(*ROWS, tail=summary(values)), "cash advances")  # fmt: skip

    def test_finance_charges(self, tmp_path: Path):
        values = ("0.00", "12.67", "2,391.30", "0.00", "2.00", "2,380.63", "2,380.63")
        _error(tmp_path, _single(*ROWS, tail=summary(values)), "finance charges")  # fmt: skip

    def test_rmb_outstanding(self, tmp_path: Path):
        _error(tmp_path, _single(*ROWS, head=header(rmb="RMB 7.00")), "RMB card account")  # fmt: skip

    def test_rows_do_not_add_up(self, tmp_path: Path):
        values = ("0.00", "12.67", "2,391.31", "0.00", "0.00", "2,378.64", "2,378.64")
        head = header(outstanding="HKD 2,378.64", balance="2,378.64")
        _error(tmp_path, _single(*ROWS, head=head, tail=summary(values)), "do not add up to the Transaction Summary")  # fmt: skip

    def test_summary_identity(self, tmp_path: Path):
        values = ("6.00", "12.67", "2,391.30", "0.00", "0.00", "2,378.63", "2,378.63")
        _error(tmp_path, _single(*ROWS, tail=summary(values)), "does not add up to its New Balance")  # fmt: skip

    def test_outstanding_differs(self, tmp_path: Path):
        head = header(outstanding="HKD 2,378.61")
        _error(tmp_path, _single(*ROWS, head=head), "differ")

    def test_credit_summary_amount(self, tmp_path: Path):
        values = (
            "0.00",
            "12.67",
            "2,391.30",
            "0.00",
            "0.00",
            "2,378.63 CR",
            "2,378.63",
        )
        _error(tmp_path, _single(*ROWS, tail=summary(values)), "unrecognised Transaction Summary values")  # fmt: skip

    def test_missing_end_marker(self, tmp_path: Path):
        tail = [line for line in summary() if line[0].text != "*** End of Statement***"]
        _error(tmp_path, _single(*ROWS, tail=tail), "End of Statement")

    def test_missing_summary_values(self, tmp_path: Path):
        _error(tmp_path, _single(*ROWS, tail=[summary_title(), *SUMMARY_HEADER]), "has no values")  # fmt: skip

    def test_wrong_page_count(self, tmp_path: Path):
        _error(tmp_path, default_pages(), "page 1 is not marked", marker=lambda n, m: f"Page  {n}  of  {m + 1}")  # fmt: skip

    def test_two_statement_dates(self, tmp_path: Path):
        pages = _single(*ROWS)
        pages[0].insert(1, [Put(327, "Statement Date 月結單截數日：Mar 18,2030")])
        _error(tmp_path, pages, "expected one Statement Date, found 2")

    def test_invalid_statement_date(self, tmp_path: Path):
        _error(tmp_path, _single(*ROWS, head=header(statement_date="Mar 32,2030")), "invalid Statement Date")  # fmt: skip

    def test_unknown_product(self, tmp_path: Path):
        _error(tmp_path, _single(*ROWS, head=header(product="OTHER Card")), "unsupported card product")  # fmt: skip

    def test_two_card_accounts(self, tmp_path: Path):
        _error(tmp_path, _single(*ROWS, head=header(entries=2)), "exactly one card account")  # fmt: skip

    def test_card_mismatch(self, tmp_path: Path):
        pages = _single(*ROWS)
        pages[0] = [
            [Put(176, f"{OTHER_CARD} {HOLDER}")]
            if line[0].text.startswith(CARD)
            else line  # fmt: skip
            for line in pages[0]
        ]
        _error(tmp_path, pages, "card number on the cardholder line differs")

    def test_continuation_page_without_header(self, tmp_path: Path):
        pages = default_pages()
        pages[1] = pages[1][2:]
        _error(tmp_path, pages, "page 2 continues the card activities without the column header")  # fmt: skip

    def test_description_width(self, tmp_path: Path):
        row = first_row(text=ACTIVITY_1 + "X")
        _error(tmp_path, _single(*row, *ROW_2, *ROW_3), "unrecognised transaction row 1")  # fmt: skip

    def test_zero_amount(self, tmp_path: Path):
        row = triplet("Mar 13,2030", "Mar 14,2030", ACTIVITY_1, ref(4), "HKD 0.00", "CNY 0.00")  # fmt: skip
        _error(tmp_path, _single(*ROWS, *row), "row 4 has a zero amount")

    def test_country_not_two_letters(self, tmp_path: Path):
        row = first_row(text=activity("MERCHANT-A", "CITY-X", "C1"))
        _error(tmp_path, _single(*row, *ROW_2, *ROW_3), "unrecognised transaction row 1")  # fmt: skip

    def test_summary_before_the_last_rows_sub_lines(self, tmp_path: Path):
        pages = _single(*ROW_1, *ROW_2, ROW_3[0], summary_title(), *SUMMARY_HEADER, *ROW_3[1:])  # fmt: skip
        _error(tmp_path, pages, "row 3: a transaction row without foreign-currency lines")  # fmt: skip

    def test_rate_line_without_foreign_line(self, tmp_path: Path):
        row = [ROW_3[0], ROW_3[2], ROW_3[1]]
        _error(tmp_path, _single(*ROW_1, *ROW_2, *row), "exchange-rate line out of place")  # fmt: skip

    def test_two_summary_values_lines(self, tmp_path: Path):
        tail = [summary_title(), *SUMMARY_HEADER, summary_values(), *summary()]
        _error(tmp_path, _single(*ROWS, tail=tail), "more than one Transaction Summary values line")  # fmt: skip

    def test_unrecognised_summary_header(self, tmp_path: Path):
        tail = summary()
        tail[2] = [Put(58.5, "Previous Balance")]
        _error(tmp_path, _single(*ROWS, tail=tail), "unrecognised Transaction Summary header")  # fmt: skip

    def test_trans_date_after_post_date(self, tmp_path: Path):
        row = first_row("Mar 06,2030", "Mar 05,2030")
        _error(tmp_path, _single(*row, *ROW_2, *ROW_3), "row 1 is not dated")

    def test_post_date_after_statement_date(self, tmp_path: Path):
        row = first_row("Mar 16,2030", "Mar 18,2030")
        _error(tmp_path, _single(*row, *ROW_2, *ROW_3), "row 1 is not dated")

    def test_row_after_notices(self, tmp_path: Path):
        _error(tmp_path, _single(*ROW_1, *ROW_2, *NOTICES, *ROW_3), "below the card activity notices")  # fmt: skip

    def test_foreign_line_without_row(self, tmp_path: Path):
        _error(tmp_path, _single(foreign("CNY 3.00"), *ROWS), "foreign-currency line out of place")  # fmt: skip

    def test_unrecognised_line(self, tmp_path: Path):
        _error(tmp_path, _single(*ROW_1, [Put(300, "INSTALMENT PLAN")], *ROW_2, *ROW_3), "unrecognised line in the card activities")  # fmt: skip

    def test_no_activities(self, tmp_path: Path):
        values = ("0.00", "0.00", "0.00", "0.00", "0.00", "0.00", "0.00")
        head = header(outstanding="HKD 0.00", balance="0.00")
        _error(tmp_path, _single(head=head, tail=summary(values)), "without card activities")  # fmt: skip
