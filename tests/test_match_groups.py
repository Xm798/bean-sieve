"""Rows one payment may have settled together: matched per row or at their sum."""

from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from bean_sieve.api import _deduplicate_cross_statements
from bean_sieve.config.schema import Config
from bean_sieve.core.metadata_keys import MATCH_GROUP
from bean_sieve.core.sieve import Sieve
from bean_sieve.core.types import Transaction
from tests.helpers import load_sieve

CARD = "Liabilities:Card"
WALLET = "Assets:Wallet"

OPEN = f"""
2020-01-01 open {CARD} CNY
2020-01-01 open {WALLET} CNY
2020-01-01 open Assets:Other CNY
2020-01-01 open Expenses:Shop CNY
"""


def _entry(amount: str, *, order_id: str | None = None, account: str = CARD) -> str:
    meta = f'\n    order_id: "{order_id}"' if order_id else ""
    return f"""
2030-05-01 * "shop" "entry {amount}"{meta}
    {account}  -{amount} CNY
    Expenses:Shop  {amount} CNY
"""


def _sieve(tmp_path: Path, *entries: str) -> Sieve:
    return load_sieve(tmp_path, OPEN + "".join(entries))


def _row(
    amount: str,
    *,
    group: tuple[str, int] | None = ("g1", 2),
    account: str | None = CARD,
    order_id: str | None = None,
    card_last4: str | None = None,
) -> Transaction:
    metadata: dict[str, object] = {}
    if group is not None:
        metadata[MATCH_GROUP] = group
    return Transaction(
        date=date(2030, 5, 1),
        time=time(12, 0),
        amount=Decimal(amount),
        currency="CNY",
        description=f"item {amount}",
        account=account,
        order_id=order_id,
        card_last4=card_last4,
        provider="alipay",
        metadata=metadata,
    )


def _amounts(postings) -> list[Decimal]:
    return [-p.posting.units.number for p in postings]


class TestSieveGroups:
    def test_group_matches_one_posting_at_its_sum(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("30.00"))
        result = sieve.match([_row("10.00"), _row("20.00")])

        assert len(result.matched) == 2
        assert result.matched[0][1] == result.matched[1][1]
        assert result.missing == []
        assert result.extra == []

    def test_per_row_postings_win_over_an_unrelated_sum(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("10.00"), _entry("20.00"), _entry("30.00"))
        result = sieve.match([_row("10.00"), _row("20.00")])

        assert _amounts(p for _, p in result.matched) == [
            Decimal("10.00"),
            Decimal("20.00"),
        ]
        assert _amounts(result.extra) == [Decimal("30.00")]

    def test_ordinary_row_takes_its_posting_before_the_group(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("30.00"), _entry("60.00"))
        unrelated = _row("30.00", group=None)
        result = sieve.match([_row("30.00"), _row("30.00"), unrelated])

        by_row = {id(t): p for t, p in result.matched}
        assert _amounts([by_row[id(unrelated)]]) == [Decimal("30.00")]
        assert _amounts(p for t, p in result.matched if t is not unrelated) == [
            Decimal("60.00"),
            Decimal("60.00"),
        ]
        assert result.missing == []
        assert result.extra == []

    def test_three_rows_per_row_leave_a_posting_at_their_sum(self, tmp_path):
        sieve = _sieve(
            tmp_path,
            _entry("10.00"),
            _entry("20.00"),
            _entry("30.00"),
            _entry("60.00"),
        )
        group = ("g1", 3)
        result = sieve.match(
            [
                _row("10.00", group=group),
                _row("20.00", group=group),
                _row("30.00", group=group),
            ]
        )

        assert len({id(p) for _, p in result.matched}) == 3
        assert _amounts(result.extra) == [Decimal("60.00")]

    def test_incomplete_group_matches_per_row(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("30.00"))
        group = ("g1", 3)
        result = sieve.match([_row("10.00", group=group), _row("20.00", group=group)])

        assert result.matched == []
        assert len(result.missing) == 2

    def test_mixed_accounts_match_per_row(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("30.00"))
        result = sieve.match([_row("10.00"), _row("20.00", account=WALLET)])

        assert result.matched == []
        assert len(result.missing) == 2

    def test_inflow_member_makes_the_group_per_row(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("10.00"))
        result = sieve.match([_row("20.00"), _row("-10.00")])

        assert result.matched == []
        assert len(result.missing) == 2

    def test_shared_posting_is_diagnosed_and_settles_one_sibling_once(self, tmp_path):
        sieve = _sieve(
            tmp_path,
            f"""
2030-05-01 * "top-up"
    {CARD}  -30.00 CNY
    {WALLET}  30.00 CNY
""",
        )
        result = sieve.match(
            [_row("10.00", card_last4="1234"), _row("20.00", card_last4="1234")],
            covered_accounts=[CARD, WALLET],
        )

        assert len(result.matched) == 2
        assert len(result.meta_diagnostics) == 1
        assert result.extra == []

    def test_order_id_posting_at_the_sum_anchors_the_group(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("30.00", order_id="o1"), _entry("10.00"))
        result = sieve.match(
            [_row("10.00", order_id="o1"), _row("20.00", order_id="o2")]
        )

        assert _amounts(p for _, p in result.matched) == [
            Decimal("30.00"),
            Decimal("30.00"),
        ]
        assert _amounts(result.extra) == [Decimal("10.00")]

    def test_order_id_posting_at_its_own_amount_leaves_others_per_row(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("10.00", order_id="o1"), _entry("30.00"))
        result = sieve.match(
            [_row("10.00", order_id="o1"), _row("20.00", order_id="o2")]
        )

        assert _amounts(p for _, p in result.matched) == [Decimal("10.00")]
        assert [t.amount for t in result.missing] == [Decimal("20.00")]
        assert _amounts(result.extra) == [Decimal("30.00")]

    def test_anchor_on_another_account_reports_other_account_once(self, tmp_path):
        sieve = _sieve(tmp_path, _entry("30.00", order_id="o1", account="Assets:Other"))
        result = sieve.match(
            [_row("10.00", order_id="o1"), _row("20.00", order_id="o2")]
        )

        assert len(result.matched) == 2
        assert [d.kind for d in result.match_diagnostics] == ["other_account"]


