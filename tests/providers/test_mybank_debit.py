from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from bean_sieve.providers import auto_detect_provider, get_provider
from bean_sieve.providers.banks.debit.mybank import MYBankDebitProvider
from tests.helpers import run_full_reconcile, select_coverage

HOLDER = "测试用户"
ID_NUMBER = "00000000000000003X"
CARD = "6200000000005814"
RANGE = "2030-01-01 00:00:00-2031-01-01 00:00:00"
HEADER = [
    "交易时间\n",
    "交易金额",
    "余额",
    "对方户名\n",
    "对方账号\n",
    "对方机构名称",
    "交易流水号\n",
    "交易名称",
]

# Newest first, as the export lists them; opening balance 4.36.
ROWS = [
    ["2030-12-01 00:00:01", "+318.57", "1149.33", "*payee-f", "****0000",
     "bank-c", "2030120100000000000000000000009", "经营星红包"],
    ["2030-05-06 12:00:00", "-158.62", "830.76", "支付宝", "****************0000",
     "支付宝", "2030050600000000000000000000005", "购买理财"],
    ["2030-05-06 12:00:00", "+158.62", "989.38", "", "", "",
     "2030050600000000000000000000004", "支付宝转入"],
    ["2030-02-03 10:11:12", "+826.40", "830.76", "fund-e|...", "00000000|...",
     "bank-a|...", "2030020300000000000000000000001", "他行汇入"],
]  # fmt: skip


_SPLIT_FIRST = "2030-03-01 00:00:00-2030-03-10 12:00:00"
_SPLIT_SECOND = "2030-03-10 12:00:00-2030-03-20 00:00:00"
_SPLIT_MORNING = ["2030-03-10 09:00:00", "-10.00", "990.00", "*payee-a", "****0000",
                  "bank-a", "2030031000000000000000000000001", "转账"]  # fmt: skip
_SPLIT_AFTERNOON = ["2030-03-10 15:00:00", "-10.00", "980.00", "*payee-b", "****0000",
                    "bank-a", "2030031000000000000000000000002", "转账"]  # fmt: skip

_CONFIG = """
providers:
  mybank_debit:
    accounts:
      "5814": Assets:Bank:MYBank
"""


def _preamble(
    *, period: str = RANGE, card: str = CARD, currency: str = "人民币"
) -> list[list[str | None]]:
    return [
        ["网商银行账户收支明细"],
        ["打印日期：", "2031-01-02 09:30:00", None, None, "明细区间：\n", period],
        ["客户信息：\n"],
        ["姓名：", HOLDER, "证照类型：", "居民身份证", None, "证照号码：", ID_NUMBER],
        ["账户信息：\n"],
        ["户名：", HOLDER, "卡号：", card, None, "币种：", currency],
        ["备注：\n本账单仅供参考，以浙江网商银行系统中的账户记录为准。\n"],
    ]


def _write(path: Path, rows: list[list]) -> Path:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    wb.save(path)
    return path


def _export(
    tmp_path: Path,
    rows: list[list] | None = None,
    *,
    name: str = "export.xlsx",
    header: list | None = None,
    **preamble: str,
) -> Path:
    return _write(
        tmp_path / name,
        [*_preamble(**preamble), header or HEADER, *(ROWS if rows is None else rows)],
    )


def _with(row_index: int, col: int, value: object) -> list[list]:
    rows = [list(r) for r in ROWS]
    rows[row_index][col] = value
    return rows


class TestDetection:
    def test_detects_the_export_by_content(self, tmp_path: Path):
        path = _export(tmp_path, name="anything.xlsx")
        assert MYBankDebitProvider.can_handle(path)
        assert isinstance(auto_detect_provider(path), MYBankDebitProvider)
        assert isinstance(get_provider("mybank_debit"), MYBankDebitProvider)

    def test_bank_name_alone_does_not_match(self, tmp_path: Path):
        path = _write(
            tmp_path / "other.xlsx",
            [["交易时间", "交易对方"], ["2030-01-01 10:00:00", "浙江网商银行"]],
        )
        assert not MYBankDebitProvider.can_handle(path)

    def test_xls_suffix_is_not_claimed(self, tmp_path: Path):
        path = _export(tmp_path, name="export.xls")
        assert not MYBankDebitProvider.can_handle(path)


