from datetime import date, time
from decimal import Decimal
from email.header import Header
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.api import full_reconcile
from bean_sieve.core.metadata_keys import (
    ORIGINAL_AMOUNT,
    ORIGINAL_CURRENCY,
    STATEMENT_CYCLE,
)
from bean_sieve.providers import PROVIDERS, auto_detect_provider, get_provider
from bean_sieve.providers.banks.credit.icbc import ICBCCreditProvider
from tests.helpers import (
    DETAIL_HEADER,
    DETAIL_ROWS,
    DetailRow,
    detail_cells,
    put_rotated,
    select_coverage,
    write_detail_csv,
)

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

# (card, trans date, post date, type, merchant lines, amount, booked amount)
StatementRow = tuple[str, str, str, str, list[str], str, str]

ROWS: list[StatementRow] = [
    (
        "1111",
        "2030-05-02",
        "2030-05-03",
        "消费",
        ["payee-a"],
        "11.70/RMB",
        "11.70/RMB(支出)",
    ),
    (
        "1111",
        "2030-05-04",
        "2030-05-04",
        "消费",
        ["payee-b-long-", "name"],
        "1,234.50/RMB",
        "1,234.50/RMB(支出)",
    ),
    (
        "1111",
        "2030-05-06",
        "2030-05-06",
        "退货",
        ["payee-a"],
        "11.70/RMB",
        "11.70/RMB(存入)",
    ),
    (
        "1111",
        "2030-05-08",
        "2030-05-08",
        "跨行消费",
        ["shop-c"],
        "19.60/HKD",
        "17.30/RMB(支出)",
    ),
    (
        "1111",
        "2030-05-10",
        "2030-05-10",
        "分期付款",
        ["shop-d 第1/3期"],
        "31.20/RMB",
        "31.20/RMB(支出)",
    ),
    (
        "1111",
        "2030-05-12",
        "2030-05-12",
        "年费减免",
        ["年费减免"],
        "0.00/RMB",
        "0.00/RMB(存入)",
    ),
    (
        "1111",
        "2030-05-20",
        "2030-05-20",
        "信用卡还款",
        ["支付宝"],
        "500.00/RMB",
        "500.00/RMB(存入)",
    ),
]
CYCLE_TEXT = "账单周期 2030年5月1日—2030年5月31日"
# The balance summary prints each card's suffix followed by its balances.
BALANCES = ["0.00/RMB"] * 4
SUMMARY_HEADER = ["卡号后四位", "上期余额", "本期收入", "本期支出", "本期余额"]
# Booked rows of ROWS: income 11.70 + 500.00, expense 11.70 + 1,234.50 + 17.30 + 31.20.
SUMMARY: list[list[str]] = [
    ["---人民币(本位币)---"],
    ["1111", "-100.00/RMB", "511.70/RMB", "1,294.70/RMB", "-883.00/RMB"],
    ["合计", "-100.00/RMB", "511.70/RMB", "1,294.70/RMB", "-883.00/RMB"],
]


def write_reissue(
    path: Path,
    rows: list[StatementRow],
    cycle: str = CYCLE_TEXT,
    summary_cards: tuple[str, ...] = (),
    summary: list[list[str]] | None = None,
) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)

    def put(x: float, y: float, text: str, size: float = 6) -> None:
        page.insert_text((x, y), text, fontname="china-s", fontsize=size)

    put(60, 100, "2030-06-01 10:00:00 中国工商银行", 13)
    put(40, 200, cycle)
    put(40, 212, "---人民币(本位币)---")
    for i, card in enumerate(summary_cards):
        for x, text in zip([20, 120, 200, 280, 360], [card, *BALANCES], strict=True):
            put(x, 220 + i * 6, text)
    if summary is not None:
        for j, cells in enumerate([SUMMARY_HEADER, *summary]):
            for x, text in zip([20, 120, 200, 280, 360], cells, strict=False):
                put(x, 214 + j * 6, text)
    put(40, 250, "---主卡明细---")
    xs = [20, 55, 120, 185, 240, 360, 460]
    y = 260.0
    for card, trans, post, kind, merchant, amount, booked in rows:
        for x, text in zip(xs[:4], [card, trans, post, kind], strict=True):
            put(x, y, text)
        for i, line in enumerate(merchant):
            put(xs[4], y + i * 12, line)
        put(xs[5], y, amount)
        put(xs[6], y, booked)
        y += 12 * len(merchant) + 10
    put(40, 700, "信用卡对账单（补）", 13)
    doc.save(path)
    doc.close()
    return path


