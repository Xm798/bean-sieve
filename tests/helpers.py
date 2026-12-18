import base64
import logging
import re
from collections.abc import Callable, Sequence
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import TypeVar

import pymupdf
from openpyxl import Workbook

from bean_sieve.api import full_reconcile
from bean_sieve.core.coverage import CoverageEntry, CoverageSelection, select
from bean_sieve.core.sieve import Sieve, SieveConfig
from bean_sieve.core.types import MatchResult, ReconcileResult, Transaction
from bean_sieve.providers.base import BaseProvider

T = TypeVar("T")

# A statement amount as an error message would print it: digits, a point, two decimals.
AMOUNT_RE = re.compile(r"\d\.\d\d(?!\d)")
# Stands for a counterparty or card number printed in a description.
TOKEN = "PAYEE-TOKEN-7Q"

ALIPAY_DATA_HEADER = (
    "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,"
    "交易状态,交易订单号,商家订单号,备注,"
)

WECHAT_COLUMNS = (
    "交易时间",
    "交易类型",
    "交易对方",
    "商品",
    "收/支",
    "金额(元)",
    "支付方式",
    "当前状态",
    "交易单号",
    "商户单号",
    "备注",
)


def select_coverage(
    provider: BaseProvider, paths: list[Path]
) -> tuple[CoverageSelection, list[Transaction]]:
    """Run statement selection over `paths` the way `api._select_coverage` does.

    Returns the selection and the parsed rows it keeps, in file order.
    """
    ranks = {kind: i for i, kind in enumerate(provider.coverage_priority)}
    parsed = {path: provider.parse(path) for path in paths}
    entries = [
        CoverageEntry(
            provider.provider_id,
            path,
            cov,
            ranks.get(cov.source, len(ranks)),
        )
        for path in paths
        for cov in provider.coverage(path, parsed[path])
    ]
    selection = select(entries)
    kept = selection.keep([t for rows in parsed.values() for t in rows])
    return selection, kept


def alipay_preamble(
    row_count: int = 0,
    *,
    period: tuple[date, date] | None = None,
    tip_count: int = 9,
) -> list[str]:
    period_line = (
        f"起始时间：[{period[0]} 00:00:00]    终止时间：[{period[1]} 23:59:59]"
        if period
        else ""
    )
    return [
        "-" * 84,
        "导出信息：",
        "姓名：测试用户",
        "支付宝账户：test@example.com",
        period_line,
        "导出交易类型：[全部]",
        "导出时间：[2030-02-01 10:00:00]",
        f"共{row_count}笔记录",
        "收入：0笔 0.00元",
        "支出：0笔 0.00元",
        "不计收支：0笔 0.00元",
        "",
        "特别提示：",
        *(f"{i}.提示{i}" for i in range(1, tip_count + 1)),
        "",
        "-" * 24 + "支付宝支付科技有限公司  电子客户回单" + "-" * 24,
    ]


def write_alipay_csv(
    tmp_path: Path,
    rows: Sequence[str],
    *,
    filename: str = "alipay.csv",
    period: tuple[date, date] | None = None,
    preamble: Sequence[str] | None = None,
) -> Path:
    if preamble is not None and period is not None:
        raise ValueError("Pass either preamble or period, not both")
    if preamble is None:
        preamble = alipay_preamble(len(rows), period=period)
    path = tmp_path / filename
    path.write_text(
        "\n".join([*preamble, ALIPAY_DATA_HEADER, *rows]) + "\n", encoding="gbk"
    )
    return path


def write_wechat_xlsx(
    tmp_path: Path,
    rows: Sequence[Sequence[object]],
    preamble: int | Sequence[str] = 16,
    *,
    filename: str = "wechat.xlsx",
) -> Path:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    if isinstance(preamble, int):
        for _ in range(preamble):
            ws.append((None,))
    else:
        for line in preamble:
            ws.append((line or None,))
    ws.append(WECHAT_COLUMNS)
    for row in rows:
        ws.append(tuple(row))
    file_path = tmp_path / filename
    wb.save(file_path)
    return file_path