class TestParse:
    def test_rows_oldest_first_with_signs_flipped(self, tmp_path: Path):
        txns = MYBankDebitProvider().parse(_export(tmp_path))

        assert [t.amount for t in txns] == [
            Decimal("-826.40"),
            Decimal("-158.62"),
            Decimal("158.62"),
            Decimal("-318.57"),
        ]
        assert [t.description for t in txns] == [
            "他行汇入",
            "支付宝转入",
            "购买理财",
            "经营星红包",
        ]
        assert [t.source_line for t in txns] == [12, 11, 10, 9]

    def test_row_fields(self, tmp_path: Path):
        first, inflow, *_ = MYBankDebitProvider().parse(_export(tmp_path))

        assert first.date == date(2030, 2, 3)
        assert first.time == time(10, 11, 12)
        assert first.currency == "CNY"
        assert first.card_last4 == "5814"
        assert first.order_id == "2030020300000000000000000000001"
        assert first.payee == "fund-e|..."
        assert first.provider == "mybank_debit"
        assert first.post_date is None
        assert first.metadata == {
            "balance": "830.76",
            "counterparty_account": "00000000|...",
            "counterparty_bank": "bank-a|...",
        }
        assert inflow.payee is None
        assert inflow.metadata == {"balance": "989.38"}

    def test_statement_period_is_the_printed_range(self, tmp_path: Path):
        txns = MYBankDebitProvider().parse(_export(tmp_path))
        assert {t.statement_period for t in txns} == {
            (date(2030, 1, 1), date(2030, 12, 31))
        }

    def test_blank_trailing_rows_are_skipped(self, tmp_path: Path):
        path = _export(tmp_path, [*ROWS, [None, "", " "]])
        assert len(MYBankDebitProvider().parse(path)) == len(ROWS)

    def test_blank_row_between_rows_keeps_the_chain(self, tmp_path: Path):
        blank: list = [None] * len(HEADER)
        path = _export(tmp_path, [ROWS[0], blank, *ROWS[1:]])
        assert len(MYBankDebitProvider().parse(path)) == len(ROWS)

        _raises(
            _export(tmp_path, [ROWS[0], blank, *ROWS[2:]], name="gap.xlsx"),
            "Balance of row 9 does not follow from row 11",
        )

    def test_serial_matches_the_ledger_order_id(self, tmp_path: Path):
        ledger = """
2030-01-01 open Assets:Bank:MYBank
2030-01-01 open Income:Rebate:MYBank

2030-12-04 * "payee-f" "rebate"
  order_id: "2030120100000000000000000000009"
  Assets:Bank:MYBank  318.57 CNY
  Income:Rebate:MYBank
"""
        result = run_full_reconcile(
            tmp_path, [_export(tmp_path, ROWS[:1])], _CONFIG, ledger
        )
        assert len(result.matched) == 1
        assert result.missing == []
        assert result.extra == []

    def test_balance_directive_takes_the_newest_row(self, tmp_path: Path):
        config = """
providers:
  mybank_debit:
    accounts:
      "5814": Assets:Bank:MYBank
    balance: true
"""
        ledger = (
            'option "operating_currency" "CNY"\n2030-01-01 open Assets:Bank:MYBank\n'
        )
        out = tmp_path / "pending.bean"
        run_full_reconcile(
            tmp_path, [_export(tmp_path)], config, ledger, output_path=out
        )
        assert "2031-01-01 balance Assets:Bank:MYBank  1149.33 CNY" in out.read_text(
            encoding="utf-8"
        )


