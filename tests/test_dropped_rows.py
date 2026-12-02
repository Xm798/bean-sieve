from __future__ import annotations

import json
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest
from click.testing import CliRunner, Result
from openpyxl import Workbook

from bean_sieve import api
from bean_sieve.cli import main
from bean_sieve.config.schema import Config, Rule, RuleAction, RuleCondition
from bean_sieve.core.coverage import Coverage
from bean_sieve.core.preset_rules import (
    PresetRule,
    PresetRuleAction,
    PresetRuleCondition,
)
from bean_sieve.core.types import (
    DroppedRow,
    DropReason,
    MatchResult,
    ParseResult,
    ReconcileResult,
    Transaction,
)
from bean_sieve.providers import PROVIDERS
from bean_sieve.providers.banks.debit.abc import ABCDebitProvider
from bean_sieve.providers.base import BaseProvider
from bean_sieve.providers.payment.alipay import AlipayProvider
from bean_sieve.providers.payment.jd import JDProvider
from bean_sieve.providers.payment.wechat import WechatProvider
from tests.helpers import (
    load_sieve,
    write_alipay_csv,
    write_wechat_csv,
    write_wechat_xlsx,
)
from tests.test_coverage import write_original_and_reissue

_UNREPORTED_STATEMENT = (
    Path(__file__).parent.parent / "examples" / "cmb_credit" / "reissue-2030-02.pdf"
)


def _run_cli(args: list[str]) -> Result:
    return CliRunner().invoke(main, args, terminal_width=200)


def _setup_alipay_reconcile(
    tmp_path: Path, rows: list[str], rules_yaml: str = ""
) -> tuple[Path, Path, Path]:
    statement = write_alipay_csv(tmp_path, rows)
    ledger = tmp_path / "main.bean"
    ledger.write_text(
        "1900-01-01 open Assets:Alipay\n1900-01-01 open Expenses:Food\n",
        encoding="utf-8",
    )
    config = tmp_path / "bean-sieve.yaml"
    config.write_text(
        'account_mappings:\n  - pattern: "余额"\n    account: Assets:Alipay\n'
        + rules_yaml,
        encoding="utf-8",
    )
    return statement, ledger, config


def _setup_alipay_mixed_drops(
    tmp_path: Path, *, closed_item: str = "closed-item"
) -> tuple[Path, Path, Path]:
    return _setup_alipay_reconcile(
        tmp_path,
        [
            "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
            "2030-01-03 10:00:00,其他,payee-b,b@example.com,ignore-me,支出,15.00,余额,交易成功,ORD002,M002,",
            "2030-01-04 10:00:00,其他,payee-c,c@example.com,zero-item,支出,0.00,余额,交易成功,ORD003,M003,",
            f"2030-01-05 10:00:00,其他,payee-d,d@example.com,{closed_item},支出,25.00,余额,交易关闭,ORD004,M004,",
        ],
        rules_yaml='rules:\n  - description: "ignore-me"\n    ignore: true\n',
    )


class TestDropTypes:
    def test_drop_reason_error_classification(self):
        assert DropReason.UNKNOWN_TX_TYPE.is_error is True
        assert DropReason.PARSE_ERROR.is_error is True
        assert DropReason.STATUS_FILTER.is_error is False
        assert DropReason.ZERO_AMOUNT.is_error is False
        assert DropReason.TYPE_FILTER.is_error is False
        assert DropReason.IGNORE_RULE.is_error is False

    def test_dropped_row_to_dict_is_json_serializable(self):
        row = DroppedRow(
            reason=DropReason.STATUS_FILTER,
            raw="2030-01-02 10:00:00,item-a,交易关闭",
            provider="alipay",
            source_file=Path("statement.csv"),
            source_line=27,
            detail="交易关闭",
        )
        data = json.loads(json.dumps(row.to_dict()))
        assert data == {
            "reason": "status_filter",
            "raw": "2030-01-02 10:00:00,item-a,交易关闭",
            "provider": "alipay",
            "source_file": "statement.csv",
            "source_line": 27,
            "detail": "交易关闭",
        }

    def test_parse_result_defaults(self):
        empty = ParseResult()
        assert empty.transactions == []
        assert empty.dropped_rows == []
        assert empty.unreported_providers == []

    def test_reconcile_result_defaults_empty_drops(self):
        res = ReconcileResult(match_result=MatchResult())
        assert res.dropped_rows == []
        assert res.unreported_providers == []


class TestBaseProviderDrops:
    def test_default_provider_does_not_report_drops(self):
        class _SilentProvider(BaseProvider):
            provider_id = "fake_silent"
            provider_name = "Fake Silent"
            supported_formats = [".csv"]

            def parse(self, file_path: Path) -> list[Transaction]:  # noqa: ARG002
                return []

        provider = _SilentProvider()
        assert provider.reports_drops is False
        assert provider.parse(Path("a.csv")) == []
        assert provider.dropped_rows == []

    def test_reporting_provider_records_and_resets_per_parse(self):
        class _ReportingProvider(BaseProvider):
            provider_id = "fake_reporting"
            provider_name = "Fake Reporting"
            supported_formats = [".csv"]
            reports_drops = True

            def parse(self, file_path: Path) -> list[Transaction]:
                self._reset_drops()
                self._record_drop(
                    DropReason.PARSE_ERROR,
                    raw=f"bad row in {file_path.name}",
                    source_file=file_path,
                    source_line=2,
                    detail="bad amount",
                )
                return []

        provider = _ReportingProvider()
        provider.parse(Path("first.csv"))
        first_drops = provider.dropped_rows
        assert len(first_drops) == 1
        assert first_drops[0].provider == "fake_reporting"
        assert first_drops[0].source_file == Path("first.csv")

        provider.parse(Path("second.csv"))
        second_drops = provider.dropped_rows
        assert len(second_drops) == 1
        assert second_drops[0].source_file == Path("second.csv")
        assert first_drops[0].source_file == Path("first.csv")


