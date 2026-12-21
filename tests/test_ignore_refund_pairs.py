from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest
from beancount import loader as beancount_loader
from click.testing import CliRunner

from bean_sieve.api import full_reconcile
from bean_sieve.cli import main as cli_main
from bean_sieve.core.types import ReconcileContext, ReconcileResult, Transaction
from bean_sieve.providers import PROVIDERS
from bean_sieve.providers.base import BaseProvider
from tests.helpers import (
    refund_pair_warnings,
    run_full_reconcile,
    run_full_reconcile_with_output,
    write_alipay_csv,
)
from tests.providers.test_hsbchk_debit import write_csv as write_hsbchk_debit_csv

ALIPAY_LEDGER = """\
option "operating_currency" "CNY"

2020-01-01 open Assets:Alipay:Balance CNY
2020-01-01 open Liabilities:Alipay:Huabei CNY
2020-01-01 open Assets:Bank:CMB CNY
2020-01-01 open Liabilities:CreditCard:CMB CNY
2020-01-01 open Expenses:Food:Meal CNY
2020-01-01 open Expenses:Shopping CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY
"""

ALIPAY_BASE_CONFIG = """\
defaults:
  currency: CNY
  date_tolerance: 1
  output_metadata:
    - time
    - order_id
    - source

account_mappings:
  - pattern: "余额"
    account: Assets:Alipay:Balance
  - pattern: "花呗"
    account: Liabilities:Alipay:Huabei
  - pattern: "招商银行信用卡"
    account: Liabilities:CreditCard:CMB
  - pattern: "招商银行储蓄卡"
    account: Assets:Bank:CMB

providers:
  alipay:
    accounts:
      "余额": Assets:Alipay:Balance
      "花呗": Liabilities:Alipay:Huabei
"""

MEITUAN_HEADER = """\
美团交易账单明细
美团用户名：[example_user]
起始时间：[2030-08-01] 终止时间：[2030-08-31]
导出交易类型：[全部]
导出时间：[2030-09-01 09:00:00]
""
共：1笔记录
支出：1笔 0.00元
收入：0笔 0.00元
不计收支：0笔 0.00元
""
特别提示：
1. 提示一
2. 提示二
3. 提示三
4. 提示四
5. 提示五
""
【美团交易账单明细列表】
交易创建时间,交易成功时间,交易类型,订单标题,收/支,支付方式,订单金额,实付金额,交易单号,商家单号,备注
"""

MEITUAN_LEDGER = """\
option "operating_currency" "CNY"

2020-01-01 open Liabilities:Meituan:YueFu CNY
2020-01-01 open Liabilities:CreditCard:CMB CNY
2020-01-01 open Expenses:Travel:Hotel CNY
2020-01-01 open Expenses:Food:Meal CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY
"""

MEITUAN_BASE_CONFIG = """\
defaults:
  currency: CNY
  date_tolerance: 1

account_mappings:
  - pattern: "招商银行信用卡"
    account: Liabilities:CreditCard:CMB

providers:
  meituan:
    accounts:
      "美团月付": Liabilities:Meituan:YueFu
"""

JD_HEADER = """\
导出信息：
京东账号名：jd_example
申请时间：2030-07-01 09:00:00
日期区间：2030-06-01 至 2030-06-30
导出交易类型：全部
导出交易场景：全部
共：1笔记录
收入：0笔，0.00元
支出：1笔，50.00元
不计收支：0笔，0.00元

特别提示
1.提示一；
2.提示二；
3.提示三；
4.提示四；
5.提示五；
6.提示六；
7.提示七；
8.提示八。

交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注
"""


def _write_file(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.write_text(text, encoding=encoding)
    return path


def _write_meituan_csv(
    tmp_path: Path,
    rows: list[tuple[str, str, str, str, str, str, str]],
    name: str = "美团账单.csv",
) -> Path:
    body = "".join(
        f'{dt},{dt},{tx_type},{title},{direction},{method},¥{amt},¥{amt},"{oid}\t","M{oid}\t",/\n'
        for dt, tx_type, title, direction, method, amt, oid in rows
    )
    return _write_file(tmp_path / name, MEITUAN_HEADER + body, encoding="utf-8-sig")


def _make_desc_provider(
    pid: str, build_txns: Callable[[Path, str], list[Transaction]]
) -> type[BaseProvider]:
    class _DescStub(BaseProvider):
        provider_id = pid
        provider_name = pid
        supported_formats = [".csv"]
        refund_by_description = True

        def parse(self, file_path: Path) -> list[Transaction]:
            return build_txns(file_path, self.provider_id)

    return _DescStub


def _reconcile_stub_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider_cls: type[BaseProvider],
    config_yaml: str,
    ledger_text: str,
    *,
    output_path: Path | None = None,
) -> ReconcileResult:
    monkeypatch.setitem(PROVIDERS, provider_cls.provider_id, provider_cls)
    stmt = _write_file(tmp_path / f"{provider_cls.provider_id}.csv", "")
    ledger = _write_file(tmp_path / f"{provider_cls.provider_id}.bean", ledger_text)
    config = _write_file(tmp_path / f"{provider_cls.provider_id}.yaml", config_yaml)
    return full_reconcile(
        [stmt],
        ledger,
        config_path=config,
        output_path=output_path,
        provider_id=provider_cls.provider_id,
    )