def write_statement_eml(
    path: Path,
    rows: list[StatementRow],
    cycle: str = CYCLE_TEXT,
    summary_cards: tuple[str, ...] = (),
    summary: list[list[str]] | None = None,
) -> Path:
    label, period = cycle.split(" ", 1)
    body = "\n".join(
        f"<tr><td>{card}</td><td>{t}</td><td>{p}</td><td>{k}</td>"
        f"<td>{'<br>'.join(m)}</td><td>{a}</td><td>{b}</td></tr>"
        for card, t, p, k, m, a, b in rows
    )
    summary_rows = "".join(
        f"<tr><td>{card}</td>{''.join(f'<td>{b}</td>' for b in BALANCES)}</tr>"
        for card in summary_cards
    )
    totals = ""
    if summary is not None:
        totals = (
            "<table>"
            + "".join(
                "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
                for cells in [SUMMARY_HEADER, *summary]
            )
            + "</table>"
        )
    html = (
        f"<html><body><table><tr><td>{label}</td><td>{period}</td></tr></table>"
        f"{totals}"
        f"<table><tr><td>---人民币(本位币)---</td></tr>{summary_rows}</table>"
        f"<table><tr><td>---主卡明细---</td></tr>{body}</table></body></html>"
    )
    subject = Header("中国工商银行客户对账单(ICBC Peony Card Bank Statement)", "utf-8")
    path.write_bytes(
        (
            f"Subject: {subject.encode()}\n"
            "MIME-Version: 1.0\n"
            'Content-Type: text/html; charset="utf-8"\n'
            "Content-Transfer-Encoding: 8bit\n\n"
        ).encode("ascii")
        + html.encode("utf-8")
    )
    return path


# (date, time, 借/贷, currency, amount, booked currency, booked amount,
#  balance, counterparty name, counterparty account, summary, place lines)
ExportRow = tuple[str, str, str, str, str, str, str, str, str, str, str, list[str]]

_EXPORT_COLUMNS = [
    ("入账日期", 790),
    ("交易卡号", 720),
    ("收支", 650),
    ("交易币种", 610),
    ("交易金额", 560),
    ("入账币种", 510),
    ("入账金额", 460),
    ("账户余额", 400),
    ("对方户名", 340),
    ("对方账号", 280),
    ("摘要", 220),
    ("交易场所", 160),
]


def write_export(
    path: Path,
    pages: list[list[ExportRow]],
    footer: str = "",
    period: str = "起止日期：2030-05-15 — 2030-06-30",
) -> Path:
    doc = pymupdf.open()
    for page_no, rows in enumerate(pages):
        page = doc.new_page(width=595, height=842)
        page.set_rotation(90)

        def put(x: float, y: float, text: str, page=page) -> None:
            put_rotated(page, x, y, text, 5)

        put(30, 400, "中国工商银行信用卡历史明细（电子版）")
        if period:
            put(55, 330, period)
        for label, y in _EXPORT_COLUMNS:
            if label == "收支":
                put(76, y, "收")
                put(83, y, "支")
            else:
                put(80, y, label)
        xs = [100.0]
        for row in rows[:-1]:
            xs.append(xs[-1] + 7 * max(2, len(row[-1])) + 4)
        # Column-major, so each cell stays its own extracted line.
        for x, row in zip(xs, rows, strict=True):
            put(x, 790, row[0])
            put(x + 7, 790, row[1])
        for x in xs:
            put(x + 3.5, 720, "6222000000001111")
        for col, (_, y) in enumerate(_EXPORT_COLUMNS[2:11], start=2):
            for x, row in zip(xs, rows, strict=True):
                if row[col]:
                    put(x + 3.5, y, row[col])
        for x, row in zip(xs, rows, strict=True):
            for i, line in enumerate(row[-1]):
                put(x + i * 7, 160, line)
        if footer and page_no == len(pages) - 1:
            put(xs[-1] + 22, 400, footer)
    doc.save(path)
    doc.close()
    return path


EXPORT_PAGE_1: list[ExportRow] = [
    (
        "2030-05-20",
        "08:00:00",
        "贷",
        "人民币",
        "500.00",
        "人民币",
        "500.00",
        "-11.70",
        "name-x",
        "6222****0000",
        "转帐",
        ["支付宝"],
    ),
    (
        "2030-06-02",
        "12:30:00",
        "借",
        "人民币",
        "42.60",
        "人民币",
        "42.60",
        "-50.00",
        "",
        "",
        "消费",
        ["payee-e-long-", "name"],
    ),
]
EXPORT_PAGE_2: list[ExportRow] = [
    (
        "2030-06-05",
        "09:00:00",
        "借",
        "港币",
        "19.60",
        "人民币",
        "17.30",
        "-68.00",
        "",
        "",
        "消费",
        ["shop-c"],
    ),
    (
        "2030-06-07",
        "10:00:00",
        "贷",
        "人民币",
        "42.60",
        "人民币",
        "42.60",
        "-28.00",
        "",
        "",
        "退货",
        ["payee-e"],
    ),
    # A reversal of an earlier charge: 借 with a negative amount.
    (
        "2030-06-09",
        "11:00:00",
        "借",
        "人民币",
        "-17.30",
        "人民币",
        "-17.30",
        "-10.70",
        "",
        "",
        "消费",
        ["shop-c"],
    ),
]


