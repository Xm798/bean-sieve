"""Tests for the SoFi Bank (US) Checking and Savings statement provider.

All sample data is synthetic: dates in 2030, invented amounts, placeholder
descriptions, account numbers and transaction ids.
"""

import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.sofi import SoFiDebitProvider, _Reader
from tests.helpers import select_coverage

FOOTER = "SoFi Checking and Savings accounts are offered through SoFi Bank, N.A., Member FDIC"  # fmt: skip
PERIOD = "Mar 1, 2030 - Mar 31, 2030"
TABLE_HEADER = ["DATE", "TYPE", "DESCRIPTION", "AMOUNT", "BALANCE"]

# Newest first, as printed: (date, type, description, amount, balance, id).
CHECKING_ROWS = [
    ("Mar 31, 2030", "Interest Earned", "Interest earned", "$2.96", "$4,273.57", "309-1"),
    ("Mar 24, 2030", "Debit Card", "STORE-E", "-$19.85", "$4,270.61", "308-900008001"),
    ("Mar 20, 2030", "Bonus", "promo-d bonus", "$147.94", "$4,290.46", "307-900007001"),
    ("Mar 17, 2030", "Deposit", "From Savings - 2222", "$235.38", "$4,142.52", "306-900006002"),
    ("Mar 9, 2030", "Withdrawal", "To Savings - 2222", "-$1,640.00", "$3,907.14", "304-900004001"),
    ("Mar 5, 2030", "Direct Payment", "utility-c payment", "-$87.65", "$5,547.14", "303-900003001"),
    ("Mar 5, 2030", "Debit Card", "MERCHANT B", "-$43.21", "$5,634.79", "302-900002001"),
    ("Mar 2, 2030", "Direct Deposit", "employer-a salary", "$2,468.00", "$5,678.00", "301-900001001"),
]  # fmt: skip
CHECKING_SUMMARY = ("$4,273.57", "$2.96", "$3,210.00")
SAVINGS_ROWS = [
    ("Mar 31, 2030", "Interest Earned", "Interest earned", "$8.19", "$2,147.35", "53-1"),
    ("Mar 17, 2030", "Withdrawal", "To Checking - 1111", "-$235.38", "$2,139.16", "52-900006001"),
    ("Mar 9, 2030", "Deposit", "From Checking - 1111", "$1,640.00", "$2,374.54", "51-900004002"),
]  # fmt: skip
SAVINGS_SUMMARY = ("$2,147.35", "$8.19", "$734.54")

Line = list[str]
Page = list[Line]

# Cell x positions by the number of cells on a line.
_CELL_X = {
    1: [20],
    2: [20, 480],
    3: [20, 170, 320],
    5: [20, 105, 220, 430, 520],
}


def _write_pdf(path: Path, pages: list[Page]) -> Path:
    """Draw each line of cells on its own baseline, one page per entry."""
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page(width=612, height=792)
        for i, line in enumerate(lines):
            xs = _CELL_X.get(len(line)) or [20 + 100 * j for j in range(len(line))]
            for x, cell in zip(xs, line, strict=True):
                page.insert_text((x, 30 + 12 * i), cell, fontname="helv", fontsize=8)
    doc.save(path)
    doc.close()
    return path


def _row_lines(rows: list[tuple[str, ...]]) -> list[Line]:
    return [
        line
        for *cells, txn_id in rows
        for line in ([*cells], [f"Transaction ID: {txn_id}"])
    ]


def _block(
    title: str,
    number: str,
    summary: tuple[str, str, str],
    rows: list[tuple[str, ...]],
    *,
    first_page_rows: int = 7,
    period: str = PERIOD,
    table_title: str | None = None,
) -> list[Page]:
    """One account's pages: page 1, continuation pages, the legal page."""
    current, interest, beginning = summary
    tables = [rows[:first_page_rows]]
    tables += [rows[i : i + 10] for i in range(first_page_rows, len(rows), 10)]
    total = len(tables) + 1

    def footer(page: int) -> Line:
        return [FOOTER, f"Page {page} of {total}"]

    first: Page = [
        ["Primary Account Holder", "Address", "Account Number"],
        ["TEST USER", "1 Example St", number],
        ["Member since Jan 5, 2030", "Monthly Statement Period"],
        ["Sampletown, CA 90000-0000", period],
        [title],
        ["Current Balance", "Monthly Interest Paid", "Annual Percentage Yield Earned"],
        [current, interest, "1.00%"],
        ["as of Mar 31, 2030"],
        ["Beginning Balance", "Year-to-date Interest Paid"],
        [beginning, "$9.00"],
        ["as of Mar 1, 2030"],
        ["Transaction Details"],
        [table_title or title],
        TABLE_HEADER,
        *_row_lines(tables[0]),
        ["Contact Information"],
        ["Website", "Mailing Address", "Contact Us"],
        footer(1),
    ]
    continued = [
        [[title], *_row_lines(table), footer(page)]
        for page, table in enumerate(tables[1:], start=2)
    ]
    legal = [["Important Information"], ["placeholder legal text"], footer(total)]
    return [first, *continued, legal]


