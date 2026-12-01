from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import fitz
import pytest
from beancount import loader as beancount_loader

from bean_sieve.api import full_reconcile, reconcile
from bean_sieve.config.schema import Config
from bean_sieve.core.sieve import Sieve
from bean_sieve.core.types import Transaction
from tests.helpers import (
    create_bocom_eml,
    run_full_reconcile,
    run_full_reconcile_with_output,
    write_detail_csv,
)
from tests.providers.test_abc import (
    NEW_HEADER as ABC_NEW_HEADER,
)
from tests.providers.test_abc import (
    Row as AbcRow,
)
from tests.providers.test_abc import (
    create_abc_eml,
    detail_rows,
    spending,
)
from tests.providers.test_bocom import SLASH_DATE_ROW_HEADER as BOCOM_ROW_HEADER
from tests.providers.test_bosc import create_bosc_eml
from tests.providers.test_ccb import csv_row, write_ccb_csv, write_ccb_eml
from tests.providers.test_cgb import write_cgb_eml
from tests.providers.test_cib import create_cib_eml
from tests.providers.test_cmb import (
    _PDF_COLUMNS as CMB_PDF_COLUMNS,
)
from tests.providers.test_cmb import (
    _RMB as CMB_RMB,
)
from tests.providers.test_cmb import (
    create_cmb_eml,
    create_cmb_html_with_transactions,
    write_cmb_pdf,
)
from tests.providers.test_cmbc import (
    create_cmbc_eml,
    create_sectioned_html,
    create_single_table_html,
)
from tests.providers.test_cncb import create_cncb_xls
from tests.providers.test_hsbchk_credit import write_csv as write_hsbchk_csv
from tests.providers.test_hxb import create_hxb_eml
from tests.providers.test_icbc_credit import (
    write_export as write_icbc_export,
)
from tests.providers.test_icbc_credit import (
    write_statement_eml as write_icbc_eml,
)
from tests.providers.test_psbc import HEADERS as PSBC_HEADERS
from tests.providers.test_psbc import create_psbc_eml
from tests.providers.test_spdb import create_spdb_xls


class CreditRow(NamedTuple):
    day: int
    description: str
    amount: Decimal


SHARED_SCENARIO_ROWS: list[CreditRow] = [
    CreditRow(2, "消费 item-a", Decimal("60.00")),
    CreditRow(4, "退货-item-a", Decimal("-60.00")),
    CreditRow(6, "消费 item-b", Decimal("75.00")),
    CreditRow(8, "退款-item-b", Decimal("-75.00")),
    CreditRow(10, "消费 item-c", Decimal("40.00")),
    CreditRow(12, "网银还款", Decimal("-40.00")),
    CreditRow(14, "消费 item-d", Decimal("55.00")),
    CreditRow(16, "刷卡金返还", Decimal("-55.00")),
    CreditRow(18, "年费", Decimal("90.00")),
    CreditRow(20, "年费返还", Decimal("-90.00")),
]


def _build_abc_eml(
    tmp_path: Path,
    rows: list[CreditRow],
    *,
    card: str = "1234",
    rebate_used: Decimal | None = None,
) -> Path:
    abc_rows: list[AbcRow] = [
        (
            f"3005{r.day:02d}",
            f"3005{r.day:02d}",
            card,
            r.description,
            f"{-r.amount:.2f}/CNY",
            f"{-r.amount:.2f}/CNY",
        )
        for r in rows
    ]
    charges = spending(abc_rows)
    due = sum((r.amount for r in rows), Decimal(0)) - (rebate_used or Decimal(0))
    rebate_html = (
        f"\n<tr><td><span>本期使用刷卡金</span></td><td>{rebate_used:.2f}</td></tr>"
        if rebate_used is not None
        else ""
    )
    html = f"""<html><head><title>金穗信用卡电子对账单</title></head><body>
<table>
<tr><td><span>620000******{card}</span></td></tr>
<tr><td><span>2030/05/01-2030/05/31</span></td></tr>
<tr><td><span>本期应还款额</span></td></tr>
<tr><td>-{due:.2f}</td></tr>{rebate_html}
</table>
<table><tr><td><span>本期账单金额</span></td></tr></table>
<table><tr><td>{charges:.2f}</td></tr></table>
<table>
{ABC_NEW_HEADER}
{detail_rows(abc_rows)}
</table>
</body></html>"""
    path = tmp_path / "农业银行金穗信用卡2030年05月电子账单.eml"
    path.write_text(create_abc_eml(html), encoding="utf-8")
    return path


def _build_boc_pdf(tmp_path: Path, rows: list[CreditRow]) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    def put(x: float, y: float, text: str, size: float = 9) -> None:
        if text.isascii():
            page.insert_text((x, y), text, fontsize=size)
        else:
            page.insert_text((x, y), text, fontname="china-s", fontsize=size)

    put(30, 40, "中国银行信用卡账单", size=14)
    put(30, 90, "2030-06-20\n2030-05-31\n0.00")
    put(30, 140, "(卡号：0000000000001234)")
    xs = [30, 100, 170, 210, 420, 520]
    headers = ["交易日", "银行记账日", "卡号后四位", "交易描述", "存入", "支出"]
    for x, label in zip(xs, headers, strict=True):
        put(x, 165, label)
    put(520, 190, "Expenditure", size=7)
    cells_per_row = [
        [
            f"2030-05-{r.day:02d}",
            f"2030-05-{r.day:02d}",
            "1234",
            r.description,
            f"{-r.amount:.2f}" if r.amount < 0 else "",
            f"{r.amount:.2f}" if r.amount > 0 else "",
        ]
        for r in rows
    ]
    for ci, x in enumerate(xs):
        for ri, row in enumerate(cells_per_row):
            if row[ci]:
                put(x, 225 + ri * 22, row[ci])
    out = tmp_path / "中国银行信用卡2030年05月账单.pdf"
    doc.save(out)
    doc.close()
    return out