@pytest.fixture
def provider() -> ICBCCreditProvider:
    return ICBCCreditProvider()


class TestDetection:
    def test_registered(self):
        assert isinstance(get_provider("icbc_credit"), ICBCCreditProvider)
        assert ICBCCreditProvider.per_card_statement is True

    def test_detects_every_source(self, tmp_path):
        files = [
            write_reissue(tmp_path / "a.pdf", ROWS),
            write_statement_eml(tmp_path / "b.eml", ROWS),
            write_export(tmp_path / "c.pdf", [EXPORT_PAGE_1]),
        ]
        for path in files:
            detected = auto_detect_provider(path)
            assert detected is not None
            assert detected.provider_id == "icbc_credit"

    def test_example_statements_detect_as_their_own_provider(self):
        """No other example PDF or eml is claimed by icbc_credit, nor the reverse."""
        for path in sorted(EXAMPLES.glob("*/*")):
            if path.suffix.lower() not in (".pdf", ".eml"):
                continue
            detected = auto_detect_provider(path)
            assert detected is not None, path
            assert detected.provider_id == path.parent.name, path


class TestReissue:
    def test_rows(self, provider, tmp_path):
        txns = provider.parse(write_reissue(tmp_path / "r.pdf", ROWS))
        assert [(t.date, t.amount, t.description) for t in txns] == [
            (date(2030, 5, 2), Decimal("11.70"), "消费 payee-a"),
            (date(2030, 5, 4), Decimal("1234.50"), "消费 payee-b-long-name"),
            (date(2030, 5, 6), Decimal("-11.70"), "退货 payee-a"),
            (date(2030, 5, 8), Decimal("17.30"), "跨行消费 shop-c"),
            (date(2030, 5, 10), Decimal("31.20"), "分期付款 shop-d 第1/3期"),
            (date(2030, 5, 20), Decimal("-500.00"), "信用卡还款 支付宝"),
        ]
        first = txns[0]
        assert first.post_date == date(2030, 5, 3)
        assert first.card_last4 == "1111"
        assert first.currency == "CNY"
        assert first.metadata["transaction_type"] == "消费"

    def test_foreign_currency_keeps_original(self, provider, tmp_path):
        txns = provider.parse(write_reissue(tmp_path / "r.pdf", ROWS))
        fx = next(t for t in txns if t.description.startswith("跨行消费"))
        assert fx.metadata[ORIGINAL_AMOUNT] == Decimal("19.60")
        assert fx.metadata[ORIGINAL_CURRENCY] == "HKD"
        assert ORIGINAL_AMOUNT not in txns[0].metadata

    def test_cycle_and_period(self, provider, tmp_path):
        delayed: StatementRow = (
            "1111",
            "2030-04-29",
            "2030-05-01",
            "消费",
            ["payee-z"],
            "4.60/RMB",
            "4.60/RMB(支出)",
        )
        txns = provider.parse(write_reissue(tmp_path / "r.pdf", [delayed, *ROWS]))
        cycle = (date(2030, 5, 1), date(2030, 5, 31))
        assert all(t.metadata[STATEMENT_CYCLE] == cycle for t in txns)
        assert all(t.statement_period == cycle for t in txns)

    def test_no_rows(self, provider, tmp_path):
        assert provider.parse(write_reissue(tmp_path / "r.pdf", [])) == []

    def test_wrapped_lines_keep_a_space_only_between_latin_letters(
        self, provider, tmp_path
    ):
        def row(merchant: list[str]) -> StatementRow:
            return (
                "0001",
                "2030-05-02",
                "2030-05-02",
                "消费",
                merchant,
                "70.00/RMB",
                "70.00/RMB(支出)",
            )

        merchants = [
            ["shop-e", "branch-f"],
            ["商户甲乙", "丙丁"],
            ["shop-g", "分店"],
            ["商户（甲", "）乙"],
            ["shop-h-", "name"],
            ["shop-n-12", "34"],
        ]
        txns = provider.parse(
            write_reissue(tmp_path / "r.pdf", [row(m) for m in merchants])
        )
        assert [t.description for t in txns] == [
            "消费 shop-e branch-f",
            "消费 商户甲乙丙丁",
            "消费 shop-g分店",
            "消费 商户（甲）乙",
            "消费 shop-h-name",
            "消费 shop-n-1234",
        ]


