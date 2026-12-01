from __future__ import annotations

import logging
from itertools import pairwise
from pathlib import Path

import fitz
import pytest
from beancount import loader as beancount_loader

from tests.helpers import (
    refund_pair_warnings,
    run_full_reconcile,
    run_full_reconcile_with_output,
)
from tests.providers.test_cmb_debit import create_cmb_debit_csv, create_cmb_debit_pdf
from tests.providers.test_cmbc_debit import _CARD as CMBC_CARD
from tests.providers.test_cmbc_debit import _build_statement as build_cmbc_pdf
from tests.providers.test_spdb_debit import _build_statement as build_spdb_pdf
from tests.providers.test_welab import (
    _BALANCE_EDGES_SHARING_AMOUNT,
    _CLOSING,
    _OPENING,
    _Statement,
)


def test_welab_debit_pairs_refund_tag_with_distinct_refs(tmp_path: Path) -> None:
    st = _Statement()
    st.put(40, 75, "Your Bank Statement (1 Feb 2030 - 28 Feb 2030) 你的银行月结单")
    st.put(
        40,
        90,
        "寰球钱包 核心账户 Global Wallet Core Account (包括智安存 Include Money Safe)",
    )
    st.section(
        "核心账户 Core Account (1010000000) - 人民币 CNY (包括智安存 Include Money Safe)"
    )
    st.balance("1 Feb 2030", _OPENING, "200.00", _BALANCE_EDGES_SHARING_AMOUNT)
    st.row(
        "5 Feb 2030",
        ["借记卡消费", "Debit Card spending"],
        ["WEIXIN*shop-a CHN Online", "Ref: FT01"],
        "-80.00",
    )
    st.row(
        "8 Feb 2030",
        ["借记卡退款", "Debit Card Refund"],
        ["WEIXIN*shop-a CHN Online", "Ref: FT02"],
        "80.00",
    )
    st.row(
        "10 Feb 2030",
        ["借记卡消费", "Debit Card spending"],
        ["WEIXIN*shop-b CHN Online", "Ref: FT03"],
        "-50.00",
    )
    st.row(
        "12 Feb 2030",
        ["收款", "Receive money"],
        ["Receive money from friend-c", "Ref: FT04"],
        "50.00",
    )
    st.balance("28 Feb 2030", _CLOSING, "200.00", _BALANCE_EDGES_SHARING_AMOUNT)
    statement = st.save(tmp_path / "welab_203002.pdf")

    match_result, content = run_full_reconcile_with_output(
        tmp_path,
        [statement],
        """\
providers:
  welab_debit:
    balance: true
    ignore_refund_pairs: true
    accounts:
      CNY: Assets:Bank:WeLab:CNY
""",
        """\
option "operating_currency" "CNY"

2020-01-01 open Assets:Bank:WeLab:CNY CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY
""",
    )

    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("FT01", "FT02")
    ]
    assert {t.order_id for t in match_result.missing} == {"FT03", "FT04"}
    assert "2030-03-01 balance Assets:Bank:WeLab:CNY  200.00 CNY" in content


