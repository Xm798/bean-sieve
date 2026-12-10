from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import fitz
import pytest

from bean_sieve.api import full_reconcile
from bean_sieve.core.coverage import Coverage
from bean_sieve.providers import auto_detect_provider
from bean_sieve.providers.banks.credit.boc import BOCCreditProvider
from bean_sieve.providers.banks.debit.boc import BOCDebitProvider
from tests.helpers import select_coverage
from tests.providers.test_boc_debit import _row, _write

# Column label, its x0, and where its cells align: centred on x, or right at x.
COLUMNS: list[tuple[str, float, str, float]] = [
    ("记账日期", 46.0, "centre", 64.0),
    ("记账时间", 108.5, "centre", 126.5),
    ("币别", 173.5, "centre", 182.5),
    ("金额", 232.5, "right", 269.0),
    ("余额", 296.5, "right", 335.0),
    ("交易名称", 347.5, "centre", 365.5),
    ("渠道", 410.0, "centre", 419.0),
    ("网点名称", 463.0, "centre", 481.0),
    ("附言", 545.5, "centre", 554.5),
    ("对方账户名", 606.0, "centre", 628.5),
    ("对方卡号/账号", 671.8, "centre", 701.0),
    ("对方开户行", 756.0, "centre", 778.5),
]
BOC_PDF_TITLE = "中国银行交易流水明细清单"
LONG_DASHES = "-" * 19
SHORT_DASHES = "-" * 10
END_LINE = "-" * 20 + "END" + "-" * 20
NOTICE = (
    "温馨提示: 1.记账日期/时间为系统进行记账处理的日期/时间,"
    "可能与实际交易提交时间存在差异。"
)

# A printed piece of text: baseline y, x0, text, font size.
Item = tuple[float, float, str, float]
# date, time, 币别, 金额, 余额, 交易名称, 渠道, 附言, 对方账户名, 对方卡号/账号,
# 对方开户行; "" prints the dash placeholder, "|" marks where a cell wraps.
Row = tuple[str, str, str, str, str, str, str, str, str, str, str]

R1: Row = ("2031-03-02", "09:14:07", "人民币", "3,158.29", "4,900.85", "转账收入", "手机银行", "", "测试用户", "6000000000000000029", "示例银行股份有限公司测|试分行")  # fmt: skip
R2: Row = ("2031-03-05", "12:31:46", "人民币", "-64.73", "4,836.12", "网上快捷支付", "银企对接", "支付宝-示例商户甲", "支付宝-示例商户甲", "", "")  # fmt: skip
R3: Row = ("2031-03-05", "18:02:55", "人民币", "-37.62", "4,798.50", "二维码消费", "POS机", "", "银联转账", "", "")  # fmt: skip
R4: Row = ("2031-03-12", "08:45:10", "人民币", "-1,926.47", "2,872.03", "跨行转账", "网上银行", "", "测试用户", "6000000000000036", "示例银行")  # fmt: skip
R5: Row = ("2031-03-21", "00:41:09", "人民币", "5.12", "2,877.15", "结息", "其他", "", "", "", "")  # fmt: skip
R6: Row = ("2031-03-27", "20:16:33", "人民币", "-17.84", "2,859.31", "网上支付", "网上银行", "", "示例网络科技有限公|司乙", "", "")  # fmt: skip

PERIOD = ("2031-03-01", "2031-03-31")


def _font(text: str) -> tuple[str, float, float]:
    """Font, size and baseline shift giving a cell NSimSun's width.

    china-s prints ASCII a full em wide where NSimSun prints half, so mixed
    text shrinks, its baseline dropping to keep its top level with the row.
    """
    if text.isascii():
        return "helv", 7.0, 0.0
    narrow = sum(char.isascii() for char in text)
    size = 7 * (len(text) - narrow / 2) / len(text)
    return "china-s", size, (7 - size) * fitz.Font("china-s").ascender