def _checking(**kwargs) -> list[Page]:
    return _block(
        "Checking Account - 1111", "100000001111", CHECKING_SUMMARY, CHECKING_ROWS, **kwargs
    )  # fmt: skip


def _savings(rows=SAVINGS_ROWS, summary=SAVINGS_SUMMARY, **kwargs) -> list[Page]:
    return _block("Savings Account - 2222", "100000002222", summary, rows, **kwargs)


def _statement(tmp_path: Path, *blocks: list[Page], name: str = "s.pdf") -> Path:
    if not blocks:
        blocks = (_checking(), _savings())
    return _write_pdf(tmp_path / name, [page for block in blocks for page in block])


def _parse(path: Path):
    return SoFiDebitProvider().parse(path)


class TestDetection:
    def test_registration(self):
        provider = get_provider("sofi_debit")
        assert isinstance(provider, SoFiDebitProvider)
        assert provider.supported_formats == [".pdf"]
        assert provider.per_card_statement is True
        assert provider.coverage_priority == ("statement",)

    def test_detects_statement_by_content(self, tmp_path: Path):
        detected = auto_detect_provider(_statement(tmp_path, name="any-name.pdf"))
        assert isinstance(detected, SoFiDebitProvider)

    @pytest.mark.parametrize(
        "dropped", ["Monthly Statement Period", "Transaction Details", FOOTER]
    )
    def test_requires_every_marker(self, tmp_path: Path, dropped: str):
        pages = [page for block in (_checking(), _savings()) for page in block]
        pages[0] = [
            [cell for cell in line if cell != dropped] or ["other text"]
            for line in pages[0]
        ]
        path = _write_pdf(tmp_path / "s.pdf", pages)
        assert not SoFiDebitProvider.can_handle(path)

    def test_file_name_alone_does_not_match(self, tmp_path: Path):
        path = _write_pdf(tmp_path / "sofi_statement.pdf", [[["SoFi Invest"]]])
        assert not SoFiDebitProvider.can_handle(path)