def write_wechat_csv(
    tmp_path: Path,
    rows: Sequence[str | Sequence[str]],
    preamble: Sequence[str] = (
        "微信支付账单明细",
        "起始时间：[2030-01-01 00:00:00] 终止时间：[2030-01-31 23:59:59]",
    ),
    *,
    filename: str = "wechat.csv",
) -> Path:
    lines = [
        *preamble,
        ",".join(WECHAT_COLUMNS),
        *(row if isinstance(row, str) else ",".join(row) for row in rows),
    ]
    file_path = tmp_path / filename
    file_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return file_path


def reconcile_files(
    tmp_path: Path,
    statements: list[Path],
    config_yaml: str,
    ledger_text: str,
    *,
    ledger_name: str = "main.bean",
    output_name: str | None = "pending.bean",
    **kwargs,
) -> tuple[ReconcileResult, str]:
    """Write bean-sieve.yaml and the ledger, then reconcile the statements.

    Returns the result and the text written to `output_name` ("" without one).
    """
    config_path = tmp_path / "bean-sieve.yaml"
    config_path.write_text(config_yaml, encoding="utf-8")
    ledger_path = tmp_path / ledger_name
    ledger_path.write_text(ledger_text, encoding="utf-8")
    output_path = tmp_path / output_name if output_name else None
    result = full_reconcile(
        statement_paths=statements,
        ledger_path=ledger_path,
        config_path=config_path,
        output_path=output_path,
        **kwargs,
    )
    text = output_path.read_text(encoding="utf-8") if output_path else ""
    return result, text


def run_full_reconcile(
    tmp_path: Path, statement_paths: list[Path], config_yaml: str, ledger_text: str
) -> MatchResult:
    return reconcile_files(
        tmp_path, statement_paths, config_yaml, ledger_text, output_name=None
    )[0].match_result


def run_full_reconcile_with_output(
    tmp_path: Path, statement_paths: list[Path], config_yaml: str, ledger_text: str
) -> tuple[MatchResult, str]:
    result, text = reconcile_files(tmp_path, statement_paths, config_yaml, ledger_text)
    return result.match_result, text


def replace_line(pages: Sequence[Sequence[T]], old: T, *new: T) -> list[list[T]]:
    return [
        [out for line in page for out in (new if line == old else (line,))]
        for page in pages
    ]


def insert_after(pages: Sequence[Sequence[T]], anchor: T, *new: T) -> list[list[T]]:
    """Insert `new` after the first `anchor` of every page that holds one."""
    out = []
    for page in pages:
        lines = list(page)
        if anchor in lines:
            i = lines.index(anchor) + 1
            lines[i:i] = new
        out.append(lines)
    return out


def without_lines(pages: Sequence[Sequence[T]], *lines: T) -> list[list[T]]:
    return [[line for line in page if line not in lines] for page in pages]


def write_text_pdf(
    path: Path,
    *lines: str,
    x: float = 50,
    y: float = 60,
    step: float = 14,
    font: str | Callable[[str], str] = "helv",
    size: float = 11,
) -> Path:
    """A one-page PDF printing `lines` from baseline `y` down, `step` apart."""
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(lines):
        fontname = font(line) if callable(font) else font
        page.insert_text((x, y + step * i), line, fontname=fontname, fontsize=size)
    doc.save(path)
    doc.close()
    return path


def write_image_only_pdf(path: Path) -> Path:
    """A one-page PDF holding a small image and no text, as a scan has."""
    doc = pymupdf.open()
    page = doc.new_page()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), False)
    page.insert_image(pymupdf.Rect(50, 50, 250, 250), pixmap=pixmap)
    doc.save(path)
    doc.close()
    return path


def put_rotated(page: pymupdf.Page, x: float, y: float, text: str, size: float) -> None:
    """Write `text` up the page in china-s, centred on `y`.

    china-s advances every character, ASCII included, by one em.
    """
    page.insert_text(
        (x, y + len(text) * size / 2),
        text,
        fontname="china-s",
        fontsize=size,
        rotate=90,
    )


def load_sieve(tmp_path: Path, ledger_text: str, *, date_tolerance: int = 0) -> Sieve:
    ledger_path = tmp_path / "ledger.bean"
    ledger_path.write_text(ledger_text, encoding="utf-8")
    sieve = Sieve(SieveConfig(date_tolerance=date_tolerance))
    sieve.load_ledger(ledger_path)
    return sieve