DEDUP_CONFIG = Config.from_dict(
    yaml.safe_load(
        """
defaults:
  currency: CNY
account_mappings:
  - pattern: "bank-a信用卡(1111)"
    account: Liabilities:Card:1111
providers:
  bank_a:
    accounts:
      "1111": Liabilities:Card:1111
"""
    )
)


def _indirect(amount: str, group: tuple[str, int] | None = ("g1", 2)) -> Transaction:
    metadata: dict[str, object] = {"method": "bank-a信用卡(1111)"}
    if group is not None:
        metadata[MATCH_GROUP] = group
    return Transaction(
        date=date(2030, 5, 1),
        time=time(12, 0),
        amount=Decimal(amount),
        currency="CNY",
        description="alipay",
        provider="alipay",
        metadata=metadata,
    )


def _direct(amount: str) -> Transaction:
    return Transaction(
        date=date(2030, 5, 1),
        time=time(12, 1),
        amount=Decimal(amount),
        currency="CNY",
        description="bank",
        card_last4="1111",
        provider="bank_a",
    )


class TestDedupGroups:
    def test_group_drops_against_one_bank_row_of_its_sum(self):
        bank = _direct("30.00")
        result = _deduplicate_cross_statements(
            [_indirect("10.00"), _indirect("20.00"), bank], DEDUP_CONFIG
        )

        assert result == [bank]

    def test_group_drops_against_bank_rows_per_item(self):
        banks = [_direct("10.00"), _direct("20.00")]
        result = _deduplicate_cross_statements(
            [_indirect("10.00"), _indirect("20.00"), *banks], DEDUP_CONFIG
        )

        assert result == banks

    def test_unrelated_bank_row_is_left_to_its_own_row(self):
        sixty, thirty = _direct("60.00"), _direct("30.00")
        unrelated = _indirect("30.00", group=None)
        result = _deduplicate_cross_statements(
            [_indirect("30.00"), _indirect("30.00"), unrelated, sixty, thirty],
            DEDUP_CONFIG,
        )

        assert result == [sixty, thirty]

    def test_group_without_a_bank_row_of_its_sum_pairs_per_row(self):
        g1, g2 = _indirect("10.00"), _indirect("20.00")
        ten = _direct("10.00")
        result = _deduplicate_cross_statements([g1, g2, ten], DEDUP_CONFIG)

        assert result == [g2, ten]