def test_option_off_leaves_refund_pair_in_missing(tmp_path: Path) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,80.00,余额,退款成功,ORD001_R001,M001,",
        ],
    )
    ledger = _write_file(tmp_path / "ledger.bean", ALIPAY_LEDGER)
    config = _write_file(tmp_path / "bean-sieve.yaml", ALIPAY_BASE_CONFIG)
    out = tmp_path / "pending.bean"

    result = full_reconcile([statement], ledger, config_path=config, output_path=out)

    assert len(result.match_result.missing) == 2
    assert len(result.processed) == 2
    assert result.match_result.ignored_refund_pairs == []
    content = out.read_text(encoding="utf-8")
    assert "Ignored refund pairs" not in content


def test_alipay_key_pairing_ignores_full_refunds_and_keeps_distractors(
    tmp_path: Path,
) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            # Old refund order ID format ({orig}_{suffix})
            "2030-03-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,80.00,余额,退款成功,ORD001_R001,M001,",
            # New refund order ID format ({orig}*REFUND_{suffix})
            "2030-03-08 11:00:00,日用百货,store-b,b@example.com,item-b,支出,60.00,余额,交易关闭,ORD002,M002,",
            "2030-03-09 12:00:00,退款,store-b,b@example.com,退款-item-b,不计收支,60.00,余额,退款成功,ORD002*REFUND_P01,M002,",
            # Distractor: repayment of same amount on same account (Huabei)
            "2030-03-04 19:00:00,交通出行,taxi-c,c@example.com,打车,支出,23.00,花呗,交易成功,ORD003,M003,",
            "2030-03-15 09:00:00,信用借还,花呗,,花呗主动还款,不计收支,23.00,招商银行储蓄卡(5678),交易成功,ORD004,,",
            # Distractor: same-amount transfer inflow on Balance
            "2030-03-02 08:30:00,餐饮美食,cafe-d,d@example.com,拿铁,支出,12.00,余额,交易成功,ORD005,M005,",
            "2030-03-16 10:00:00,转账红包,friend-e,e@example.com,转账,收入,12.00,余额,交易成功,ORD006,,",
        ],
    )
    ledger = _write_file(tmp_path / "ledger.bean", ALIPAY_LEDGER)
    config = _write_file(
        tmp_path / "bean-sieve.yaml",
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
    )
    out = tmp_path / "pending.bean"

    cli_result = CliRunner().invoke(
        cli_main,
        [
            "reconcile",
            str(statement),
            "-l",
            str(ledger),
            "-c",
            str(config),
            "-o",
            str(out),
        ],
    )
    assert cli_result.exit_code == 0, cli_result.output
    assert "Ignored refund pairs: 2" in cli_result.output

    result = full_reconcile([statement], ledger, config_path=config, output_path=out)
    assert len(result.match_result.ignored_refund_pairs) == 2
    assert {
        (p.payee, p.amount, r.date) for p, r in result.match_result.ignored_refund_pairs
    } == {
        ("store-a", Decimal("80.00"), date(2030, 3, 7)),
        ("store-b", Decimal("60.00"), date(2030, 3, 9)),
    }
    remaining_ids = {t.order_id for t in result.match_result.missing}
    assert remaining_ids == {"ORD003", "ORD004", "ORD005", "ORD006"}
    assert {t.order_id for t in result.processed} == remaining_ids

    content = out.read_text(encoding="utf-8")
    assert "; Ignored refund pairs (2)" in content
    assert (
        "2030-03-05" in content
        and "2030-03-07" in content
        and "80.00 CNY" in content
        and "store-a" in content
    )
    assert (
        "2030-03-08" in content
        and "2030-03-09" in content
        and "60.00 CNY" in content
        and "store-b" in content
    )
    assert "ORD001" not in content
    assert "ORD002" not in content

    _entries, errors, _opts = beancount_loader.load_string(
        ALIPAY_LEDGER + "\n" + content
    )
    assert errors == []


def test_alipay_keyed_refund_without_original_does_not_pair_unrelated_purchase(
    tmp_path: Path,
) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-04 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,ORDNEW,M001,",
            "2030-03-07 10:00:00,退款,store-old,old@example.com,退款-old,不计收支,80.00,余额,退款成功,ORDOLD_R001,M000,",
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        ALIPAY_LEDGER,
    )

    assert match_result.ignored_refund_pairs == []
    assert {t.order_id for t in match_result.missing} == {
        "ORDNEW",
        "ORDOLD_R001",
    }


def test_alipay_cross_file_key_pairing(tmp_path: Path) -> None:
    jan = write_alipay_csv(
        tmp_path,
        [
            "2030-01-29 10:00:00,日用百货,store-a,a@example.com,item-a,支出,70.00,余额,交易成功,ORDCROSS,M001,",
        ],
        filename="alipay_jan.csv",
    )
    feb = write_alipay_csv(
        tmp_path,
        [
            "2030-02-05 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,70.00,余额,退款成功,ORDCROSS_R001,M001,",
        ],
        filename="alipay_feb.csv",
    )
    ledger = _write_file(tmp_path / "ledger.bean", ALIPAY_LEDGER)
    config = _write_file(
        tmp_path / "bean-sieve.yaml",
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
    )

    result = full_reconcile([jan, feb], ledger, config_path=config)

    assert len(result.match_result.ignored_refund_pairs) == 1
    assert result.match_result.missing == []
    assert result.processed == []