class TestParse:
    def test_rows_oldest_first_per_account(self, tmp_path: Path):
        txns = _parse(_statement(tmp_path))

        assert [(t.card_last4, t.date, t.description) for t in txns] == [
            ("1111", date(2030, 3, 2), "employer-a salary"),
            ("1111", date(2030, 3, 5), "MERCHANT B"),
            ("1111", date(2030, 3, 5), "utility-c payment"),
            ("1111", date(2030, 3, 9), "To Savings - 2222"),
            ("1111", date(2030, 3, 17), "From Savings - 2222"),
            ("1111", date(2030, 3, 20), "promo-d bonus"),
            ("1111", date(2030, 3, 24), "STORE-E"),
            ("1111", date(2030, 3, 31), "Interest earned"),
            ("2222", date(2030, 3, 9), "From Checking - 1111"),
            ("2222", date(2030, 3, 17), "To Checking - 1111"),
            ("2222", date(2030, 3, 31), "Interest earned"),
        ]
        assert [t.source_line for t in txns] == list(range(1, 12))

    def test_row_fields(self, tmp_path: Path):
        path = _statement(tmp_path)
        salary, purchase, *_, interest = [
            t for t in _parse(path) if t.card_last4 == "1111"
        ]

        assert salary.amount == Decimal("-2468.00")
        assert salary.currency == "USD"
        assert salary.post_date is None and salary.time is None and salary.payee is None
        assert salary.order_id == "1111:301-900001001"
        assert salary.metadata == {
            "transaction_type": "Direct Deposit",
            "transaction_id": "301-900001001",
            "balance": "5678.00",
        }
        assert salary.provider == "sofi_debit"
        assert salary.source_file == path
        assert salary.statement_period == (date(2030, 3, 1), date(2030, 3, 31))
        assert purchase.amount == Decimal("43.21")
        assert interest.amount == Decimal("-2.96")
        assert interest.metadata["balance"] == "4273.57"

    def test_coinciding_ids_stay_apart(self, tmp_path: Path):
        rows = [*SAVINGS_ROWS]
        rows[0] = (*rows[0][:5], "309-1")
        txns = _parse(_statement(tmp_path, _checking(), _savings(rows)))

        interest = [t for t in txns if t.metadata["transaction_id"] == "309-1"]
        assert [t.order_id for t in interest] == ["1111:309-1", "2222:309-1"]

    def test_table_continued_on_several_pages(self, tmp_path: Path):
        txns = _parse(_statement(tmp_path, _checking(first_page_rows=1), _savings()))
        assert len(txns) == 11
        assert txns[0].description == "employer-a salary"

    def test_empty_account(self, tmp_path: Path):
        empty = _savings([], ("$734.54", "$0.00", "$734.54"))
        provider = SoFiDebitProvider()
        path = _statement(tmp_path, _checking(), empty)

        txns = provider.parse(path)

        assert {t.card_last4 for t in txns} == {"1111"}
        coverages = provider.coverage(path, txns)
        assert [(c.account, len(c.rows)) for c in coverages] == [("1111", 8), ("2222", 0)]  # fmt: skip

    def test_single_account_file(self, tmp_path: Path):
        txns = _parse(_statement(tmp_path, _savings()))
        assert {t.card_last4 for t in txns} == {"2222"}

    def test_period_starting_mid_month(self, tmp_path: Path):
        period = "Mar 2, 2030 - Mar 31, 2030"
        path = _statement(tmp_path, _checking(period=period), _savings(period=period))
        txns = _parse(path)
        assert txns[0].statement_period == (date(2030, 3, 2), date(2030, 3, 31))

    def test_legal_text_on_several_pages(self, tmp_path: Path):
        checking = _checking()
        checking.append([["more placeholder legal text"], [FOOTER, "Page 4 of 4"]])
        assert len(_parse(_statement(tmp_path, checking, _savings()))) == 11

    def test_interest_mismatch_only_warns(self, tmp_path: Path, caplog):
        summary = ("$2,147.35", "$7.00", "$734.54")
        path = _statement(tmp_path, _checking(), _savings(summary=summary))
        with caplog.at_level(logging.WARNING):
            txns = _parse(path)
        assert len(txns) == 11
        assert "interest rows total 8.19, monthly interest paid is 7.00" in caplog.text


def _swap(rows, index: int, **fields) -> list[tuple[str, ...]]:
    names = ("day", "kind", "description", "amount", "balance", "txn_id")
    changed = list(rows)
    row = dict(zip(names, changed[index], strict=True))
    row.update(fields)
    changed[index] = tuple(row[n] for n in names)
    return changed


def _with_page(block: list[Page], index: int, page: Page) -> list[Page]:
    return [*block[:index], page, *block[index + 1 :]]


def _edit_first_page(block: list[Page], old: Line, *new: Line) -> list[Page]:
    first = block[0]
    i = first.index(old)
    return _with_page(block, 0, [*first[:i], *new, *first[i + 1 :]])