def create_bocom_eml(html_content: str) -> str:
    encoded = base64.b64encode(html_content.encode("gbk")).decode("ascii")
    return f"""From: test@bocomcc.com
Subject: =?gbk?B?vbvNqNL40NC49sjL0MXTw7+o?=
To: test@example.com
MIME-Version: 1.0
Content-Type: text/html; charset="gbk"
Content-Transfer-Encoding: base64

{encoded}
"""


# (交易日期, 记账日期, 摘要, 交易场所, 交易金额(收入), 交易金额(支出), 交易币种,
#  记账金额(收入), 记账金额(支出), 记账币种, 余额, 对方户名, 对方账户); the
# writers add 交易国家或地区简称 after 交易场所.
DetailRow = tuple[str, str, str, str, str, str, str, str, str, str, str, str, str]

DETAIL_HEADER = [
    "交易日期",
    "记账日期",
    "摘要",
    "交易场所",
    "交易国家或地区简称",
    "交易金额(收入)",
    "交易金额(支出)",
    "交易币种",
    "记账金额(收入)",
    "记账金额(支出)",
    "记账币种",
    "余额",
    "对方户名",
    "对方账户",
]

# Booking order, oldest first; the download lists them the other way round.
DETAIL_ROWS: list[DetailRow] = [
    ("2030-07-01", "2030-07-01", "消费", "payee-b", "", "100.00", "人民币", "", "100.00", "人民币", "-100.00", "", ""),
    ("2030-07-03", "2030-07-05", "消费", "payee-a", "", "120.00", "人民币", "", "120.00", "人民币", "-220.00", "", ""),
    ("2030-07-05", "2030-07-05", "退款", "payee-a", "20.00", "", "人民币", "20.00", "", "人民币", "-200.00", "", ""),
    ("2030-07-05", "2030-07-05", "白金卡年费", "loc-fee", "", "200.00", "人民币", "", "200.00", "人民币", "-400.00", "", ""),
    ("2030-07-05", "2030-07-06", "跨行消费", "overseas-shop-c", "", "88.00", "港币", "", "80.00", "人民币", "-480.00", "", ""),
    # A fee reversal: an income in the transaction columns, a negative booked expense.
    ("2030-07-06", "2030-07-06", "年费及工本费", "loc-fee", "200.00", "", "人民币", "", "-200.00", "人民币", "-280.00", "", ""),
    ("2030-07-10", "2030-07-10", "信用卡还款", "手机银行", "250.00", "", "人民币", "250.00", "", "人民币", "-30.00", "name-x", "6222****0000"),
    ("2030-07-12", "2030-07-12", "年费减免", "loc-fee", "0.00", "", "人民币", "0.00", "", "人民币", "-30.00", "", ""),
]  # fmt: skip


def detail_cells(row: DetailRow) -> list[str]:
    return [*row[:4], "CHN", *row[4:]]


def write_detail_csv(
    path: Path, rows: list[DetailRow] = DETAIL_ROWS, card: str = "1111"
) -> Path:
    def cell(value: str) -> str:
        return f'"{value:<20}\t"'

    lines = [
        "﻿明细查询文件下载",
        "",
        f'卡号: 6222****{card},"卡别名: "',
        "",
        "子账户类别: 0",
        "",
        ",".join(DETAIL_HEADER),
        *(
            ",".join(
                [
                    f"{row[0]:<15}\t",
                    f"{row[1]:<15}\t",
                    *map(cell, detail_cells(row)[2:]),
                ]
            )
            for row in reversed(rows)
        ),
        " ",
        '合计金额,,,,,"1,000.00   \t","1,000.00   \t",\t,"1,000.00   \t","1,000.00   \t",',
    ]
    path.write_bytes("\r\n".join(lines).encode("utf-8"))
    return path


def refund_pair_warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if "ignore_refund_pairs" in r.message]


ZABANK_PAGE_BREAK = "<page break>"
ZABANK_FCY = "Foreign-Currency Savings 外币活期储蓄"
_ZABANK_RECTS = (46, 112, 329, 404, 480, 555)
_ZABANK_ZEBRA = ((1.0, 1.0, 1.0), (0.95, 0.95, 0.96))
_ZABANK_SIZE = 5.0
_ZABANK_LINE = 7.0
# Left edges of the date and details columns, right edges of the amounts.
_ZABANK_DATE_X = 50
_ZABANK_DETAILS_X = 116
_ZABANK_AMOUNT_X1 = (400, 476, 551)


