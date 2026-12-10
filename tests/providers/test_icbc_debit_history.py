from collections.abc import Sequence
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.api import full_reconcile
from bean_sieve.providers import auto_detect_provider
from bean_sieve.providers.banks.credit.icbc import ICBCCreditProvider
from bean_sieve.providers.banks.debit.icbc import ICBCDebitProvider
from tests.helpers import select_coverage
from tests.providers.test_icbc import create_icbc_csv

EXAMPLES = Path(__file__).parents[2] / "examples"

# Column label and the y its cells centre on.
COLUMNS = {
    "交易日期": 733.4,
    "账号": 669.9,
    "储种": 614.6,
    "序号": 582.1,
    "币种": 549.5,
    "钞汇": 521.1,
    "摘要": 488.5,
    "地区": 451.9,
    "收入/支出金额": 391.75,
    "余额": 303.8,
    "对方户名": 231.5,
    "对方账号": 163.9,
    "渠道": 104.5,
}

Row = dict[str, tuple[list[str], float]]


def row(
    stamp: str,
    summary: str,
    amount: str,
    balance: str,
    payee: str = "（空）",
    account: str = "（空）",
    channel: str = "其他",
    *,
    payee_size: float = 6.5,
    **overrides: str,
) -> Row:
    """One table row; "|" marks where a cell wraps onto its next line."""
    cells = {
        "交易日期": stamp.replace(" ", "|"),
        "账号": "6222000000000000101",
        "储种": "活期",
        "序号": "00000",
        "币种": "人民币",
        "钞汇": "钞",
        "摘要": summary,
        "地区": "9917",
        "收入/支出金额": amount,
        "余额": balance,
        "对方户名": payee,
        "对方账号": account,
        "渠道": channel,
        **overrides,
    }
    sizes = {"账号": 4.0, "对方账号": 4.0, "对方户名": payee_size}
    return {
        label: (text.split("|") if text else [], sizes.get(label, 7.0))
        for label, text in cells.items()
    }


PAGE_1 = [
    row("2030-05-02 08:15:00", "开户", "+0.00", "0.00", channel="柜面"),
    row(
        "2030-05-03 10:20:31",
        "他行汇入",
        "+1,630.00",
        "1,630.00",
        "payer-a",
        "6222****0011",
    ),  # fmt: skip
    row(
        "2030-05-06 12:01:02",
        "消费",
        "-52.70",
        "1,577.30",
        "示例商户甲乙丙丁|戊",
        "3100****0031",
        "快捷支付",
    ),  # fmt: skip
    row(
        "2030-05-09 19:30:45",
        "微信零钱提|现",
        "+247.00",
        "1,824.30",
        "示例支付科技服务有限责任公司",
        "3100****0037",
        "快捷支付",
        payee_size=2.9,
    ),  # fmt: skip
]
PAGE_2 = [
    row(
        "2030-05-12 07:07:07",
        "小额费",
        "-3.00",
        "1,821.30",
        channel="中间业务后|台方式",
    ),  # fmt: skip
    row(
        "2030-05-20 23:59:58",
        "利息",
        "+143.70",
        "1,965.00",
        "示例银行",
        "6222000000000000044",
        "批量业务",
    ),  # fmt: skip
    row(
        "2030-05-25 14:00:00",
        "跨行汇款",
        "-905.00",
        "1,060.00",
        "holder-a",
        "6222000000000000055",
        "手机银行",
    ),  # fmt: skip
]