def _cell(align: str, at: float, y: float, text: str) -> Item:
    font, size, shift = _font(text)
    width = fitz.get_text_length(text, fontname=font, fontsize=size)
    return (y - shift, at - width if align == "right" else at - width / 2, text, size)


def page(
    number: int,
    count: int,
    rows: Sequence[Row],
    *,
    period: tuple[str, str] = PERIOD,
    card: str = "6000000000000000017",
) -> list[Item]:
    """One page of a 交易流水明细清单, rows newest first, totals from its rows."""
    amounts = [Decimal(row[3].replace(",", "")) for row in rows]
    debit = -sum((a for a in amounts if a < 0), Decimal(0))
    credit = sum((a for a in amounts if a > 0), Decimal(0))
    items: list[Item] = [
        (54.4, 283.5, "中国银行交易流水明细清单", 20),
        (87.8, 32.0, f"交易区间：{period[0]}", 9),
        (87.8, 134.0, f"至{period[1]}", 9),
        (87.8, 204.0, "客户姓名：测试用户", 9),
        (87.8, 573.0, "页数:", 9),
        (87.8, 607.2, str(number), 9),
        (87.8, 618.8, f"/ {count}", 9),
        (103.8, 32.0, f"借记卡号：{card}", 9),
        (103.8, 204.0, "借方发生数：", 9),
        (103.8, 266.0, f"{debit:,.2f}", 9),
        (103.8, 366.0, f"贷方发生数：{credit:,.2f}", 9),
        (103.8, 573.0, "行数:", 9),
        (103.8, 607.2, str(len(rows)), 9),
        (120.8, 32.0, "账号：000000000017", 9),
        (120.8, 204.0, "按收支筛选：", 9),
        (120.8, 266.0, "全部", 9),
        (120.8, 366.0, "按币种筛选：全部", 9),
        (120.8, 573.0, "打印时间：2031/04/02 10:15:20", 9),
        *((141.8, x, label, 9) for label, x, _, _ in COLUMNS),
    ]
    y = 155.0
    for row in rows:
        cells = [*row[:7], "", *row[7:]]
        for (label, _, align, at), text in zip(COLUMNS, cells, strict=True):
            placeholder = SHORT_DASHES if label == "附言" else LONG_DASHES
            for i, line in enumerate((text or placeholder).split("|")):
                items.append(_cell(align, at, y + 7.9 * i, line))
        y += 18
    items += [
        (y + 1.0, 308.5, END_LINE, 10),
        (562.8, 20.0, NOTICE, 10),
        (585.5, 366.0, f"第{number}", 9),
        (585.5, 389.8, f"页/共{count}", 9),
        (585.5, 428.0, "页", 9),
    ]
    return items


def mock_pages() -> list[list[Item]]:
    return [page(1, 2, [R6, R5, R4, R3]), page(2, 2, [R2, R1])]


def write_pdf(path: Path, pages: list[list[Item]]) -> Path:
    doc = fitz.open()
    for items in pages:
        pdf_page = doc.new_page(width=842, height=595)
        for y, x, text, size in items:
            font = "helv" if text.isascii() else "china-s"
            pdf_page.insert_text((x, y), text, fontname=font, fontsize=size)
    doc.save(path)
    doc.close()
    return path


def replace(items: list[Item], old: str, new: str) -> None:
    """Change the text of the page's only item reading ``old``."""
    [index] = [i for i, item in enumerate(items) if item[2] == old]
    y, x, _, size = items[index]
    items[index] = (y, x, new, size)


def _mock(tmp_path: Path, edit: Callable[[list[list[Item]]], None] | None = None):
    pages = mock_pages()
    if edit:
        edit(pages)
    return write_pdf(tmp_path / "BOC_0000_0000.pdf", pages)