def _build_bosc_eml(tmp_path: Path, rows: list[CreditRow]) -> Path:
    body = "\n".join(
        f'<tr loop2="{i}"><td>2030年05月{r.day:02d}日</td><td>2030年05月{r.day:02d}日</td>'
        f"<td>{r.description}</td><td>{abs(r.amount):.2f}{'+' if r.amount > 0 else '-'}</td>"
        "<td>1234</td></tr>"
        for i, r in enumerate(rows, 1)
    )
    html = f"""<html><head><title>上海银行信用卡电子对账单</title></head><body>
<table><tr><td>对账周期：2030年05月01日-2030年05月31日</td></tr></table>
<table>{body}</table>
</body></html>"""
    path = tmp_path / "上海银行信用卡2030年05月电子对账单.eml"
    path.write_text(create_bosc_eml(html), encoding="utf-8")
    return path


def _build_cib_eml(tmp_path: Path, rows: list[CreditRow]) -> Path:
    body = "\n".join(
        f'<tr id="detail_tr_{i}">'
        f'<td><span id="detail_tdate_{i}">2030-05-{r.day:02d}</span></td>'
        f'<td><span id="detail_adate_{i}">2030-05-{r.day:02d}</span></td>'
        f'<td><span id="detail_desc1_{i}">{r.description}</span></td>'
        "<td></td>"
        f'<td><span id="detail_tamt_{i}">{r.amount:.2f}</span></td>'
        "</tr>"
        for i, r in enumerate(rows, 1)
    )
    html = f"""<html><head><title>兴业银行信用卡对账单</title></head><body>
<table><tr><td>2030/05/01-2030/05/31</td></tr></table>
<table id="detail_table_1">
<tr><td>卡号末四位 1234</td></tr>
{body}
</table>
</body></html>"""
    path = tmp_path / "兴业银行信用卡2030年05月电子账单.eml"
    path.write_text(create_cib_eml(html), encoding="utf-8")
    return path


def _build_cncb_xls(tmp_path: Path, rows: list[CreditRow]) -> Path:
    return create_cncb_xls(
        [
            [
                f"2030-05-{r.day:02d}",
                f"2030-05-{r.day:02d}",
                r.description,
                "1234",
                "人民币",
                "人民币",
                f"{r.amount:.2f}",
                f"{r.amount:.2f}",
            ]
            for r in rows
        ],
        tmp_path / "中信信用卡已出账单明细2030年05月.xls",
    )


def _build_hxb_eml(tmp_path: Path, rows: list[CreditRow]) -> Path:
    body = "\n".join(
        f"<table><tr><td>05/{r.day:02d}</td></tr><tr><td>05/{r.day:02d}</td></tr>"
        f"<tr><td>{r.description}</td></tr><tr><td>1234</td></tr>"
        f"<tr><td>{f'￥{r.amount:.2f}' if r.amount > 0 else f'-￥{-r.amount:.2f}'}</td></tr></table>"
        for r in rows
    )
    html = f"""<html><head><title>华夏信用卡对账单</title></head><body>
<div>2030/05/01-2030/05/31</div>
<table><tr><td>交易日</td></tr></table>
{body}
</body></html>"""
    path = tmp_path / "华夏信用卡-电子账单2030年05月.eml"
    path.write_text(create_hxb_eml(html), encoding="utf-8")
    return path


def _build_psbc_eml(tmp_path: Path, rows: list[CreditRow]) -> Path:
    return create_psbc_eml(
        tmp_path / "邮储银行信用卡电子账单2030年05月.eml",
        rows=[
            dict(
                zip(
                    PSBC_HEADERS,
                    (
                        f"203005{r.day:02d}",
                        f"203005{r.day:02d}",
                        r.description,
                        f"￥{r.amount:.2f}",
                        "1234",
                        "CHN",
                        "境内",
                    ),
                    strict=True,
                )
            )
            for r in rows
        ],
        period="2030/05/01-2030/05/31",
    )


def _build_spdb_xls(tmp_path: Path, rows: list[CreditRow]) -> Path:
    return create_spdb_xls(
        [
            [
                f"203005{r.day:02d}",
                f"203005{r.day:02d}",
                r.description,
                "1234",
                "主卡",
                "人民币",
                f"{r.amount:.2f}",
                "-",
            ]
            for r in rows
        ],
        tmp_path / "浦发银行信用卡交易明细2030年05月.xls",
    )


SHARED_PROVIDERS: list[tuple[str, Callable[[Path, list[CreditRow]], Path]]] = [
    ("abc_credit", _build_abc_eml),
    ("boc_credit", _build_boc_pdf),
    ("bosc_credit", _build_bosc_eml),
    ("cib_credit", _build_cib_eml),
    ("cncb_credit", _build_cncb_xls),
    ("hxb_credit", _build_hxb_eml),
    ("psbc_credit", _build_psbc_eml),
    ("spdb_credit", _build_spdb_xls),
]


@pytest.mark.parametrize(
    ("provider_id", "builder"),
    SHARED_PROVIDERS,
    ids=[pid for pid, _ in SHARED_PROVIDERS],
)
def test_shared_credit_providers_pair_refunds_and_keep_same_amount_distractors(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    provider_id: str,
    builder: Callable[[Path, list[CreditRow]], Path],
) -> None:
    statement = builder(tmp_path, SHARED_SCENARIO_ROWS)
    ledger = tmp_path / "ledger.bean"
    ledger.write_text(
        'option "operating_currency" "CNY"\n'
        "2020-01-01 open Liabilities:CreditCard:Test CNY\n",
        encoding="utf-8",
    )
    off_config = tmp_path / "off.yaml"
    off_config.write_text(
        f"""\
providers:
  {provider_id}:
    accounts:
      "1234": Liabilities:CreditCard:Test
""",
        encoding="utf-8",
    )
    off_result = full_reconcile([statement], ledger, config_path=off_config)
    assert off_result.match_result.ignored_refund_pairs == []
    assert len(off_result.match_result.missing) == 10

    on_config = tmp_path / "on.yaml"
    on_config.write_text(
        f"""\
providers:
  {provider_id}:
    accounts:
      "1234": Liabilities:CreditCard:Test
    ignore_refund_pairs: true
rules:
  - description: "退货-item-a"
    target_description: "normalized-return"
""",
        encoding="utf-8",
    )
    out = tmp_path / "pending.bean"
    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        on_result = full_reconcile(
            [statement],
            ledger,
            config_path=on_config,
            output_path=out,
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.amount, r.amount) for p, r in on_result.match_result.ignored_refund_pairs
    ] == [
        (Decimal("60.00"), Decimal("-60.00")),
        (Decimal("75.00"), Decimal("-75.00")),
    ]
    assert [(t.description, t.amount) for t in on_result.match_result.missing] == [
        ("消费 item-c", Decimal("40.00")),
        ("网银还款", Decimal("-40.00")),
        ("消费 item-d", Decimal("55.00")),
        ("刷卡金返还", Decimal("-55.00")),
        ("年费", Decimal("90.00")),
        ("年费返还", Decimal("-90.00")),
    ]
    assert "; Ignored refund pairs (2)" in out.read_text(encoding="utf-8")