class TestCoverage:
    def test_covers_the_printed_range_with_the_rows(self, tmp_path: Path):
        provider = MYBankDebitProvider()
        path = _export(tmp_path)
        txns = provider.parse(path)

        (coverage,) = provider.coverage(path, txns)
        assert (coverage.account, coverage.start, coverage.end) == (
            "5814",
            date(2030, 1, 1),
            date(2030, 12, 31),
        )
        assert coverage.rows == txns
        assert coverage.source == "export"
        assert coverage.clip
        assert coverage.itemized

    def test_empty_export_covers_its_range(self, tmp_path: Path):
        provider = MYBankDebitProvider()
        path = _export(tmp_path, [], period="2031-01-01 00:00:00-2031-06-15 00:00:00")
        assert provider.parse(path) == []

        (coverage,) = provider.coverage(path, [])
        assert (coverage.account, coverage.start, coverage.end) == (
            "5814",
            date(2031, 1, 1),
            date(2031, 6, 14),
        )
        assert coverage.rows == []
        assert coverage.clip

    def test_non_midnight_end_keeps_its_own_day(self, tmp_path: Path):
        provider = MYBankDebitProvider()
        path = _export(tmp_path, period="2030-01-01 00:00:00-2030-12-31 18:00:00")
        provider.parse(path)
        (coverage,) = provider.coverage(path, [])
        assert coverage.end == date(2030, 12, 31)

    def test_coverage_before_parse_raises(self, tmp_path: Path):
        with pytest.raises(RuntimeError, match="before parse"):
            MYBankDebitProvider().coverage(tmp_path / "x.xlsx", [])

    @pytest.mark.parametrize("tail_first", [False, True])
    def test_overlapping_exports_keep_each_row_once(
        self, tmp_path: Path, tail_first: bool
    ):
        whole = _export(tmp_path, name="whole.xlsx")
        tail = _export(
            tmp_path,
            ROWS[:1],
            name="tail.xlsx",
            period="2030-11-01 00:00:00-2031-01-01 00:00:00",
        )
        paths = [tail, whole] if tail_first else [whole, tail]

        selection, kept = select_coverage(MYBankDebitProvider(), paths)

        assert sorted(t.order_id or "" for t in kept) == sorted(r[6] for r in ROWS)
        assert selection.mismatches == []

    def test_coverage_carries_the_printed_instants(self, tmp_path: Path):
        provider = MYBankDebitProvider()
        path = _export(tmp_path, period="2030-01-01 00:00:00-2030-12-31 18:00:00")
        provider.parse(path)
        (coverage,) = provider.coverage(path, [])
        assert (coverage.start_at, coverage.end_at) == (
            datetime(2030, 1, 1),
            datetime(2030, 12, 31, 18),
        )

    @pytest.mark.parametrize("later_first", [False, True])
    def test_exports_meeting_during_a_day_keep_both_rows(
        self, tmp_path: Path, later_first: bool
    ):
        # Two transfers of one amount on the day the ranges meet, one each side.
        first = _export(tmp_path, [_SPLIT_MORNING], name="e1.xlsx", period=_SPLIT_FIRST)
        second = _export(
            tmp_path, [_SPLIT_AFTERNOON], name="e2.xlsx", period=_SPLIT_SECOND
        )
        paths = [second, first] if later_first else [first, second]

        selection, kept = select_coverage(MYBankDebitProvider(), paths)

        assert sorted(t.order_id or "" for t in kept) == [
            _SPLIT_MORNING[6],
            _SPLIT_AFTERNOON[6],
        ]
        assert selection.drops == []
        assert selection.mismatches == []

    def test_row_listed_by_both_overlapping_exports_is_kept_once(self, tmp_path: Path):
        first = _export(
            tmp_path,
            [_SPLIT_AFTERNOON, _SPLIT_MORNING],
            name="e1.xlsx",
            period="2030-03-01 00:00:00-2030-03-10 18:00:00",
        )
        second = _export(
            tmp_path, [_SPLIT_AFTERNOON], name="e2.xlsx", period=_SPLIT_SECOND
        )

        selection, kept = select_coverage(MYBankDebitProvider(), [first, second])

        assert [t.source_file for t in kept] == [first, first]
        (drop,) = selection.drops
        assert [t.order_id for t in drop.rows] == [_SPLIT_AFTERNOON[6]]
        assert drop.unpaired == []
        assert selection.mismatches == []

    def test_empty_export_reports_ledger_postings_as_extra(self, tmp_path: Path):
        quiet = _export(tmp_path, [], period="2031-01-01 00:00:00-2031-06-15 00:00:00")
        ledger = """
2030-01-01 open Assets:Bank:MYBank
2030-01-01 open Expenses:Shopping

2031-03-01 * "store-a" "inside"
  Assets:Bank:MYBank  -10.00 CNY
  Expenses:Shopping

2031-06-15 * "store-b" "on the end stamp"
  Assets:Bank:MYBank  -21.43 CNY
  Expenses:Shopping
"""
        result = run_full_reconcile(tmp_path, [quiet], _CONFIG, ledger)

        assert [e.txn.date for e in result.extra] == [date(2031, 3, 1)]

    def test_days_between_two_exports_are_not_covered(self, tmp_path: Path):
        first = _export(
            tmp_path,
            [],
            name="a.xlsx",
            period="2031-01-01 00:00:00-2031-03-01 00:00:00",
        )
        second = _export(
            tmp_path,
            [],
            name="b.xlsx",
            period="2031-04-01 00:00:00-2031-06-01 00:00:00",
        )
        ledger = """
2030-01-01 open Assets:Bank:MYBank
2030-01-01 open Expenses:Shopping

2031-02-28 * "store-a" "inside the first"
  Assets:Bank:MYBank  -10.00 CNY
  Expenses:Shopping

2031-03-15 * "store-b" "between the exports"
  Assets:Bank:MYBank  -21.43 CNY
  Expenses:Shopping

2031-04-01 * "store-c" "inside the second"
  Assets:Bank:MYBank  -31.11 CNY
  Expenses:Shopping
"""
        result = run_full_reconcile(tmp_path, [first, second], _CONFIG, ledger)

        assert sorted(e.txn.date for e in result.extra) == [
            date(2031, 2, 28),
            date(2031, 4, 1),
        ]