def _write_zabank_pdf(path: Path) -> Path:
    cols = [30, 95, 390, 450, 515, 580]
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    def put(x: float, y: float, text: str) -> None:
        page.insert_text((x, y), text, fontsize=5.0, fontname="china-s")

    def draw_table(top: float, rows: list[list[str]]) -> float:
        y = top
        for row in rows:
            h = max(c.count("\n") + 1 for c in row) * 9.0 + 4
            for (x0, x1), cell in zip(pairwise(cols), row, strict=True):
                page.draw_rect(fitz.Rect(x0, y, x1, y + h), color=(0, 0, 0), width=0.5)
                for j, line in enumerate(cell.split("\n")):
                    put(x0 + 2, y + 7 + j * 9.0, line)
            y += h
        return y

    header = [
        "Date 日期",
        "Transaction Details 交易详情",
        "Deposit 存入",
        "Withdrawal 支出",
        "Balance 结余",
    ]
    put(40, 60, "ZA Bank 众安银行 Consolidated Statement 综合月结单")
    put(40, 72, "01 Mar 2030 - 31 Mar 2030")
    put(40, 100, "HKD Savings 港元活期储蓄")
    y = draw_table(
        110,
        [
            header,
            ["05 Mar 2030", "Card spending\nSHOP*B", "", "85.00", "915.00"],
            ["08 Mar 2030", "Card spending\nrefund\nSHOP*B", "85.00", "", "1,000.00"],
            ["10 Mar 2030", "Card spending\nSHOP*C", "", "60.00", "940.00"],
            ["12 Mar 2030", "Transfer in 转入\nCORP*REFUND", "60.00", "", "1,000.00"],
            [
                "13 Mar 2030",
                "FPS inward\n存入\nACME REFUND LTD",
                "60.00",
                "",
                "1,060.00",
            ],
            ["20 Mar 2030", "Annual fee\nBANK*FEE", "", "50.00", "1,010.00"],
            ["22 Mar 2030", "Annual fee refund\n年费返还", "50.00", "", "1,060.00"],
            ["24 Mar 2030", "Card spending\nSHOP*T", "", "40.00", "1,020.00"],
            ["25 Mar 2030", "Tax refund\n退税", "40.00", "", "1,060.00"],
        ],
    )
    put(40, y + 30, "CNY 人民币")
    draw_table(
        y + 40,
        [
            header,
            [
                "15 Mar 2030",
                "Card spending\n消费\nALIPAY*SHOP-A",
                "",
                "120.00",
                "880.00",
            ],
            [
                "18 Mar 2030",
                "Card spending reversal\n消费冲正\nALIPAY*SHOP-A",
                "120.00",
                "",
                "1,000.00",
            ],
        ],
    )
    doc.save(path)
    doc.close()
    return path


def test_zabank_debit_pairs_chinese_and_english_refund_details_across_lines(
    tmp_path: Path,
) -> None:
    statement = _write_zabank_pdf(tmp_path / "zabank_203003.pdf")
    ledger_text = """\
option "operating_currency" "HKD"

2020-01-01 open Assets:Bank:ZABank HKD,CNY
2020-01-01 open Expenses:Shopping
2020-01-01 open Expenses:FIXME
2020-01-01 open Income:FIXME
"""
    base_config = """\
providers:
  zabank_debit:
    accounts:
      HKD: Assets:Bank:ZABank
      CNY: Assets:Bank:ZABank

rules:
  - payee: "SHOP\\\\*B"
    target_description: "normalized-shop-b"
    contra_account: Expenses:Shopping
"""
    off_result, off_content = run_full_reconcile_with_output(
        tmp_path, [statement], base_config, ledger_text
    )
    assert len(off_result.missing) == 11
    assert '"ALIPAY*SHOP-A" "Card spending reversal"' in off_content
    forbidden_tokens = ("_is_refund", "_is_credit", "is_refund", "is_credit")
    for forbidden in forbidden_tokens:
        assert forbidden not in off_content
    _, off_errors, _ = beancount_loader.load_string(ledger_text + "\n" + off_content)
    assert off_errors == []

    match_result, content = run_full_reconcile_with_output(
        tmp_path,
        [statement],
        "defaults:\n  ignore_refund_pairs: true\n\n" + base_config,
        ledger_text,
    )

    assert {(p.currency, p.amount) for p, _r in match_result.ignored_refund_pairs} == {
        ("HKD", 85),
        ("CNY", 120),
    }
    assert [(t.payee, t.description, t.amount) for t in match_result.missing] == [
        ("SHOP*C", "Card spending", 60),
        ("CORP*REFUND", "Transfer in 转入", -60),
        (None, "FPS inward", -60),
        ("BANK*FEE", "Annual fee", 50),
        (None, "Annual fee refund", -50),
        ("SHOP*T", "Card spending", 40),
        (None, "Tax refund", -40),
    ]
    for forbidden in forbidden_tokens:
        assert forbidden not in content
    _, errors, _ = beancount_loader.load_string(ledger_text + "\n" + content)
    assert errors == []