def test_parse_the_mock_oldest_first(tmp_path: Path) -> None:
    path = _mock(tmp_path)

    txns = BOCDebitProvider().parse(path)

    assert [
        (
            t.date.isoformat(),
            t.source_line,
            t.amount,
            t.description,
            t.payee,
            t.metadata["counterparty_account"],
            t.metadata["channel"],
            t.metadata["balance"],
        )
        for t in txns
    ] == [
        ("2031-03-02", 6, Decimal("-3158.29"), "转账收入 | -", "测试用户", "6000***********0029", "手机银行", "4,900.85"),
        ("2031-03-05", 5, Decimal("64.73"), "网上快捷支付 | 支付宝-示例商户甲", "支付宝-示例商户甲", "-", "银企对接", "4,836.12"),
        ("2031-03-05", 4, Decimal("37.62"), "二维码消费 | -", "银联转账", "-", "POS机", "4,798.50"),
        ("2031-03-12", 3, Decimal("1926.47"), "跨行转账 | -", "测试用户", "6000********0036", "网上银行", "2,872.03"),
        ("2031-03-21", 2, Decimal("-5.12"), "结息 | -", "-", "-", "-", "2,877.15"),
        ("2031-03-27", 1, Decimal("17.84"), "网上支付 | -", "示例网络科技有限公司乙", "-", "网上银行", "2,859.31"),
    ]  # fmt: skip
    for txn in txns:
        assert txn.time is None
        assert txn.card_last4 is None
        assert txn.currency == "CNY"
        assert txn.source_file == path
        assert txn.statement_period == (date(2031, 3, 1), date(2031, 3, 31))
        assert txn.metadata["summary"] == txn.description.split(" | ")[0]
        assert txn.metadata["cash_remit"] == "-"


def test_rows_match_the_download_of_the_same_rows(tmp_path: Path) -> None:
    """The download prints "-" in empty cells and 其他 channels, and masks accounts."""
    pdf = _mock(tmp_path)

    def csv_row(row: Row, account: str, channel: str) -> list[str]:
        amount = row[3]
        return _row(
            date=row[0].replace("-", "/"),
            summary=row[5],
            counterparty=row[8].replace("|", "") or "-",
            account=account,
            currency="人民币元",
            income="" if amount.startswith("-") else amount,
            expense=amount.removeprefix("-") if amount.startswith("-") else "",
            balance=row[4],
            channel=channel,
            remarks=row[7] or "-",
        )

    csv = _write(
        tmp_path,
        [
            csv_row(R6, "-", "网上银行"),
            csv_row(R5, "-", "-"),
            csv_row(R4, "6000********0036", "网上银行"),
            csv_row(R3, "-", "POS机"),
            csv_row(R2, "-", "银企对接"),
            csv_row(R1, "6000***********0029", "手机银行"),
        ],
    )

    exclude = {"source_file", "source_line", "statement_period"}
    from_pdf = [t.model_dump(exclude=exclude) for t in BOCDebitProvider().parse(pdf)]
    from_csv = [t.model_dump(exclude=exclude) for t in BOCDebitProvider().parse(csv)]

    assert from_pdf == from_csv


def test_short_counterparty_account_stays_unmasked(tmp_path: Path) -> None:
    """Accounts of 8 characters or fewer were never seen; they print as is."""
    row = (*R4[:9], "00000058", R4[10])

    path = write_pdf(tmp_path / "BOC_0000_0000.pdf", [page(1, 1, [row])])

    [txn] = BOCDebitProvider().parse(path)
    assert txn.metadata["counterparty_account"] == "00000058"


def test_latin_wrap_rejoins_with_a_space(tmp_path: Path) -> None:
    row = (*R4[:8], "MERCHANT|BRAVO", *R4[9:])

    path = write_pdf(tmp_path / "BOC_0000_0000.pdf", [page(1, 1, [row])])

    [txn] = BOCDebitProvider().parse(path)
    assert txn.payee == "MERCHANT BRAVO"