class TestAlipayDrops:
    def test_records_all_drop_categories(self, tmp_path: Path):
        csv_path = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-02 10:05:00,其他,payee-b,b@example.com,item-b,未知收支,12.00,余额,交易成功,ORD002,M002,",
                "2030-01-02 10:10:00,其他,payee-c,c@example.com,item-c,支出,bad-amt,余额,交易成功,ORD003,M003,",
                "2030-01-02 10:15:00,其他,payee-d,d@example.com,item-d,支出,0.00,余额,交易成功,ORD004,M004,",
                "2030-01-02 10:20:00,其他,payee-e,e@example.com,item-e,支出,20.00,余额,交易关闭,ORD005,M005,",
                "2030-01-02 10:22:00,其他,payee-g,g@example.com,item-g,支出,25.00,余额,已关闭,ORD007,M007,",
                "2030-01-02 10:25:00,其他,payee-f,f@example.com,item-f,支出,30.00,余额,交易关闭,ORD006,M006,",
                "2030-01-02 10:30:00,退款,payee-f,f@example.com,退款-item-f,不计收支,30.00,,退款成功,ORD006_R,M006,",
                "2030-01-02 10:35:00,too,few",
                "---separator---",
                "注：本账单仅供参考",
            ],
        )

        provider = AlipayProvider()
        assert provider.reports_drops is True
        txns = provider.parse(csv_path)

        assert len(txns) == 3
        drops = provider.dropped_rows
        assert [d.reason for d in drops] == [
            DropReason.UNKNOWN_TX_TYPE,
            DropReason.PARSE_ERROR,
            DropReason.ZERO_AMOUNT,
            DropReason.PARSE_ERROR,
            DropReason.STATUS_FILTER,
            DropReason.STATUS_FILTER,
        ]
        assert all(d.provider == "alipay" and d.source_file == csv_path for d in drops)
        assert "payee-b" in drops[0].raw and drops[0].source_line == 27
        assert "bad-amt" in drops[1].raw and drops[1].source_line == 28
        assert "payee-d" in drops[2].raw and drops[2].source_line == 29
        assert (
            "2030-01-02 10:35:00,too,few" in drops[3].raw and drops[3].source_line == 34
        )
        assert "payee-e" in drops[4].raw and drops[4].source_line == 30
        assert "交易关闭" in drops[4].detail
        assert "payee-g" in drops[5].raw and drops[5].source_line == 31
        assert "已关闭" in drops[5].detail

    def test_clean_statement_records_no_drops(self, tmp_path: Path):
        csv_path = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
            ],
        )
        provider = AlipayProvider()
        txns = provider.parse(csv_path)
        assert len(txns) == 1
        assert provider.dropped_rows == []

    def test_empty_tx_type_uses_non_error_reasons_while_unknown_fails_strict(
        self, tmp_path: Path
    ):
        clean_empty_csv = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-02 10:05:00,其他,payee-b,b@example.com,closed-empty-1,,15.00,余额,交易关闭,ORD002,M002,",
                "2030-01-02 10:10:00,其他,payee-c,c@example.com,closed-empty-2,,20.00,余额,已关闭,ORD003,M003,",
                "2030-01-02 10:15:00,其他,payee-d,d@example.com,open-empty,,25.00,余额,交易成功,ORD004,M004,",
            ],
            filename="alipay_empty_type.csv",
        )
        res = api.parse_with_report([clean_empty_csv], strict=True)
        assert len(res.transactions) == 1
        assert [(d.reason, d.detail) for d in res.dropped_rows] == [
            (DropReason.STATUS_FILTER, "交易关闭"),
            (DropReason.STATUS_FILTER, "已关闭"),
            (DropReason.TYPE_FILTER, "收/支为空"),
        ]

        unknown_csv = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:20:00,其他,payee-e,e@example.com,unknown-type,新类型,30.00,余额,交易关闭,ORD005,M005,",
            ],
            filename="alipay_unknown_type.csv",
        )
        with pytest.raises(api.StrictDropError) as exc_info:
            api.parse_with_report([unknown_csv], strict=True)
        assert [(d.reason, d.detail) for d in exc_info.value.dropped_rows] == [
            (DropReason.UNKNOWN_TX_TYPE, "收/支: 新类型"),
        ]

    def test_skips_trailer_note_and_total_rows_but_records_broken_data_rows(
        self, tmp_path: Path
    ):
        clean_csv = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
                "---separator---",
                "共1笔记录",
                "1.特别提示：账单仅供参考",
                "合计,,,,,支出,10.00,,,,,",
            ],
            filename="alipay_trailers.csv",
        )
        res = api.parse_with_report([clean_csv], strict=True)
        assert len(res.transactions) == 1
        assert res.dropped_rows == []

        broken_csv = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,too,few",
                "2030-99-99 10:00:00,其他,payee-b,b@example.com,item-b,支出,10.00,余额,交易成功,ORD002,M002,",
            ],
            filename="alipay_broken.csv",
        )
        with pytest.raises(api.StrictDropError) as exc_info:
            api.parse_with_report([broken_csv], strict=True)
        assert [d.reason for d in exc_info.value.dropped_rows] == [
            DropReason.PARSE_ERROR,
            DropReason.PARSE_ERROR,
        ]