def write_history(
    path: Path,
    pages: list[list[Row]],
    *,
    card: str = "卡号 6222000000000001234",
    period: str = "起止日期：2030-05-01 — 2030-05-31",
    header: dict[int, dict[str, str | None]] | None = None,
    footer: dict[int, dict[str, str | None]] | None = None,
    label_x: dict[str, float | None] | None = None,
    extra: Sequence[tuple[int, float, float, str]] = (),
) -> Path:
    """Write a rotated history PDF like the bank's.

    ``header`` and ``footer`` replace (or, with None, omit) a page's title,
    card and range lines or its footer items; ``label_x`` moves (or, with
    None, omits) a header label; ``extra`` adds (page, x, y, text) cells.
    """
    doc = fitz.open()
    for number, rows in enumerate(pages, start=1):
        page = doc.new_page(width=595, height=842)
        page.set_rotation(90)

        def put(x: float, y: float, text: str, size: float = 7, page=page) -> None:
            # Centred on y; china-s advances every character by one em.
            page.insert_text(
                (x, y + len(text) * size / 2),
                text,
                fontname="china-s",
                fontsize=size,
                rotate=90,
            )

        top = {
            "title": "中国工商银行借记账户历史明细（电子版）",
            "card": card,
            "range": period,
            **(header or {}).get(number, {}),
        }
        for key, (y, size) in {
            "title": (421.0, 16),
            "card": (683.8, 12),
            "range": (303.5, 12),
        }.items():
            if top[key]:
                put(10.2 if key == "title" else 33.7, y, top[key], size)
        put(33.7, 552.1, "户名：holder-a", 12)
        for label, y in COLUMNS.items():
            if (lx := (label_x or {}).get(label, 57.0)) is not None:
                put(lx, y, label)

        xs = [71.5 + 18 * i for i in range(len(rows))]
        # Column-major writes keep each cell its own span.
        for label, y in COLUMNS.items():
            for x, cells in zip(xs, rows, strict=True):
                lines, size = cells[label]
                if len(lines) == 1:
                    put(x + 3.5, y, lines[0], size)
                else:
                    for i, line in enumerate(lines):
                        put(x + 7 * i, y, line, size)

        amounts = [
            Decimal(cells["收入/支出金额"][0][0].replace(",", "")) for cells in rows
        ]
        items = {
            "expense": f"本页支出算术合计：{-sum(a for a in amounts if a < 0):,.2f}",
            "income": f"本页收入算术合计：{sum(a for a in amounts if a > 0):,.2f}",
            "ordered": "下单时间：2030-06-01 08:00:00",
            "count": f"本页交易笔数：{len(rows)}",
            "page": f"第 {number} 页",
            "pages": f"共 {len(pages)} 页",
            **(footer or {}).get(number, {}),
        }
        x = (xs[-1] if xs else 53.5) + 22.5
        places = {
            "expense": (x, 710.3),
            "income": (x, 407.2),
            "ordered": (x, 137.0),
            "count": (x + 14, 729.6),
            "page": (x + 14, 98.5),
            "pages": (x + 14, 142.3),
        }
        for key, text in items.items():
            if text:
                put(*places[key], text)
        for on_page, ex, ey, text in extra:
            if on_page == number:
                put(ex, ey, text)
        pivot = fitz.Point(300, 300)
        page.insert_text(
            pivot,
            "中国工商银行 87654321 2030-06-01 08:00:00 0123456789AB",
            fontname="china-s",
            fontsize=20,
            morph=(pivot, fitz.Matrix(120)),
        )
    doc.save(path)
    doc.close()
    return path


@pytest.fixture
def provider() -> ICBCDebitProvider:
    return ICBCDebitProvider()


@pytest.fixture
def history(tmp_path: Path) -> Path:
    return write_history(tmp_path / "history.pdf", [PAGE_1, PAGE_2])


class TestDetection:
    def test_history_pdf_is_icbc_debit(self, history):
        assert ICBCDebitProvider.can_handle(history)
        assert not ICBCCreditProvider.can_handle(history)
        detected = auto_detect_provider(history)
        assert detected is not None
        assert detected.provider_id == "icbc_debit"

    def test_credit_history_pdf_is_not_claimed(self):
        path = EXAMPLES / "icbc_credit" / "中国工商银行信用卡历史明细.pdf"
        assert not ICBCDebitProvider.can_handle(path)

    def test_example_statements_detect_as_icbc_debit(self):
        for path in (EXAMPLES / "icbc_debit").iterdir():
            if path.suffix in (".csv", ".pdf"):
                detected = auto_detect_provider(path)
                assert detected is not None
                assert detected.provider_id == "icbc_debit", path