@pytest.mark.parametrize(
    ("account", "masked"),
    [
        ("000000027", "0000*0027"),
        ("60000000000000000083", "6000************0083"),
        ("AB00-0000-34", "AB00****0-34"),
    ],
)
def test_long_counterparty_account_is_masked(
    tmp_path: Path, account: str, masked: str
) -> None:
    row = (*R4[:9], account, R4[10])

    path = write_pdf(tmp_path / "BOC_0000_0000.pdf", [page(1, 1, [row])])

    [txn] = BOCDebitProvider().parse(path)
    assert txn.metadata["counterparty_account"] == masked


@pytest.mark.parametrize(
    ("index", "text", "field", "joined"),
    [
        (5, "跨行|转账", "summary", "跨行转账"),
        (6, "网上|银行", "channel", "网上银行"),
        (7, "remark-a|-b", "remarks", "remark-a-b"),
        (8, "示例商户|丙", "payee", "示例商户丙"),
        (9, "6000000000|0000000036", "counterparty_account", "6000************0036"),
    ],
)
def test_wrapped_cell_in_each_column_rejoins(
    tmp_path: Path, index: int, text: str, field: str, joined: str
) -> None:
    row = (*R4[:index], text, *R4[index + 1 :])

    path = write_pdf(tmp_path / "BOC_0000_0000.pdf", [page(1, 1, [row])])

    [txn] = BOCDebitProvider().parse(path)
    values = {
        "summary": txn.metadata["summary"],
        "channel": txn.metadata["channel"],
        "remarks": txn.description.split(" | ")[1],
        "payee": txn.payee,
        "counterparty_account": txn.metadata["counterparty_account"],
    }
    assert values[field] == joined


def test_two_wrapped_cells_in_one_row(tmp_path: Path) -> None:
    row = (*R4[:8], "示例商户|丙", R4[9], "示例银行股份有限公司测|试分行")

    path = write_pdf(tmp_path / "BOC_0000_0000.pdf", [page(1, 1, [row, R3])])

    txns = BOCDebitProvider().parse(path)
    assert [t.payee for t in txns] == ["银联转账", "示例商户丙"]


def test_failed_parse_leaves_no_coverage(tmp_path: Path) -> None:
    path = _mock(tmp_path, _edit_page(1, ("4", "5")))
    provider = BOCDebitProvider()

    with pytest.raises(ValueError):
        provider.parse(path)
    with pytest.raises(RuntimeError, match="before parse"):
        provider.coverage(path, [])


def test_zero_amount_row_counts_towards_the_checks_only(tmp_path: Path) -> None:
    zero = ("2031-03-20", "10:00:00", "人民币", "0.00", "2,872.03", "结息", "其他", "", "", "", "")  # fmt: skip
    path = write_pdf(tmp_path / "BOC_0000_0000.pdf", [page(1, 1, [R5, zero, R4])])

    txns = BOCDebitProvider().parse(path)

    assert [t.source_line for t in txns] == [3, 1]


def _fields(coverage: Coverage) -> tuple[str, date, date, str, bool]:
    return (
        coverage.account,
        coverage.start,
        coverage.end,
        coverage.source,
        coverage.clip,
    )


def test_coverage_is_the_printed_range(tmp_path: Path) -> None:
    path = _mock(tmp_path)
    provider = BOCDebitProvider()
    txns = provider.parse(path)

    [coverage] = provider.coverage(path, txns)

    assert _fields(coverage) == (
        "",
        date(2031, 3, 1),
        date(2031, 3, 31),
        "history",
        True,
    )
    assert coverage.rows == txns


def test_coverage_requires_parse(tmp_path: Path) -> None:
    path = _mock(tmp_path)

    with pytest.raises(RuntimeError, match="before parse"):
        BOCDebitProvider().coverage(path, [])


def test_pdf_without_rows_covers_its_range(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "BOC_0000_0000.pdf", [page(1, 1, [])])
    provider = BOCDebitProvider()

    assert provider.parse(path) == []
    [coverage] = provider.coverage(path, [])
    assert _fields(coverage) == (
        "",
        date(2031, 3, 1),
        date(2031, 3, 31),
        "history",
        True,
    )
    assert coverage.rows == []