class TestWechatDrops:
    def test_csv_records_unknown_tx_type_and_parse_error(self, tmp_path: Path):
        csv_path = write_wechat_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,商户消费,payee-a,item-a,支出,¥10.00,零钱,支付成功,TX001,M001,/",
                "2030-01-02 10:05:00,神秘中性类型,payee-b,item-b,/,¥20.00,零钱,支付成功,TX002,M002,/",
                "not-a-date,商户消费,payee-c,item-c,支出,¥30.00,零钱,支付成功,TX003,M003,/",
                "too,few,cols",
            ],
        )
        provider = WechatProvider()
        assert provider.reports_drops is True
        txns = provider.parse(csv_path)

        assert len(txns) == 1
        drops = provider.dropped_rows
        assert [d.reason for d in drops] == [
            DropReason.UNKNOWN_TX_TYPE,
            DropReason.PARSE_ERROR,
            DropReason.PARSE_ERROR,
        ]
        assert "神秘中性类型" in drops[0].raw and drops[0].source_line == 5
        assert "神秘中性类型" in drops[0].detail
        assert "not-a-date" in drops[1].raw and drops[1].source_line == 6
        assert "too,few,cols" in drops[2].raw and drops[2].source_line == 7

    def test_xlsx_records_unknown_tx_type_and_parse_error(self, tmp_path: Path):
        xlsx_path = write_wechat_xlsx(
            tmp_path,
            [
                (
                    "2030-01-02 10:00:00",
                    "商户消费",
                    "payee-a",
                    "item-a",
                    "支出",
                    "¥10.00",
                    "零钱",
                    "支付成功",
                    "TX001",
                    "M001",
                    "/",
                ),
                (
                    "2030-01-02 10:05:00",
                    "未知中性",
                    "payee-b",
                    "item-b",
                    "/",
                    "¥20.00",
                    "零钱",
                    "支付成功",
                    "TX002",
                    "M002",
                    "/",
                ),
                (
                    "2030-01-02 10:10:00",
                    "商户消费",
                    "payee-c",
                    "item-c",
                    "支出",
                    "bad-amt",
                    "零钱",
                    "支付成功",
                    "TX003",
                    "M003",
                    "/",
                ),
                ("   ", " ", None, "", "  ", None, None, None, None, None, None),
            ],
            preamble=["微信支付账单明细"],
        )
        provider = WechatProvider()
        txns = provider.parse(xlsx_path)

        assert len(txns) == 1
        drops = provider.dropped_rows
        assert [d.reason for d in drops] == [
            DropReason.UNKNOWN_TX_TYPE,
            DropReason.PARSE_ERROR,
        ]
        assert "未知中性" in drops[0].raw and drops[0].source_line == 4
        assert "bad-amt" in drops[1].raw and drops[1].source_line == 5

    def test_xlsx_short_rows_record_parse_error(self, tmp_path: Path):
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["微信支付账单明细"])
        ws.append(
            [
                "交易时间",
                "交易类型",
                "交易对方",
                "商品",
                "收/支",
                "金额(元)",
                "支付方式",
                "当前状态",
            ]
        )
        ws.append(
            [
                "2030-01-02 10:00:00",
                "商户消费",
                "payee-a",
                "item-a",
                "支出",
                "¥10.00",
                "零钱",
                "支付成功",
            ]
        )
        path = tmp_path / "wechat_short.xlsx"
        wb.save(path)

        provider = WechatProvider()
        assert provider.parse(path) == []
        (drop,) = provider.dropped_rows
        assert drop.reason == DropReason.PARSE_ERROR
        assert drop.source_line == 3
        assert drop.detail == "too few columns (8)"
        assert "payee-a" in drop.raw


class TestJDDrops:
    @staticmethod
    def _write_jd(
        tmp_path: Path, rows: list[str], name: str = "京东交易流水.csv"
    ) -> Path:
        header = ["info"] * 20 + [
            "",
            "交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注",
        ]
        path = tmp_path / name
        path.write_text("\n".join([*header, *rows]) + "\n", encoding="utf-8-sig")
        return path

    def test_records_type_filter_zero_amount_and_parse_error(self, tmp_path: Path):
        path = self._write_jd(
            tmp_path,
            [
                "2030-01-02 10:00:00\t,payee-a,item-a,10.00,京东白条,交易成功,支出,分类,ORD001\t,M001\t,",
                "2030-01-02 10:05:00\t,payee-b,退款-item-b,20.00,京东白条,退款成功,不计收支,退款,ORD002\t,M002\t,",
                "2030-01-02 10:10:00\t,payee-c,item-c,30.00(已全额退款),京东白条,交易成功,支出,分类,ORD003\t,M003\t,",
                "2030-01-02 10:15:00\t,too,few",
                "2030-99-99 10:20:00\t,payee-d,item-d,40.00,京东白条,交易成功,支出,分类,ORD004\t,M004\t,",
                "2030-01-02 10:25:00\t,payee-e,item-e,,京东白条,交易成功,支出,分类,ORD005\t,M005\t,",
            ],
        )

        provider = JDProvider()
        assert provider.reports_drops is True
        txns = provider.parse(path)

        assert len(txns) == 1
        drops = provider.dropped_rows
        assert [d.reason for d in drops] == [
            DropReason.TYPE_FILTER,
            DropReason.ZERO_AMOUNT,
            DropReason.PARSE_ERROR,
            DropReason.PARSE_ERROR,
            DropReason.PARSE_ERROR,
        ]
        assert "不计收支" in drops[0].raw and drops[0].source_line == 24
        assert "已全额退款" in drops[1].raw and drops[1].source_line == 25
        assert (
            "2030-01-02 10:15:00,too,few" in drops[2].raw and drops[2].source_line == 26
        )
        assert "2030-99-99" in drops[3].raw and drops[3].source_line == 27
        assert "payee-e" in drops[4].raw and drops[4].source_line == 28

    def test_skips_trailer_note_and_total_rows_but_records_broken_data_rows(
        self, tmp_path: Path
    ):
        clean_path = self._write_jd(
            tmp_path,
            [
                "2030-01-02 10:00:00\t,payee-a,item-a,10.00,京东白条,交易成功,支出,分类,ORD001\t,M001\t,",
                "注：本流水仅供参考",
                "1.特别提示",
                "合计,,,10.00,,,,,,,",
            ],
            name="京东交易流水_clean.csv",
        )
        res = api.parse_with_report([clean_path], strict=True)
        assert len(res.transactions) == 1
        assert res.dropped_rows == []

        broken_path = self._write_jd(
            tmp_path,
            [
                "2030-01-02 10:00:00\t,payee-a,item-a,,京东白条,交易成功,支出,分类,ORD001\t,M001\t,",
            ],
            name="京东交易流水_broken.csv",
        )
        with pytest.raises(api.StrictDropError) as exc_info:
            api.parse_with_report([broken_path], strict=True)
        assert [d.reason for d in exc_info.value.dropped_rows] == [
            DropReason.PARSE_ERROR
        ]