def test_cmbc_and_spdb_debit_pair_refund_descriptions_and_keep_transfers(
    tmp_path: Path,
) -> None:
    cmbc_pdf = build_cmbc_pdf(
        tmp_path / "cmbc_debit.pdf",
        [
            [
                [
                    "卡",
                    CMBC_CARD,
                    "2030/04/05 10:00:00",
                    "快捷支付",
                    "-65.00",
                    "935.00",
                    "转账",
                    "网络银行",
                    "8101",
                    "商户甲/1001",
                    "",
                ],
                [
                    "卡",
                    CMBC_CARD,
                    "2030/04/07 10:00:00",
                    "快捷支付退款",
                    "65.00",
                    "1,000.00",
                    "转账",
                    "网络银行",
                    "8101",
                    "商户甲/1001",
                    "",
                ],
                [
                    "卡",
                    CMBC_CARD,
                    "2030/04/10 10:00:00",
                    "扫码付款",
                    "-40.00",
                    "960.00",
                    "转账",
                    "手机银行",
                    "8102",
                    "商户乙/1002",
                    "",
                ],
                [
                    "卡",
                    CMBC_CARD,
                    "2030/04/12 10:00:00",
                    "跨行转入",
                    "40.00",
                    "1,000.00",
                    "转账",
                    "手机银行",
                    "8102",
                    "亲友丙/1003",
                    "",
                ],
            ]
        ],
        period="2030/04/01-2030/04/30",
    )
    card_spdb = "62000000000\n01234"
    spdb_pdf = build_spdb_pdf(
        tmp_path / "spdb_debit.pdf",
        [
            [
                [
                    "20300305",
                    "100000",
                    card_spdb,
                    "网上支付-渠\n道",
                    "-35.00",
                    "965.00",
                    "商户丁",
                    "2001",
                    "",
                ],
                [
                    "20300307",
                    "100000",
                    card_spdb,
                    "网上支付-渠\n道退款",
                    "35.00",
                    "1000.00",
                    "商户丁",
                    "2001",
                    "",
                ],
                [
                    "20300310",
                    "100000",
                    card_spdb,
                    "网上支付-渠\n道",
                    "-20.00",
                    "980.00",
                    "商户戊",
                    "2002",
                    "",
                ],
                [
                    "20300312",
                    "100000",
                    card_spdb,
                    "汇入汇款\n30031200001",
                    "20.00",
                    "1000.00",
                    "亲友己",
                    "2003",
                    "退款备注",
                ],
            ]
        ],
        period="20300301-20300331",
    )

    match_result = run_full_reconcile(
        tmp_path,
        [cmbc_pdf, spdb_pdf],
        """\
defaults:
  ignore_refund_pairs: true

providers:
  cmbc_debit:
    accounts:
      "1111": Assets:Bank:CMBC
  spdb_debit:
    accounts:
      "1234": Assets:Bank:SPDB

rules:
  - payee: "商户甲"
    target_description: "normalized-cmbc"
    contra_account: Expenses:Shopping
  - payee: "商户丁"
    target_description: "normalized-spdb"
    contra_account: Expenses:Shopping
""",
        """\
option "operating_currency" "CNY"

2020-01-01 open Assets:Bank:CMBC CNY
2020-01-01 open Assets:Bank:SPDB CNY
2020-01-01 open Expenses:Shopping CNY
""",
    )

    assert {(p.provider, p.amount) for p, _r in match_result.ignored_refund_pairs} == {
        ("cmbc_debit", 65),
        ("spdb_debit", 35),
    }
    assert [(t.provider, t.payee, t.amount) for t in match_result.missing] == [
        ("cmbc_debit", "商户乙", 40),
        ("cmbc_debit", "亲友丙", -40),
        ("spdb_debit", "商户戊", 20),
        ("spdb_debit", "亲友己", -20),
    ]