def test_csv_covers_its_booked_span(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        [_row(date="2030/01/09", expense="32.55"), _row(date="2030/01/02", expense="10.00")],
    )  # fmt: skip
    provider = BOCDebitProvider()
    txns = provider.parse(path)

    [coverage] = provider.coverage(path, txns)

    assert _fields(coverage) == ("", date(2030, 1, 2), date(2030, 1, 9), "export", True)


class TestDetection:
    def test_pdf_is_recognised_by_its_title(self, tmp_path: Path) -> None:
        path = _mock(tmp_path)

        assert BOCDebitProvider.can_handle(path)
        assert not BOCCreditProvider.can_handle(path)
        assert isinstance(auto_detect_provider(path), BOCDebitProvider)

    def test_pdf_named_with_the_bank_goes_to_boc_debit(self, tmp_path: Path) -> None:
        path = write_pdf(tmp_path / "中国银行流水.pdf", mock_pages())

        assert not BOCCreditProvider.can_handle(path)
        assert BOCDebitProvider.can_handle(path)
        assert isinstance(auto_detect_provider(path), BOCDebitProvider)

    def test_credit_pdf_named_with_the_bank_is_not_claimed(
        self, tmp_path: Path
    ) -> None:
        path = write_pdf(
            tmp_path / "中国银行信用卡.pdf", [[(40, 30, "中国银行信用卡账单", 14)]]
        )

        assert not BOCDebitProvider.can_handle(path)

    def test_other_pdf_with_the_csv_keyword_is_not_claimed(
        self, tmp_path: Path
    ) -> None:
        path = write_pdf(
            tmp_path / "statement.pdf", [[(40, 30, "业务摘要 金额 余额", 10)]]
        )

        assert not BOCDebitProvider.can_handle(path)

    def test_csv_needs_the_csv_keyword(self, tmp_path: Path) -> None:
        path = tmp_path / "export.csv"
        path.write_text(f"{BOC_PDF_TITLE}\n", encoding="utf-8")

        assert not BOCDebitProvider.can_handle(path)

    def test_csv_is_still_recognised_by_name_or_content(self, tmp_path: Path) -> None:
        named = _write(tmp_path, [_row(expense="10.00")])
        neutral = named.rename(tmp_path / "export.csv")

        assert BOCDebitProvider.can_handle(neutral)
        named_csv = tmp_path / "中国银行.csv"
        named_csv.write_text("no header", encoding="utf-8")
        assert BOCDebitProvider.can_handle(named_csv)


def _edit_page(number: int, *edits: tuple[str, str]):
    def edit(pages: list[list[Item]]) -> None:
        for old, new in edits:
            replace(pages[number - 1], old, new)

    return edit


def _drop_text(number: int, text: str):
    def edit(pages: list[list[Item]]) -> None:
        items = pages[number - 1]
        [index] = [i for i, item in enumerate(items) if item[2] == text]
        del items[index]

    return edit


def _add_text(number: int, item: Item):
    def edit(pages: list[list[Item]]) -> None:
        pages[number - 1].append(item)

    return edit


def _rebuild(*pages_rows: list[Row], period: tuple[str, str] = PERIOD):
    def edit(pages: list[list[Item]]) -> None:
        pages[:] = [
            page(i, len(pages_rows), rows, period=period)
            for i, rows in enumerate(pages_rows, start=1)
        ]

    return edit