class TestABCDebitDrops:
    @staticmethod
    def _abc_row(
        tx_date: str,
        amount: object,
        *,
        tx_time: str = "10:00:00",
        balance: str = "90.00",
        counterparty: str = "",
        branch: str = "",
        tx_type: str = "",
        purpose: str = "",
        summary: str = "",
    ) -> list[object]:
        return [
            tx_date,
            tx_time,
            amount,
            balance,
            counterparty,
            "",
            branch,
            "",
            tx_type,
            purpose,
            summary,
        ]

    def test_records_zero_amount_and_parse_error_but_skips_blank(self, tmp_path: Path):
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["账户明细查询"])
        ws.append(
            [
                "账户：622848****1234 户名：测试用户 起始日期：20300101 截止日期：20300131"
            ]
        )
        ws.append(
            [
                "交易日期",
                "交易时间",
                "交易金额",
                "本次余额",
                "对方户名",
                "对方账号",
                "交易行",
                "交易渠道",
                "交易类型",
                "交易用途",
                "交易摘要",
            ]
        )
        ws.append(
            self._abc_row(
                "2030-01-02", "-10.00", counterparty="payee-a", summary="消费"
            )
        )
        for amount, summary in [("+0.00", "利息税"), (0, "整数零"), (0.0, "浮点零")]:
            ws.append(
                self._abc_row(
                    "2030-01-03",
                    amount,
                    tx_time="",
                    branch="测试分理处",
                    tx_type="转账",
                    purpose="结息",
                    summary=summary,
                )
            )
        ws.append([None] * 11)
        ws.append(
            self._abc_row(
                "2030-99-99", "-20.00", balance="70.00", counterparty="payee-b"
            )
        )
        ws.append(
            self._abc_row(
                "2030-01-04", "bad-amt", balance="70.00", counterparty="payee-c"
            )
        )
        ws.append(
            ["合计", "", "-10.00", None, None, None, None, None, None, None, None]
        )
        ws.append(["注：以上明细仅供参考"])
        path = tmp_path / "detail20300131.xlsx"
        wb.save(path)

        provider = ABCDebitProvider()
        assert provider.reports_drops is True
        txns = provider.parse(path)

        assert len(txns) == 1
        drops = provider.dropped_rows
        assert [d.reason for d in drops] == [
            DropReason.ZERO_AMOUNT,
            DropReason.ZERO_AMOUNT,
            DropReason.ZERO_AMOUNT,
            DropReason.PARSE_ERROR,
            DropReason.PARSE_ERROR,
        ]
        assert "利息税" in drops[0].raw and drops[0].source_line == 5
        assert "整数零" in drops[1].raw and drops[1].source_line == 6
        assert "浮点零" in drops[2].raw and drops[2].source_line == 7
        assert "2030-99-99" in drops[3].raw and drops[3].source_line == 9
        assert "bad-amt" in drops[4].raw and drops[4].source_line == 10

    def test_skips_trailer_note_and_total_rows_but_records_broken_data_rows(
        self, tmp_path: Path
    ):
        def write_book(rows: list[list[object]], name: str) -> Path:
            wb = Workbook()
            ws = wb.active
            assert ws is not None
            ws.append(["账户明细查询"])
            ws.append(
                [
                    "账户：622848****1234 户名：测试用户 起始日期：20300101 截止日期：20300131"
                ]
            )
            ws.append(
                [
                    "交易日期",
                    "交易时间",
                    "交易金额",
                    "本次余额",
                    "对方户名",
                    "对方账号",
                    "交易行",
                    "交易渠道",
                    "交易类型",
                    "交易用途",
                    "交易摘要",
                ]
            )
            for r in rows:
                ws.append(r)
            path = tmp_path / name
            wb.save(path)
            return path

        clean_path = write_book(
            [
                self._abc_row("2030-01-02", "-10.00", counterparty="payee-a"),
                ["合计", "", "-10.00", "", "", "", "", "", "", "", ""],
                ["1.特别提示：本明细仅供参考"],
                ["注：不作为对账凭证"],
            ],
            "detail20300131.xlsx",
        )
        res = api.parse_with_report([clean_path], strict=True)
        assert len(res.transactions) == 1
        assert res.dropped_rows == []

        broken_path = write_book(
            [
                self._abc_row("2030-99-99", "-20.00", counterparty="payee-b"),
            ],
            "detail20300130.xlsx",
        )
        with pytest.raises(api.StrictDropError) as exc_info:
            api.parse_with_report([broken_path], strict=True)
        assert [d.reason for d in exc_info.value.dropped_rows] == [
            DropReason.PARSE_ERROR
        ]