class TestLayoutErrors:
    @pytest.mark.parametrize(
        ("blocks", "message"),
        [
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(),
                        ["Transaction ID: 52-900006001"],
                        ["Transaction ID: 52-900006001"],
                        ["wrapped description tail"],
                    ),
                ),  # fmt: skip
                "unexpected line in transaction table",
                id="wrapped-description",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(_savings(), ["Transaction ID: 52-900006001"]),
                ),  # fmt: skip
                "no Transaction ID line under",
                id="missing-id-line",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(), ["Transaction ID: 53-1"], ["Ref: 53-1"]
                    ),
                ),  # fmt: skip
                "no Transaction ID line",
                id="unknown-id-line",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(), list(SAVINGS_ROWS[0][:5]), list(SAVINGS_ROWS[0][:4])
                    ),
                ),  # fmt: skip
                "unexpected line in transaction table",
                id="four-cell-row",
            ),
            pytest.param(
                lambda: (_savings(_swap(SAVINGS_ROWS, 1, amount="235.38")),),
                "unreadable amount",
                id="unreadable-amount",
            ),
            pytest.param(
                lambda: (_savings(_swap(SAVINGS_ROWS, 1, balance="$2,191.00")),),
                "balance after 52-900006001 is 2191.00, the rows add up to 2139.16",
                id="balance-chain",
            ),
            pytest.param(
                lambda: (_savings(summary=("$2,147.36", "$8.19", "$734.54")),),
                "current balance 2147.36, the rows add up to 2147.35",
                id="closing-balance",
            ),
            pytest.param(
                lambda: (_savings([], ("$734.55", "$0.00", "$734.54")),),
                "current balance 734.55, the rows add up to 734.54",
                id="empty-account-balance",
            ),
            pytest.param(
                lambda: (_savings(_swap(SAVINGS_ROWS, 2, day="Mar 32, 2030")),),
                "unreadable date 'Mar 32, 2030'",
                id="unreadable-date",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(), ["$2,147.35", "$8.19", "1.00%"], ["$2,147.35"]
                    ),
                ),  # fmt: skip
                "account summary values missing",
                id="summary-values-missing",
            ),
            pytest.param(
                lambda: (_savings(_swap(SAVINGS_ROWS, 2, day="Feb 28, 2030")),),
                "outside the statement period",
                id="row-outside-period",
            ),
            pytest.param(
                lambda: (_checking(), _savings(period="Feb 1, 2030 - Feb 28, 2030")),
                "accounts print different statement periods",
                id="periods-differ",
            ),
            pytest.param(
                lambda: (_savings(period="Mar 31, 2030 - Mar 1, 2030"),),
                "ends before it starts",
                id="period-reversed",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(),
                        ["Sampletown, CA 90000-0000", PERIOD],
                        ["Sampletown, CA 90000-0000"],
                    ),
                ),  # fmt: skip
                "no statement period",
                id="no-period",
            ),
            pytest.param(
                lambda: (_savings(), _savings()),
                "an account is printed twice",
                id="account-twice",
            ),
            pytest.param(
                lambda: (
                    _block(
                        "Savings Account - 3333",
                        "100000002222",
                        SAVINGS_SUMMARY,
                        SAVINGS_ROWS,
                    ),
                ),  # fmt: skip
                "differs from account number ending",
                id="title-number-mismatch",
            ),
            pytest.param(
                lambda: (_savings(table_title="Savings Account - 3333"),),
                "table title",
                id="table-title-mismatch",
            ),
            pytest.param(
                lambda: (
                    _block(
                        "Vault Account - 2222",
                        "100000002222",
                        SAVINGS_SUMMARY,
                        SAVINGS_ROWS,
                    ),
                ),  # fmt: skip
                "account title outside the summary and table",
                id="unknown-account-kind",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(),
                        ["Contact Information"],
                        ["Savings Account - 2222"],
                        ["Contact Information"],
                    ),
                ),  # fmt: skip
                "account title outside the summary and table",
                id="title-inside-table",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(),
                        ["Contact Information"],
                        TABLE_HEADER,
                        ["Contact Information"],
                    ),
                ),  # fmt: skip
                "one transaction table header",
                id="header-twice",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(), ["Contact Information"], ["Contact Us"]
                    ),
                ),  # fmt: skip
                "not closed by Contact Information",
                id="no-contact-box",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(),
                        [
                            "Current Balance",
                            "Monthly Interest Paid",
                            "Annual Percentage Yield Earned",
                        ],
                        ["Balance"],
                    ),
                ),  # fmt: skip
                "no 'Current Balance' in the account summary",
                id="no-current-balance",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(), ["$734.54", "$9.00"], ["n/a", "$9.00"]
                    ),
                ),  # fmt: skip
                "unreadable beginning balance",
                id="unreadable-beginning",
            ),
            pytest.param(
                lambda: (
                    _edit_first_page(
                        _savings(),
                        ["TEST USER", "1 Example St", "100000002222"],
                        ["TEST USER", "1 Example St", "n/a"],
                    ),
                ),  # fmt: skip
                "unreadable account number",
                id="unreadable-account-number",
            ),
            pytest.param(
                lambda: (
                    _with_page(
                        _checking(first_page_rows=1),
                        1,
                        [["Checking Account - 1111"], *_row_lines(CHECKING_ROWS[1:])],
                    ),
                ),  # fmt: skip
                "has no footer",
                id="continuation-without-footer",
            ),
            pytest.param(
                lambda: (
                    [[["Some other document"], [FOOTER, "Page 1 of 1"]]],
                    _savings(),
                ),  # fmt: skip
                "page 1 fits no account statement",
                id="page-before-statement",
            ),
            pytest.param(
                lambda: (
                    _savings()[:1],
                    [
                        [
                            ["Checking Account - 1111"],
                            *_row_lines(CHECKING_ROWS[:1]),
                            [FOOTER, "Page 2 of 2"],
                        ]
                    ],
                ),  # fmt: skip
                "page 2 fits no account statement",
                id="continuation-of-other-account",
            ),
            pytest.param(
                lambda: (
                    _savings(),
                    [[["placeholder"], *_row_lines(SAVINGS_ROWS[:1])]],
                ),  # fmt: skip
                "page 3 fits no account statement",
                id="rows-after-legal-page",
            ),
            pytest.param(
                lambda: ([[["Some other document"]]],),
                "page 1 fits no account statement",
                id="no-statement",
            ),
        ],
    )
    def test_raises_naming_file(self, tmp_path: Path, blocks, message: str):
        path = _statement(tmp_path, *blocks())
        with pytest.raises(ValueError, match=str(path)) as error:
            _parse(path)
        assert message in str(error.value)

    def test_empty_pdf(self, tmp_path: Path):
        path = _write_pdf(tmp_path / "s.pdf", [[]])
        with pytest.raises(ValueError, match="fits no account statement"):
            _parse(path)