@pytest.mark.parametrize(
    ("edit", "page_number", "reason"),
    [
        pytest.param(_edit_page(1, ("中国银行交易流水明细清单", "中国银行明细")), 1, "title", id="no-title"),
        pytest.param(_edit_page(1, ("4", "5")), 1, "行数", id="row-count"),
        pytest.param(_edit_page(1, ("1,981.93", "1,981.39")), 1, "借方发生数", id="debit-total"),
        pytest.param(_edit_page(2, ("贷方发生数：3,158.29", "贷方发生数：3,158.92")), 2, "贷方发生数", id="credit-total"),
        pytest.param(_edit_page(1, ("2,872.03", "2,872.04")), 1, "balance", id="balance"),
        pytest.param(_rebuild([R6, R5, R3, R4], [R2, R1]), 1, "older than", id="order"),
        pytest.param(_rebuild([R6, R5, R4, R3], [R2, R1], period=("2031-03-03", "2031-03-31")), 2, "outside", id="outside-range"),
        pytest.param(_edit_page(2, ("至2031-03-31", "至2031-04-30")), 2, "range", id="page-range"),
        pytest.param(_edit_page(2, ("借记卡号：6000000000000000017", "借记卡号：6000000000000000093")), 2, "card", id="page-card"),
        pytest.param(_edit_page(2, ("账号：000000000017", "账号：000000000093")), 2, "account", id="page-account"),
        pytest.param(_edit_page(1, ("全部", "支出")), 1, "filtered", id="direction-filter"),
        pytest.param(_edit_page(1, ("按币种筛选：全部", "按币种筛选：人民币")), 1, "filtered", id="currency-filter"),
        pytest.param(_edit_page(1, ("1", "2")), 1, "header prints page", id="header-page"),
        pytest.param(_edit_page(2, ("第2", "第3")), 2, "footer", id="footer-page"),
        pytest.param(_drop_text(1, "第1"), 1, "unexpected text", id="footer-missing"),
        pytest.param(_edit_page(1, ("页数:", "页码:")), 1, "header lacks pages", id="header-missing"),
        pytest.param(_edit_page(1, ("渠道", "交易渠道")), 1, "column label", id="labels"),
        pytest.param(_drop_text(1, END_LINE), 1, "END", id="no-end"),
        pytest.param(_add_text(1, (520.0, 20.0, "note-a", 10)), 1, "unexpected text", id="text-after-end"),
        pytest.param(_drop_text(1, "银联转账"), 1, "11 cells", id="cell-dropped"),
        pytest.param(_add_text(1, (151.0, 700.0, "stray-a", 7)), 1, "before its first row", id="text-before-rows"),
        pytest.param(_add_text(1, (162.9, 20.0, "stray-b", 7)), 1, "left of its row", id="text-left-of-row"),
        pytest.param(_edit_page(1, ("-17.84", "-17.8")), 1, "malformed amount", id="amount"),
        pytest.param(_edit_page(1, ("20:16:33", "20:16")), 1, "malformed time", id="time"),
        pytest.param(_edit_page(1, ("2,859.31", "-2,859.31")), 1, "malformed balance", id="balance-format"),
        pytest.param(_rebuild([R6, R5, R4, ("2031-03-05", "18:02:55", "港币", *R3[3:])], [R2, R1]), 1, "港币", id="currency"),
    ],
)  # fmt: skip
def test_rejects(tmp_path: Path, edit, page_number: int, reason: str) -> None:
    path = _mock(tmp_path, edit)

    with pytest.raises(ValueError, match="Unrecognised BOC debit PDF") as err:
        BOCDebitProvider().parse(path)

    assert str(path) in str(err.value)
    assert f"page {page_number} " in str(err.value)
    assert reason in str(err.value)
    # Neither the holder's details nor free text from the page reach the message.
    for private in ("测试用户", "0000000017", "0000000093", "note-a", "stray-"):
        assert private not in str(err.value)


def _reconcile(tmp_path: Path, statements: list[Path], ledger: str = "", **kwargs):
    (tmp_path / "bean-sieve.yaml").write_text(
        'providers:\n  boc_debit:\n    accounts:\n      "1234": Assets:Bank:BOC\n',
        encoding="utf-8",
    )
    (tmp_path / "main.bean").write_text(
        "2029-01-01 open Assets:Bank:BOC\n2029-01-01 open Expenses:Misc\n" + ledger,
        encoding="utf-8",
    )
    return full_reconcile(
        statement_paths=statements,
        ledger_path=tmp_path / "main.bean",
        config_path=tmp_path / "bean-sieve.yaml",
        output_path=tmp_path / "pending.bean",
        **kwargs,
    )


