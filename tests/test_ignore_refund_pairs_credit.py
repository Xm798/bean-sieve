from __future__ import annotations

import logging
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import fitz
import pytest

from bean_sieve.api import full_reconcile
from tests.helpers import run_full_reconcile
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
from tests.providers.test_bosc import create_bosc_eml
from tests.providers.test_cgb import write_cgb_eml
from tests.providers.test_cib import create_cib_eml
from tests.providers.test_cncb import create_cncb_xls
from tests.providers.test_hsbchk_credit import write_csv as write_hsbchk_csv
from tests.providers.test_hxb import create_hxb_eml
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