class TestStatementEml:
    def test_same_transactions_as_reissue(self, provider, tmp_path):
        def fields(path: Path):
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
                for t in provider.parse(path)
            ]

        eml = fields(write_statement_eml(tmp_path / "s.eml", ROWS))
        assert len(eml) == 6
        assert eml == fields(write_reissue(tmp_path / "r.pdf", ROWS))


class TestExport:
    def test_rows_across_pages(self, provider, tmp_path):
        path = write_export(
            tmp_path / "e.pdf",
            [EXPORT_PAGE_1, EXPORT_PAGE_2],
            footer="支出合计：58.00",
        )
        txns = provider.parse(path)
        assert [(t.date, t.time, t.amount, t.description) for t in txns] == [
            (date(2030, 5, 20), time(8, 0), Decimal("-500.00"), "转帐 支付宝"),
            (
                date(2030, 6, 2),
                time(12, 30),
                Decimal("42.60"),
                "消费 payee-e-long-name",
            ),
            (date(2030, 6, 5), time(9, 0), Decimal("17.30"), "消费 shop-c"),
            (date(2030, 6, 7), time(10, 0), Decimal("-42.60"), "退货 payee-e"),
            (date(2030, 6, 9), time(11, 0), Decimal("-17.30"), "消费 shop-c"),
        ]
        assert {t.card_last4 for t in txns} == {"1111"}
        assert all(t.post_date is None for t in txns)
        repayment = txns[0]
        assert repayment.metadata["summary"] == "转帐"
        assert repayment.metadata["counterparty_name"] == "name-x"
        assert repayment.metadata["counterparty_account"] == "6222****0000"
        assert repayment.metadata["balance"] == Decimal("-11.70")
        assert txns[2].metadata[ORIGINAL_AMOUNT] == Decimal("19.60")
        assert txns[2].metadata[ORIGINAL_CURRENCY] == "HKD"
        assert all(
            t.metadata[STATEMENT_CYCLE] == (date(2030, 5, 15), date(2030, 6, 30))
            for t in txns
        )


class TestExportEdges:
    def test_wrapped_place_keeps_a_space_between_latin_letters(
        self, provider, tmp_path
    ):
        row: ExportRow = (
            "2030-06-02",
            "12:30:00",
            "借",
            "人民币",
            "70.00",
            "人民币",
            "70.00",
            "-70.00",
            "",
            "",
            "消费",
            ["payee-k", "loc-m"],
        )
        [txn] = provider.parse(write_export(tmp_path / "e.pdf", [[row]]))
        assert txn.description == "消费 payee-k loc-m"

    def test_without_range_warns_and_covers_nothing(self, provider, tmp_path, caplog):
        path = write_export(tmp_path / "e.pdf", [EXPORT_PAGE_1], period="")
        with caplog.at_level("WARNING"):
            txns = provider.parse(path)
        assert len(txns) == 2
        assert provider.coverage(path, txns) == []
        assert "起止日期" in caplog.text

    def test_unreadable_original_amount_is_not_stored(self, provider, tmp_path):
        row: ExportRow = (
            "2030-06-05",
            "09:00:00",
            "借",
            "港币",
            "-",
            "人民币",
            "17.30",
            "-68.00",
            "",
            "",
            "消费",
            ["shop-c"],
        )
        [txn] = provider.parse(write_export(tmp_path / "e.pdf", [[row]]))
        assert ORIGINAL_AMOUNT not in txn.metadata
        assert ORIGINAL_CURRENCY not in txn.metadata


