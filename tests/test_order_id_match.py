"""A row matched by order_id settles the posting on its own account and currency."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve import cli
from bean_sieve.core.types import (
    MatchDiagnostic,
    MatchResult,
    ReconcileResult,
    Transaction,
)
from bean_sieve.web import describe_result
from tests.helpers import (
    load_sieve,
    run_full_reconcile,
    run_full_reconcile_with_output,
    write_alipay_csv,
)

OPENS = """
2020-01-01 open Assets:A CNY
2020-01-01 open Assets:B CNY
2020-01-01 open Assets:C CNY
2020-01-01 open Assets:Wise
2020-01-01 open Assets:Wise:EUR EUR
2020-01-01 open Assets:Wise:USD USD
2020-01-01 open Expenses:Shop
2020-01-01 open Expenses:Fee
"""

PURCHASE_ON_A = """
2030-01-05 * "payee-d" "purchase"
    order_id: "ord-1"
    Assets:A  -10.00 CNY
    Expenses:Shop  10.00 CNY
"""

SPLIT = """
2030-01-05 * "payee-b" "split purchase"
    order_id: "ord-1"
    Assets:A  -6.00 CNY
    Assets:B  -4.00 CNY
    Expenses:Shop  10.00 CNY
"""

SEPARATE_GROUPS = [{"Assets:A"}, {"Assets:B"}]
ONE_GROUP = [{"Assets:A", "Assets:B"}]


def _row(
    amount: str,
    account: str | None,
    order_id: str | None = "ord-1",
    currency: str = "CNY",
    **extra: object,
) -> Transaction:
    return Transaction(
        date=date(2030, 1, 5),
        amount=Decimal(amount),
        currency=currency,
        description="row",
        provider="test",
        account=account,
        order_id=order_id,
        **extra,  # type: ignore[arg-type]
    )


def _transfer(first: str) -> str:
    legs = {"A": "    Assets:A  -10.00 CNY", "B": "    Assets:B  10.00 CNY"}
    second = "B" if first == "A" else "A"
    return (
        '\n2030-01-05 * "payee-a" "transfer"\n'
        '    order_id: "ord-1"\n'
        f"{legs[first]}\n{legs[second]}\n"
    )


def _pairs(result: MatchResult) -> dict[str | None, str]:
    return {t.account: e.posting.account for t, e in result.matched}


@pytest.mark.parametrize("posting_first", ["A", "B"])
@pytest.mark.parametrize("row_first", ["A", "B"])
@pytest.mark.parametrize("groups", [SEPARATE_GROUPS, ONE_GROUP])
def test_transfer_rows_each_take_their_own_posting(
    tmp_path: Path, posting_first: str, row_first: str, groups: list[set[str]]
) -> None:
    sieve = load_sieve(tmp_path, OPENS + _transfer(posting_first))
    rows = {"A": _row("10.00", "Assets:A"), "B": _row("-10.00", "Assets:B")}
    ordered = [rows[row_first], rows["B" if row_first == "A" else "A"]]

    result = sieve.match(
        ordered, covered_accounts=["Assets:A", "Assets:B"], covered_groups=groups
    )

    assert _pairs(result) == {"Assets:A": "Assets:A", "Assets:B": "Assets:B"}
    assert result.missing == []
    assert result.extra == []
    assert result.match_diagnostics == []


@pytest.mark.parametrize("posting_first", ["A", "B"])
def test_lone_row_takes_its_own_posting_listed_second(
    tmp_path: Path, posting_first: str
) -> None:
    sieve = load_sieve(tmp_path, OPENS + _transfer(posting_first))

    result = sieve.match(
        [_row("10.00", "Assets:A")],
        covered_accounts=["Assets:A"],
        covered_groups=[{"Assets:A"}],
    )

    assert _pairs(result) == {"Assets:A": "Assets:A"}
    assert result.extra == []
    assert result.match_diagnostics == []


def test_split_funding_rows_take_their_own_postings(tmp_path: Path) -> None:
    sieve = load_sieve(tmp_path, OPENS + SPLIT)

    result = sieve.match(
        [_row("4.00", "Assets:B"), _row("6.00", "Assets:A")],
        covered_accounts=["Assets:A", "Assets:B"],
        covered_groups=SEPARATE_GROUPS,
    )

    assert [(t.account, e.posting.units.number) for t, e in result.matched] == [
        ("Assets:B", Decimal("-4.00")),
        ("Assets:A", Decimal("-6.00")),
    ]
    assert result.extra == []


def test_split_funding_second_account_row_alone(tmp_path: Path) -> None:
    sieve = load_sieve(tmp_path, OPENS + SPLIT)

    result = sieve.match(
        [_row("4.00", "Assets:B")],
        covered_accounts=["Assets:B"],
        covered_groups=[{"Assets:B"}],
    )

    assert _pairs(result) == {"Assets:B": "Assets:B"}
    assert result.extra == []


# A wallet withdrawal to a bank card: the wallet row carries the order id, the
# bank statement's row does not, and each provider covers its own account.
@pytest.mark.parametrize("posting_first", ["A", "B"])
@pytest.mark.parametrize("keyed_row_first", [True, False])
def test_row_with_id_leaves_the_other_providers_posting(
    tmp_path: Path, posting_first: str, keyed_row_first: bool
) -> None:
    sieve = load_sieve(tmp_path, OPENS + _transfer(posting_first))
    keyed = _row("10.00", "Assets:A")
    unkeyed = _row("-10.00", "Assets:B", order_id=None)
    rows = [keyed, unkeyed] if keyed_row_first else [unkeyed, keyed]

    result = sieve.match(
        rows,
        covered_accounts=["Assets:A", "Assets:B"],
        covered_groups=SEPARATE_GROUPS,
    )

    assert _pairs(result) == {"Assets:A": "Assets:A", "Assets:B": "Assets:B"}
    assert result.missing == []
    assert result.extra == []


def _conversion(usd_first: bool, eur_account: str, usd_account: str) -> str:
    usd = f"    {usd_account}  566.00 USD @@ 487.00 EUR"
    eur = f"    {eur_account}  -489.00 EUR"
    legs = [usd, eur] if usd_first else [eur, usd]
    return (
        '\n2030-01-05 * "payee-x" "exchange"\n'
        '    order_id: "conv-1"\n' + "\n".join(legs) + "\n    Expenses:Fee  2.00 EUR\n"
    )


def _sell(account: str) -> Transaction:
    return _row(
        "489.00",
        account,
        order_id="conv-1",
        currency="EUR",
        card_last4="EUR",
        price_amount=Decimal("566.00"),
        price_currency="USD",
        fee=Decimal("2.00"),
    )


@pytest.mark.parametrize("usd_first", [False, True])
def test_conversion_on_one_account_takes_the_row_currency(
    tmp_path: Path, usd_first: bool
) -> None:
    sieve = load_sieve(
        tmp_path, OPENS + _conversion(usd_first, "Assets:Wise", "Assets:Wise")
    )

    result = sieve.match(
        [_sell("Assets:Wise")],
        covered_accounts=["Assets:Wise"],
        covered_groups=[{"Assets:Wise"}],
    )

    assert [e.posting.units.currency for _, e in result.matched] == ["EUR"]
    assert result.extra == []


@pytest.mark.parametrize("usd_first", [False, True])
def test_conversion_buy_row_takes_the_bought_leg(
    tmp_path: Path, usd_first: bool
) -> None:
    sieve = load_sieve(
        tmp_path, OPENS + _conversion(usd_first, "Assets:Wise", "Assets:Wise")
    )
    buy = _row(
        "-566.00", "Assets:Wise", order_id="conv-1", currency="USD", card_last4="USD"
    )

    result = sieve.match(
        [buy], covered_accounts=["Assets:Wise"], covered_groups=[{"Assets:Wise"}]
    )

    assert [e.posting.units.currency for _, e in result.matched] == ["USD"]
    assert result.extra == []


def test_posting_priced_in_the_row_currency_beats_a_foreign_posting(
    tmp_path: Path,
) -> None:
    sieve = load_sieve(
        tmp_path,
        OPENS
        + """