def test_alipay_partial_refund_stays_in_missing(tmp_path: Path) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,30.00,余额,退款成功,ORD001_R001,M001,",
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        ALIPAY_LEDGER,
    )

    assert match_result.ignored_refund_pairs == []
    assert {t.order_id for t in match_result.missing} == {
        "ORD001",
        "ORD001_R001",
    }


@pytest.mark.parametrize(
    ("booked_entry", "expected_missing_id"),
    [
        (
            '2030-03-05 * "store-a" "item-a"\n'
            "  Assets:Alipay:Balance  -80.00 CNY\n"
            "  Expenses:Shopping\n",
            "ORD001_R001",
        ),
        (
            '2030-03-07 * "store-a" "退款-item-a"\n'
            "  Assets:Alipay:Balance  80.00 CNY\n"
            "  Income:FIXME\n",
            "ORD001",
        ),
    ],
    ids=["purchase_in_ledger", "refund_in_ledger"],
)
def test_one_side_booked_in_ledger_matches_without_extra(
    tmp_path: Path, booked_entry: str, expected_missing_id: str
) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,80.00,余额,退款成功,ORD001_R001,M001,",
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        ALIPAY_LEDGER + "\n" + booked_entry,
    )

    assert len(match_result.matched) == 1
    assert match_result.extra == []
    assert match_result.ignored_refund_pairs == []
    assert [t.order_id for t in match_result.missing] == [expected_missing_id]


def test_meituan_fallback_pairing_and_distractor(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    statement = _write_meituan_csv(
        tmp_path,
        [
            (
                "2030-08-07 10:00:00",
                "支付",
                "酒店丙-房费",
                "支出",
                "美团月付",
                "40.00",
                "TX01",
            ),
            (
                "2030-08-08 09:00:00",
                "退款",
                "酒店丙-房费",
                "收入",
                "美团月付",
                "40.00",
                "TX02",
            ),
            (
                "2030-08-10 08:00:00",
                "支付",
                "电费充值",
                "支出",
                "美团月付",
                "50.00",
                "TX03",
            ),
            (
                "2030-08-12 08:00:00",
                "返现",
                "平台活动-返现",
                "收入",
                "美团月付",
                "50.00",
                "TX04",
            ),
        ],
    )
    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [statement],
            MEITUAN_BASE_CONFIG + "    ignore_refund_pairs: true\n",
            MEITUAN_LEDGER,
        )

    assert not refund_pair_warnings(caplog)
    assert len(match_result.ignored_refund_pairs) == 1
    purchase, refund = match_result.ignored_refund_pairs[0]
    assert (purchase.order_id, refund.order_id) == ("TX01", "TX02")
    assert {t.order_id for t in match_result.missing} == {"TX03", "TX04"}