class TestApiDroppedRows:
    def test_parse_with_report_returns_drops_and_unreported_providers(
        self, tmp_path: Path
    ):
        alipay_csv = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,item-a,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-02 10:05:00,其他,payee-b,b@example.com,item-b,支出,20.00,余额,交易关闭,ORD002,M002,",
            ],
        )
        only_alipay = api.parse_with_report([alipay_csv])
        assert len(only_alipay.transactions) == 1
        assert [d.reason for d in only_alipay.dropped_rows] == [
            DropReason.STATUS_FILTER
        ]
        assert only_alipay.unreported_providers == []

        mixed = api.parse_with_report([alipay_csv, _UNREPORTED_STATEMENT])
        assert [d.reason for d in mixed.dropped_rows] == [DropReason.STATUS_FILTER]
        assert mixed.unreported_providers == ["cmb_credit"]

    def test_reconcile_records_ignore_rule_drops_from_metadata_flag(
        self, tmp_path: Path
    ):
        sieve = load_sieve(tmp_path, "1900-01-01 open Assets:Wallet\n")
        config = Config(
            rules=[
                Rule(
                    condition=RuleCondition(description="skip-user"),
                    action=RuleAction(ignore=True),
                ),
            ]
        )
        preset = PresetRule(
            rule_id="preset_skip",
            name="Skip preset",
            provider="alipay",
            condition=PresetRuleCondition(description="skip-preset"),
            action=PresetRuleAction(ignore=True),
        )
        txns = [
            Transaction(
                date=date(2030, 1, 2),
                amount=Decimal("10.00"),
                currency="CNY",
                description="keep-me",
                payee="payee-a",
                provider="alipay",
                source_file=Path("alipay.csv"),
                source_line=26,
            ),
            Transaction(
                date=date(2030, 1, 3),
                amount=Decimal("20.00"),
                currency="CNY",
                description="skip-user item",
                payee="payee-b",
                provider="alipay",
                source_file=Path("alipay.csv"),
                source_line=27,
            ),
            Transaction(
                date=date(2030, 1, 4),
                amount=Decimal("30.00"),
                currency="CNY",
                description="skip-preset item",
                payee="payee-c",
                provider="alipay",
                source_file=Path("alipay.csv"),
                source_line=28,
            ),
        ]

        result = api.reconcile(txns, sieve, config=config, preset_rules=[preset])
        assert [t.description for t in result.processed] == ["keep-me"]
        assert [d.reason for d in result.dropped_rows] == [
            DropReason.IGNORE_RULE,
            DropReason.IGNORE_RULE,
        ]
        assert result.dropped_rows[0].detail == "description=skip-user"
        assert result.dropped_rows[0].source_line == 27
        assert "skip-user item" in result.dropped_rows[0].raw
        assert result.dropped_rows[1].detail == "preset_skip"
        assert result.dropped_rows[1].source_line == 28

    def test_full_reconcile_combines_parse_and_rule_drops_without_overlap(
        self, tmp_path: Path
    ):
        alipay_csv, ledger, config = _setup_alipay_mixed_drops(tmp_path)

        result = api.full_reconcile(
            statement_paths=[alipay_csv],
            ledger_path=ledger,
            config_path=config,
        )
        assert [t.description for t in result.processed] == ["keep-item"]
        assert [d.reason for d in result.dropped_rows] == [
            DropReason.ZERO_AMOUNT,
            DropReason.STATUS_FILTER,
            DropReason.IGNORE_RULE,
        ]
        # The ignored row also matched the alipay_balance preset rule, so detail
        # must report the user ignore rule rather than the non-ignoring preset.
        assert result.dropped_rows[2].detail == "description=ignore-me"
        assert result.unreported_providers == []

    def test_ignore_rule_detail_for_metadata_condition_and_preset_short_circuit(
        self, tmp_path: Path
    ):
        sieve = load_sieve(tmp_path, "1900-01-01 open Assets:Wallet\n")
        config = Config(
            rules=[
                Rule(
                    condition=RuleCondition(metadata={"status": "还款失败"}),
                    action=RuleAction(ignore=True),
                ),
                Rule(
                    condition=RuleCondition(description="preset-ignored"),
                    action=RuleAction(
                        contra_account="Expenses:Other",
                        description="mutated-desc",
                    ),
                ),
            ]
        )
        preset = PresetRule(
            rule_id="preset_skip",
            name="Skip preset",
            provider="alipay",
            condition=PresetRuleCondition(description="preset-ignored"),
            action=PresetRuleAction(ignore=True),
        )
        unnamed_preset = PresetRule(
            rule_id="",
            name="Unnamed skip",
            provider="alipay",
            condition=PresetRuleCondition(description="empty-id-ignored"),
            action=PresetRuleAction(ignore=True),
        )
        txns = [
            Transaction(
                date=date(2030, 1, 2),
                amount=Decimal("10.00"),
                currency="CNY",
                description="repay-item",
                provider="alipay",
                metadata={"status": "还款失败"},
            ),
            Transaction(
                date=date(2030, 1, 3),
                amount=Decimal("20.00"),
                currency="CNY",
                description="preset-ignored",
                provider="alipay",
            ),
            Transaction(
                date=date(2030, 1, 4),
                amount=Decimal("30.00"),
                currency="CNY",
                description="empty-id-ignored",
                provider="alipay",
            ),
        ]

        result = api.reconcile(
            txns, sieve, config=config, preset_rules=[preset, unnamed_preset]
        )
        assert result.processed == []
        assert [(d.reason, d.detail) for d in result.dropped_rows] == [
            (DropReason.IGNORE_RULE, "status=还款失败"),
            (DropReason.IGNORE_RULE, "preset_skip"),
            (DropReason.IGNORE_RULE, "Unnamed skip"),
        ]
        assert "preset-ignored" in result.dropped_rows[1].raw
        assert "mutated-desc" not in result.dropped_rows[1].raw

    def test_overlap_drops_stay_out_of_dropped_rows(self, tmp_path: Path):
        original, reissue = write_original_and_reissue(tmp_path)
        result = api.full_reconcile(
            statement_paths=[original, reissue],
            ledger_path=tmp_path / "main.bean",
            config_path=tmp_path / "bean-sieve.yaml",
        )
        assert result.coverage is not None
        assert len(result.coverage.drops) == 1
        assert result.dropped_rows == []
        assert result.unreported_providers == ["bocom_credit"]

    def test_ignore_rule_detail_for_time_and_amount_conditions(self, tmp_path: Path):
        sieve = load_sieve(tmp_path, "1900-01-01 open Assets:Wallet\n")
        config = Config(
            rules=[
                Rule(
                    condition=RuleCondition(time_range="00:00-06:00"),
                    action=RuleAction(ignore=True),
                ),
                Rule(
                    condition=RuleCondition(min_amount=500.0, max_amount=1000.0),
                    action=RuleAction(ignore=True),
                ),
                Rule(
                    condition=RuleCondition(
                        description=".*",
                        metadata={"status": "失败"},
                    ),
                    action=RuleAction(ignore=True),
                ),
            ]
        )
        txns = [
            Transaction(
                date=date(2030, 1, 2),
                time=time(2, 30, 0),
                amount=Decimal("10.00"),
                currency="CNY",
                description="night-item",
                provider="alipay",
            ),
            Transaction(
                date=date(2030, 1, 3),
                time=time(12, 0, 0),
                amount=Decimal("750.00"),
                currency="CNY",
                description="mid-amount-item",
                provider="alipay",
            ),
            Transaction(
                date=date(2030, 1, 4),
                time=time(12, 0, 0),
                amount=Decimal("20.00"),
                currency="CNY",
                description="failed-item",
                provider="alipay",
                metadata={"status": "失败"},
            ),
        ]

        result = api.reconcile(txns, sieve, config=config)
        assert result.processed == []
        assert [(d.reason, d.detail) for d in result.dropped_rows] == [
            (DropReason.IGNORE_RULE, "time_range=00:00-06:00"),
            (DropReason.IGNORE_RULE, "min_amount=500.0, max_amount=1000.0"),
            (DropReason.IGNORE_RULE, "description=.*, status=失败"),
        ]

    @staticmethod
    def _setup_coverage_drop_provider(
        tmp_path: Path,
        monkeypatch,
        provider_id: str,
        *,
        drop_orig: bool = True,
    ) -> tuple[Path, Path, Path]:
        class _CoverageDropProvider(BaseProvider):
            provider_name = "Fake Coverage Drop"
            supported_formats = [".csv"]
            coverage_priority = ("statement", "reissue")
            reports_drops = True

            def parse(self, file_path: Path) -> list[Transaction]:
                self._reset_drops()
                if drop_orig or "reissue" in file_path.name:
                    self._record_drop(
                        DropReason.PARSE_ERROR,
                        raw=f"bad-row-in-{file_path.name}",
                        source_file=file_path,
                        source_line=2,
                        detail="bad row",
                    )
                return [
                    Transaction(
                        date=date(2030, 1, 5),
                        amount=Decimal("10.00"),
                        currency="CNY",
                        description=f"txn-{file_path.stem}",
                        card_last4="1234",
                        provider=self.provider_id,
                        source_file=file_path,
                        source_line=1,
                    )
                ]

            def coverage(
                self, file_path: Path, transactions: list[Transaction]
            ) -> list[Coverage]:
                source = "statement" if "orig" in file_path.name else "reissue"
                return [
                    Coverage(
                        account="1234",
                        start=date(2030, 1, 1),
                        end=date(2030, 1, 31),
                        rows=transactions,
                        source=source,
                    )
                ]

        _CoverageDropProvider.provider_id = provider_id
        monkeypatch.setitem(PROVIDERS, provider_id, _CoverageDropProvider)
        orig = tmp_path / "orig.csv"
        reissue = tmp_path / "reissue.csv"
        orig.write_text("", encoding="utf-8")
        reissue.write_text("", encoding="utf-8")
        ledger = tmp_path / "main.bean"
        ledger.write_text("1900-01-01 open Liabilities:CC:Fake\n", encoding="utf-8")
        return orig, reissue, ledger

    def test_parse_drops_of_coverage_discarded_file_are_excluded(
        self, tmp_path: Path, monkeypatch
    ):
        orig, reissue, ledger = self._setup_coverage_drop_provider(
            tmp_path, monkeypatch, "fake_cov_drop"
        )

        selected = api.full_reconcile(
            statement_paths=[orig, reissue],
            ledger_path=ledger,
            provider_id="fake_cov_drop",
        )
        assert [d.source_file for d in selected.dropped_rows] == [orig]

        kept_all = api.full_reconcile(
            statement_paths=[orig, reissue],
            ledger_path=ledger,
            provider_id="fake_cov_drop",
            keep_overlap=True,
        )
        assert [d.source_file for d in kept_all.dropped_rows] == [orig, reissue]

    def test_full_reconcile_strict_raises_without_writing_output_on_error_drops(
        self, tmp_path: Path
    ):
        statement, ledger, config = _setup_alipay_reconcile(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,bad-type-item,未知收支,15.00,余额,交易成功,ORD002,M002,",
                "2030-01-04 10:00:00,其他,payee-c,c@example.com,bad-amt-item,支出,not-a-num,余额,交易成功,ORD003,M003,",
                "2030-01-05 10:00:00,其他,payee-d,d@example.com,closed-item,支出,20.00,余额,交易关闭,ORD004,M004,",
            ],
        )
        out_bean = tmp_path / "pending.bean"

        with pytest.raises(api.StrictDropError) as exc_info:
            api.full_reconcile(
                statement_paths=[statement],
                ledger_path=ledger,
                config_path=config,
                output_path=out_bean,
                strict=True,
            )

        exc = exc_info.value
        assert [d.reason for d in exc.dropped_rows] == [
            DropReason.UNKNOWN_TX_TYPE,
            DropReason.PARSE_ERROR,
        ]
        assert "bad-type-item" in exc.dropped_rows[0].raw
        assert "bad-amt-item" in exc.dropped_rows[1].raw
        assert exc.unreported_providers == []
        assert not out_bean.exists()

    def test_full_reconcile_strict_allows_non_error_and_ignore_rule_drops(
        self, tmp_path: Path
    ):
        statement, ledger, config = _setup_alipay_mixed_drops(tmp_path)
        out_bean = tmp_path / "pending.bean"

        result = api.full_reconcile(
            statement_paths=[statement],
            ledger_path=ledger,
            config_path=config,
            output_path=out_bean,
            strict=True,
        )
        assert [t.description for t in result.processed] == ["keep-item"]
        assert out_bean.exists()
        assert "keep-item" in out_bean.read_text(encoding="utf-8")

    def test_parse_with_report_strict_raises_on_error_drops_and_returns_on_deliberate(
        self, tmp_path: Path
    ):
        bad_alipay = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,unknown-item,未知收支,20.00,余额,交易成功,ORD002,M002,",
                "2030-01-04 10:00:00,其他,payee-c,c@example.com,closed-item,支出,25.00,余额,交易关闭,ORD003,M003,",
            ],
            filename="alipay_bad.csv",
        )
        with pytest.raises(api.StrictDropError) as exc_info:
            api.parse_with_report([bad_alipay, _UNREPORTED_STATEMENT], strict=True)

        exc = exc_info.value
        assert [d.reason for d in exc.dropped_rows] == [DropReason.UNKNOWN_TX_TYPE]
        assert "unknown-item" in exc.dropped_rows[0].raw
        assert exc.unreported_providers == ["cmb_credit"]

        ok_alipay = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,closed-item,支出,20.00,余额,交易关闭,ORD002,M002,",
            ],
            filename="alipay_ok.csv",
        )
        ok_result = api.parse_with_report([ok_alipay], strict=True)
        assert len(ok_result.transactions) == 1
        assert [d.reason for d in ok_result.dropped_rows] == [DropReason.STATUS_FILTER]
        assert ok_result.unreported_providers == []

    def test_full_reconcile_strict_ignores_error_drops_in_coverage_discarded_file(
        self, tmp_path: Path, monkeypatch
    ):
        orig, reissue, ledger = self._setup_coverage_drop_provider(
            tmp_path, monkeypatch, "fake_cov_strict", drop_orig=False
        )
        out_bean = tmp_path / "pending.bean"

        result = api.full_reconcile(
            statement_paths=[orig, reissue],
            ledger_path=ledger,
            output_path=out_bean,
            provider_id="fake_cov_strict",
            strict=True,
        )
        assert result.dropped_rows == []
        assert out_bean.exists()

        kept_out = tmp_path / "kept.bean"
        with pytest.raises(api.StrictDropError) as exc_info:
            api.full_reconcile(
                statement_paths=[orig, reissue],
                ledger_path=ledger,
                output_path=kept_out,
                provider_id="fake_cov_strict",
                keep_overlap=True,
                strict=True,
            )
        assert [d.source_file for d in exc_info.value.dropped_rows] == [reissue]
        assert not kept_out.exists()