def test_cgb_credit_strips_type_prefix_for_refunds_and_keeps_repayments(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    statement = write_cgb_eml(
        tmp_path / "广发信用卡2030年05月电子账单.eml",
        {
            "4321": [
                ("2030/05/02", "2030/05/03", "(消费)item-a", "80.00", "人民币", "80.00", "人民币"),
                ("2030/05/04", "2030/05/05", "(还款)退货-item-a", "-80.00", "人民币", "-80.00", "人民币"),
                ("2030/05/06", "2030/05/07", "(消费)item-b", "65.00", "人民币", "65.00", "人民币"),
                ("2030/05/08", "2030/05/09", "(还款)退款-item-b", "-65.00", "人民币", "-65.00", "人民币"),
                ("2030/05/10", "2030/05/11", "(消费)item-c", "95.00", "人民币", "95.00", "人民币"),
                ("2030/05/12", "2030/05/12", "(还款)网银还款", "-95.00", "人民币", "-95.00", "人民币"),
                ("2030/05/14", "2030/05/15", "(消费)item-d", "15.00", "人民币", "15.00", "人民币"),
                ("2030/05/16", "2030/05/16", "(赠送)活动返还", "-15.00", "人民币", "-15.00", "人民币"),
                ("2030/05/18", "2030/05/19", "(消费)item-e", "25.00", "人民币", "25.00", "人民币"),
                ("2030/05/20", "2030/05/20", "(赠送)退款补贴", "-25.00", "人民币", "-25.00", "人民币"),
            ]
        },
        cycle=("2030/05/01", "2030/05/31"),
    )  # fmt: skip

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [statement],
            """\
providers:
  cgb_credit:
    accounts:
      "4321": Liabilities:CreditCard:CGB:4321
    ignore_refund_pairs: true
rules:
  - description: "退货-item-a"
    target_description: "normalized-cgb-return"
""",
            'option "operating_currency" "CNY"\n'
            "2020-01-01 open Liabilities:CreditCard:CGB:4321 CNY\n",
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("(消费)item-a", Decimal("80.00"), Decimal("-80.00")),
        ("(消费)item-b", Decimal("65.00"), Decimal("-65.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("(消费)item-c", Decimal("95.00")),
        ("(还款)网银还款", Decimal("-95.00")),
        ("(消费)item-d", Decimal("15.00")),
        ("(赠送)活动返还", Decimal("-15.00")),
        ("(消费)item-e", Decimal("25.00")),
        ("(赠送)退款补贴", Decimal("-25.00")),
    ]


def test_hsbchk_credit_pairs_return_rows_and_keeps_payments(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    statement = write_hsbchk_csv(
        tmp_path,
        [
            '02/05/2030,03/05/2030,SHOP-A                   HONG KONG    HK,"-120.00"\t,HKD,POSTED,shop-a,HONG KONG,HKG,DEBIT',
            '04/05/2030,05/05/2030,RETURN:  SHOP-A          HONG KONG    HK,"120.00"\t,HKD,POSTED,shop-a,HONG KONG,HKG,CREDIT',
            '06/05/2030,07/05/2030,SHOP-B                   HONG KONG    HK,"-95.00"\t,HKD,POSTED,shop-b,HONG KONG,HKG,DEBIT',
            '08/05/2030,08/05/2030,PAYMENT - THANK YOU,"95.00"\t,HKD,POSTED,,,,CREDIT',
            '10/05/2030,11/05/2030,SHOP-C                   HONG KONG    HK,"-30.00"\t,HKD,POSTED,shop-c,HONG KONG,HKG,DEBIT',
            '12/05/2030,12/05/2030,CASH REBATE,"30.00"\t,HKD,POSTED,,,,CREDIT',
        ],
        filename="TransactionHistory_8888.csv",
    )

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [statement],
            """\
defaults:
  currency: HKD
providers:
  hsbchk_credit:
    accounts:
      "8888": Liabilities:CreditCard:HSBCHK:8888
    ignore_refund_pairs: true
rules:
  - description: "^RETURN:"
    target_description: "normalized-hsbc-return"
""",
            'option "operating_currency" "HKD"\n'
            "2020-01-01 open Liabilities:CreditCard:HSBCHK:8888 HKD\n",
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.payee, p.amount, r.amount) for p, r in match_result.ignored_refund_pairs
    ] == [
        ("shop-a", Decimal("120.00"), Decimal("-120.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("SHOP-B HONG KONG HK", Decimal("95.00")),
        ("PAYMENT - THANK YOU", Decimal("-95.00")),
        ("SHOP-C HONG KONG HK", Decimal("30.00")),
        ("CASH REBATE", Decimal("-30.00")),
    ]


def test_abc_credit_post_output_rebate_deduction_does_not_pair(
    tmp_path: Path,
) -> None:
    statement = _build_abc_eml(
        tmp_path,
        [
            CreditRow(2, "消费 item-a", Decimal("110.00")),
            CreditRow(4, "退货-item-a", Decimal("-110.00")),
            CreditRow(6, "消费 item-b", Decimal("15.00")),
        ],
        card="4321",
        rebate_used=Decimal("15.00"),
    )
    ledger = tmp_path / "ledger.bean"
    ledger.write_text(
        'option "operating_currency" "CNY"\n'
        "2020-01-01 open Liabilities:CreditCard:ABC:4321 CNY\n"
        "2020-01-01 open Income:Rebate:ABC CNY\n",
        encoding="utf-8",
    )
    config = tmp_path / "bean-sieve.yaml"
    config.write_text(
        """\
providers:
  abc_credit:
    accounts:
      "4321": Liabilities:CreditCard:ABC:4321
    rebate_income_account: Income:Rebate:ABC
    ignore_refund_pairs: true
""",
        encoding="utf-8",
    )
    out = tmp_path / "pending.bean"

    result = full_reconcile([statement], ledger, config_path=config, output_path=out)

    assert [
        (p.description, p.amount, r.amount)
        for p, r in result.match_result.ignored_refund_pairs
    ] == [
        ("消费 item-a", Decimal("110.00"), Decimal("-110.00")),
    ]
    assert [(t.description, t.amount) for t in result.match_result.missing] == [
        ("消费 item-b", Decimal("15.00")),
        ("刷卡金抵扣 (尾号4321)", Decimal("-15.00")),
    ]
    content = out.read_text(encoding="utf-8")
    assert "; --- 刷卡金抵扣 ---" in content
    assert '2030-05-31 * "农业银行" "刷卡金抵扣 (尾号4321)"' in content


def test_bocom_credit_pairs_payment_section_refunds_and_keeps_same_section_distractors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def row_html(day: int, desc: str, amount: str) -> str:
        return (
            f"<tr><td></td><td>05/{day:02d}</td><td>05/{day:02d}</td>"
            f"<td>4321</td><td>{desc}</td><td>CNY{amount}</td><td>CNY{amount}</td></tr>"
        )

    html = f"""<html><head><title>交通银行信用卡电子账单</title></head><body>
<table>
<tr><td>交通银行个人信用卡 622200******4321</td></tr>
<tr><td>账单周期 2030/05/01-2030/05/31</td></tr>
</table>
<table>
<tr><td>还款、退货、费用返还明细</td></tr>
<tr><td><table>{BOCOM_ROW_HEADER}
{row_html(4, "退货 item-a", "65.00")}
{row_html(8, "退款 item-b", "80.00")}
{row_html(12, "信用卡还款 转账还款", "45.00")}
{row_html(16, "刷卡金返还 活动抵扣", "35.00")}
{row_html(20, "费用返还 年费减免", "25.00")}
</table></td></tr>
<tr><td>消费、取现、其他费用明细</td></tr>
<tr><td><table>{BOCOM_ROW_HEADER}
{row_html(2, "消费 item-a", "65.00")}
{row_html(6, "消费 item-b", "80.00")}
{row_html(10, "消费 item-c", "45.00")}
{row_html(14, "消费 item-d", "35.00")}
{row_html(18, "消费 item-e", "25.00")}
</table></td></tr>
</table></body></html>"""
    statement = tmp_path / "交通银行个人信用卡2030年05月电子账单.eml"
    statement.write_text(create_bocom_eml(html), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [statement],
            """\
providers:
  bocom_credit:
    accounts:
      "4321": Liabilities:CreditCard:BOCOM:4321
    ignore_refund_pairs: true
rules:
  - description: "退货 item-a"
    target_description: "normalized-bocom-return"
""",
            'option "operating_currency" "CNY"\n'
            "2020-01-01 open Liabilities:CreditCard:BOCOM:4321 CNY\n",
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("消费 item-a", Decimal("65.00"), Decimal("-65.00")),
        ("消费 item-b", Decimal("80.00"), Decimal("-80.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("信用卡还款 转账还款", Decimal("-45.00")),
        ("刷卡金返还 活动抵扣", Decimal("-35.00")),
        ("费用返还 年费减免", Decimal("-25.00")),
        ("消费 item-c", Decimal("45.00")),
        ("消费 item-d", Decimal("35.00")),
        ("消费 item-e", Decimal("25.00")),
    ]

    non_payment_rows = [
        Transaction(
            date=date(2030, 5, 2),
            amount=Decimal("30.00"),
            currency="CNY",
            description="消费 item-f",
            account="Liabilities:CreditCard:BOCOM:4321",
            card_last4="4321",
            provider="bocom_credit",
            metadata={"section": "spending"},
        ),
        Transaction(
            date=date(2030, 5, 4),
            amount=Decimal("-30.00"),
            currency="CNY",
            description="退货 item-f",
            account="Liabilities:CreditCard:BOCOM:4321",
            card_last4="4321",
            provider="bocom_credit",
            metadata={"section": "unknown"},
        ),
    ]
    non_payment_result = reconcile(
        non_payment_rows,
        Sieve(),
        config=Config.from_dict(
            {"providers": {"bocom_credit": {"ignore_refund_pairs": True}}}
        ),
    )
    assert non_payment_result.match_result.ignored_refund_pairs == []
    assert len(non_payment_result.match_result.missing) == 2


def test_ccb_credit_pairs_refunds_and_excludes_tax_refunds(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    eml = write_ccb_eml(
        tmp_path / "中国建设银行信用卡电子账单2030年05月.eml",
        [
            ("2030-05-02", "2030-05-02", "4321", "store-a", "CNY", "70.00", "CNY", "70.00"),
            ("2030-05-04", "2030-05-04", "4321", "退货-store-a", "CNY", "-70.00", "CNY", "-70.00"),
            ("2030-05-06", "2030-05-06", "4321", "store-b", "CNY", "50.00", "CNY", "50.00"),
            ("2030-05-08", "2030-05-08", "4321", "银联入账 还款", "CNY", "-50.00", "CNY", "-50.00"),
        ],
        "2030/05/01-2030/05/31",
    )  # fmt: skip
    card = "6200000000004321"
    export = write_ccb_csv(
        tmp_path / "downfile.csv",
        [
            csv_row("20300612", "20300612", card, "费用", "-20.00", "冲减年费"),
            csv_row("20300610", "20300610", card, "消费", "20.00", "store-f"),
            csv_row("20300608", "20300608", card, "退货退税", "-30.00", "退税-store-e"),
            csv_row("20300607", "20300607", card, "消费", "30.00", "store-e"),
            csv_row(
                "20300606", "20300606", card, "退货退税", "-40.00", "退货退税-store-d"
            ),
            csv_row("20300605", "20300605", card, "消费", "40.00", "store-d"),
            csv_row("20300604", "20300604", card, "退货退税", "-85.00", "退款-store-c"),
            csv_row("20300602", "20300602", card, "消费", "85.00", "store-c"),
        ],
    )

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [eml, export],
            """\
providers:
  ccb_credit:
    accounts:
      "4321": Liabilities:CreditCard:CCB:4321
    ignore_refund_pairs: true
rules:
  - description: "退货-store-a"
    target_description: "normalized-ccb-return"
""",
            'option "operating_currency" "CNY"\n'
            "2020-01-01 open Liabilities:CreditCard:CCB:4321 CNY\n",
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("store-a", Decimal("70.00"), Decimal("-70.00")),
        ("store-c", Decimal("85.00"), Decimal("-85.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("store-b", Decimal("50.00")),
        ("银联入账 还款", Decimal("-50.00")),
        ("store-d", Decimal("40.00")),
        ("退货退税-store-d", Decimal("-40.00")),
        ("store-e", Decimal("30.00")),
        ("退税-store-e", Decimal("-30.00")),
        ("store-f", Decimal("20.00")),
        ("冲减年费", Decimal("-20.00")),
    ]


def test_icbc_credit_statement_pairs_refund_types_and_keeps_repayments(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    statement = write_icbc_eml(
        tmp_path / "中国工商银行客户对账单2030年05月.eml",
        [
            ("1111", "2030-05-02", "2030-05-02", "消费", ["store-a"], "60.00/RMB", "60.00/RMB(支出)"),
            ("1111", "2030-05-04", "2030-05-04", "退货", ["store-a"], "60.00/RMB", "60.00/RMB(存入)"),
            ("1111", "2030-05-06", "2030-05-06", "消费", ["store-b"], "75.00/RMB", "75.00/RMB(支出)"),
            ("1111", "2030-05-08", "2030-05-08", "退款", ["store-b"], "75.00/RMB", "75.00/RMB(存入)"),
            ("1111", "2030-05-10", "2030-05-10", "消费", ["store-c"], "90.00/RMB", "90.00/RMB(支出)"),
            ("1111", "2030-05-12", "2030-05-12", "信用卡还款", ["支付宝"], "90.00/RMB", "90.00/RMB(存入)"),
            ("1111", "2030-05-14", "2030-05-14", "白金卡年费", ["卡中心"], "100.00/RMB", "100.00/RMB(支出)"),
            ("1111", "2030-05-16", "2030-05-16", "年费及工本费", ["卡中心"], "100.00/RMB", "100.00/RMB(存入)"),
        ],
    )  # fmt: skip

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [statement],
            """\
providers:
  icbc_credit:
    accounts:
      "1111": Liabilities:CreditCard:ICBC:1111
    ignore_refund_pairs: true
rules:
  - description: "退货 store-a"
    target_description: "normalized-icbc-return"
""",
            'option "operating_currency" "CNY"\n'
            "2020-01-01 open Liabilities:CreditCard:ICBC:1111 CNY\n",
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("消费 store-a", Decimal("60.00"), Decimal("-60.00")),
        ("消费 store-b", Decimal("75.00"), Decimal("-75.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("消费 store-c", Decimal("90.00")),
        ("信用卡还款 支付宝", Decimal("-90.00")),
        ("白金卡年费 卡中心", Decimal("100.00")),
        ("年费及工本费 卡中心", Decimal("-100.00")),
    ]


def test_icbc_credit_exports_pair_negative_consumption_and_keep_negative_annual_fees(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    detail_csv = write_detail_csv(
        tmp_path / "hisdetail20300531.csv",
        [
            ("2030-05-02", "2030-05-02", "消费", "shop-a", "", "64.00", "人民币", "", "64.00", "人民币", "-64.00", "", ""),
            ("2030-05-04", "2030-05-04", "消费", "shop-a", "64.00", "", "人民币", "", "-64.00", "人民币", "0.00", "", ""),
            ("2030-05-06", "2030-05-06", "消费", "shop-b", "", "48.00", "人民币", "", "48.00", "人民币", "-48.00", "", ""),
            ("2030-05-08", "2030-05-08", "退货", "shop-b", "48.00", "", "人民币", "48.00", "", "人民币", "0.00", "", ""),
            ("2030-05-10", "2030-05-10", "消费", "shop-c", "", "52.00", "人民币", "", "52.00", "人民币", "-52.00", "", ""),
            ("2030-05-12", "2030-05-12", "退款", "shop-c", "52.00", "", "人民币", "52.00", "", "人民币", "0.00", "", ""),
            ("2030-05-14", "2030-05-14", "白金卡年费", "卡中心", "", "200.00", "人民币", "", "200.00", "人民币", "-200.00", "", ""),
            ("2030-05-16", "2030-05-16", "年费及工本费", "卡中心", "200.00", "", "人民币", "", "-200.00", "人民币", "0.00", "", ""),
            ("2030-05-18", "2030-05-18", "消费", "shop-d", "", "110.00", "人民币", "", "110.00", "人民币", "-110.00", "", ""),
            ("2030-05-20", "2030-05-20", "信用卡还款", "手机银行", "110.00", "", "人民币", "110.00", "", "人民币", "0.00", "", ""),
        ],
        card="1111",
    )  # fmt: skip
    history_pdf = write_icbc_export(
        tmp_path / "中国工商银行信用卡历史明细.pdf",
        [
            [
                ("2030-06-02", "10:00:00", "借", "人民币", "42.00", "人民币", "42.00", "-42.00", "", "", "消费", ["shop-e"]),
                ("2030-06-04", "11:00:00", "借", "人民币", "-42.00", "人民币", "-42.00", "0.00", "", "", "消费", ["shop-e"]),
                ("2030-06-06", "12:00:00", "借", "人民币", "200.00", "人民币", "200.00", "-200.00", "", "", "白金卡年费", ["卡中心"]),
                ("2030-06-08", "13:00:00", "借", "人民币", "-200.00", "人民币", "-200.00", "0.00", "", "", "年费及工本费", ["卡中心"]),
                ("2030-06-10", "14:00:00", "借", "人民币", "85.00", "人民币", "85.00", "-85.00", "", "", "消费", ["shop-f"]),
                ("2030-06-12", "15:00:00", "贷", "人民币", "85.00", "人民币", "85.00", "0.00", "", "", "转帐", ["手机银行"]),
            ]
        ],
        period="起止日期：2030-06-01 — 2030-06-30",
    )  # fmt: skip

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [detail_csv, history_pdf],
            """\
providers:
  icbc_credit:
    accounts:
      "1111": Liabilities:CreditCard:ICBC:1111
    ignore_refund_pairs: true
""",
            'option "operating_currency" "CNY"\n'
            "2020-01-01 open Liabilities:CreditCard:ICBC:1111 CNY\n",
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.description, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("消费 shop-a", Decimal("64.00"), "消费 shop-a", Decimal("-64.00")),
        ("消费 shop-b", Decimal("48.00"), "退货 shop-b", Decimal("-48.00")),
        ("消费 shop-c", Decimal("52.00"), "退款 shop-c", Decimal("-52.00")),
        ("消费 shop-e", Decimal("42.00"), "消费 shop-e", Decimal("-42.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("白金卡年费 卡中心", Decimal("200.00")),
        ("年费及工本费 卡中心", Decimal("-200.00")),
        ("消费 shop-d", Decimal("110.00")),
        ("信用卡还款 手机银行", Decimal("-110.00")),
        ("白金卡年费 卡中心", Decimal("200.00")),
        ("年费及工本费 卡中心", Decimal("-200.00")),
        ("消费 shop-f", Decimal("85.00")),
        ("转帐 手机银行", Decimal("-85.00")),
    ]


def test_cmb_credit_pdf_refund_section_pairs_without_refund_keyword_and_hides_internal_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pdf = write_cmb_pdf(
        tmp_path / "reissue-2030-05.pdf",
        [
            (
                CMB_RMB,
                [
                    ("消费", "", "", "", "", ""),
                    ("05/02", "05/03", "merchant-alpha", "73.40", "8765", "73.40(CN)"),
                    ("05/04", "05/05", "merchant-beta", "95.00", "4321", "95.00(CN)"),
                    ("05/06", "05/07", "merchant-gamma", "42.00", "4321", "42.00(CN)"),
                    ("05/08", "05/09", "merchant-delta", "38.00", "8765", "38.00(CN)"),
                    ("退款", "", "", "", "", ""),
                    ("05/10", "05/11", "merchant-alpha", "-73.40", "8765", "-73.40(CN)"),
                    ("05/12", "05/13", "merchant-delta", "-38.00", "8765", "-38.00(CN)"),
                    ("还款", "05/15", "银联在线网络还款", "-95.00", "4321", "-95.00"),
                    ("回馈", "05/17", "退款补贴", "-42.00", "4321", "-42.00"),
                ],
            )
        ],
        month="2030年05月",
        closing="2030年05月22日",
    )  # fmt: skip
    base_config = """\
providers:
  cmb_credit:
    accounts:
      "4321": Liabilities:CreditCard:CMB
      "8765": Liabilities:CreditCard:CMB
    posting_metadata:
      - card_last4
"""
    ledger_text = (
        'option "operating_currency" "CNY"\n'
        "2020-01-01 open Liabilities:CreditCard:CMB CNY\n"
        "2020-01-01 open Expenses:FIXME CNY\n"
        "2020-01-01 open Income:FIXME CNY\n"
    )
    off_result, off_content = run_full_reconcile_with_output(
        tmp_path, [pdf], base_config, ledger_text
    )
    assert off_result.ignored_refund_pairs == []
    assert "; Ignored refund pairs" not in off_content
    assert [(t.description, t.amount) for t in off_result.missing] == [
        ("merchant-alpha", Decimal("73.40")),
        ("merchant-beta", Decimal("95.00")),
        ("merchant-gamma", Decimal("42.00")),
        ("merchant-delta", Decimal("38.00")),
        ("merchant-alpha", Decimal("-73.40")),
        ("merchant-delta", Decimal("-38.00")),
        ("银联在线网络还款", Decimal("-95.00")),
        ("退款补贴", Decimal("-42.00")),
    ]
    for forbidden in (
        "_section",
        "section:",
        *(f': "{v}"' for v in ("消费", "退款", "还款", "回馈")),
    ):
        assert forbidden not in off_content
    _, off_errors, _ = beancount_loader.load_string(ledger_text + "\n" + off_content)
    assert off_errors == []

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result, content = run_full_reconcile_with_output(
            tmp_path,
            [pdf],
            base_config + "    ignore_refund_pairs: true\n",
            ledger_text,
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.description, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("merchant-alpha", Decimal("73.40"), "merchant-alpha", Decimal("-73.40")),
        ("merchant-delta", Decimal("38.00"), "merchant-delta", Decimal("-38.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("merchant-beta", Decimal("95.00")),
        ("merchant-gamma", Decimal("42.00")),
        ("银联在线网络还款", Decimal("-95.00")),
        ("退款补贴", Decimal("-42.00")),
    ]
    assert "; Ignored refund pairs (2)" in content
    for forbidden in (
        "_section",
        "section:",
        *(f': "{v}"' for v in ("消费", "退款", "还款", "回馈")),
    ):
        assert forbidden not in content
    _, errors, _ = beancount_loader.load_string(ledger_text + "\n" + content)
    assert errors == []


def test_cmb_credit_pdf_refund_section_survives_footer_and_continued_page(
    tmp_path: Path,
) -> None:
    pdf = write_cmb_pdf(
        tmp_path / "reissue-2030-06.pdf",
        [
            (
                CMB_RMB,
                [
                    ("消费", "", "", "", "", ""),
                    ("06/02", "06/03", "merchant-alpha", "73.40", "8765", "73.40(CN)"),
                    ("06/04", "06/05", "merchant-delta", "38.00", "8765", "38.00(CN)"),
                    ("退款", "", "", "", "", ""),
                    ("06/10", "06/11", "merchant-alpha", "-73.40", "8765", "-73.40(CN)"),
                ],
            )
        ],
        month="2030年06月",
        closing="2030年06月22日",
    )  # fmt: skip

    def put(page: fitz.Page, x: float, y: float, text: str) -> None:
        page.insert_text((x, y), text, fontname="china-s", fontsize=8)

    with fitz.open(pdf) as doc:
        put(doc[0], 43, 500, "温馨提示")
        page2 = doc.new_page(width=624, height=863)
        put(page2, 45, 126, "到期还款日")
        put(page2, 42, 133, CMB_RMB)
        for y, cells in (
            (
                140,
                (
                    "交易日",
                    "记账日",
                    "交易摘要",
                    "人民币金额",
                    "卡号末四位",
                    "交易地金额",
                ),
            ),
            (150, ("06/12", "06/13", "merchant-delta", "-38.00", "8765", "-38.00(CN)")),
        ):
            for x, text in zip(CMB_PDF_COLUMNS.values(), cells, strict=True):
                put(page2, x, y, text)
        put(page2, 40, 820, "招商银行信用卡对账单（个人消费卡账户 2030年06月）（补）")
        rewritten = tmp_path / "reissue-2030-06-multipage.pdf"
        doc.save(rewritten)

    match_result = run_full_reconcile(
        tmp_path,
        [rewritten],
        """\
providers:
  cmb_credit:
    accounts:
      "8765": Liabilities:CreditCard:CMB
    ignore_refund_pairs: true
""",
        'option "operating_currency" "CNY"\n'
        "2020-01-01 open Liabilities:CreditCard:CMB CNY\n",
    )
    assert [
        (p.description, p.amount, r.description, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("merchant-alpha", Decimal("73.40"), "merchant-alpha", Decimal("-73.40")),
        ("merchant-delta", Decimal("38.00"), "merchant-delta", Decimal("-38.00")),
    ]
    assert match_result.missing == []


def test_cmb_credit_pdf_trailing_section_label_carries_to_next_page_of_same_currency(
    tmp_path: Path,
) -> None:
    pdf = write_cmb_pdf(
        tmp_path / "reissue-2030-06.pdf",
        [
            (
                CMB_RMB,
                [
                    ("消费", "", "", "", "", ""),
                    ("06/02", "06/03", "merchant-alpha", "73.40", "8765", "73.40(CN)"),
                    ("06/04", "06/05", "merchant-beta", "52.00", "8765", "52.00(CN)"),
                    ("退款", "", "", "", "", ""),
                ],
            )
        ],
        month="2030年06月",
        closing="2030年06月22日",
    )  # fmt: skip

    def put(page: fitz.Page, x: float, y: float, text: str) -> None:
        page.insert_text((x, y), text, fontname="china-s", fontsize=8)

    def add_table_page(
        doc: fitz.Document,
        heading: str,
        rows: list[tuple[str, ...]],
    ) -> None:
        page = doc.new_page(width=624, height=863)
        put(page, 42, 120, heading)
        amount_header = "美元金额" if heading.startswith("美元") else "人民币金额"
        headers = (
            "交易日",
            "记账日",
            "交易摘要",
            amount_header,
            "卡号末四位",
            "交易地金额",
        )
        for x, label in zip(CMB_PDF_COLUMNS.values(), headers, strict=True):
            put(page, x, 134, label)
        y = 150.0
        for row in rows:
            for x, cell in zip(CMB_PDF_COLUMNS.values(), row, strict=True):
                if cell:
                    put(page, x, y, cell)
            y += 13
        put(page, 40, 820, "招商银行信用卡对账单（个人消费卡账户 2030年06月）（补）")

    with fitz.open(pdf) as doc:
        put(doc[0], 43, 500, "温馨提示")
        add_table_page(
            doc,
            CMB_RMB,
            [
                ("06/10", "06/11", "merchant-alpha", "-73.40", "8765", "-73.40(CN)"),
                ("回馈", "", "", "", "", ""),
            ],
        )
        add_table_page(
            doc,
            CMB_RMB,
            [
                ("06/12", "06/13", "merchant-beta", "-52.00", "8765", "-52.00(CN)"),
                ("退款", "", "", "", "", ""),
            ],
        )
        add_table_page(
            doc,
            "美元账户 USD A/C",
            [
                ("06/14", "06/15", "usd-shop", "25.00", "8765", "25.00(US)"),
                ("06/16", "06/17", "usd-shop", "-25.00", "8765", "-25.00(US)"),
            ],
        )
        rewritten = tmp_path / "reissue-2030-06-trailing.pdf"
        doc.save(rewritten)

    match_result = run_full_reconcile(
        tmp_path,
        [rewritten],
        """\
providers:
  cmb_credit:
    accounts:
      "8765": Liabilities:CreditCard:CMB
    ignore_refund_pairs: true
""",
        'option "operating_currency" "CNY"\n'
        "2020-01-01 open Liabilities:CreditCard:CMB CNY,USD\n",
    )
    assert [
        (p.description, p.amount, r.description, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("merchant-alpha", Decimal("73.40"), "merchant-alpha", Decimal("-73.40")),
    ]
    assert [(t.description, t.amount, t.currency) for t in match_result.missing] == [
        ("merchant-beta", Decimal("52.00"), "CNY"),
        ("merchant-beta", Decimal("-52.00"), "CNY"),
        ("usd-shop", Decimal("25.00"), "USD"),
        ("usd-shop", Decimal("-25.00"), "USD"),
    ]


def test_cmb_credit_eml_pairs_refund_descriptions_and_keeps_distractors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    html = create_cmb_html_with_transactions(
        [
            {"trans_date": "0502", "post_date": "0503", "description": "store-a", "card_last4": "8765", "amount": "68.00"},
            {"trans_date": "0504", "post_date": "0505", "description": "退款-store-a", "card_last4": "8765", "amount": "-68.00"},
            {"trans_date": "0506", "post_date": "0507", "description": "store-b", "card_last4": "4321", "amount": "52.00"},
            {"trans_date": "0508", "post_date": "0509", "description": "掌上生活返现", "card_last4": "4321", "amount": "-52.00"},
            {"trans_date": "0510", "post_date": "0511", "description": "store-c", "card_last4": "4321", "amount": "110.00"},
            {"trans_date": "", "post_date": "0512", "description": "银联在线网络还款", "card_last4": "4321", "amount": "-110.00"},
        ],
        statement_month="2030年05月",
    )  # fmt: skip
    eml = tmp_path / "招商银行信用卡电子账单2030年05月.eml"
    eml.write_text(create_cmb_eml(html), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [eml],
            """\
providers:
  cmb_credit:
    accounts:
      "4321": Liabilities:CreditCard:CMB
      "8765": Liabilities:CreditCard:CMB
    ignore_refund_pairs: true
rules:
  - description: "退款-store-a"
    target_description: "normalized-cmb-return"
""",
            'option "operating_currency" "CNY"\n'
            "2020-01-01 open Liabilities:CreditCard:CMB CNY\n",
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("store-a", Decimal("68.00"), Decimal("-68.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("store-b", Decimal("52.00")),
        ("掌上生活返现", Decimal("-52.00")),
        ("store-c", Decimal("110.00")),
        ("银联在线网络还款", Decimal("-110.00")),
    ]


def test_cmbc_credit_sectioned_and_single_table_pair_refunds_and_keep_distractors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    single = tmp_path / "民生信用卡2030年02月电子对账单.eml"
    single.write_text(
        create_cmbc_eml(
            create_single_table_html(
                [
                    ("02/03", "02/03", "merchant-delta", "47.00", "4321"),
                    ("02/05", "02/05", "退货-merchant-delta", "-47.00", "4321"),
                    ("02/07", "02/07", "merchant-epsilon", "59.00", "4321"),
                    ("02/09", "02/09", "银联入账还款", "-59.00", "4321"),
                ]
            ).replace("2030/03/20", "2030/02/20")
        ),
        encoding="utf-8",
    )
    sectioned = tmp_path / "民生信用卡2030年03月电子对账单.eml"
    sectioned.write_text(
        create_cmbc_eml(
            create_sectioned_html(
                {
                    "loopBand1": [
                        ("03/02", "03/02", "merchant-alpha", "88.00", "8765"),
                        ("03/04", "03/04", "merchant-beta", "64.00", "4321"),
                        ("03/06", "03/06", "merchant-gamma", "35.00", "4321"),
                    ],
                    "loopBand7": [
                        ("03/08", "03/08", "merchant-alpha", "-88.00", "8765"),
                    ],
                    "loopBand5": [
                        ("03/10", "03/10", "银联入账还款", "-64.00", "4321"),
                    ],
                    "loopBand9": [
                        ("03/12", "03/12", "退款补贴", "-35.00", "4321"),
                    ],
                }
            )
        ),
        encoding="utf-8",
    )
    base_config = """\
rules:
  - description: "退货-merchant-delta"
    target_description: "normalized-cmbc-return"
providers:
  cmbc_credit:
    accounts:
      "4321": Liabilities:CreditCard:CMBC
      "8765": Liabilities:CreditCard:CMBC
    posting_metadata:
      - card_last4
"""
    ledger_text = (
        'option "operating_currency" "CNY"\n'
        "2020-01-01 open Liabilities:CreditCard:CMBC CNY\n"
        "2020-01-01 open Expenses:FIXME CNY\n"
        "2020-01-01 open Income:FIXME CNY\n"
    )
    off_result, off_content = run_full_reconcile_with_output(
        tmp_path, [single, sectioned], base_config, ledger_text
    )
    assert off_result.ignored_refund_pairs == []
    assert "; Ignored refund pairs" not in off_content
    assert [(t.description, t.amount) for t in off_result.missing] == [
        ("merchant-delta", Decimal("47.00")),
        ("normalized-cmbc-return", Decimal("-47.00")),
        ("merchant-epsilon", Decimal("59.00")),
        ("银联入账还款", Decimal("-59.00")),
        ("merchant-alpha", Decimal("88.00")),
        ("merchant-beta", Decimal("64.00")),
        ("merchant-gamma", Decimal("35.00")),
        ("merchant-alpha", Decimal("-88.00")),
        ("银联入账还款", Decimal("-64.00")),
        ("退款补贴", Decimal("-35.00")),
    ]
    for forbidden in (
        "_section",
        "section:",
        *(f': "{v}"' for v in ("消费", "退货", "还款", "奖励返还")),
    ):
        assert forbidden not in off_content
    _, off_errors, _ = beancount_loader.load_string(ledger_text + "\n" + off_content)
    assert off_errors == []

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result, content = run_full_reconcile_with_output(
            tmp_path,
            [single, sectioned],
            base_config + "    ignore_refund_pairs: true\n",
            ledger_text,
        )

    assert not [r for r in caplog.records if "ignore_refund_pairs" in r.message]
    assert [
        (p.description, p.amount, r.description, r.amount)
        for p, r in match_result.ignored_refund_pairs
    ] == [
        (
            "merchant-delta",
            Decimal("47.00"),
            "normalized-cmbc-return",
            Decimal("-47.00"),
        ),
        ("merchant-alpha", Decimal("88.00"), "merchant-alpha", Decimal("-88.00")),
    ]
    assert [(t.description, t.amount) for t in match_result.missing] == [
        ("merchant-epsilon", Decimal("59.00")),
        ("银联入账还款", Decimal("-59.00")),
        ("merchant-beta", Decimal("64.00")),
        ("merchant-gamma", Decimal("35.00")),
        ("银联入账还款", Decimal("-64.00")),
        ("退款补贴", Decimal("-35.00")),
    ]
    assert "; Ignored refund pairs (2)" in content
    for forbidden in (
        "_section",
        "section:",
        *(f': "{v}"' for v in ("消费", "退货", "还款", "奖励返还")),
    ):
        assert forbidden not in content
    _, errors, _ = beancount_loader.load_string(ledger_text + "\n" + content)
    assert errors == []