def _csv_overlapping_the_mock(tmp_path: Path, name: str = "export.csv") -> Path:
    """A download from 03-27 to 04-07: one row in the mock's range, one after."""
    path = _write(
        tmp_path,
        [
            _row(date="2031/04/07", expense="49.18", balance="2,810.13"),
            _row(date="2031/03/27", summary="网上支付", expense="17.84", balance="2,859.31"),
        ],
    )  # fmt: skip
    return path.rename(tmp_path / name)


@pytest.mark.parametrize("pdf_first", [True, False])
def test_pdf_outranks_an_overlapping_csv(tmp_path: Path, pdf_first: bool) -> None:
    pdf = _mock(tmp_path)
    csv = _csv_overlapping_the_mock(tmp_path)
    provider = BOCDebitProvider()

    selection, kept = select_coverage(provider, [pdf, csv] if pdf_first else [csv, pdf])

    assert [entry.path for entry in selection.adopted] == (
        [pdf, csv] if pdf_first else [csv, pdf]
    )
    [drop] = selection.drops
    assert drop.entry.path == csv
    assert [row.date for row in drop.rows] == [date(2031, 3, 27)]
    assert sorted((t.date, t.source_file) for t in kept) == [
        *((d, pdf) for d in sorted(t.date for t in provider.parse(pdf))),
        (date(2031, 4, 7), csv),
    ]


def test_overlapping_csvs_compete(tmp_path: Path) -> None:
    first = _write(
        tmp_path,
        [_row(date="2031/01/20", expense="21.66"), _row(date="2031/01/10", expense="10.00")],
    ).rename(tmp_path / "first.csv")  # fmt: skip
    second = _write(
        tmp_path,
        [_row(date="2031/01/30", expense="32.55"), _row(date="2031/01/20", expense="21.66")],
    ).rename(tmp_path / "second.csv")  # fmt: skip

    result = _reconcile(tmp_path, [first, second])

    assert sorted((t.date, t.source_file) for t in result.match_result.missing) == [
        (date(2031, 1, 10), first),
        (date(2031, 1, 20), first),
        (date(2031, 1, 30), second),
    ]


def test_single_csv_output_is_unchanged_by_coverage(tmp_path: Path) -> None:
    """One download covers its span: same pending file and Extra as without selection."""
    csv = _write(
        tmp_path,
        [_row(date="2031/01/20", expense="21.66"), _row(date="2031/01/10", expense="10.00")],
    )  # fmt: skip
    ledger = "".join(
        f'{day} * "ledger-{tag}" "entry"\n  Assets:Bank:BOC  -{amount} CNY\n  Expenses:Misc\n\n'
        for day, tag, amount in [
            ("2031-01-09", "before", "1.31"),
            ("2031-01-10", "first-day", "2.22"),
            ("2031-01-20", "last-day", "45.71"),
            ("2031-01-21", "after", "4.83"),
        ]
    )

    selected = _reconcile(tmp_path, [csv], ledger)
    with_selection = (tmp_path / "pending.bean").read_text(encoding="utf-8")
    kept = _reconcile(tmp_path, [csv], ledger, keep_overlap=True)
    without_selection = (tmp_path / "pending.bean").read_text(encoding="utf-8")

    assert with_selection == without_selection
    assert selected.coverage is not None
    assert [e.path for e in selected.coverage.adopted] == [csv]
    assert not selected.coverage.drops
    for result in (selected, kept):
        assert sorted(p.txn.payee for p in result.match_result.extra) == [
            "ledger-first-day",
            "ledger-last-day",
        ]