class TestCliDroppedRows:
    @staticmethod
    def _invoke(args: list[str]) -> Result:
        res = _run_cli(args)
        assert res.exit_code == 0, res.output
        return res

    def test_reconcile_shows_counts_and_verbose_rows(self, tmp_path: Path):
        statement, ledger, config = _setup_alipay_mixed_drops(
            tmp_path, closed_item="[closed]-item"
        )
        out_bean = tmp_path / "pending.bean"

        summary_res = self._invoke(
            [
                "reconcile",
                str(statement),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "-o",
                str(out_bean),
            ]
        )
        assert "Dropped rows (3):" in summary_res.output
        assert "status_filter: 1" in summary_res.output
        assert "zero_amount: 1" in summary_res.output
        assert "ignore_rule: 1" in summary_res.output
        assert "[closed]-item" not in summary_res.output
        assert "not implemented" not in summary_res.output

        verbose_res = self._invoke(
            [
                "reconcile",
                str(statement),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "--dry-run",
                "--verbose",
            ]
        )
        assert "[zero_amount]" in verbose_res.output
        assert "zero-item" in verbose_res.output
        assert "[status_filter]" in verbose_res.output
        assert "[closed]-item" in verbose_res.output
        assert "[ignore_rule]" in verbose_res.output
        assert "ignore-me" in verbose_res.output
        bean_text = out_bean.read_text(encoding="utf-8")
        assert "keep-item" in bean_text
        assert "Dropped rows" not in bean_text

    def test_reconcile_hides_section_when_nothing_dropped(self, tmp_path: Path):
        statement, ledger, config = _setup_alipay_reconcile(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
            ],
        )
        res = self._invoke(
            [
                "reconcile",
                str(statement),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "--dry-run",
            ]
        )
        assert "Dropped rows" not in res.output
        assert "not implemented" not in res.output

    def test_reconcile_notes_unreported_provider_without_false_section(
        self, tmp_path: Path
    ):
        ledger = tmp_path / "main.bean"
        ledger.write_text(
            "1900-01-01 open Liabilities:CreditCard:CMB\n", encoding="utf-8"
        )

        res = self._invoke(
            [
                "reconcile",
                str(_UNREPORTED_STATEMENT),
                "-l",
                str(ledger),
                "--dry-run",
            ]
        )
        assert "Dropped rows" not in res.output
        assert "cmb_credit" in res.output
        assert "parse-stage drop reporting not implemented" in res.output

    def test_reconcile_unreported_provider_with_ignore_rule_specifies_parse_stage(
        self, tmp_path: Path
    ):
        ledger = tmp_path / "main.bean"
        ledger.write_text(
            "1900-01-01 open Liabilities:CreditCard:CMB\n", encoding="utf-8"
        )
        config = tmp_path / "bean-sieve.yaml"
        config.write_text(
            'rules:\n  - description: ".*"\n    ignore: true\n',
            encoding="utf-8",
        )

        res = self._invoke(
            [
                "reconcile",
                str(_UNREPORTED_STATEMENT),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "--dry-run",
            ]
        )
        assert "ignore_rule:" in res.output
        assert (
            "parse-stage drop reporting not implemented for: cmb_credit" in res.output
        )

    def test_parse_shows_drops_and_keeps_json_stdout_clean(self, tmp_path: Path):
        statement = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,closed-item,支出,20.00,余额,交易关闭,ORD002,M002,",
            ],
        )

        summary_res = self._invoke(["parse", str(statement)])
        assert "Dropped rows (1):" in summary_res.output
        assert "status_filter: 1" in summary_res.output
        assert "closed-item" not in summary_res.output

        table_res = self._invoke(["parse", str(statement), "--verbose"])
        assert "Dropped rows (1):" in table_res.output
        assert "status_filter: 1" in table_res.output
        assert "closed-item" in table_res.output

        json_res = self._invoke(["parse", str(statement), "-f", "json", "--verbose"])
        parsed_json = json.loads(json_res.stdout)
        assert len(parsed_json) == 1
        assert "Dropped rows (1):" in json_res.stderr
        assert "closed-item" in json_res.stderr

    def test_parse_hides_section_when_nothing_dropped(self, tmp_path: Path):
        statement = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
            ],
        )
        res = self._invoke(["parse", str(statement)])
        assert "Dropped rows" not in res.output

    def test_check_shows_drops_and_verbose_rows(self, tmp_path: Path):
        statement, ledger, _config = _setup_alipay_reconcile(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,bad-row,未知收支,20.00,余额,交易成功,ORD002,M002,",
            ],
        )

        summary_res = self._invoke(["check", str(statement), "-l", str(ledger)])
        assert "Dropped rows (1):" in summary_res.output
        assert "unknown_tx_type: 1" in summary_res.output
        assert "bad-row" not in summary_res.output

        verbose_res = self._invoke(
            ["check", str(statement), "-l", str(ledger), "--verbose"]
        )
        assert "[unknown_tx_type]" in verbose_res.output
        assert "bad-row" in verbose_res.output

    def test_check_hides_section_when_nothing_dropped(self, tmp_path: Path):
        statement, ledger, _config = _setup_alipay_reconcile(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
            ],
        )
        res = self._invoke(["check", str(statement), "-l", str(ledger)])
        assert "Dropped rows" not in res.output