def test_nearest_preceding_candidate_and_row_seq_tiebreaker(tmp_path: Path) -> None:
    statement = _write_meituan_csv(
        tmp_path,
        [
            # Different dates: refund on 08-06 pairs with 08-04, leaving 08-01
            (
                "2030-08-01 10:00:00",
                "支付",
                "店甲-早购",
                "支出",
                "美团月付",
                "50.00",
                "D_EARLY",
            ),
            (
                "2030-08-04 10:00:00",
                "支付",
                "店乙-近购",
                "支出",
                "美团月付",
                "50.00",
                "D_NEAR",
            ),
            (
                "2030-08-06 10:00:00",
                "退款",
                "店乙-近购",
                "收入",
                "美团月付",
                "50.00",
                "D_REF",
            ),
            # Same day, two purchases before refund: nearest by _row_seq (S_SECOND) wins
            (
                "2030-08-10 09:00:00",
                "支付",
                "店丙-首笔",
                "支出",
                "美团月付",
                "30.00",
                "S_FIRST",
            ),
            (
                "2030-08-10 11:00:00",
                "支付",
                "店丁-次笔",
                "支出",
                "美团月付",
                "30.00",
                "S_SECOND",
            ),
            (
                "2030-08-10 14:00:00",
                "退款",
                "店丁-次笔",
                "收入",
                "美团月付",
                "30.00",
                "S_REF",
            ),
            # Same day, refund between two purchases: preceding row (B_BEFORE) wins
            (
                "2030-08-12 09:00:00",
                "支付",
                "店戊-前笔",
                "支出",
                "美团月付",
                "20.00",
                "B_BEFORE",
            ),
            (
                "2030-08-12 12:00:00",
                "退款",
                "店戊-前笔",
                "收入",
                "美团月付",
                "20.00",
                "B_REF",
            ),
            (
                "2030-08-12 16:00:00",
                "支付",
                "店己-后笔",
                "支出",
                "美团月付",
                "20.00",
                "B_AFTER",
            ),
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        MEITUAN_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        MEITUAN_LEDGER,
    )

    paired = {(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs}
    assert paired == {
        ("D_NEAR", "D_REF"),
        ("S_SECOND", "S_REF"),
        ("B_BEFORE", "B_REF"),
    }
    assert {t.order_id for t in match_result.missing} == {
        "D_EARLY",
        "S_FIRST",
        "B_AFTER",
    }


def test_ambiguous_fallback_candidates_warn_once_with_refund_and_chosen_purchase(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    statement = _write_meituan_csv(
        tmp_path,
        [
            (
                "2030-08-01 10:00:00",
                "支付",
                "店甲-早购",
                "支出",
                "美团月付",
                "50.00",
                "D_EARLY",
            ),
            (
                "2030-08-04 10:00:00",
                "支付",
                "店乙-近购",
                "支出",
                "美团月付",
                "50.00",
                "D_NEAR",
            ),
            (
                "2030-08-06 10:00:00",
                "退款",
                "退货方乙-退近购",
                "收入",
                "美团月付",
                "50.00",
                "D_REF",
            ),
            (
                "2030-08-10 09:00:00",
                "支付",
                "店丙-唯一候选",
                "支出",
                "美团月付",
                "30.00",
                "U_BEFORE",
            ),
            (
                "2030-08-11 09:00:00",
                "退款",
                "店丙-唯一候选",
                "收入",
                "美团月付",
                "30.00",
                "U_REF",
            ),
            (
                "2030-08-15 09:00:00",
                "支付",
                "店丁-晚于退款",
                "支出",
                "美团月付",
                "30.00",
                "U_AFTER",
            ),
        ],
    )

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [statement],
            MEITUAN_BASE_CONFIG
            + """\
    ignore_refund_pairs: true
rules:
  - payee: "店乙"
    target_payee: ""
    contra_account: Expenses:Shopping
""",
            MEITUAN_LEDGER + "2020-01-01 open Expenses:Shopping CNY\n",
        )

    assert {(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs} == {
        ("D_NEAR", "D_REF"),
        ("U_BEFORE", "U_REF"),
    }
    assert {t.order_id for t in match_result.missing} == {"D_EARLY", "U_AFTER"}

    warnings = refund_pair_warnings(caplog)
    assert len(warnings) == 1
    msg = warnings[0].message
    for expected in (
        "2030-08-06",
        "-50.00 CNY",
        "退货方乙",
        "2030-08-04",
        "50.00 CNY",
        "店乙",
    ):
        assert expected in msg
    assert "2030-08-01" not in msg
    assert "店甲" not in msg
    assert "None" not in msg


def test_keyed_refund_and_status_filtered_purchase_do_not_warn(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    alipay_csv = write_alipay_csv(
        tmp_path,
        [
            "2030-03-02 10:00:00,日用百货,store-other,o@example.com,item-other,支出,80.00,余额,交易成功,ORD000,M000,",
            "2030-03-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,80.00,余额,退款成功,ORD001_R001,M001,",
        ],
    )
    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [alipay_csv],
            ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
            ALIPAY_LEDGER,
        )

    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("ORD001", "ORD001_R001")
    ]
    assert [t.order_id for t in match_result.missing] == ["ORD000"]
    assert not refund_pair_warnings(caplog)


def test_each_row_pairs_at_most_once(tmp_path: Path) -> None:
    statement = _write_meituan_csv(
        tmp_path,
        [
            (
                "2030-08-05 10:00:00",
                "支付",
                "店甲-商品",
                "支出",
                "美团月付",
                "40.00",
                "P1",
            ),
            (
                "2030-08-06 10:00:00",
                "退款",
                "店甲-商品",
                "收入",
                "美团月付",
                "40.00",
                "R1",
            ),
            (
                "2030-08-07 10:00:00",
                "退款",
                "店甲-商品",
                "收入",
                "美团月付",
                "40.00",
                "R2",
            ),
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        MEITUAN_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        MEITUAN_LEDGER,
    )

    assert len(match_result.ignored_refund_pairs) == 1
    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("P1", "R1")
    ]
    assert [t.order_id for t in match_result.missing] == ["R2"]


def test_refund_before_purchase_stays_in_missing(tmp_path: Path) -> None:
    statement = _write_meituan_csv(
        tmp_path,
        [
            (
                "2030-08-02 10:00:00",
                "退款",
                "店甲-商品",
                "收入",
                "美团月付",
                "40.00",
                "R_EARLY",
            ),
            (
                "2030-08-05 10:00:00",
                "支付",
                "店甲-商品",
                "支出",
                "美团月付",
                "40.00",
                "P_LATE",
            ),
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        MEITUAN_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        MEITUAN_LEDGER,
    )

    assert match_result.ignored_refund_pairs == []
    assert {t.order_id for t in match_result.missing} == {"R_EARLY", "P_LATE"}


def test_cross_provider_and_cross_account_do_not_pair(tmp_path: Path) -> None:
    # Purchase on Alipay via CMB card 1234; refund on Meituan via CMB card 1234.
    alipay_csv = write_alipay_csv(
        tmp_path,
        [
            "2030-08-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,40.00,招商银行信用卡(1234),交易成功,ALI001,M001,",
        ],
    )
    # Plus Meituan purchase on YueFu vs Meituan refund on CMB card 1234 (cross-account).
    meituan_csv = _write_meituan_csv(
        tmp_path,
        [
            (
                "2030-08-06 10:00:00",
                "退款",
                "store-a-item-a",
                "收入",
                "招商银行信用卡(1234)",
                "40.00",
                "MT_REF1",
            ),
            (
                "2030-08-07 10:00:00",
                "支付",
                "店乙-商品",
                "支出",
                "美团月付",
                "60.00",
                "MT_PUR2",
            ),
            (
                "2030-08-08 10:00:00",
                "退款",
                "店乙-商品",
                "收入",
                "招商银行信用卡(1234)",
                "60.00",
                "MT_REF2",
            ),
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [alipay_csv, meituan_csv],
        """\
defaults:
  currency: CNY
  date_tolerance: 1
  ignore_refund_pairs: true

account_mappings:
  - pattern: "招商银行信用卡"
    account: Liabilities:CreditCard:CMB

providers:
  alipay:
    accounts:
      "余额": Assets:Alipay:Balance
  meituan:
    accounts:
      "美团月付": Liabilities:Meituan:YueFu
""",
        ALIPAY_LEDGER + "2020-01-01 open Liabilities:Meituan:YueFu CNY\n",
    )

    assert match_result.ignored_refund_pairs == []
    assert {t.order_id for t in match_result.missing} == {
        "ALI001",
        "MT_REF1",
        "MT_PUR2",
        "MT_REF2",
    }


def test_cross_card_and_cross_currency_on_same_account_do_not_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_cls = _make_desc_provider(
        "fake_bank_cc",
        lambda file_path, pid: [
            Transaction(
                date=date(2030, 5, 1),
                amount=Decimal("50.00"),
                currency="CNY",
                description="消费-merchant-a",
                card_last4="1111",
                order_id="C1",
                provider=pid,
                source_file=file_path,
            ),
            Transaction(
                date=date(2030, 5, 2),
                amount=Decimal("-50.00"),
                currency="CNY",
                description="退货-merchant-a",
                card_last4="2222",
                order_id="C2",
                provider=pid,
                source_file=file_path,
            ),
            Transaction(
                date=date(2030, 5, 3),
                amount=Decimal("-50.00"),
                currency="USD",
                description="退货-merchant-a",
                card_last4="1111",
                order_id="C3",
                provider=pid,
                source_file=file_path,
            ),
        ],
    )
    result = _reconcile_stub_provider(
        tmp_path,
        monkeypatch,
        provider_cls,
        """\
defaults:
  ignore_refund_pairs: true
providers:
  fake_bank_cc:
    accounts:
      "1111": Liabilities:Credit:Fake
      "2222": Liabilities:Credit:Fake
""",
        "2020-01-01 open Liabilities:Credit:Fake\n",
    )

    assert result.match_result.ignored_refund_pairs == []
    assert {t.order_id for t in result.match_result.missing} == {"C1", "C2", "C3"}


def test_is_refunded_false_blocks_fallback_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _StatusProvider(BaseProvider):
        provider_id = "fake_status"
        provider_name = "Fake Status"
        supported_formats = [".csv"]

        def is_refund(self, tx: Transaction) -> bool:
            return tx.is_income and tx.metadata.get("kind") == "refund"

        def is_refunded(self, tx: Transaction) -> bool | None:
            return tx.metadata.get("status") == "fully_refunded"

        def parse(self, file_path: Path) -> list[Transaction]:
            return [
                Transaction(
                    date=date(2030, 5, 1),
                    amount=Decimal("25.00"),
                    currency="CNY",
                    description="item-refunded",
                    order_id="P_OK",
                    provider=self.provider_id,
                    source_file=file_path,
                    metadata={"status": "fully_refunded", "method": "wallet"},
                ),
                Transaction(
                    date=date(2030, 5, 3),
                    amount=Decimal("25.00"),
                    currency="CNY",
                    description="item-paid",
                    order_id="P_NO",
                    provider=self.provider_id,
                    source_file=file_path,
                    metadata={"status": "paid", "method": "wallet"},
                ),
                Transaction(
                    date=date(2030, 5, 4),
                    amount=Decimal("-25.00"),
                    currency="CNY",
                    description="refund",
                    order_id="R1",
                    provider=self.provider_id,
                    source_file=file_path,
                    metadata={"kind": "refund", "method": "wallet"},
                ),
            ]

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        result = _reconcile_stub_provider(
            tmp_path,
            monkeypatch,
            _StatusProvider,
            """\
providers:
  fake_status:
    accounts:
      "wallet": Assets:Wallet:Fake
    ignore_refund_pairs: true
""",
            "2020-01-01 open Assets:Wallet:Fake CNY\n",
        )

    assert not refund_pair_warnings(caplog)
    assert [
        (p.order_id, r.order_id) for p, r in result.match_result.ignored_refund_pairs
    ] == [("P_OK", "R1")]
    assert [t.order_id for t in result.match_result.missing] == ["P_NO"]


def test_defaults_and_provider_override(tmp_path: Path) -> None:
    alipay_csv = write_alipay_csv(
        tmp_path,
        [
            "2030-08-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,A1,M1,",
            "2030-08-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,80.00,余额,退款成功,A1_R1,M1,",
        ],
    )
    meituan_csv = _write_meituan_csv(
        tmp_path,
        [
            (
                "2030-08-05 10:00:00",
                "支付",
                "店甲-餐",
                "支出",
                "美团月付",
                "40.00",
                "M1",
            ),
            (
                "2030-08-06 10:00:00",
                "退款",
                "店甲-餐",
                "收入",
                "美团月付",
                "40.00",
                "M2",
            ),
        ],
    )
    match_result = run_full_reconcile(
        tmp_path,
        [alipay_csv, meituan_csv],
        """\
defaults:
  ignore_refund_pairs: true

account_mappings:
  - pattern: "余额"
    account: Assets:Alipay:Balance

providers:
  alipay:
    accounts:
      "余额": Assets:Alipay:Balance
  meituan:
    accounts:
      "美团月付": Liabilities:Meituan:YueFu
    ignore_refund_pairs: false
""",
        ALIPAY_LEDGER + "2020-01-01 open Liabilities:Meituan:YueFu CNY\n",
    )

    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("A1", "A1_R1")
    ]
    assert {t.order_id for t in match_result.missing} == {"M1", "M2"}


def test_unsupported_provider_warns_only_when_explicitly_enabled(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    hsbc_a = write_hsbchk_debit_csv(
        tmp_path,
        [
            '02/08/2030,SHOP-A,"-50.00"\t,HKD,"950.00"\t,HKD',
            '03/08/2030,REFUND SHOP-A,"50.00"\t,HKD,"1,000.00"\t,HKD',
        ],
        filename="TransactionHistory_a.csv",
    )
    hsbc_b = write_hsbchk_debit_csv(
        tmp_path,
        [
            '10/08/2030,SHOP-B,"-20.00"\t,HKD,"980.00"\t,HKD',
        ],
        filename="TransactionHistory_b.csv",
    )
    ledger_text = "2020-01-01 open Assets:Bank:HSBCHK HKD\n"

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        res_global = run_full_reconcile(
            tmp_path,
            [hsbc_a, hsbc_b],
            """\
defaults:
  currency: HKD
  ignore_refund_pairs: true
providers:
  hsbchk_debit:
    accounts:
      default: Assets:Bank:HSBCHK
""",
            ledger_text,
        )
    assert res_global.ignored_refund_pairs == []
    assert len(res_global.missing) == 3
    assert not refund_pair_warnings(caplog)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        res_explicit = run_full_reconcile(
            tmp_path,
            [hsbc_a, hsbc_b],
            """\
defaults:
  currency: HKD
providers:
  hsbchk_debit:
    accounts:
      default: Assets:Bank:HSBCHK
    ignore_refund_pairs: true
""",
            ledger_text,
        )
    assert res_explicit.ignored_refund_pairs == []
    assert len(res_explicit.missing) == 3
    warnings = refund_pair_warnings(caplog)
    assert len(warnings) == 1
    assert "hsbchk_debit" in warnings[0].message


def test_jd_nets_refunds_without_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert not PROVIDERS["jd"].supports_refund_pairing()
    row = "2030-06-02 10:00:00\t,store-a,日用品,50.00,京东白条,交易成功,支出,日用百货,300001\t,400001\t,\n"
    jd_csv = _write_file(
        tmp_path / "京东交易流水.csv", JD_HEADER + row, encoding="utf-8-sig"
    )

    with caplog.at_level(logging.WARNING, logger="bean_sieve.api"):
        match_result = run_full_reconcile(
            tmp_path,
            [jd_csv],
            """\
providers:
  jd:
    accounts:
      "京东白条": Liabilities:JD:Baitiao
    ignore_refund_pairs: true
""",
            "2020-01-01 open Liabilities:JD:Baitiao CNY\n",
        )

    assert len(match_result.missing) == 1
    assert match_result.ignored_refund_pairs == []
    assert not refund_pair_warnings(caplog)


def test_post_output_hook_rows_do_not_participate_in_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _HookProvider(BaseProvider):
        provider_id = "fake_hook"
        provider_name = "Fake Hook"
        supported_formats = [".csv"]
        refund_by_tag = True

        def parse(self, file_path: Path) -> list[Transaction]:
            return [
                Transaction(
                    date=date(2030, 5, 5),
                    amount=Decimal("10.00"),
                    currency="CNY",
                    description="purchase-a",
                    order_id="P1",
                    card_last4="1234",
                    provider=self.provider_id,
                    source_file=file_path,
                )
            ]

        def post_output(
            self,
            content: str,
            result: ReconcileResult,
            context: ReconcileContext,  # noqa: ARG002
        ) -> str:
            # Mirrors abc_credit appending a rebate deduction to match_result.missing.
            hook_row = Transaction(
                date=date(2030, 5, 10),
                amount=Decimal("-10.00"),
                currency="CNY",
                description="刷卡金抵扣",
                order_id="HOOK1",
                card_last4="1234",
                account="Liabilities:Credit:Hook",
                tags=["refund"],
                provider=self.provider_id,
            )
            result.match_result.missing.append(hook_row)
            return content + "\n; hook appended\n"

    out = tmp_path / "pending.bean"
    result = _reconcile_stub_provider(
        tmp_path,
        monkeypatch,
        _HookProvider,
        """\
providers:
  fake_hook:
    accounts:
      "1234": Liabilities:Credit:Hook
    ignore_refund_pairs: true
""",
        "2020-01-01 open Liabilities:Credit:Hook CNY\n",
        output_path=out,
    )

    assert result.match_result.ignored_refund_pairs == []
    assert [t.order_id for t in result.match_result.missing] == ["P1", "HOOK1"]


def test_balance_directive_includes_ignored_refund_pair_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_cls = _make_desc_provider(
        "fake_bal",
        lambda file_path, pid: [
            Transaction(
                date=date(2030, 5, 1),
                time=time(9, 0, 0),
                amount=Decimal("100.00"),
                currency="CNY",
                description="purchase-a",
                card_last4="1234",
                provider=pid,
                source_file=file_path,
                metadata={"balance": "900.00"},
            ),
            Transaction(
                date=date(2030, 5, 2),
                time=time(10, 0, 0),
                amount=Decimal("50.00"),
                currency="CNY",
                description="purchase-b",
                card_last4="1234",
                provider=pid,
                source_file=file_path,
                metadata={"balance": "850.00"},
            ),
            Transaction(
                date=date(2030, 5, 3),
                time=time(11, 0, 0),
                amount=Decimal("-50.00"),
                currency="CNY",
                description="退款-purchase-b",
                card_last4="1234",
                provider=pid,
                source_file=file_path,
                metadata={"balance": "900.00"},
            ),
        ],
    )
    out = tmp_path / "pending.bean"
    result = _reconcile_stub_provider(
        tmp_path,
        monkeypatch,
        provider_cls,
        """\
providers:
  fake_bal:
    accounts:
      "1234": Assets:Bank:Fake
    balance: true
    ignore_refund_pairs: true
""",
        "2020-01-01 open Assets:Bank:Fake CNY\n",
        output_path=out,
    )

    assert len(result.match_result.ignored_refund_pairs) == 1
    content = out.read_text(encoding="utf-8")
    assert "2030-05-04 balance Assets:Bank:Fake  900.00 CNY" in content


def test_rules_interaction_with_ignored_refund_pairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. A user rule matching an ignored pair produces no output and no Categorized count.
    # 2. A user rule with ignore: true runs before pairing, so the remaining refund stays Missing.
    statement = _write_meituan_csv(
        tmp_path,
        [
            (
                "2030-08-05 10:00:00",
                "支付",
                "酒店丙-房费",
                "支出",
                "美团月付",
                "40.00",
                "P_RULE",
            ),
            (
                "2030-08-06 10:00:00",
                "退款",
                "酒店丙-房费",
                "收入",
                "美团月付",
                "40.00",
                "R_RULE",
            ),
            (
                "2030-08-07 10:00:00",
                "支付",
                "跳过店-跳过品",
                "支出",
                "美团月付",
                "25.00",
                "P_IGN",
            ),
            (
                "2030-08-08 10:00:00",
                "退款",
                "跳过店-跳过品",
                "收入",
                "美团月付",
                "25.00",
                "R_IGN",
            ),
        ],
    )
    ledger = _write_file(tmp_path / "ledger.bean", MEITUAN_LEDGER)
    config = _write_file(
        tmp_path / "bean-sieve.yaml",
        MEITUAN_BASE_CONFIG
        + """\
    ignore_refund_pairs: true

rules:
  - payee: "酒店丙"
    contra_account: Expenses:Travel:Hotel
  - description: "跳过品"
    direction: expense
    ignore: true
""",
    )
    out = tmp_path / "pending.bean"

    result = full_reconcile([statement], ledger, config_path=config, output_path=out)

    assert [
        (p.order_id, r.order_id) for p, r in result.match_result.ignored_refund_pairs
    ] == [("P_RULE", "R_RULE")]
    assert [t.order_id for t in result.processed] == ["R_IGN"]
    assert "Expenses:Travel:Hotel" not in out.read_text(encoding="utf-8")
    assert "Categorized: 0/1" in result.summary

    # 3. A user rule rewriting description via target_description still lets
    # refund_by_description recognise the original bank description.
    desc_bank = _make_desc_provider(
        "fake_desc_bank",
        lambda file_path, pid: [
            Transaction(
                date=date(2030, 5, 1),
                amount=Decimal("30.00"),
                currency="CNY",
                description="消费-shop-a",
                card_last4="1234",
                provider=pid,
                source_file=file_path,
            ),
            Transaction(
                date=date(2030, 5, 2),
                amount=Decimal("-30.00"),
                currency="CNY",
                description="退货-shop-a",
                card_last4="1234",
                provider=pid,
                source_file=file_path,
            ),
        ],
    )
    bank_res = _reconcile_stub_provider(
        tmp_path,
        monkeypatch,
        desc_bank,
        """\
providers:
  fake_desc_bank:
    accounts:
      "1234": Liabilities:Credit:Desc
    ignore_refund_pairs: true

rules:
  - description: "shop-a"
    target_description: "normalized-shop"
    contra_account: Expenses:Shopping
""",
        "2020-01-01 open Liabilities:Credit:Desc CNY\n",
    )
    assert len(bank_res.match_result.ignored_refund_pairs) == 1
    assert bank_res.processed == []


def test_booked_amount_only_ignores_original_amount_on_fx_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx_bank = _make_desc_provider(
        "fake_fx_bank",
        lambda file_path, pid: [
            Transaction(
                date=date(2030, 5, 1),
                amount=Decimal("700.00"),
                currency="CNY",
                description="消费-overseas-a",
                card_last4="1234",
                order_id="FX_PUR",
                provider=pid,
                source_file=file_path,
                metadata={"original_amount": "100.00", "original_currency": "USD"},
            ),
            Transaction(
                date=date(2030, 5, 4),
                amount=Decimal("-695.00"),
                currency="CNY",
                description="退货-overseas-a",
                card_last4="1234",
                order_id="FX_REF",
                provider=pid,
                source_file=file_path,
                metadata={"original_amount": "100.00", "original_currency": "USD"},
            ),
        ],
    )
    result = _reconcile_stub_provider(
        tmp_path,
        monkeypatch,
        fx_bank,
        """\
providers:
  fake_fx_bank:
    accounts:
      "1234": Liabilities:Credit:FX
    ignore_refund_pairs: true
""",
        "2020-01-01 open Liabilities:Credit:FX CNY\n",
    )

    assert result.match_result.ignored_refund_pairs == []
    assert {t.order_id for t in result.match_result.missing} == {"FX_PUR", "FX_REF"}


def test_alipay_empty_method_refund_pairs_by_key_while_different_account_does_not(
    tmp_path: Path,
) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,交易成功,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,80.00,,退款成功,ORD001_R001,M001,",
            "2030-03-08 10:00:00,日用百货,store-b,b@example.com,item-b,支出,40.00,花呗,交易成功,ORD002,M002,",
            "2030-03-09 10:00:00,退款,store-b,b@example.com,退款-item-b,不计收支,40.00,余额,退款成功,ORD002_R001,M002,",
            "2030-03-10 10:00:00,日用百货,store-c,c@example.com,item-c,支出,30.00,余额,交易成功,ORD003,M003,",
            "2030-03-11 10:00:00,退款,store-c,c@example.com,退款-item-c,不计收支,30.00,/,退款成功,ORD003_R001,M003,",
        ],
    )

    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        ALIPAY_LEDGER,
    )

    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("ORD001", "ORD001_R001")
    ]
    assert {t.order_id for t in match_result.missing} == {
        "ORD002",
        "ORD002_R001",
        "ORD003",
        "ORD003_R001",
    }