class TestCoverage:
    def test_one_coverage_per_account(self, tmp_path: Path):
        provider = SoFiDebitProvider()
        path = _statement(tmp_path)
        txns = provider.parse(path)

        coverages = provider.coverage(path, txns)

        assert [(c.account, c.start, c.end, len(c.rows), c.source) for c in coverages] == [
            ("1111", date(2030, 3, 1), date(2030, 3, 31), 8, "statement"),
            ("2222", date(2030, 3, 1), date(2030, 3, 31), 3, "statement"),
        ]  # fmt: skip

    def test_rows_follow_the_transactions_passed(self, tmp_path: Path):
        provider = SoFiDebitProvider()
        path = _statement(tmp_path)
        kept = [t for t in provider.parse(path) if t.card_last4 == "2222"]

        coverages = provider.coverage(path, kept)

        assert [len(c.rows) for c in coverages] == [0, 3]

    def test_before_parse(self, tmp_path: Path):
        with pytest.raises(RuntimeError):
            SoFiDebitProvider().coverage(tmp_path / "s.pdf", [])

    def test_overlapping_copy_dropped_per_account(self, tmp_path: Path):
        empty = _savings([], ("$734.54", "$0.00", "$734.54"))
        first = _statement(tmp_path, _checking(), empty, name="a.pdf")
        second = _statement(tmp_path, name="b.pdf")

        selection, kept = select_coverage(SoFiDebitProvider(), [first, second])

        assert {t.source_file for t in kept} == {first}
        assert len(kept) == 8
        assert len(selection.adopted) == 2


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("Mar 5, 2030", date(2030, 3, 5)),
        ("Mar 05, 2030", date(2030, 3, 5)),
        ("Mar 31, 2030", date(2030, 3, 31)),
        ("Mar 1٥, 2030", date(2030, 3, 15)),
        ("Mar 5, ٢٠٣٠", date(2030, 3, 5)),
    ],
)
def test_reads_dates_as_strptime_does(text: str, day: date):
    assert _Reader(Path("s.pdf")).day(text) == day


@pytest.mark.parametrize(
    "text",
    ["Mar 0, 2030", "Mar 00, 2030", "Feb 30, 2030", "Mar ٥, 2030"],
)
def test_rejects_dates_strptime_rejects(text: str):
    with pytest.raises(ValueError, match=f"unreadable date {text!r}"):
        _Reader(Path("s.pdf")).day(text)