def write_zabank_pdf(
    path: Path,
    period: str,
    sections: Sequence[tuple[str | None, list[list[str]]] | str],
) -> Path:
    """A ZA Bank consolidated statement, laid out as the bank prints it.

    ``sections`` lists, in order: ``(heading, rows)`` tables, heading None for
    a section continued after a page break (the bank repeats only its column
    header); bare strings printed alone on a line, such as a savings pot
    heading; and ZABANK_PAGE_BREAK. A row is [date, details, deposit,
    withdrawal, balance], its details lines split by ``\\n``. The group
    heading ZABANK_FCY comes before the first heading of another currency
    than HKD, unless ``sections`` places it as a bare string.

    As in the bank's file, each page's header block, drawn at its top, comes
    last in the text stream, after every row.
    """
    doc = pymupdf.open()
    doc.new_page(width=595, height=842)

    def put(
        x: float, y: float, text: str, *, right: bool = False, page: int = -1
    ) -> None:
        if right:
            x -= pymupdf.get_text_length(
                text, fontname="china-s", fontsize=_ZABANK_SIZE
            )
        doc[page].insert_text((x, y), text, fontsize=_ZABANK_SIZE, fontname="china-s")

    def put_row(y: float, cells: Sequence[str]) -> None:
        put(_ZABANK_DATE_X, y, cells[0])
        put(_ZABANK_DETAILS_X, y, cells[1])
        for x1, text in zip(_ZABANK_AMOUNT_X1, cells[2:], strict=True):
            if text:
                put(x1, y, text, right=True)

    def draw_table(top: float, rows: list[list[str]]) -> float:
        put_row(
            top, ["Date", "Transaction Details", "Deposit", "Withdrawal", "Balance"]
        )
        put_row(top + _ZABANK_LINE, ["日期", "收支详情", "存入", "支出", "结余"])
        y = top + 2 * _ZABANK_LINE + 4
        for i, row in enumerate(rows):
            details = row[1].split("\n")
            height = len(details) * _ZABANK_LINE + 4
            for x0, x1 in pairwise(_ZABANK_RECTS):
                doc[-1].draw_rect(
                    pymupdf.Rect(x0, y - 6, x1, y - 6 + height),
                    color=None,
                    fill=_ZABANK_ZEBRA[i % 2],
                )
            put_row(y, [row[0], details[0], *row[2:]])
            for j, line in enumerate(details[1:], start=1):
                put(_ZABANK_DETAILS_X, y + j * _ZABANK_LINE, line)
            y += height
        return y

    put(40, 230, "Deposit Summary 存款摘要")
    put(225, 240, "HKD Savings 港元活期储蓄 (0.10%)")
    put(40, 260, "Transaction History 交易历史")
    y = 265.0
    foreign = False
    for item in sections:
        if item == ZABANK_PAGE_BREAK:
            doc.new_page(width=595, height=842)
            y = 200.0
            continue
        if isinstance(item, str):
            foreign = foreign or item == ZABANK_FCY
            y += 12
            put(48, y, item)
            continue
        heading, rows = item
        if heading is not None:
            if not foreign and not heading.startswith("HKD"):
                foreign = True
                y += 12
                put(48, y, ZABANK_FCY)
            y += 12
            put(48, y, heading)
        y = draw_table(y + 10, rows)
    put(40, y + 12, "Important Notice 重要提示")
    put(40, y + 22, "1. Please examine this statement.")

    for index in range(doc.page_count):
        put(139, 91, "CONSOLIDATED MONTHLY STATEMENT 综合月结单", page=index)
        put(218, 110, period, page=index)
        put(379, 164, "Account Number 账户号码: 000000000", page=index)
        put(398, 182, f"Statement Date 结单日期: {period.split(' - ')[1]}", page=index)
        if index == 0:
            put(40, 182, "TEST USER", page=index)
            put(40, 200, "FLAT A, 1 SAMPLE ROAD", page=index)
        put(40, 771, "ZA Bank Limited 众安银\u2f8f有限公司", page=index)
        put(40, 782, "1 SAMPLE ROAD, HONG KONG", page=index)
        put(498, 782, f"P.{index + 1} of {doc.page_count}", page=index)
        put(40, 795, "香港样例道1号", page=index)
        put(40, 805, "bank.za.group", page=index)
    doc.save(path)
    doc.close()
    return path