2030-01-05 * "payee-x" "exchange"
    order_id: "conv-1"
    Assets:Wise  -5.00 GBP
    Assets:Wise  566.00 USD @@ 487.00 EUR
    Assets:Wise  -487.00 EUR
    Expenses:Fee  5.00 GBP
""",
    )

    result = sieve.match(
        [
            _row("-487.00", "Assets:Wise", order_id="conv-1", currency="EUR"),
            _row("487.00", "Assets:Wise", order_id="conv-1", currency="EUR"),
        ],
        covered_accounts=["Assets:Wise"],
    )

    assert [str(e.posting.units) for _, e in result.matched] == [
        "-487.00 EUR",
        "566.00 USD",
    ]


@pytest.mark.parametrize("usd_first", [False, True])
def test_conversion_on_per_currency_accounts_takes_the_row_account(
    tmp_path: Path, usd_first: bool
) -> None:
    sieve = load_sieve(
        tmp_path,
        OPENS + _conversion(usd_first, "Assets:Wise:EUR", "Assets:Wise:USD"),
    )

    result = sieve.match(
        [_sell("Assets:Wise:EUR")],
        covered_accounts=["Assets:Wise:EUR", "Assets:Wise:USD"],
        covered_groups=[{"Assets:Wise:EUR"}, {"Assets:Wise:USD"}],
    )

    assert _pairs(result) == {"Assets:Wise:EUR": "Assets:Wise:EUR"}
    # The merged conversion leaves no USD row, and per-card groups keep the
    # USD leg out of the EUR posting's exemption.
    assert [e.posting.account for e in result.extra] == ["Assets:Wise:USD"]


@pytest.mark.parametrize("account", ["Assets:A", None])
def test_single_posting(tmp_path: Path, account: str | None) -> None:
    sieve = load_sieve(tmp_path, OPENS + PURCHASE_ON_A)

    result = sieve.match([_row("10.00", account)], covered_accounts=["Assets:A"])

    assert [e.posting.account for _, e in result.matched] == ["Assets:A"]
    assert result.extra == []
    assert result.missing == []
    assert result.match_diagnostics == []


def test_row_without_account_takes_any_linked_posting_by_currency(
    tmp_path: Path,
) -> None:
    sieve = load_sieve(
        tmp_path, OPENS + _conversion(False, "Assets:Wise:EUR", "Assets:Wise:USD")
    )
    buy = _row("-566.00", None, order_id="conv-1", currency="USD")

    result = sieve.match([buy])

    assert [e.posting.account for _, e in result.matched] == ["Assets:Wise:USD"]
    assert result.match_diagnostics == []


def test_order_booked_on_another_account_matches_with_a_diagnostic(
    tmp_path: Path,
) -> None:
    sieve = load_sieve(tmp_path, OPENS + PURCHASE_ON_A)

    result = sieve.match(
        [_row("10.00", "Assets:C")],
        covered_accounts=["Assets:A", "Assets:C"],
        covered_groups=[{"Assets:A"}, {"Assets:C"}],
    )

    assert [e.posting.account for _, e in result.matched] == ["Assets:A"]
    assert result.missing == []
    assert result.extra == []
    [diagnostic] = result.match_diagnostics
    assert diagnostic.kind == "other_account"
    assert diagnostic.chosen_account == "Assets:A"
    assert diagnostic.alternatives == 0
    assert diagnostic.line == 11
    assert "order_id ord-1" in diagnostic.message
    assert "is on Assets:C in the statement" in diagnostic.message
    assert "books this order on Assets:A" in diagnostic.message


def test_used_own_posting_falls_back_to_amount_matching_on_the_row_account(
    tmp_path: Path,
) -> None:
    sieve = load_sieve(
        tmp_path,
        OPENS
        + _transfer("A")
        + """