GROUP_CONFIG = """\
defaults:
  currency: CNY
  date_tolerance: 0
  ignore_refund_pairs: true
  output_metadata:
    - time
    - order_id
    - source

account_mappings:
  - pattern: "余额"
    account: Assets:Alipay:Balance
"""

GROUP_LEDGER = """\
2020-01-01 open Assets:Alipay:Balance CNY
2020-01-01 open Expenses:Shop CNY
2020-01-01 open Expenses:FIXME CNY
2020-01-01 open Income:FIXME CNY
"""

ITEM_A = "2030-06-01 10:00:00,日用百货,shop-a,,item-a,支出,10.00,余额,交易成功,ORD501,,"
ITEM_B = "2030-06-01 10:00:00,日用百货,shop-b,,item-b,支出,20.00,余额,交易成功,ORD502,,"


def _reconcile(tmp_path, rows, *, config=GROUP_CONFIG, ledger=GROUP_LEDGER):
    from tests.helpers import reconcile_files, write_alipay_csv

    statement = write_alipay_csv(tmp_path, rows)
    return reconcile_files(tmp_path, [statement], config, ledger)


def _entries(text: str) -> list[str]:
    return [
        block
        for block in text.split("\n\n")
        if block[:1].isdigit() and " balance " not in block
    ]


class TestPendingGroupEntry:
    def test_wholly_missing_group_is_one_entry(self, tmp_path):
        result, text = _reconcile(tmp_path, [ITEM_A, ITEM_B])

        assert [len(g) for g in result.pending_groups] == [2]
        assert len(result.processed) == 2
        assert _entries(text) == [
            '2030-06-01 ! "shop-a shop-b" "item-a等2件"\n'
            '    time: "10:00:00"\n'
            '    source: "alipay"\n'
            "    Assets:Alipay:Balance  -30.00 CNY\n"
            "    Expenses:FIXME  10.00 CNY\n"
            '        narration: "item-a"\n'
            '        order_id: "ORD501"\n'
            "    Expenses:FIXME  20.00 CNY\n"
            '        narration: "item-b"\n'
            '        order_id: "ORD502"'
        ]

    def test_partly_matched_group_is_written_per_row(self, tmp_path):
        ledger = GROUP_LEDGER + (
            '\n2030-06-01 * "shop-a" "item-a"\n'
            "    Assets:Alipay:Balance  -10.00 CNY\n"
            "    Expenses:Shop  10.00 CNY\n"
        )
        result, text = _reconcile(tmp_path, [ITEM_A, ITEM_B], ledger=ledger)

        assert result.pending_groups == []
        (entry,) = _entries(text)
        assert entry.startswith('2030-06-01 ! "shop-b" "item-b"')

    def test_wholly_ignored_group_is_dropped_per_row(self, tmp_path):
        config = GROUP_CONFIG + 'rules:\n  - description: "item-"\n    ignore: true\n'
        result, text = _reconcile(tmp_path, [ITEM_A, ITEM_B], config=config)

        assert result.pending_groups == []
        assert result.processed == []
        assert [r.reason.value for r in result.dropped_rows] == [
            "ignore_rule",
            "ignore_rule",
        ]
        assert _entries(text) == []

    def test_partly_ignored_group_flags_the_ignored_item(self, tmp_path):
        config = GROUP_CONFIG + (
            "rules:\n"
            '  - description: "item-a"\n'
            "    ignore: true\n"
            '  - description: "item-b"\n'
            "    contra_account: Expenses:Shop\n"
            '    flag: "*"\n'
        )
        result, text = _reconcile(tmp_path, [ITEM_A, ITEM_B], config=config)

        assert result.dropped_rows == []
        (entry,) = _entries(text)
        lines = entry.splitlines()
        assert lines[0].startswith("2030-06-01 ! ")
        assert "    ! Expenses:FIXME  10.00 CNY" in lines
        assert "    Expenses:Shop  20.00 CNY" in lines

    def test_refund_of_an_item_stays_unpaired(self, tmp_path):
        refund = (
            "2030-06-02 10:00:00,退款,shop-a,,退款-item-a,不计收支,10.00,余额,"
            "退款成功,ORD501_R1,,"
        )
        result, text = _reconcile(tmp_path, [ITEM_A, ITEM_B, refund])

        assert result.match_result.ignored_refund_pairs == []
        assert [len(g) for g in result.pending_groups] == [2]
        assert [t.order_id for t in result.processed] == [
            "ORD501",
            "ORD502",
            "ORD501_R1",
        ]

    def test_beanfmt_keeps_posting_flags_and_metadata(self, tmp_path):
        from beancount import loader

        config = GROUP_CONFIG + (
            "format:\n  enabled: true\n"
            "rules:\n"
            '  - description: "item-a"\n'
            "    ignore: true\n"
        )
        _, text = _reconcile(tmp_path, [ITEM_A, ITEM_B], config=config)
        pending = tmp_path / "check.bean"
        pending.write_text(GROUP_LEDGER + "\n" + text, encoding="utf-8")

        entries, errors, _ = loader.load_file(str(pending))

        assert errors == []
        (txn,) = [e for e in entries if hasattr(e, "postings")]
        assert txn.narration == "item-a等2件"
        funding, item_a, item_b = txn.postings
        assert funding.units.number == Decimal("-30.00")
        assert item_a.flag == "!"
        assert item_a.meta["narration"] == "item-a"
        assert item_b.meta["order_id"] == "ORD502"