class TestCoverage:
    def test_sources(self, provider, tmp_path):
        files = {
            "statement": write_statement_eml(tmp_path / "s.eml", ROWS),
            "reissue": write_reissue(tmp_path / "r.pdf", ROWS),
            "export": write_export(tmp_path / "e.pdf", [EXPORT_PAGE_1]),
        }
        for source, path in files.items():
            [cov] = provider.coverage(path, provider.parse(path))
            assert (cov.account, cov.source, cov.clip) == (
                "1111",
                source,
                source == "export",
            )
        [cov] = provider.coverage(files["reissue"], provider.parse(files["reissue"]))
        assert (cov.start, cov.end, len(cov.rows)) == (
            date(2030, 5, 1),
            date(2030, 5, 31),
            6,
        )

    def test_card_with_only_zero_rows_is_covered(self, provider, tmp_path):
        rows: list[StatementRow] = [
            (
                "0001",
                "2030-05-02",
                "2030-05-02",
                "消费",
                ["payee-a"],
                "70.00/RMB",
                "70.00/RMB(支出)",
            ),
            (
                "1234",
                "2030-05-12",
                "2030-05-12",
                "年费减免",
                ["年费减免"],
                "0.00/RMB",
                "0.00/RMB(存入)",
            ),
        ]
        path = write_reissue(tmp_path / "r.pdf", rows)
        txns = provider.parse(path)
        assert [t.card_last4 for t in txns] == ["0001"]
        covs = {c.account: c for c in provider.coverage(path, txns)}
        assert sorted(covs) == ["0001", "1234"]
        assert covs["1234"].rows == []
        assert covs["0001"].rows == txns
        for cov in covs.values():
            assert (cov.start, cov.end) == (date(2030, 5, 1), date(2030, 5, 31))
            assert (cov.source, cov.itemized, cov.clip) == ("reissue", True, False)

    @pytest.mark.parametrize("writer", [write_reissue, write_statement_eml])
    def test_quiet_statement_covers_its_summary_cards(self, provider, tmp_path, writer):
        name = "q.pdf" if writer is write_reissue else "q.eml"
        path = writer(tmp_path / name, [], summary_cards=("1234",))
        assert provider.parse(path) == []
        [cov] = provider.coverage(path, [])
        assert (cov.account, cov.start, cov.end, cov.rows, cov.itemized) == (
            "1234",
            date(2030, 5, 1),
            date(2030, 5, 31),
            [],
            True,
        )

    def test_wrapped_merchant_ending_in_digits_names_no_card(self, provider, tmp_path):
        row: StatementRow = (
            "0001",
            "2030-05-02",
            "2030-05-02",
            "消费",
            ["shop-n", "5678"],
            "70.00/RMB",
            "70.00/RMB(支出)",
        )
        quiet = write_reissue(tmp_path / "a.pdf", [row], summary_cards=("0001",))
        covs = provider.coverage(quiet, provider.parse(quiet))
        assert [c.account for c in covs] == ["0001"]

        other: StatementRow = (
            "5678",
            "2030-05-03",
            "2030-05-03",
            "消费",
            ["payee-a"],
            "70.00/RMB",
            "70.00/RMB(支出)",
        )
        real = write_reissue(tmp_path / "b.pdf", [other])
        _, kept = select_coverage(provider, [quiet, real])
        assert [t.card_last4 for t in kept if t.source_file == real] == ["5678"]

    def test_quiet_statement_clips_the_export_in_its_cycle(self, provider, tmp_path):
        quiet = write_reissue(tmp_path / "q.pdf", [], summary_cards=("1111",))
        export = write_export(tmp_path / "e.pdf", [EXPORT_PAGE_1, EXPORT_PAGE_2])
        _, kept = select_coverage(provider, [quiet, export])
        # Every export row in the May cycle is dropped; the June rows stay.
        assert [t.date for t in kept] == [
            date(2030, 6, 2),
            date(2030, 6, 5),
            date(2030, 6, 7),
            date(2030, 6, 9),
        ]

    def test_coverage_before_parse_names_the_file(self, provider, tmp_path):
        path = write_reissue(tmp_path / "r.pdf", ROWS)
        with pytest.raises(RuntimeError, match="r.pdf"):
            provider.coverage(path, [])

    def test_without_cycle_covers_nothing(self, provider, tmp_path):
        path = write_reissue(
            tmp_path / "r.pdf", ROWS, cycle="", summary_cards=("1234",)
        )
        assert provider.coverage(path, provider.parse(path)) == []

    @pytest.mark.parametrize("reverse", [False, True])
    def test_statement_outranks_reissue_and_export_fills_the_rest(
        self, provider, tmp_path, reverse
    ):
        paths = [
            write_reissue(tmp_path / "r.pdf", ROWS),
            write_export(tmp_path / "e.pdf", [EXPORT_PAGE_1, EXPORT_PAGE_2]),
            write_statement_eml(tmp_path / "s.eml", ROWS),
        ]
        if reverse:
            paths.reverse()
        _, kept = select_coverage(provider, paths)
        by_file = {
            path.name: sum(t.source_file == path for t in kept) for path in paths
        }
        # The export's May row is inside the statement cycle; its June rows stay.
        assert by_file == {"s.eml": 6, "r.pdf": 0, "e.pdf": 4}