2030-01-05 * "payee-e" "purchase"
    Assets:A  -10.00 CNY
    Expenses:Shop  10.00 CNY
""",
    )

    result = sieve.match(
        [_row("10.00", "Assets:A"), _row("10.00", "Assets:A")],
        covered_accounts=["Assets:A", "Assets:B"],
        covered_groups=SEPARATE_GROUPS,
    )

    assert [e.txn.payee for _, e in result.matched] == ["payee-a", "payee-e"]
    assert [e.posting.account for _, e in result.matched] == ["Assets:A", "Assets:A"]
    assert [e.posting.account for e in result.extra] == ["Assets:B"]
    assert result.match_diagnostics == []


def test_used_own_posting_never_takes_another_accounts_posting(
    tmp_path: Path,
) -> None:
    sieve = load_sieve(tmp_path, OPENS + _transfer("B"))

    result = sieve.match(
        [_row("10.00", "Assets:A"), _row("10.00", "Assets:A")],
        covered_accounts=["Assets:A", "Assets:B"],
        covered_groups=SEPARATE_GROUPS,
    )

    assert [e.posting.account for _, e in result.matched] == ["Assets:A"]
    assert len(result.missing) == 1
    assert [e.posting.account for e in result.extra] == ["Assets:B"]


def test_order_id_match_ignores_amount_sign_and_date(tmp_path: Path) -> None:
    sieve = load_sieve(
        tmp_path,
        OPENS
        + """