def test_cmb_debit_csv_and_pdf_pair_refund_types_and_keep_distractors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pdf_path = create_cmb_debit_pdf(
        tmp_path / "CMB_1234.pdf",
        [
            [
                ("2030-01-04", "CNY", "-60.00", "940.00", "快捷支付", "shop-a 20880001"),
                ("2030-01-06", "CNY", "60.00", "1,000.00", "快捷退款", "shop-a 20880001"),
                ("2030-01-08", "CNY", "-85.00", "915.00", "转账汇款", "shop-b 62220002"),
                ("2030-01-10", "CNY", "85.00", "1,000.00", "转账退款", "shop-b 62220002"),
                ("2030-01-12", "CNY", "-45.00", "955.00", "数币兑出", "wallet-c 00990003"),
                ("2030-01-14", "CNY", "45.00", "1,000.00", "数币兑回退款", "wallet-c 00990003"),
                ("2030-01-16", "CNY", "-30.00", "970.00", "银联快捷支付", "shop-d 20880004"),
                ("2030-01-18", "CNY", "30.00", "1,000.00", "银联快捷支付", "shop-d 20880004"),
                ("2030-01-20", "CNY", "-25.00", "975.00", "快捷支付", "shop-e 20880005"),
                ("2030-01-22", "CNY", "25.00", "1,000.00", "冲补账处理", "shop-e 20880005"),
            ]
        ],
    )  # fmt: skip
    csv_path = create_cmb_debit_csv(
        tmp_path,
        [
            {"date": "20300222", "income": "20.00", "type": "冲补账处理", "remark": "账务调整"},
            {"date": "20300221", "income": "20.00", "type": "银联快捷支付", "remark": "shop-j"},
            {"date": "20300219", "expense": "20.00", "type": "银联快捷支付", "remark": "shop-j"},
            {"date": "20300217", "income": "35.00", "type": "汇入汇款", "remark": "亲友聚餐退款"},
            {"date": "20300215", "expense": "35.00", "type": "快捷支付", "remark": "支付宝-shop-i"},
            {"date": "20300213", "income": "55.00", "type": "数币兑回退款", "remark": "wallet-h"},
            {"date": "20300211", "expense": "55.00", "type": "数币兑出", "remark": "wallet-h"},
            {"date": "20300209", "income": "90.00", "type": "转账退款", "remark": "merchant-g"},
            {"date": "20300207", "expense": "90.00", "type": "转账汇款", "remark": "merchant-g"},
            {"date": "20300205", "income": "70.00", "type": "快捷退款", "remark": "支付宝-shop-f"},
            {"date": "20300203", "expense": "70.00", "type": "快捷支付", "remark": "支付宝-shop-f"},
        ],
        card_suffix="5678",
        filename="CMB_5678.csv",
    )  # fmt: skip
    ledger_text = """\
option "operating_currency" "CNY"

2020-01-01 open Assets:Bank:CMB:1234 CNY
2020-01-01 open Assets:Bank:CMB:5678 CNY
2020-01-01 open Expenses:Shopping CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY
"""
    base_config = """\
providers:
  cmb_debit:
    accounts:
      "1234": Assets:Bank:CMB:1234
      "5678": Assets:Bank:CMB:5678

rules:
  - payee: "shop-a"
    target_description: "normalized-cmb-pdf"
    contra_account: Expenses:Shopping
  - description: "shop-f"
    target_description: "normalized-cmb-csv"
    contra_account: Expenses:Shopping
"""

    off_result, off_content = run_full_reconcile_with_output(
        tmp_path, [pdf_path, csv_path], base_config, ledger_text
    )
    assert off_result.ignored_refund_pairs == []
    assert len(off_result.missing) == 21
    assert "Ignored refund pairs" not in off_content
    _, off_errors, _ = beancount_loader.load_string(ledger_text + "\n" + off_content)
    assert off_errors == []

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result, content = run_full_reconcile_with_output(
            tmp_path,
            [pdf_path, csv_path],
            "defaults:\n  ignore_refund_pairs: true\n\n" + base_config,
            ledger_text,
        )

    assert not refund_pair_warnings(caplog)
    assert [
        (p.card_last4, p.amount, r.metadata["type"])
        for p, r in match_result.ignored_refund_pairs
    ] == [
        ("1234", 60, "快捷退款"),
        ("1234", 85, "转账退款"),
        ("1234", 45, "数币兑回退款"),
        ("5678", 70, "快捷退款"),
        ("5678", 90, "转账退款"),
        ("5678", 55, "数币兑回退款"),
    ]
    assert [
        (t.card_last4, t.metadata["type"], t.amount) for t in match_result.missing
    ] == [
        ("1234", "银联快捷支付", 30),
        ("1234", "银联快捷支付", -30),
        ("1234", "快捷支付", 25),
        ("1234", "冲补账处理", -25),
        ("5678", "快捷支付", 35),
        ("5678", "汇入汇款", -35),
        ("5678", "银联快捷支付", 20),
        ("5678", "银联快捷支付", -20),
        ("5678", "冲补账处理", -20),
    ]
    _, errors, _ = beancount_loader.load_string(ledger_text + "\n" + content)
    assert errors == []