def _member(amount: str, line: int, **overrides) -> Transaction:
    from bean_sieve.core.types import MatchSource

    base: dict[str, object] = {
        "date": date(2030, 6, 1),
        "time": time(10, 0),
        "amount": Decimal(amount),
        "currency": "CNY",
        "description": f"item-{line}",
        "payee": "shop",
        "order_id": f"ORD{line}",
        "provider": "alipay",
        "account": "Assets:Wallet",
        "contra_account": "Expenses:Shop",
        "match_source": MatchSource.RULE,
        "flag": "*",
        "metadata": {MATCH_GROUP: ("g", 2)},
    }
    return Transaction(**{**base, **overrides})


def _writer(**kwargs):
    from bean_sieve.core.output import BeancountWriter

    return BeancountWriter(**kwargs)


class TestGroupWriter:
    def test_fees_sum_per_fee_account(self):
        from bean_sieve.core.metadata_keys import FEE_ACCOUNT

        members = [
            _member("10.00", 1, fee=Decimal("1.00")),
            _member(
                "20.00",
                2,
                fee=Decimal("2.00"),
                metadata={MATCH_GROUP: ("g", 2), FEE_ACCOUNT: "Expenses:Fee"},
            ),
        ]
        lines = _writer(output_metadata=[]).format_group(members).splitlines()

        assert lines[1:] == [
            "    Assets:Wallet  -30.00 CNY",
            "    Expenses:FIXME  1.00 CNY",
            "    Expenses:Fee  2.00 CNY",
            "    Expenses:Shop  9.00 CNY",
            '        narration: "item-1"',
            "    Expenses:Shop  18.00 CNY",
            '        narration: "item-2"',
        ]

    def test_output_metadata_limits_item_lines(self):
        members = [_member("10.00", 1), _member("20.00", 2)]
        lines = _writer(output_metadata=["time"]).format_group(members).splitlines()

        assert lines[1] == '    time: "10:00:00"'
        assert not any("order_id" in line for line in lines)

    def test_flag_is_shared_or_review(self):
        same = [_member("10.00", 1), _member("20.00", 2)]
        mixed = [_member("10.00", 1), _member("20.00", 2, flag="!")]
        writer = _writer(output_metadata=[])

        assert writer.format_group(same).startswith('2030-06-01 * "shop" "item-1等2件"')
        assert writer.format_group(mixed).startswith("2030-06-01 ! ")

    def test_posting_metadata_differing_moves_to_items(self):
        from bean_sieve.core.metadata_keys import POSTING_METADATA

        members = [
            _member(
                "10.00",
                1,
                metadata={MATCH_GROUP: ("g", 2), POSTING_METADATA: ["order_id"]},
            ),
            _member(
                "20.00",
                2,
                metadata={MATCH_GROUP: ("g", 2), POSTING_METADATA: ["order_id"]},
            ),
        ]
        lines = _writer(output_metadata=[]).format_group(members).splitlines()

        assert lines[1:3] == [
            "    Assets:Wallet  -30.00 CNY",
            "    Expenses:Shop  10.00 CNY",
        ]
        assert '        order_id: "ORD1"' in lines

    @pytest.mark.parametrize(
        ("sort_by_time", "expected"),
        [
            ("asc", ["item-1等2件", "later"]),
            ("desc", ["later", "item-1等2件"]),
            (None, ["later", "item-1等2件"]),
        ],
    )
    def test_group_sorts_by_its_first_member(self, sort_by_time, expected):
        members = [_member("10.00", 1), _member("20.00", 2)]
        later = _member("5.00", 3, time=time(11, 0), description="later", metadata={})
        text = _writer(output_metadata=[], sort_by_time=sort_by_time)
        out = text.format_transactions(
            [later, members[0], members[1]], groups=[members]
        )

        narrations = [
            block.splitlines()[0].rsplit('"', 2)[1]
            for block in _entries(out.split("\n\n", 1)[1])
        ]
        assert narrations == expected