2030-03-01 * "payee-e" "purchase"
    order_id: "ord-1"
    Assets:A  -10.00 CNY
    Expenses:Shop  10.00 CNY
""",
    )

    result = sieve.match([_row("-99.00", "Assets:A")], covered_accounts=["Assets:A"])

    assert len(result.matched) == 1
    assert result.match_diagnostics == []


ALIPAY_CONFIG = """
defaults:
  currency: CNY
  date_tolerance: 2
account_mappings:
  - pattern: "余额宝"
    account: Assets:Wallet:Alipay:YuEBao
  - pattern: "余额"
    account: Assets:Wallet:Alipay:Balance
providers:
  alipay:
    accounts:
      "余额": Assets:Wallet:Alipay:Balance
      "余额宝": Assets:Wallet:Alipay:YuEBao
"""

ALIPAY_OPENS = """
2020-01-01 open Assets:Wallet:Alipay:Balance CNY
2020-01-01 open Assets:Wallet:Alipay:YuEBao CNY
2020-01-01 open Expenses:Shop
"""


def _alipay_statement(tmp_path: Path, row: str) -> Path:
    return write_alipay_csv(
        tmp_path, [row], period=(date(2030, 1, 1), date(2030, 1, 31))
    )


@pytest.mark.parametrize("yuebao_first", [True, False])
def test_alipay_transfer_with_order_id_takes_the_row_account(
    tmp_path: Path, yuebao_first: bool
) -> None:
    statement = _alipay_statement(
        tmp_path,
        "2030-01-05 10:00:00,投资理财,payee-a,,余额宝-自动转入,不计收支,10.00,"
        "账户余额,交易成功,2030010510000001,,",
    )
    legs = [
        "    Assets:Wallet:Alipay:YuEBao  10.00 CNY",
        "    Assets:Wallet:Alipay:Balance  -10.00 CNY",
    ]
    if not yuebao_first:
        legs.reverse()
    ledger = (
        ALIPAY_OPENS
        + '\n2030-01-05 * "payee-a" "transfer"\n'
        + '    order_id: "2030010510000001"\n'
        + "\n".join(legs)
        + "\n"
    )

    result = run_full_reconcile(tmp_path, [statement], ALIPAY_CONFIG, ledger)

    [(txn, entry)] = result.matched
    assert entry.posting.account == txn.account
    assert result.missing == []
    assert result.extra == []
    assert result.match_diagnostics == []


def test_alipay_order_on_another_account_is_reported(tmp_path: Path) -> None:
    statement = _alipay_statement(
        tmp_path,
        "2030-01-05 10:00:00,日用百货,payee-b,,item-b,支出,12.00,"
        "账户余额,交易成功,2030010510000002,,",
    )
    ledger = (
        ALIPAY_OPENS
        + """