class TestParse:
    def test_rows(self, provider, history):
        transactions = provider.parse(history)
        assert [
            (
                t.date,
                t.time,
                t.amount,
                t.currency,
                t.description,
                t.payee,
                t.metadata.get("balance"),
                t.metadata.get("counterparty_account"),
                t.metadata.get("channel"),
            )
            for t in transactions
        ] == [
            (date(2030, 5, 3), time(10, 20, 31), Decimal("-1630.00"), "CNY", "他行汇入", "payer-a", "1630.00", "6222****0011", "其他"),
            (date(2030, 5, 6), time(12, 1, 2), Decimal("52.70"), "CNY", "消费", "示例商户甲乙丙丁戊", "1577.30", "3100****0031", "快捷支付"),
            (date(2030, 5, 9), time(19, 30, 45), Decimal("-247.00"), "CNY", "微信零钱提现", "示例支付科技服务有限责任公司", "1824.30", "3100****0037", "快捷支付"),
            (date(2030, 5, 12), time(7, 7, 7), Decimal("3.00"), "CNY", "小额费", None, "1821.30", None, "中间业务后台方式"),
            (date(2030, 5, 20), time(23, 59, 58), Decimal("-143.70"), "CNY", "利息", "示例银行", "1965.00", "6222000000000000044", "批量业务"),
            (date(2030, 5, 25), time(14, 0, 0), Decimal("905.00"), "CNY", "跨行汇款", "holder-a", "1060.00", "6222000000000000055", "手机银行"),
        ]  # fmt: skip

    def test_card_source_line_and_period(self, provider, history):
        transactions = provider.parse(history)
        assert {t.card_last4 for t in transactions} == {"1234"}
        assert {t.provider for t in transactions} == {"icbc_debit"}
        # The dropped 0.00 opening row keeps its place in the count.
        assert [t.source_line for t in transactions] == [2, 3, 4, 5, 6, 7]
        assert {t.statement_period for t in transactions} == {
            (date(2030, 5, 1), date(2030, 5, 31))
        }
        assert transactions[0].metadata["summary"] == "他行汇入"

    def test_matches_the_download_row_for_row(self, provider, tmp_path):
        pdf = write_history(
            tmp_path / "h.pdf",
            [
                [
                    row(
                        "2030-05-06 12:01:02",
                        "消费",
                        "-52.70",
                        "47.30",
                        "payee-a",
                        "3100****0031",
                    )
                ]
            ],  # fmt: skip
        )
        csv = create_icbc_csv(
            tmp_path,
            [
                {
                    "date": "2030-05-06",
                    "summary": "消费",
                    "expense": "52.70",
                    "counterparty": "payee-a",
                    "counter_account": "3100****0031",
                }
            ],
            card_suffix="1234",
        )

        def fields(path: Path):
            [txn] = provider.parse(path)
            return (
                txn.date,
                txn.amount,
                txn.currency,
                txn.description,
                txn.payee,
                txn.card_last4,
                txn.metadata["summary"],
                txn.metadata["counterparty_account"],
            )

        assert fields(pdf) == fields(csv)

    def test_zero_rows_are_dropped_but_the_range_stays(self, provider, tmp_path):
        path = write_history(
            tmp_path / "h.pdf",
            [[row("2030-05-02 08:15:00", "开户", "+0.00", "0.00", channel="柜面")]],
        )
        assert provider.parse(path) == []
        [cov] = provider.coverage(path, [])
        assert (cov.account, cov.start, cov.end) == (
            "1234",
            date(2030, 5, 1),
            date(2030, 5, 31),
        )

    def test_page_without_rows(self, provider, tmp_path):
        path = write_history(tmp_path / "h.pdf", [[]])
        assert provider.parse(path) == []

    def test_latin_wrap_keeps_a_space(self, provider, tmp_path):
        path = write_history(
            tmp_path / "h.pdf",
            [[row("2030-05-06 12:01:02", "消费", "-1.00", "9.00", "MERCHANT|B")]],
        )
        [txn] = provider.parse(path)
        assert txn.payee == "MERCHANT B"


def bad(tmp_path: Path, pages=None, **kwargs) -> Path:
    return write_history(tmp_path / "bad.pdf", pages or [PAGE_1, PAGE_2], **kwargs)