def write_detail_txt(
    path: Path, rows: list[DetailRow] = DETAIL_ROWS, card: str = "1111"
) -> Path:
    def line(cells: list[str]) -> str:
        return "    " + "".join(f"^{cell:<20}" for cell in cells)

    lines = [
        "明细查询文件下载",
        "",
        f"    卡号: 6222****{card}    卡别名: ",
        "",
        "    子账户类别: 0",
        "",
        line(DETAIL_HEADER),
        *(line(detail_cells(row)) for row in reversed(rows)),
        " ",
        f"     #合计金额{' ' * 40}^1,000.00   ^1,000.00   ^1,000.00   ^1,000.00   ",
    ]
    path.write_bytes("\r\n".join(lines).encode("utf-8"))
    return path


DETAIL_WRITERS = {".csv": write_detail_csv, ".txt": write_detail_txt}


@pytest.fixture(params=sorted(DETAIL_WRITERS))
def detail_file(request, tmp_path) -> Path:
    suffix = request.param
    return DETAIL_WRITERS[suffix](tmp_path / f"hisdetail123{suffix}")


class TestDetailDownload:
    @pytest.mark.parametrize("name", ["hisdetail123", "export-a"])
    @pytest.mark.parametrize("suffix", sorted(DETAIL_WRITERS))
    def test_only_icbc_credit_claims_it(self, tmp_path, name, suffix):
        path = DETAIL_WRITERS[suffix](tmp_path / f"{name}{suffix}")
        claimed = [pid for pid, cls in PROVIDERS.items() if cls.can_handle(path)]
        assert claimed == ["icbc_credit"]
        detected = auto_detect_provider(path)
        assert detected is not None
        assert detected.provider_id == "icbc_credit"

    def test_csv_and_txt_read_the_same(self, tmp_path):
        def fields(path: Path):
            return [
                t.model_dump(exclude={"source_file"})
                for t in ICBCCreditProvider().parse(path)
            ]

        csv_rows = fields(write_detail_csv(tmp_path / "a.csv"))
        assert len(csv_rows) == 7
        assert csv_rows == fields(write_detail_txt(tmp_path / "a.txt"))

    def test_rows_in_booking_order(self, provider, detail_file):
        txns = provider.parse(detail_file)
        assert [(t.date, t.post_date, t.amount, t.description) for t in txns] == [
            (date(2030, 7, 1), date(2030, 7, 1), Decimal("100.00"), "消费 payee-b"),
            (date(2030, 7, 3), date(2030, 7, 5), Decimal("120.00"), "消费 payee-a"),
            (date(2030, 7, 5), date(2030, 7, 5), Decimal("-20.00"), "退款 payee-a"),
            (
                date(2030, 7, 5),
                date(2030, 7, 5),
                Decimal("200.00"),
                "白金卡年费 loc-fee",
            ),
            (
                date(2030, 7, 5),
                date(2030, 7, 6),
                Decimal("80.00"),
                "跨行消费 overseas-shop-c",
            ),
            (
                date(2030, 7, 6),
                date(2030, 7, 6),
                Decimal("-200.00"),
                "年费及工本费 loc-fee",
            ),
            (
                date(2030, 7, 10),
                date(2030, 7, 10),
                Decimal("-250.00"),
                "信用卡还款 手机银行",
            ),
        ]
        assert {(t.card_last4, t.currency, t.time) for t in txns} == {
            ("1111", "CNY", None)
        }

    def test_metadata(self, provider, detail_file):
        txns = provider.parse(detail_file)
        assert [t.metadata["balance"] for t in txns] == [
            Decimal(b)
            for b in ("-100.00", "-220.00", "-200.00", "-400.00", "-480.00")
            + ("-280.00", "-30.00")
        ]
        repayment = txns[-1]
        assert repayment.metadata["summary"] == "信用卡还款"
        assert repayment.metadata["counterparty_name"] == "name-x"
        assert repayment.metadata["counterparty_account"] == "6222****0000"
        assert "counterparty_name" not in txns[0].metadata
        fx = txns[4]
        assert fx.metadata[ORIGINAL_AMOUNT] == Decimal("88.00")
        assert fx.metadata[ORIGINAL_CURRENCY] == "HKD"
        assert all(ORIGINAL_AMOUNT not in t.metadata for t in txns if t is not fx)

    def test_zero_row_is_dropped_but_bounds_the_period(self, provider, detail_file):
        txns = provider.parse(detail_file)
        assert all(t.amount for t in txns)
        span = (date(2030, 7, 1), date(2030, 7, 12))
        assert all(t.statement_period == span for t in txns)
        assert all(t.metadata[STATEMENT_CYCLE] == span for t in txns)
        [cov] = provider.coverage(detail_file, txns)
        assert (cov.account, cov.start, cov.end, cov.source, cov.clip) == (
            "1111",
            *span,
            "export",
            True,
        )
        assert cov.rows == txns

    def test_thousands_commas(self, provider, tmp_path):
        row: DetailRow = ("2030-07-01", "2030-07-01", "消费", "payee-b", "", "1,200.00", "人民币", "", "1,200.00", "人民币", "-1,200.00", "", "")  # fmt: skip
        for suffix, writer in DETAIL_WRITERS.items():
            [txn] = provider.parse(writer(tmp_path / f"t{suffix}", [row]))
            assert txn.amount == Decimal("1200.00")
            assert txn.metadata["balance"] == Decimal("-1200.00")

    def test_without_rows_warns_and_covers_nothing(
        self, provider, detail_file, tmp_path, caplog
    ):
        path = DETAIL_WRITERS[detail_file.suffix](
            tmp_path / f"e{detail_file.suffix}", []
        )
        with caplog.at_level("WARNING"):
            assert provider.parse(path) == []
        assert provider.coverage(path, []) == []
        assert "记账日期" in caplog.text

    def test_debit_layout_names_the_file(self, provider, tmp_path):
        path = tmp_path / "hisdetail123.csv"
        path.write_text(
            "明细查询文件下载\n\n卡号: 6222****1111\n\n子账户序号: 00000\n\n"
            "交易日期,摘要,交易详情,交易场所,交易国家或地区简称,钞/汇,交易金额(收入),"
            "交易金额(支出),交易币种,记账金额(收入),记账金额(支出),记账币种,余额,"
            "对方户名,对方账户\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="hisdetail123.csv"):
            provider.parse(path)


LEDGER = """option "operating_currency" "CNY"
2030-01-01 open Liabilities:CreditCard:ICBC:1111 CNY
"""


def _reconcile(tmp_path: Path, paths: list[Path]):
    config = tmp_path / "bean-sieve.yaml"
    config.write_text(
        "providers:\n  icbc_credit:\n    balance: true\n    accounts:\n"
        '      "1111": Liabilities:CreditCard:ICBC:1111\n',
        encoding="utf-8",
    )
    ledger = tmp_path / "ledger.bean"
    ledger.write_text(LEDGER, encoding="utf-8")
    output = tmp_path / "pending.bean"
    result = full_reconcile(
        statement_paths=paths,
        ledger_path=ledger,
        config_path=config,
        output_path=output,
    )
    return result, output.read_text(encoding="utf-8")


class TestDetailReconcile:
    def test_balance_directive_follows_the_last_booked_row(self, tmp_path):
        _, output = _reconcile(tmp_path, [write_detail_csv(tmp_path / "d.csv")])
        # The 0.00 row booked on 07-12 still ends the period.
        assert output.endswith(
            "\n2030-07-13 balance Liabilities:CreditCard:ICBC:1111  -30.00 CNY\n"
        )

    @pytest.mark.parametrize("reverse", [False, True])
    def test_mailed_statement_wins_its_cycle(self, tmp_path, reverse):
        in_cycle: list[StatementRow] = [
            ("1111", "2030-07-01", "2030-07-01", "消费", ["payee-b"], "100.00/RMB", "100.00/RMB(支出)"),
            ("1111", "2030-07-03", "2030-07-05", "消费", ["payee-a"], "120.00/RMB", "120.00/RMB(支出)"),
            ("1111", "2030-07-05", "2030-07-05", "退款", ["payee-a"], "20.00/RMB", "20.00/RMB(存入)"),
            ("1111", "2030-07-05", "2030-07-05", "白金卡年费", ["loc-fee"], "200.00/RMB", "200.00/RMB(支出)"),
        ]  # fmt: skip
        statement = write_statement_eml(
            tmp_path / "s.eml", in_cycle, cycle="账单周期 2030年6月6日—2030年7月5日"
        )
        download = write_detail_csv(tmp_path / "d.csv")
        paths = [statement, download]
        if reverse:
            paths.reverse()
        result, output = _reconcile(tmp_path, paths)

        missing = result.match_result.missing
        assert sorted((t.source_file.name, t.post_date) for t in missing) == [
            ("d.csv", date(2030, 7, 6)),
            ("d.csv", date(2030, 7, 6)),
            ("d.csv", date(2030, 7, 10)),
            *[("s.eml", date(2030, 7, d)) for d in (1, 5, 5, 5)],
        ]
        assert result.coverage is not None
        [drop] = result.coverage.drops
        assert drop.entry.path == download
        assert len(drop.rows) == 4
        assert output.endswith(
            "\n2030-07-13 balance Liabilities:CreditCard:ICBC:1111  -30.00 CNY\n"
        )


WRITERS = {"reissue": write_reissue, "eml": write_statement_eml}


@pytest.fixture(params=sorted(WRITERS))
def write_statement(request):
    def write(tmp_path: Path, rows, **kwargs) -> Path:
        suffix = "pdf" if request.param == "reissue" else "eml"
        return WRITERS[request.param](tmp_path / f"s.{suffix}", rows, **kwargs)

    return write


class TestSummaryCheck:
    def test_balanced_statement_parses(self, provider, tmp_path, write_statement):
        path = write_statement(tmp_path, ROWS, summary=SUMMARY)
        assert len(provider.parse(path)) == 6

    def test_no_summary_warns_and_is_not_checked(
        self, provider, tmp_path, write_statement, caplog
    ):
        path = write_statement(tmp_path, ROWS)
        with caplog.at_level("WARNING"):
            assert len(provider.parse(path)) == 6
        assert "icbc_credit found no 本期交易汇总" in caplog.text
        assert str(path) in caplog.text

    def test_history_export_does_not_warn(self, provider, tmp_path, caplog):
        path = write_export(
            tmp_path / "e.pdf",
            [EXPORT_PAGE_1, EXPORT_PAGE_2],
            footer="支出合计：58.00",
        )
        with caplog.at_level("WARNING"):
            assert len(provider.parse(path)) == 5
        assert caplog.text == ""

    def test_dropped_row_raises(self, provider, tmp_path, write_statement):
        path = write_statement(tmp_path, ROWS[:2] + ROWS[3:], summary=SUMMARY)
        with pytest.raises(ValueError, match=r"1111 CNY.*本期收入"):
            provider.parse(path)

    def test_dropped_expense_raises(self, provider, tmp_path, write_statement):
        path = write_statement(tmp_path, ROWS[:1] + ROWS[2:], summary=SUMMARY)
        with pytest.raises(ValueError, match=r"1111 CNY.*本期支出"):
            provider.parse(path)

    def test_unbalanced_summary_raises(self, provider, tmp_path, write_statement):
        broken = [SUMMARY[0], [*SUMMARY[1][:4], "-882.00/RMB"], SUMMARY[2]]
        path = write_statement(tmp_path, ROWS, summary=broken)
        with pytest.raises(ValueError, match=r"1111 CNY.*本期余额"):
            provider.parse(path)

    def test_unreadable_summary_raises(self, provider, tmp_path, write_statement):
        broken = [SUMMARY[0], ["1111", "-100.00/RMB", "oops", "1.00/RMB", "0.00/RMB"]]
        path = write_statement(tmp_path, ROWS, summary=broken)
        with pytest.raises(ValueError, match="本期交易汇总"):
            provider.parse(path)

    def test_error_names_no_amounts(self, provider, tmp_path, write_statement):
        path = write_statement(tmp_path, ROWS[1:], summary=SUMMARY)
        with pytest.raises(ValueError) as error:
            provider.parse(path)
        assert not any(ch.isdigit() for ch in str(error.value).replace("1111", ""))

    def test_cards_share_a_currency_total(self, provider, tmp_path, write_statement):
        # A linked card's rows count toward the account's summary rows.
        other = [("2222", *row[1:]) for row in ROWS[:2]]
        rows = [*other, *ROWS[2:]]
        two_cards = [
            SUMMARY[0],
            ["1111", "-100.00/RMB", "511.70/RMB", "0.00/RMB", "411.70/RMB"],
            ["2222", "0.00/RMB", "0.00/RMB", "1,294.70/RMB", "-1,294.70/RMB"],
        ]
        path = write_statement(tmp_path, rows, summary=two_cards)
        assert len(provider.parse(path)) == 6

    def test_rows_after_page_furniture_are_read(
        self, provider, tmp_path, write_statement
    ):
        """A page footer and an undashed currency label sit between the rows."""
        other = [("2222", *row[1:]) for row in ROWS[:2]]
        rows = [*other, *ROWS[2:]]
        split = [
            SUMMARY[0],
            ["1111", "-100.00/RMB", "511.70/RMB", "0.00/RMB", "411.70/RMB"],
            ["第 1 页 / 共 2 页"],
            ["人民币(本位币)"],
            ["2222", "0.00/RMB", "0.00/RMB", "1,294.70/RMB", "-1,294.70/RMB"],
        ]
        path = write_statement(tmp_path, rows, summary=split)
        assert len(provider.parse(path)) == 6