UNMAPPED_CONFIG = """\
defaults:
  currency: CNY
  date_tolerance: 0
  output_metadata:
    - time
    - source
"""

CARD_ITEM = (
    "2030-06-03 10:00:00,日用百货,shop-{n},,item-{n},支出,{amount},"
    "Bank-A信用卡(1234),交易成功,ORD60{n},,"
)


class TestUnmappedGroup:
    def test_unmapped_group_is_one_fixme_entry(self, tmp_path):
        result, text = _reconcile(tmp_path, [ITEM_A, ITEM_B], config=UNMAPPED_CONFIG)

        assert [len(g) for g in result.pending_groups] == [2]
        (entry,) = _entries(text)
        lines = entry.splitlines()
        assert lines[0] == '2030-06-01 ! "shop-a shop-b" "item-a等2件"'
        assert "    Assets:FIXME  -30.00 CNY" in lines

    def test_unmapped_group_matches_an_entry_at_its_sum(self, tmp_path):
        ledger = GROUP_LEDGER + (
            '\n2030-06-01 * "shop-a" "items"\n'
            "    Assets:Alipay:Balance  -30.00 CNY\n"
            "    Expenses:Shop  30.00 CNY\n"
        )
        result, _ = _reconcile(
            tmp_path, [ITEM_A, ITEM_B], config=UNMAPPED_CONFIG, ledger=ledger
        )

        assert len(result.match_result.matched) == 2
        assert result.match_result.missing == []
        assert result.match_result.extra == []

    def test_partly_ignored_group_on_a_mapped_method_stays_one_entry(self, tmp_path):
        # The mapping differs from the method only in case, so the account is
        # resolved by the rules, which skip the ignored item.
        config = UNMAPPED_CONFIG + (
            "account_mappings:\n"
            '  - pattern: "bank-a信用卡"\n'
            "    account: Liabilities:Card:A\n"
            "rules:\n"
            '  - description: "item-1"\n'
            "    ignore: true\n"
        )
        rows = [
            CARD_ITEM.format(n=1, amount="10.00"),
            CARD_ITEM.format(n=2, amount="20.00"),
        ]
        result, text = _reconcile(tmp_path, rows, config=config)

        assert result.dropped_rows == []
        (entry,) = _entries(text)
        lines = entry.splitlines()
        assert "    Liabilities:Card:A  -30.00 CNY" in lines
        assert "    ! Expenses:FIXME  10.00 CNY" in lines


class TestGroupNarrationAndArguments:
    def test_narration_takes_the_first_description_present(self):
        members = [_member("10.00", 1, description=""), _member("20.00", 2)]
        header = _writer(output_metadata=[]).format_group(members).splitlines()[0]

        assert header == '2030-06-01 * "shop" "item-2等2件"'

    def test_narration_without_any_description_counts_the_items(self):
        members = [
            _member("10.00", 1, description=""),
            _member("20.00", 2, description=""),
        ]
        header = _writer(output_metadata=[]).format_group(members).splitlines()[0]

        assert header == '2030-06-01 * "shop" "等2件"'

    def test_group_missing_from_the_rows_is_an_error(self):
        members = [_member("10.00", 1), _member("20.00", 2)]

        with pytest.raises(ValueError):
            _writer().format_transactions([members[1]], groups=[members])