2030-01-05 * "payee-b" "item-b"
    order_id: "2030010510000002"
    Assets:Wallet:Alipay:YuEBao  -12.00 CNY
    Expenses:Shop  12.00 CNY
"""
    )

    result, output = run_full_reconcile_with_output(
        tmp_path, [statement], ALIPAY_CONFIG, ledger
    )

    assert len(result.matched) == 1
    assert result.missing == []
    [diagnostic] = result.match_diagnostics
    assert diagnostic.kind == "other_account"
    assert "; Order ids booked on another account (1)\n" in output
    assert f"; {diagnostic.message}\n" in output
    assert "Ambiguous matches" not in output


def test_surfaces_count_each_kind_on_its_own(tmp_path: Path) -> None:
    sieve = load_sieve(tmp_path, OPENS + PURCHASE_ON_A)
    match_result = sieve.match(
        [_row("10.00", "Assets:C")], covered_accounts=["Assets:C"]
    )

    described = describe_result(ReconcileResult(match_result=match_result))
    assert described["summary"]["ambiguous"] == 0
    assert described["summary"]["other_account"] == 1
    assert described["ambiguous"] == []
    assert [d["chosen_account"] for d in described["other_account"]] == ["Assets:A"]

    with cli.console.capture() as capture:
        cli._print_match_counts(match_result)
    printed = capture.get()
    assert "Order id on another account: 1" in printed
    assert "Ambiguous" not in printed


def test_match_diagnostic_kind_defaults_to_ambiguous() -> None:
    diagnostic = MatchDiagnostic(
        file="ledger.bean",
        line=1,
        chosen_account="Assets:A",
        alternatives=1,
        message="m",
    )

    assert diagnostic.kind == "ambiguous"


@pytest.mark.parametrize("posting_first", ["A", "B"])
def test_lone_row_exempts_the_offsetting_posting_in_its_group(
    tmp_path: Path, posting_first: str
) -> None:
    sieve = load_sieve(tmp_path, OPENS + _transfer(posting_first))

    result = sieve.match(
        [_row("10.00", "Assets:A")],
        covered_accounts=["Assets:A", "Assets:B"],
        covered_groups=ONE_GROUP,
    )

    assert _pairs(result) == {"Assets:A": "Assets:A"}
    assert result.extra == []


def test_rows_sharing_an_order_id_take_its_transactions_in_ledger_order(
    tmp_path: Path,
) -> None:
    sieve = load_sieve(
        tmp_path,
        OPENS
        + PURCHASE_ON_A
        + """
2030-01-07 * "payee-f" "refund"
    order_id: "ord-1"
    Assets:A  10.00 CNY
    Expenses:Shop  -10.00 CNY
""",
    )

    result = sieve.match(
        [_row("-10.00", "Assets:A"), _row("10.00", "Assets:A")],
        covered_accounts=["Assets:A"],
    )

    assert [e.txn.payee for _, e in result.matched] == ["payee-d", "payee-f"]
    assert result.extra == []


def test_numeric_order_id_meta_does_not_equal_the_row_string(tmp_path: Path) -> None:
    sieve = load_sieve(
        tmp_path,
        OPENS
        + """
2030-03-01 * "payee-g" "purchase"
    order_id: 2030
    Assets:A  -10.00 CNY
    Expenses:Shop  10.00 CNY
""",
    )

    result = sieve.match([_row("10.00", "Assets:A", order_id="2030")])

    assert result.matched == []