class TestRejects:
    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"header": {2: {"title": None}}}, "page 2 has no title"),
            ({"header": {2: {"card": None}}}, "page 2 has no single 卡号"),
            ({"header": {1: {"range": None}}}, "page 1 has no single 起止日期"),
            (
                {"header": {2: {"card": "卡号 6222000000000005678"}}},
                "page 2 prints another card or range",
            ),
            (
                {"header": {2: {"range": "起止日期：2030-05-01 — 2030-06-30"}}},
                "page 2 prints another card or range",
            ),
            ({"label_x": {"渠道": 50.0}}, "header labels are not in one row"),
            ({"footer": {1: {"count": None}}}, r"page 1 footer lacks \['count'\]"),
            ({"footer": {2: {"count": "本页交易笔数：4"}}}, "page 2 本页交易笔数 is 4"),
            (
                {"footer": {1: {"expense": "本页支出算术合计：52.71"}}},
                "page 1 本页支出算术合计",
            ),
            (
                {"footer": {2: {"income": "本页收入算术合计：143.75"}}},
                "page 2 本页收入算术合计",
            ),
            ({"footer": {2: {"page": "第 3 页"}}}, "page 2 第 N 页 is 3"),
            ({"footer": {1: {"pages": "共 3 页"}}}, "page 1 共 M 页 is 3"),
            ({"extra": [(1, 120.0, 300.0, "stray-text")]}, "page 1 row 3 has no"),
            (
                {"extra": [(2, 140.0, 488.5, "stray-text")]},
                "page 2 has unexpected text 'stray-text'",
            ),
        ],
    )
    def test_layout(self, provider, tmp_path, kwargs, message):
        path = bad(tmp_path, **kwargs)
        with pytest.raises(ValueError, match=message) as info:
            provider.parse(path)
        assert "Unrecognised ICBC debit history PDF" in str(info.value)
        assert "bad.pdf" in str(info.value)

    def test_header_label_missing(self, provider, tmp_path):
        path = bad(tmp_path, label_x={"地区": None})
        with pytest.raises(ValueError, match="page 1 header row is"):
            provider.parse(path)

    @pytest.mark.parametrize(
        ("cells", "message"),
        [
            ({"交易日期": "2030-05-12|07:07"}, "page 2 row 1 has no date and time"),
            ({"收入/支出金额": "12.00"}, "page 2 row 1 has no signed amount"),
            ({"余额": "-1,821.30"}, "page 2 row 1 has no balance"),
            ({"币种": "比特币"}, "page 2 row 1 has an unknown currency"),
            ({"序号": "00001"}, "is on another sub-account"),
            ({"钞汇": "汇"}, "is on another sub-account"),
            ({"余额": "1,821.31"}, "balance 1821.31 does not follow 1824.30"),
            ({"交易日期": "2030-05-09|19:30:44"}, "precedes the row before it"),
            (
                {"交易日期": "2030-06-01|07:07:07"},
                "lies outside 2030-05-01 — 2030-05-31",
            ),
        ],
    )
    def test_row(self, provider, tmp_path, cells, message):
        first = dict(PAGE_2[0])
        for label, text in cells.items():
            first[label] = (text.split("|"), first[label][1])
        path = bad(tmp_path, [PAGE_1, [first, *PAGE_2[1:]]])
        with pytest.raises(ValueError, match=message):
            provider.parse(path)

    def test_balance_breaks_across_pages(self, provider, tmp_path):
        moved = {**PAGE_2[0], "余额": (["1,821.29"], 7.0)}
        path = bad(tmp_path, [PAGE_1, [moved, *PAGE_2[1:]]])
        with pytest.raises(ValueError, match="page 2 row dated 2030-05-12 balance"):
            provider.parse(path)