def test_preset_ignored_item_does_not_split_the_group(tmp_path):
    # A preset ignore returns before the account mapping, so the ignored item
    # keeps no account while the kept one is mapped by the rules.
    from bean_sieve.api import reconcile
    from bean_sieve.core.preset_rules import (
        PresetRule,
        PresetRuleAction,
        PresetRuleCondition,
    )

    config = Config.from_dict(
        yaml.safe_load(
            """
account_mappings:
  - pattern: "bank-a信用卡"
    account: Liabilities:Card:A
"""
        )
    )
    preset = PresetRule(
        rule_id="ignore-item-1",
        name="ignore item 1",
        condition=PresetRuleCondition(description="item-1"),
        action=PresetRuleAction(ignore=True),
    )
    members = [
        _member(
            amount,
            n,
            account=None,
            contra_account=None,
            match_source=None,
            metadata={MATCH_GROUP: ("g", 2), "method": "Bank-A信用卡(1234)"},
        )
        for n, amount in ((1, "10.00"), (2, "20.00"))
    ]

    result = reconcile(members, Sieve(), config=config, preset_rules=[preset])

    assert [len(g) for g in result.pending_groups] == [2]
    assert [t.account for t in result.processed] == [None, "Liabilities:Card:A"]
    lines = _writer(output_metadata=[]).format_group(result.pending_groups[0])
    assert "    Liabilities:Card:A  -30.00 CNY" in lines.splitlines()


@pytest.mark.parametrize(
    ("description", "narration"),
    [
        ("item-x等多件", "item-x等2件"),
        ("item-x等3件 ", "item-x等2件"),
        ("等多件", "等2件"),
        ("item-x等件套装", "item-x等件套装等2件"),
        ("item-x等", "item-x等2件"),
        ("item-x 等多件", "item-x等2件"),
        ("一等", "一等2件"),
    ],
)
def test_narration_drops_a_trailing_item_count(description, narration):
    members = [_member("10.00", 1, description=description), _member("20.00", 2)]
    lines = _writer(output_metadata=[]).format_group(members).splitlines()

    assert lines[0] == f'2030-06-01 * "shop" "{narration}"'
    assert f'        narration: "{description}"' in lines


INCOME_A = (
    "2030-06-04 10:00:00,其他,payer-a,,income-a,收入,10.00,余额,交易成功,ORD801,,"
)
INCOME_B = (
    "2030-06-04 10:00:00,其他,payer-b,,income-b,收入,15.00,余额,交易成功,ORD802,,"
)


def _inflow(amount: str, narration: str) -> str:
    return (
        f'\n2030-06-04 * "payer" "{narration}"\n'
        f"    Assets:Alipay:Balance  {amount} CNY\n"
        f"    Income:FIXME  -{amount} CNY\n"
    )


