from __future__ import annotations

import json
from pathlib import Path

from beancount import loader as beancount_loader

from tests.helpers import run_full_reconcile, run_full_reconcile_with_output
from tests.providers.test_app_store import _make_har, _make_purchase

WECHAT_HEADER = """\
微信支付账单明细,,,,,,,,,,
微信昵称：[示例用户],,,,,,,,,,
起始时间：[2030-05-01 00:00:00] 终止时间：[2030-05-31 23:59:59],,,,,,,,,,
导出类型：[全部],,,,,,,,,,
导出时间：[2030-06-01 09:00:00],,,,,,,,,,
,,,,,,,,,,
共1笔记录,,,,,,,,,,
收入：0笔 0.00元,,,,,,,,,,
支出：1笔 0.00元,,,,,,,,,,
中性交易：0笔 0.00元,,,,,,,,,,
注：,,,,,,,,,,
1. 提示1,,,,,,,,,,
2. 提示2,,,,,,,,,,
3. 提示3,,,,,,,,,,
,,,,,,,,,,
----------------------微信支付账单明细列表--------------------,,,,,,,,,,
交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注
"""

WECHAT_LEDGER = """\
option "operating_currency" "CNY"

2020-01-01 open Assets:WeChat:Balance CNY
2020-01-01 open Liabilities:CreditCard:CMB CNY
2020-01-01 open Assets:FIXME CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY
"""

WECHAT_BASE_CONFIG = """\
defaults:
  currency: CNY
  date_tolerance: 1

account_mappings:
  - pattern: "零钱"
    account: Assets:WeChat:Balance
  - pattern: "招商银行信用卡"
    account: Liabilities:CreditCard:CMB

providers:
  wechat:
    accounts:
      "零钱": Assets:WeChat:Balance
"""


def _write_wechat_csv(
    tmp_path: Path, rows: list[str], name: str = "微信账单.csv"
) -> Path:
    path = tmp_path / name
    path.write_text(WECHAT_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_wechat_red_packet_pairs_by_key_and_never_falls_back_by_amount(
    tmp_path: Path,
) -> None:
    statement = _write_wechat_csv(
        tmp_path,
        [
            "2030-05-03 09:00:00,商户消费,store-z,item-z,支出,¥20.00,零钱,已全额退款,M_PUR_20\t,MZ20\t,/",
            "2030-05-04 10:00:00,微信红包（单发）,friend-a,/,支出,¥50.00,零钱,已全额退款,RP_TX1\t,RP_M1\t,/",
            "2030-05-04 11:00:00,微信红包（单发）,friend-b,/,支出,¥50.00,零钱,已全额退款,RP_TX2\t,RP_M2\t,/",
            "2030-05-04 12:00:00,微信红包（单发）,friend-c,/,支出,¥35.00,招商银行信用卡(1234),已全额退款,RP_TX3\t,RP_M3\t,/",
            "2030-05-05 10:00:00,微信红包-退款,发出红包,/,收入,¥50.00,零钱,已退回零钱,RP_M1\t,/,/",
            "2030-05-05 12:00:00,微信红包-退款,发出红包,/,收入,¥35.00,/,已全额退款,RP_M3\t,/,/",
            "2030-05-06 10:00:00,微信红包-退款,发出红包,/,收入,¥20.00,零钱,已退回零钱,RP_ORPHAN_KEY\t,/,/",
            "2030-05-07 10:00:00,商户消费-退款,store-y,退款-item-y,收入,¥50.00,零钱,已退回零钱,M_ORPHAN_50\t,RY50\t,/",
            "2030-05-08 10:00:00,微信红包-退款,发出红包,斜杠单号红包退款,收入,¥20.00,零钱,已退回零钱,/,/,/",
            "2030-05-08 11:00:00,微信红包-退款,发出红包,空单号红包退款,收入,¥20.00,零钱,已退回零钱,,/,/",
        ],
    )

    _, off_content = run_full_reconcile_with_output(
        tmp_path,
        [statement],
        WECHAT_BASE_CONFIG + "    posting_metadata:\n      - method\n",
        WECHAT_LEDGER,
    )
    assert 'order_id: "RP_M3"' in off_content
    assert 'method: "/"' in off_content
    _, off_errors, _ = beancount_loader.load_string(WECHAT_LEDGER + "\n" + off_content)
    assert off_errors == []

    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        WECHAT_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        WECHAT_LEDGER,
    )

    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("RP_TX1", "RP_M1"),
        ("RP_TX3", "RP_M3"),
    ]
    assert {(t.order_id, t.description) for t in match_result.missing} == {
        ("M_PUR_20", "item-z"),
        ("RP_TX2", "微信红包（单发）"),
        ("RP_ORPHAN_KEY", "微信红包-退款"),
        ("M_ORPHAN_50", "退款-item-y"),
        ("/", "斜杠单号红包退款"),
        ("", "空单号红包退款"),
    }