def test_cmb_debit_csv_same_day_refund_prefers_earlier_booked_purchase_and_latest_balance(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    csv_path = create_cmb_debit_csv(
        tmp_path,
        [
            {"date": "20300210", "time": "18:00:00", "expense": "15.00", "balance": "925.00", "type": "快捷支付", "remark": "latest-same-second"},
            {"date": "20300210", "time": "18:00:00", "expense": "10.00", "balance": "940.00", "type": "快捷支付", "remark": "earlier-same-second"},
            {"date": "20300210", "time": "15:00:00", "expense": "50.00", "balance": "950.00", "type": "快捷支付", "remark": "shop-after"},
            {"date": "20300210", "time": "12:00:00", "income": "50.00", "balance": "1000.00", "type": "快捷退款", "remark": "shop-before"},
            {"date": "20300210", "time": "09:00:00", "expense": "50.00", "balance": "950.00", "type": "快捷支付", "remark": "shop-before"},
        ],
        card_suffix="5678",
        filename="CMB_5678.csv",
    )  # fmt: skip
    ledger_text = """\
option "operating_currency" "CNY"

2020-01-01 open Assets:Bank:CMB:5678 CNY
2020-01-01 open Equity:Opening-Balances CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY

2030-01-01 * "Opening"
  Assets:Bank:CMB:5678  1000.00 CNY
  Equity:Opening-Balances
"""

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result, content = run_full_reconcile_with_output(
            tmp_path,
            [csv_path],
            """\
providers:
  cmb_debit:
    balance: true
    ignore_refund_pairs: true
    accounts:
      "5678": Assets:Bank:CMB:5678
""",
            ledger_text,
        )

    assert [
        (p.metadata["remark"], r.metadata["remark"])
        for p, r in match_result.ignored_refund_pairs
    ] == [("shop-before", "shop-before")]
    assert [t.metadata["remark"] for t in match_result.missing] == [
        "shop-after",
        "earlier-same-second",
        "latest-same-second",
    ]
    warnings = refund_pair_warnings(caplog)
    assert len(warnings) == 1
    assert "shop-before" in warnings[0].message
    assert "shop-after" not in warnings[0].message
    assert "2030-02-11 balance Assets:Bank:CMB:5678  925.00 CNY" in content
    _, errors, _ = beancount_loader.load_string(ledger_text + "\n" + content)
    assert errors == []
