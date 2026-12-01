import base64
from datetime import date
from pathlib import Path

from bean_sieve.api import full_reconcile
from bean_sieve.core.coverage import CoverageEntry, CoverageSelection, select
from bean_sieve.core.sieve import Sieve, SieveConfig
from bean_sieve.core.types import MatchResult, Transaction
from bean_sieve.providers.base import BaseProvider

ALIPAY_DATA_HEADER = (
    "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,"
    "交易状态,交易订单号,商家订单号,备注,"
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


def write_alipay_csv(
    tmp_path: Path,
    rows: list[str],
    *,
    filename: str = "alipay.csv",
    period: tuple[date, date] | None = None,
) -> Path:
    """Write a GBK Alipay export: 24 header lines, the column header, then rows."""
    period_line = (
        f"起始时间：[{period[0]} 00:00:00]    终止时间：[{period[1]} 23:59:59]"
        if period
        else ""
    )
    header = [
        "-" * 84,
        "导出信息：",
        "姓名：测试用户",
        "支付宝账户：test@example.com",
        period_line,
        "导出交易类型：[全部]",
        "导出时间：[2030-02-01 10:00:00]",
        f"共{len(rows)}笔记录",
        "收入：0笔 0.00元",
        "支出：0笔 0.00元",
        "不计收支：0笔 0.00元",
        "",
        "特别提示：",
        *(f"{i}.提示{i}" for i in range(1, 10)),
        "",
        "-" * 24 + "支付宝支付科技有限公司  电子客户回单" + "-" * 24,
    ]
    path = tmp_path / filename
    path.write_text(
        "\n".join([*header, ALIPAY_DATA_HEADER, *rows]) + "\n", encoding="gbk"
    )
    return path


def _write_reconcile_inputs(
    tmp_path: Path, config_yaml: str, ledger_text: str
) -> tuple[Path, Path]:
    config_path = tmp_path / "bean-sieve.yaml"
    config_path.write_text(config_yaml, encoding="utf-8")
    ledger_path = tmp_path / "main.bean"
    ledger_path.write_text(ledger_text, encoding="utf-8")
    return config_path, ledger_path


def run_full_reconcile(
    tmp_path: Path,
    statement_paths: list[Path],
    config_yaml: str,
    ledger_text: str,
    *,
    output_path: Path | None = None,
) -> MatchResult:
    """Write bean-sieve.yaml and main.bean, then reconcile the statements."""
    config_path, ledger_path = _write_reconcile_inputs(
        tmp_path, config_yaml, ledger_text
    )
    return full_reconcile(
        statement_paths=statement_paths,
        ledger_path=ledger_path,
        config_path=config_path,
        output_path=output_path,
    ).match_result


def run_full_reconcile_with_output(
    tmp_path: Path, statement_paths: list[Path], config_yaml: str, ledger_text: str
) -> tuple[MatchResult, str]:
    """Write config and ledger, run full_reconcile with output, and return (match_result, content)."""
    config_path, ledger_path = _write_reconcile_inputs(
        tmp_path, config_yaml, ledger_text
    )
    output_path = tmp_path / "pending.bean"
    result = full_reconcile(
        statement_paths=statement_paths,
        ledger_path=ledger_path,
        config_path=config_path,
        output_path=output_path,
    )
    return result.match_result, output_path.read_text(encoding="utf-8")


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