def test_wechat_merchant_and_transfer_fallback_with_payee_mismatch_and_status_checks(
    tmp_path: Path,
) -> None:
    statement = _write_wechat_csv(
        tmp_path,
        [
            "2030-05-02 12:00:00,商户消费,shop-front-a,item-a,支出,¥45.00,零钱,已全额退款,TX_M1\t,M001\t,/",
            "2030-05-04 12:00:00,商户消费-退款,settlement-corp-a,退款-item-a,收入,¥45.00,零钱,已退回零钱,TX_MR1\t,R001\t,/",
            "2030-05-02 15:00:00,转账,friend-b,转账,支出,¥32.00,零钱,已全额退款,TX_T_OK\t,/,/",
            "2030-05-04 15:00:00,转账-退款,friend-b,转账退款,收入,¥32.00,零钱,已退回零钱,TX_TR_OK\t,/,/",
            "2030-05-03 14:00:00,转账,friend-b,转账,支出,¥30.00,零钱,已退款(¥30.00),TX_T1\t,/,/",
            "2030-05-05 14:00:00,转账-退款,friend-b,转账退款,收入,¥30.00,零钱,已退回零钱,TX_TR1\t,/,/",
            "2030-05-03 16:00:00,商户消费,shop-r,item-r,支出,¥40.00,招商银行信用卡(1234),已退款(¥40.00),TX_REB_40\t,M040\t,已优惠¥5.00",
            "2030-05-05 16:00:00,商户消费-退款,shop-r,退款-item-r,收入,¥40.00,招商银行信用卡(1234),已全额退款,TX_REB_REF_40\t,R040\t,/",
            "2030-05-03 18:00:00,商户消费,shop-s,item-s,支出,¥28.00,零钱,/,TX_SLASH_28\t,M028\t,/",
            "2030-05-05 18:00:00,商户消费-退款,shop-s,退款-item-s,收入,¥28.00,零钱,已退回零钱,TX_SLASH_REF_28\t,R028\t,/",
            "2030-05-06 09:00:00,商户消费,cafe-d,咖啡,支出,¥25.00,零钱,支付成功,TX_PAID_25\t,M004\t,/",
            "2030-05-06 10:00:00,商户消费,shop-c,item-c,支出,¥80.00,零钱,已退款(¥25.00),TX_PART_PUR\t,M003\t,/",
            "2030-05-07 10:00:00,商户消费-退款,shop-c,退款-item-c,收入,¥25.00,零钱,已退回零钱,TX_PART_REF\t,R003\t,/",
            "2030-05-08 10:00:00,商户消费-退款,shop-x,退款-item-x,收入,¥80.00,零钱,已退回零钱,TX_ORPHAN_80\t,R005\t,/",
            "2030-05-09 11:00:00,商户消费,shop-e,item-e,支出,¥18.00,零钱,已全额退款,TX_WAIT_18\t,M006\t,/",
            "2030-05-10 11:00:00,转账,friend-f,退款备注,收入,¥18.00,/,已存入零钱,TX_IN_18\t,/,/",
            "2030-05-11 11:00:00,退款,shop-e,退款-item-e,收入,¥18.00,零钱,已退回零钱,TX_BARE_REF_18\t,R006\t,/",
        ],
    )

    match_result = run_full_reconcile(
        tmp_path,
        [statement],
        WECHAT_BASE_CONFIG + "    ignore_refund_pairs: true\n",
        WECHAT_LEDGER,
    )

    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("TX_M1", "TX_MR1"),
        ("TX_T_OK", "TX_TR_OK"),
    ]
    assert {t.order_id for t in match_result.missing} == {
        "TX_T1",
        "TX_TR1",
        "TX_REB_40",
        "TX_REB_REF_40",
        "TX_SLASH_28",
        "TX_SLASH_REF_28",
        "TX_PAID_25",
        "TX_PART_PUR",
        "TX_PART_REF",
        "TX_ORPHAN_80",
        "TX_WAIT_18",
        "TX_IN_18",
        "TX_BARE_REF_18",
    }

    off_res = run_full_reconcile(
        tmp_path, [statement], WECHAT_BASE_CONFIG, WECHAT_LEDGER
    )
    assert off_res.ignored_refund_pairs == []
    assert len(off_res.missing) == 17