def _raises(path: Path, match: str) -> pytest.ExceptionInfo[ValueError]:
    with pytest.raises(ValueError, match=match) as info:
        MYBankDebitProvider().parse(path)
    assert str(path) in str(info.value)
    for private in (HOLDER, ID_NUMBER, CARD):
        assert private not in str(info.value)
    return info


class TestErrors:
    def test_missing_title(self, tmp_path: Path):
        path = _write(tmp_path / "x.xlsx", [["其他标题"], *_preamble()[1:], HEADER])
        _raises(path, "Missing title")

    @pytest.mark.parametrize("label", ["明细区间：\n", "卡号：", "币种："])
    def test_missing_label(self, tmp_path: Path, label: str):
        rows = [[None if v == label else v for v in r] for r in _preamble()]
        path = _write(tmp_path / "x.xlsx", [*rows, HEADER, *ROWS])
        _raises(path, f"Missing {label.strip()}")

    def test_label_without_value(self, tmp_path: Path):
        _raises(_export(tmp_path, card=""), "No value after 卡号")

    @pytest.mark.parametrize(
        "period",
        [
            "2030-01-01-2031-01-01",
            "2030-01-01 00:00:00 - 2031-01-01 00:00:00",
            "2030-13-01 00:00:00-2031-01-01 00:00:00",
            "2031-01-01 00:00:00-2031-01-01 00:00:00",
            "2031-01-01 00:00:00-2030-01-01 00:00:00",
        ],
    )
    def test_bad_range(self, tmp_path: Path, period: str):
        _raises(_export(tmp_path, period=period), "Unreadable 明细区间")

    @pytest.mark.parametrize("card", ["6200****5814", "12345678901", "6" * 20])
    def test_bad_card(self, tmp_path: Path, card: str):
        _raises(_export(tmp_path, card=card), "Unreadable card number")

    def test_unknown_currency(self, tmp_path: Path):
        _raises(_export(tmp_path, currency="金币"), "Unsupported currency")

    def test_missing_header(self, tmp_path: Path):
        path = _write(tmp_path / "x.xlsx", [*_preamble(), *ROWS])
        _raises(path, "No transaction header")

    def test_header_out_of_order(self, tmp_path: Path):
        header = [HEADER[1], HEADER[0], *HEADER[2:]]
        _raises(_export(tmp_path, header=header), "Unexpected header in row 8")

    def test_header_extra_column(self, tmp_path: Path):
        _raises(_export(tmp_path, header=[*HEADER, "备注"]), "Unexpected header")

    @pytest.mark.parametrize(
        ("col", "value", "match"),
        [
            (0, "2030/12/01 00:00:01", "交易时间 in row 9"),
            (1, "318.57", "交易金额 in row 9"),
            (1, "+1,318.57", "交易金额 in row 9"),
            (2, "-1149.33", "余额 in row 9"),
            (6, "", "Empty 交易流水号 in row 9"),
            (0, None, "交易时间 in row 9"),
        ],
    )
    def test_malformed_cell(self, tmp_path: Path, col: int, value, match: str):
        _raises(_export(tmp_path, _with(0, col, value)), match)

    def test_non_text_cell(self, tmp_path: Path):
        _raises(_export(tmp_path, _with(0, 2, 1149.33)), "Non-text cell in row 9")

    def test_cell_right_of_the_table(self, tmp_path: Path):
        rows = [list(r) for r in ROWS]
        rows[1].append("extra")
        _raises(_export(tmp_path, rows), "right of the table in row 10")

    def test_rows_not_newest_first(self, tmp_path: Path):
        _raises(_export(tmp_path, list(reversed(ROWS))), "newer than the row above")

    def test_balance_chain_break(self, tmp_path: Path):
        _raises(
            _export(tmp_path, _with(2, 2, "989.73")),
            "Balance of row 10 does not follow from row 11",
        )

    def test_same_stamp_rows_in_the_wrong_order_break_the_chain(self, tmp_path: Path):
        rows = [ROWS[0], ROWS[2], ROWS[1], ROWS[3]]
        _raises(_export(tmp_path, rows), "Balance of row")

    def test_row_outside_the_range(self, tmp_path: Path):
        _raises(
            _export(tmp_path, period="2030-03-01 00:00:00-2031-01-01 00:00:00"),
            "Row 12 lies outside",
        )

    def test_row_after_the_end_stamp(self, tmp_path: Path):
        _raises(
            _export(tmp_path, period="2030-01-01 00:00:00-2030-12-01 00:00:00"),
            "Row 9 lies outside",
        )

    def test_duplicate_serial(self, tmp_path: Path):
        _raises(
            _export(tmp_path, _with(1, 6, ROWS[0][6])),
            "Duplicate 交易流水号 in row 10",
        )