class TestInflowGroups:
    def test_inflow_group_booked_per_row_matches_per_row(self, tmp_path):
        ledger = GROUP_LEDGER + _inflow("10.00", "a") + _inflow("15.00", "b")
        result, _ = _reconcile(tmp_path, [INCOME_A, INCOME_B], ledger=ledger)

        matched = result.match_result.matched
        assert [t.amount for t, _ in matched] == [Decimal("-10.00"), Decimal("-15.00")]
        assert [p.posting.units.number for _, p in matched] == [
            Decimal("10.00"),
            Decimal("15.00"),
        ]
        assert result.match_result.missing == []
        assert result.match_result.extra == []

    def test_inflow_group_booked_at_its_sum_shares_one_entry(self, tmp_path):
        ledger = GROUP_LEDGER + _inflow("25.00", "both")
        result, _ = _reconcile(tmp_path, [INCOME_A, INCOME_B], ledger=ledger)

        matched = result.match_result.matched
        assert len(matched) == 2
        assert matched[0][1] == matched[1][1]
        assert matched[0][1].posting.units.number == Decimal("25.00")
        assert result.match_result.missing == []
        assert result.match_result.extra == []

    def test_wholly_missing_inflow_group_is_one_entry(self, tmp_path):
        result, text = _reconcile(tmp_path, [INCOME_A, INCOME_B])

        assert [len(g) for g in result.pending_groups] == [2]
        assert _entries(text) == [
            '2030-06-04 ! "payer-a payer-b" "income-a等2件"\n'
            '    time: "10:00:00"\n'
            '    source: "alipay"\n'
            "    Assets:Alipay:Balance  25.00 CNY\n"
            "    Income:FIXME  -10.00 CNY\n"
            '        narration: "income-a"\n'
            '        order_id: "ORD801"\n'
            "    Income:FIXME  -15.00 CNY\n"
            '        narration: "income-b"\n'
            '        order_id: "ORD802"'
        ]

    def test_refund_in_a_pending_inflow_group_pairs_and_leaves_it(self, tmp_path):
        purchase = (
            "2030-06-01 10:00:00,日用百货,shop-a,,item-a,支出,10.00,余额,"
            "交易成功,ORD901,,"
        )
        refunds = [
            "2030-06-04 10:00:00,退款,shop-a,,退款-item-a,收入,10.00,余额,"
            "退款成功,ORD901_R1,,",
            "2030-06-04 10:00:00,退款,shop-b,,退款-item-b,收入,15.00,余额,"
            "退款成功,ORD902_R1,,",
        ]
        result, text = _reconcile(tmp_path, [purchase, *refunds])

        assert [
            (p.order_id, r.order_id)
            for p, r in result.match_result.ignored_refund_pairs
        ] == [("ORD901", "ORD901_R1")]
        assert result.pending_groups == []
        assert [t.order_id for t in result.processed] == ["ORD902_R1"]
        (entry,) = _entries(text)
        assert "    Assets:Alipay:Balance  15.00 CNY" in entry.splitlines()

    def test_refunds_of_separate_orders_in_one_second_all_pair(self, tmp_path):
        rows = [
            "2030-06-01 10:00:00,日用百货,shop-a,,item-a,支出,50.00,余额,"
            "交易成功,ORD001,,",
            "2030-06-02 10:00:00,日用百货,shop-b,,item-b,支出,30.00,余额,"
            "交易成功,ORD002,,",
            "2030-06-05 10:00:00,退款,shop-a,,退款-item-a,收入,50.00,余额,"
            "退款成功,ORD001_R1,,",
            "2030-06-05 10:00:00,退款,shop-b,,退款-item-b,收入,30.00,余额,"
            "退款成功,ORD002_R1,,",
        ]
        result, text = _reconcile(tmp_path, rows)

        assert len(result.match_result.ignored_refund_pairs) == 2
        assert result.match_result.missing == []
        assert result.pending_groups == []
        assert _entries(text) == []

    def test_ignored_row_of_a_broken_group_is_dropped(self, tmp_path):
        config = (
            GROUP_CONFIG + 'rules:\n  - description: "退款-item-b"\n    ignore: true\n'
        )
        purchase = (
            "2030-06-01 10:00:00,日用百货,shop-a,,item-a,支出,10.00,余额,"
            "交易成功,ORD901,,"
        )
        refunds = [
            "2030-06-04 10:00:00,退款,shop-a,,退款-item-a,收入,10.00,余额,"
            "退款成功,ORD901_R1,,",
            "2030-06-04 10:00:00,退款,shop-b,,退款-item-b,收入,15.00,余额,"
            "退款成功,ORD902_R1,,",
        ]
        result, text = _reconcile(tmp_path, [purchase, *refunds], config=config)

        assert len(result.match_result.ignored_refund_pairs) == 1
        assert result.processed == []
        assert [r.reason.value for r in result.dropped_rows] == ["ignore_rule"]
        assert _entries(text) == []


def test_ignored_refund_of_a_pending_group_never_pairs(tmp_path):
    config = GROUP_CONFIG + 'rules:\n  - description: "退款-item-a"\n    ignore: true\n'
    rows = [
        "2030-06-01 10:00:00,日用百货,shop-a,,item-a,支出,50.00,余额,交易成功,ORD001,,",
        "2030-06-05 10:00:00,退款,shop-a,,退款-item-a,收入,50.00,余额,"
        "退款成功,ORD001_R001,,",
        "2030-06-05 10:00:00,退款,shop-b,,退款-item-b,收入,30.00,余额,"
        "退款成功,ORD002_R001,,",
    ]
    result, text = _reconcile(tmp_path, rows, config=config)

    assert result.match_result.ignored_refund_pairs == []
    assert [t.order_id for t in result.processed][0] == "ORD001"
    assert any(e.startswith('2030-06-01 ! "shop-a" "item-a"') for e in _entries(text))