class TestCliStrictMode:
    def test_reconcile_strict_fails_on_error_drops_without_writing_output(
        self, tmp_path: Path
    ):
        statement, ledger, config = _setup_alipay_reconcile(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,unknown-item,未知收支,15.00,余额,交易成功,ORD002,M002,",
                "2030-01-04 10:00:00,其他,payee-c,c@example.com,bad-amt-item,支出,bad-amt,余额,交易成功,ORD003,M003,",
                "2030-01-05 10:00:00,其他,payee-d,d@example.com,closed-item,支出,20.00,余额,交易关闭,ORD004,M004,",
            ],
        )
        new_out = tmp_path / "new.bean"
        existing_out = tmp_path / "existing.bean"
        existing_out.write_text("; untouched\n", encoding="utf-8")

        res = _run_cli(
            [
                "reconcile",
                str(statement),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "-o",
                str(new_out),
                "--strict",
            ]
        )
        assert res.exit_code != 0
        assert not new_out.exists()
        assert "[unknown_tx_type]" in res.stderr
        assert "unknown-item" in res.stderr
        assert "[parse_error]" in res.stderr
        assert "bad-amt-item" in res.stderr
        assert "closed-item" not in res.stderr
        assert "Output written to:" not in res.output

        existing_res = _run_cli(
            [
                "reconcile",
                str(statement),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "-o",
                str(existing_out),
                "--strict",
                "--quiet",
            ]
        )
        assert existing_res.exit_code != 0
        assert existing_out.read_text(encoding="utf-8") == "; untouched\n"
        assert "unknown-item" in existing_res.stderr

        default_res = _run_cli(
            [
                "reconcile",
                str(statement),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "-o",
                str(new_out),
            ]
        )
        assert default_res.exit_code == 0, default_res.output
        assert new_out.exists()
        assert "keep-item" in new_out.read_text(encoding="utf-8")
        assert "unknown_tx_type: 1" in default_res.output

    def test_reconcile_strict_succeeds_with_only_ignore_rule_and_deliberate_drops(
        self, tmp_path: Path
    ):
        statement, ledger, config = _setup_alipay_mixed_drops(tmp_path)
        out_bean = tmp_path / "pending.bean"

        res = _run_cli(
            [
                "reconcile",
                str(statement),
                "-l",
                str(ledger),
                "-c",
                str(config),
                "-o",
                str(out_bean),
                "--strict",
            ]
        )
        assert res.exit_code == 0, res.output
        assert out_bean.exists()
        assert "keep-item" in out_bean.read_text(encoding="utf-8")
        assert "ignore_rule: 1" in res.output

    def test_parse_strict_fails_without_writing_output_and_allows_deliberate_drops(
        self, tmp_path: Path
    ):
        bad_statement = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,unknown-item,未知收支,20.00,余额,交易成功,ORD002,M002,",
                "2030-01-04 10:00:00,其他,payee-c,c@example.com,bad-amt-item,支出,bad-amt,余额,交易成功,ORD003,M003,",
            ],
            filename="alipay_bad.csv",
        )
        out_json = tmp_path / "parsed.json"
        existing_csv = tmp_path / "existing.csv"
        existing_csv.write_text("keep\n", encoding="utf-8")

        file_res = _run_cli(
            [
                "parse",
                str(bad_statement),
                "-f",
                "json",
                "-o",
                str(out_json),
                "--strict",
            ]
        )
        assert file_res.exit_code != 0
        assert not out_json.exists()
        assert "[unknown_tx_type]" in file_res.stderr
        assert "unknown-item" in file_res.stderr
        assert "[parse_error]" in file_res.stderr
        assert "bad-amt-item" in file_res.stderr

        csv_res = _run_cli(
            [
                "parse",
                str(bad_statement),
                "-f",
                "csv",
                "-o",
                str(existing_csv),
                "--strict",
            ]
        )
        assert csv_res.exit_code != 0
        assert existing_csv.read_text(encoding="utf-8") == "keep\n"

        stdout_res = _run_cli(["parse", str(bad_statement), "-f", "json", "--strict"])
        assert stdout_res.exit_code != 0
        assert stdout_res.stdout == ""
        assert "unknown-item" in stdout_res.stderr

        default_res = _run_cli(
            ["parse", str(bad_statement), "-f", "json", "-o", str(out_json)]
        )
        assert default_res.exit_code == 0, default_res.output
        assert out_json.exists()

        ok_statement = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,closed-item,支出,20.00,余额,交易关闭,ORD002,M002,",
            ],
            filename="alipay_ok.csv",
        )
        ok_res = _run_cli(["parse", str(ok_statement), "--strict"])
        assert ok_res.exit_code == 0, ok_res.output
        assert "status_filter: 1" in ok_res.output

    def test_check_strict_fails_on_error_drops_and_allows_deliberate_drops(
        self, tmp_path: Path
    ):
        bad_statement, ledger, _config = _setup_alipay_reconcile(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,unknown-item,未知收支,20.00,余额,交易成功,ORD002,M002,",
                "2030-01-04 10:00:00,其他,payee-c,c@example.com,bad-amt-item,支出,bad-amt,余额,交易成功,ORD003,M003,",
            ],
        )

        strict_res = _run_cli(
            ["check", str(bad_statement), "-l", str(ledger), "--strict"]
        )
        assert strict_res.exit_code != 0
        assert "[unknown_tx_type]" in strict_res.stderr
        assert "unknown-item" in strict_res.stderr
        assert "[parse_error]" in strict_res.stderr
        assert "bad-amt-item" in strict_res.stderr

        default_res = _run_cli(["check", str(bad_statement), "-l", str(ledger)])
        assert default_res.exit_code == 0, default_res.output
        assert "unknown_tx_type: 1" in default_res.output

        ok_statement = write_alipay_csv(
            tmp_path,
            [
                "2030-01-02 10:00:00,餐饮美食,payee-a,a@example.com,keep-item,支出,10.00,余额,交易成功,ORD001,M001,",
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,closed-item,支出,20.00,余额,交易关闭,ORD002,M002,",
            ],
            filename="alipay_ok.csv",
        )
        ok_res = _run_cli(["check", str(ok_statement), "-l", str(ledger), "--strict"])
        assert ok_res.exit_code == 0, ok_res.output
        assert "status_filter: 1" in ok_res.output

    def test_strict_notes_unreported_providers_on_pass_and_fail(self, tmp_path: Path):
        bad_alipay = write_alipay_csv(
            tmp_path,
            [
                "2030-01-03 10:00:00,其他,payee-b,b@example.com,unknown-item,未知收支,20.00,余额,交易成功,ORD002,M002,",
            ],
        )
        ledger = tmp_path / "main.bean"
        ledger.write_text(
            "1900-01-01 open Liabilities:CreditCard:CMB\n1900-01-01 open Assets:Alipay\n",
            encoding="utf-8",
        )

        pass_res = _run_cli(
            [
                "reconcile",
                str(_UNREPORTED_STATEMENT),
                "-l",
                str(ledger),
                "--dry-run",
                "--strict",
            ]
        )
        assert pass_res.exit_code == 0, pass_res.output
        assert "parse-stage drop reporting not implemented for: cmb_credit" in (
            pass_res.output
        )

        fail_res = _run_cli(
            [
                "reconcile",
                str(bad_alipay),
                str(_UNREPORTED_STATEMENT),
                "-l",
                str(ledger),
                "--dry-run",
                "--strict",
            ]
        )
        assert fail_res.exit_code != 0
        assert "unknown-item" in fail_res.stderr
        assert "parse-stage drop reporting not implemented for: cmb_credit" in (
            fail_res.stderr
        )

    def test_help_documents_strict_and_provider_coverage_limit(self):
        for cmd in ("reconcile", "parse", "check"):
            res = _run_cli([cmd, "--help"])
            assert res.exit_code == 0, res.output
            normalized = " ".join(res.output.split())
            assert "--strict" in normalized
            assert "whole files" in normalized
            assert "--date-range" in normalized
            assert "providers with drop reporting" in normalized