def test_refund_by_description_ignores_user_added_refund_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desc_only_bank = _make_desc_provider(
        "fake_desc_only",
        lambda file_path, pid: [
            Transaction(
                date=date(2030, 5, 1),
                amount=Decimal("50.00"),
                currency="CNY",
                description="消费-shop-a",
                card_last4="1234",
                order_id="P1",
                provider=pid,
                source_file=file_path,
            ),
            Transaction(
                date=date(2030, 5, 2),
                amount=Decimal("-50.00"),
                currency="CNY",
                description="活动返现",
                card_last4="1234",
                order_id="R1",
                provider=pid,
                source_file=file_path,
            ),
        ],
    )
    result = _reconcile_stub_provider(
        tmp_path,
        monkeypatch,
        desc_only_bank,
        """\
providers:
  fake_desc_only:
    accounts:
      "1234": Liabilities:Credit:DescOnly
    ignore_refund_pairs: true

rules:
  - description: "活动返现"
    tags: ["refund"]
""",
        "2020-01-01 open Liabilities:Credit:DescOnly CNY\n",
    )

    assert result.match_result.ignored_refund_pairs == []
    assert {t.order_id for t in result.match_result.missing} == {"P1", "R1"}


def test_ignored_refund_comment_preserves_original_payee_when_rule_clears_it(
    tmp_path: Path,
) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-05 10:00:00,日用百货,store-cleared,a@example.com,item-a,支出,80.00,余额,交易成功,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-cleared,a@example.com,退款-item-a,不计收支,80.00,余额,退款成功,ORD001_R001,M001,",
        ],
    )
    match_result, content = run_full_reconcile_with_output(
        tmp_path,
        [statement],
        ALIPAY_BASE_CONFIG
        + """\
    ignore_refund_pairs: true

rules:
  - payee: "store-cleared"
    target_payee: ""
    contra_account: Expenses:Shopping
""",
        ALIPAY_LEDGER,
    )

    assert len(match_result.ignored_refund_pairs) == 1
    assert "store-cleared" in content