def test_app_store_pairs_credit_refunds_and_keeps_internal_flag_hidden(
    tmp_path: Path,
) -> None:
    har = _make_har(
        [
            _make_purchase(
                weborder="MXG0000000101",
                item_id="900000000000101",
                amount="¥18.00",
                pli_date="2030-07-08T04:00:00Z",
                item_name="年度订阅",
                detail="app-a",
            ),
            _make_purchase(
                weborder="MXG0000000102",
                item_id="900000000000102",
                amount="¥18.00",
                pli_date="2030-07-10T04:00:00Z",
                item_name="年度订阅",
                detail="app-a",
                is_credit=True,
            ),
            _make_purchase(
                weborder="MXG0000000103",
                item_id="900000000000103",
                amount="¥25.00",
                pli_date="2030-07-11T04:00:00Z",
                item_name="月度会员",
                detail="app-b",
            ),
            _make_purchase(
                weborder="MXG0000000104",
                item_id="900000000000104",
                amount="¥15.00",
                pli_date="2030-07-12T04:00:00Z",
                item_name="月度会员",
                detail="app-b",
                is_credit=True,
            ),
            _make_purchase(
                weborder="MXG0000000105",
                item_id="900000000000105",
                amount="¥30.00",
                pli_date="2030-07-13T04:00:00Z",
                item_name="礼包",
                detail="app-c",
            ),
            _make_purchase(
                weborder="MXG0000000106",
                item_id="900000000000106",
                amount="¥-30.00",
                pli_date="2030-07-14T04:00:00Z",
                item_name="调整",
                detail="app-c",
                is_credit=False,
            ),
        ]
    )
    statement = tmp_path / "reportaproblem.apple.com.har"
    statement.write_text(json.dumps(har, ensure_ascii=False), encoding="utf-8")
    ledger_text = """\
option "operating_currency" "CNY"

2020-01-01 open Assets:AppleID:Balance CNY
2020-01-01 open Assets:FIXME CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY
"""
    base_config = """\
providers:
  app_store:
    accounts:
      "Apple ID": Assets:AppleID:Balance
"""
    off_result, off_content = run_full_reconcile_with_output(
        tmp_path, [statement], base_config, ledger_text
    )
    assert len(off_result.missing) == 6
    assert 'order_id: "MXG0000000102-900000000000102"' in off_content
    forbidden_tokens = ("_is_refund", "_is_credit", "is_refund", "is_credit")
    for forbidden in forbidden_tokens:
        assert forbidden not in off_content
    _, off_errors, _ = beancount_loader.load_string(ledger_text + "\n" + off_content)
    assert off_errors == []

    match_result, content = run_full_reconcile_with_output(
        tmp_path,
        [statement],
        base_config + "    ignore_refund_pairs: true\n",
        ledger_text,
    )

    assert [(p.order_id, r.order_id) for p, r in match_result.ignored_refund_pairs] == [
        ("MXG0000000101-900000000000101", "MXG0000000102-900000000000102")
    ]
    assert {t.order_id for t in match_result.missing} == {
        "MXG0000000103-900000000000103",
        "MXG0000000104-900000000000104",
        "MXG0000000105-900000000000105",
        "MXG0000000106-900000000000106",
    }
    for forbidden in forbidden_tokens:
        assert forbidden not in content
    assert "; Ignored refund pairs (1)" in content
    _, errors, _ = beancount_loader.load_string(ledger_text + "\n" + content)
    assert errors == []