class TestCoverage:
    def test_history_covers_its_range(self, provider, history):
        transactions = provider.parse(history)
        [cov] = provider.coverage(history, transactions)
        assert (cov.account, cov.start, cov.end) == (
            "1234",
            date(2030, 5, 1),
            date(2030, 5, 31),
        )
        assert cov.rows == transactions
        assert (cov.source, cov.clip, cov.itemized) == ("history", True, True)

    def test_coverage_before_parse_names_the_file(self, provider, history):
        with pytest.raises(RuntimeError, match="history.pdf"):
            provider.coverage(history, [])

    def test_download_covers_its_rows(self, provider, tmp_path):
        csv = create_icbc_csv(tmp_path, DOWNLOAD_ROWS, card_suffix="1234")
        [cov] = provider.coverage(csv, provider.parse(csv))
        assert (cov.account, cov.start, cov.end) == (
            "1234",
            date(2030, 5, 20),
            date(2030, 6, 3),
        )
        assert (cov.source, cov.clip) == ("export", True)

    @pytest.mark.parametrize("reverse", [False, True])
    def test_history_outranks_the_download(self, provider, tmp_path, reverse):
        paths = [
            write_history(tmp_path / "h.pdf", [PAGE_1, PAGE_2]),
            create_icbc_csv(tmp_path, DOWNLOAD_ROWS, card_suffix="1234"),
        ]
        if reverse:
            paths.reverse()
        _, kept = select_coverage(provider, paths)
        # The download's May rows repeat the PDF's; its June row stays.
        assert sorted(
            (t.date, t.source_file.suffix) for t in kept if t.date >= date(2030, 5, 20)
        ) == [
            (date(2030, 5, 20), ".pdf"),
            (date(2030, 5, 25), ".pdf"),
            (date(2030, 6, 3), ".csv"),
        ]

    def test_earlier_download_wins_the_overlap(self, provider, tmp_path):
        first = create_icbc_csv(
            tmp_path, DOWNLOAD_ROWS, card_suffix="1234", filename="a.csv"
        )
        later = create_icbc_csv(
            tmp_path,
            [
                {"date": "2030-06-10", "summary": "消费", "expense": "5.00"},
                {"date": "2030-06-03", "summary": "消费", "expense": "40.00"},
            ],
            card_suffix="1234",
            filename="b.csv",
        )
        selection, kept = select_coverage(provider, [first, later])
        assert [(t.source_file, t.date) for t in kept] == [
            (first, date(2030, 5, 20)),
            (first, date(2030, 5, 25)),
            (first, date(2030, 6, 3)),
            (later, date(2030, 6, 10)),
        ]
        [drop] = selection.drops
        assert drop.entry.path == later


# Newest first, as the download lists them; May repeats PAGE_2.
DOWNLOAD_ROWS = [
    {"date": "2030-06-03", "summary": "消费", "expense": "40.00"},
    {"date": "2030-05-25", "summary": "跨行汇款", "expense": "905.00"},
    {"date": "2030-05-20", "summary": "利息", "income": "143.70"},
]


class TestReconcile:
    def _run(self, tmp_path: Path, paths: list[Path], *, keep_overlap: bool) -> str:
        config = tmp_path / "bean-sieve.yaml"
        config.write_text(
            'providers:\n  icbc_debit:\n    accounts:\n      "1234": Assets:Bank:ICBC\n',
            encoding="utf-8",
        )
        ledger = tmp_path / "ledger.bean"
        ledger.write_text(
            'option "operating_currency" "CNY"\n'
            "2030-01-01 open Assets:Bank:ICBC CNY\n"
            '2030-05-21 * "store-h" "ledger only"\n'
            "  Assets:Bank:ICBC  -42.00 CNY\n"
            "  Expenses:Shopping\n",
            encoding="utf-8",
        )
        output = tmp_path / "pending.bean"
        full_reconcile(
            statement_paths=paths,
            ledger_path=ledger,
            config_path=config,
            output_path=output,
            keep_overlap=keep_overlap,
        )
        return output.read_text(encoding="utf-8")

    def test_single_download_is_unchanged_by_coverage(self, tmp_path):
        csv = create_icbc_csv(tmp_path, DOWNLOAD_ROWS, card_suffix="1234")
        selected = self._run(tmp_path, [csv], keep_overlap=False)
        kept = self._run(tmp_path, [csv], keep_overlap=True)
        selected_body = selected.split("; ===", 2)[2]
        kept_body = kept.split("; ===", 2)[2]
        assert selected_body == kept_body
        assert selected_body.count("Assets:Bank:ICBC  ") == 4  # 3 rows + 1 Extra

    def test_history_and_download_list_each_row_once(self, tmp_path):
        paths = [
            write_history(tmp_path / "h.pdf", [PAGE_1, PAGE_2]),
            create_icbc_csv(tmp_path, DOWNLOAD_ROWS, card_suffix="1234"),
        ]
        output = self._run(tmp_path, paths, keep_overlap=False)
        assert output.count("905.00 CNY") == 2  # one entry, two postings
        assert output.count("40.00 CNY") == 2
        # The ledger-only entry lies in the PDF's range, so it is Extra.
        assert "ledger only" in output.split("Extra entries", 1)[1]