def test_alipay_unkeyed_refund_does_not_pair_purchase_with_non_refunded_status(
    tmp_path: Path,
) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-05 10:00:00,日用百货,store-a,a@example.com,item-a,支出,80.00,余额,部分退款,ORD001,M001,",
            "2030-03-07 10:00:00,退款,store-a,a@example.com,退款-item-a,不计收支,80.00,余额,退款成功,UNKEYED001,M001,",
            "2030-03-08 10:00:00,其他,store-b,b@example.com,item-b,支出,50.00,余额,还款成功,ORD002,M002,",
            "2030-03-09 10:00:00,退款,store-b,b@example.com,退款-item-b,不计收支,50.00,余额,退款成功,UNKEYED002,M002,",
        ],
    )

    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        ALIPAY_LEDGER,
    )

    assert match_result.ignored_refund_pairs == []
    assert {t.order_id for t in match_result.missing} == {
        "ORD001",
        "UNKEYED001",
        "ORD002",
        "UNKEYED002",
    }


def test_alipay_multi_item_purchase_does_not_pair_with_refund_of_order_total(
    tmp_path: Path,
) -> None:
    statement = write_alipay_csv(
        tmp_path,
        [
            "2030-03-10 15:00:00,日用百货,store-a,a@example.com,item-a1,支出,50.00,余额,交易成功,ORD101,M101,",
            "2030-03-10 15:00:00,日用百货,store-a,a@example.com,item-a2,支出,30.00,余额,交易成功,ORD102,M102,",
            "2030-03-12 10:00:00,退款,store-a,a@example.com,退款-item-a1,不计收支,80.00,余额,退款成功,ORD101_R001,M101,",
        ],
    )

    match_result, output = run_full_reconcile_with_output(
        tmp_path,
        [statement],
        ALIPAY_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        ALIPAY_LEDGER,
    )

    # The refund's key names the 50.00 item, but it returns the 80.00 total
    # of both items, so no purchase row has its amount.
    assert match_result.ignored_refund_pairs == []
    assert [t.order_id for t in match_result.missing] == [
        "ORD101",
        "ORD102",
        "ORD101_R001",
    ]
    # The two items are one payment, written as one entry.
    assert output.count('"item-a1等2件"') == 1
    assert '"store-a" "item-a2"' not in output
