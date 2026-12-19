from datetime import date
from decimal import Decimal

import pytest
from beancount.parser import parser

from bean_sieve.core.output import BeancountWriter
from bean_sieve.core.types import Transaction


def test_shared_account_posting_emits_card_last4():
    writer = BeancountWriter(
        output_metadata=["source"],
        check_scope=lambda a: a == "Liabilities:Credit:HXB",
    )
    txn = Transaction(
        date=date(2025, 3, 15),
        amount=Decimal("28.00"),
        currency="CNY",
        description="拿铁",
        payee="瑞幸咖啡",
        card_last4="1234",
        account="Liabilities:Credit:HXB",
        contra_account="Expenses:Food:Coffee",
        provider="alipay",
    )
    output = writer.format_transaction(txn)
    assert 'card_last4: "1234"' in output
    assert "Liabilities:Credit:HXB" in output


def test_non_shared_account_omits_card_last4_posting_meta():
    writer = BeancountWriter(output_metadata=["source"], check_scope=lambda _a: False)
    txn = Transaction(
        date=date(2025, 3, 15),
        amount=Decimal("28.00"),
        currency="CNY",
        description="拿铁",
        payee="瑞幸咖啡",
        card_last4="1234",
        account="Assets:Bank:CCB:9753",
        contra_account="Expenses:Food:Coffee",
        provider="alipay",
    )
    output = writer.format_transaction(txn)
    assert 'card_last4: "1234"' not in output


def test_explicit_posting_metadata_does_not_duplicate():
    """Explicit _posting_metadata + shared account -> single card_last4 line."""
    writer = BeancountWriter(
        output_metadata=["source"],
        check_scope=lambda a: a == "Liabilities:Credit:HXB",
    )
    txn = Transaction(
        date=date(2025, 3, 15),
        amount=Decimal("28.00"),
        currency="CNY",
        description="拿铁",
        payee="瑞幸咖啡",
        card_last4="1234",
        account="Liabilities:Credit:HXB",
        contra_account="Expenses:Food:Coffee",
        provider="alipay",
        metadata={"_posting_metadata": ["card_last4"]},
    )
    output = writer.format_transaction(txn)
    assert output.count('card_last4: "1234"') == 1


def test_posting_metadata_skips_underscore_prefixed_keys():
    writer = BeancountWriter(output_metadata=["source"], check_scope=lambda _a: False)
    txn = Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("10.00"),
        currency="CNY",
        description="desc-a",
        payee="payee-a",
        account="Assets:Bank:Test",
        contra_account="Expenses:Test",
        provider="prov-a",
        metadata={
            "method": "m",
            "_withdrawal_target": "bank-a",
            "_posting_metadata": ["_withdrawal_target", "method"],
        },
    )
    output = writer.format_transaction(txn)
    assert 'method: "m"' in output
    assert "_withdrawal_target" not in output


def test_format_result_renders_meta_diagnostics_section():
    from bean_sieve.core.types import MatchResult, MetaDiagnostic, ReconcileResult

    diagnostics = [
        MetaDiagnostic(
            severity="hint",
            file="books/2025/q1.bean",
            line=1234,
            account="Liabilities:Credit:HXB",
            key="card_last4",
            expected="1234",
            actual=None,
            message='books/2025/q1.bean:1234  hint  missing posting meta `card_last4: "1234"` on Liabilities:Credit:HXB',
        ),
        MetaDiagnostic(
            severity="warn",
            file="books/2025/q2.bean",
            line=88,
            account="Liabilities:Credit:SPDB",
            key="card_last4",
            expected="1234",
            actual="5678",
            message='books/2025/q2.bean:88  warn  posting meta `card_last4` mismatch on Liabilities:Credit:SPDB: ledger "5678", statement "1234"',
        ),
    ]
    mr = MatchResult(meta_diagnostics=diagnostics)
    result = ReconcileResult(match_result=mr)

    writer = BeancountWriter(check_scope=lambda _a: True)
    output = writer.format_result(result)

    assert "Metadata diagnostics (2)" in output
    assert "books/2025/q1.bean:1234  hint  missing posting meta" in output
    assert "books/2025/q2.bean:88  warn  posting meta `card_last4` mismatch" in output


def test_format_result_filters_diagnostics_by_check_scope():
    from bean_sieve.core.types import MatchResult, MetaDiagnostic, ReconcileResult

    diagnostics = [
        MetaDiagnostic(
            severity="hint",
            file="books/a.bean",
            line=1,
            account="Liabilities:Credit:HXB",
            key="card_last4",
            expected="1234",
            actual=None,
            message="books/a.bean:1  hint  in-scope",
        ),
        MetaDiagnostic(
            severity="hint",
            file="books/b.bean",
            line=2,
            account="Assets:Bank:ICBC:9999",
            key="card_last4",
            expected="9999",
            actual=None,
            message="books/b.bean:2  hint  out-of-scope",
        ),
    ]
    mr = MatchResult(meta_diagnostics=diagnostics)
    result = ReconcileResult(match_result=mr)

    writer = BeancountWriter(check_scope=lambda a: "HXB" in a)
    output = writer.format_result(result)

    assert "Metadata diagnostics (1)" in output
    assert "in-scope" in output
    assert "out-of-scope" not in output


def test_format_result_omits_section_when_no_diagnostics():
    from bean_sieve.core.types import MatchResult, ReconcileResult

    result = ReconcileResult(match_result=MatchResult())
    writer = BeancountWriter()
    output = writer.format_result(result)
    assert "Metadata diagnostics" not in output


def test_format_result_sorts_diagnostics():
    """Diagnostics sorted by (file, line, severity)."""
    from bean_sieve.core.types import MatchResult, MetaDiagnostic, ReconcileResult

    diagnostics = [
        MetaDiagnostic(
            severity="warn",
            file="books/b.bean",
            line=10,
            account="A",
            key="card_last4",
            expected="1",
            actual="2",
            message="books/b.bean:10  warn  msg",
        ),
        MetaDiagnostic(
            severity="hint",
            file="books/a.bean",
            line=50,
            account="A",
            key="card_last4",
            expected="1",
            actual=None,
            message="books/a.bean:50  hint  msg",
        ),
        MetaDiagnostic(
            severity="hint",
            file="books/a.bean",
            line=10,
            account="A",
            key="card_last4",
            expected="1",
            actual=None,
            message="books/a.bean:10  hint  msg",
        ),
    ]
    mr = MatchResult(meta_diagnostics=diagnostics)
    result = ReconcileResult(match_result=mr)
    writer = BeancountWriter(check_scope=lambda _a: True)
    output = writer.format_result(result)

    idx_a10 = output.index("books/a.bean:10")
    idx_a50 = output.index("books/a.bean:50")
    idx_b10 = output.index("books/b.bean:10")
    assert idx_a10 < idx_a50 < idx_b10


def test_shared_account_card_last4_not_duplicated_at_txn_level():
    """With output_metadata left at None (emit every field) on a shared account,
    card_last4 appears once, at posting level."""
    writer = BeancountWriter(check_scope=lambda a: a == "Liabilities:Credit:HXB")
    txn = Transaction(
        date=date(2025, 3, 15),
        amount=Decimal("28.00"),
        currency="CNY",
        description="拿铁",
        payee="瑞幸咖啡",
        card_last4="1234",
        account="Liabilities:Credit:HXB",
        contra_account="Expenses:Food:Coffee",
        provider="alipay",
    )
    output = writer.format_transaction(txn)
    assert output.count('card_last4: "1234"') == 1
    lines = output.split("\n")
    card_lines = [ln for ln in lines if "card_last4" in ln]
    assert len(card_lines) == 1
    assert card_lines[0].startswith("        ")  # 8-space = posting level


def test_non_shared_account_keeps_txn_level_card_last4():
    writer = BeancountWriter(check_scope=lambda _a: False)
    txn = Transaction(
        date=date(2025, 3, 15),
        amount=Decimal("28.00"),
        currency="CNY",
        description="拿铁",
        payee="瑞幸咖啡",
        card_last4="1234",
        account="Assets:Bank:CCB:9753",
        contra_account="Expenses:Food:Coffee",
        provider="alipay",
    )
    output = writer.format_transaction(txn)
    lines = output.split("\n")
    card_lines = [ln for ln in lines if "card_last4" in ln]
    assert len(card_lines) == 1
    assert card_lines[0].startswith("    ") and not card_lines[0].startswith("        ")


def _characterisation_txn() -> Transaction:
    """Transaction carrying one of every metadata key the writer can see."""
    return Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("10.00"),
        currency="CNY",
        description="desc-a",
        payee="payee-a",
        account="Assets:Bank:Test",
        contra_account="Expenses:Test",
        provider="prov-a",
        metadata={
            "method": "m",
            "rebate": "1.00",
            "rebate_currency": "CNY",
            "_rebate_account": "Income:Rebate:Test",
            "_withdrawal_target": "bank-a",
            "matched_preset_rule": "pr-a",
            "matched_rule": "mr-a",
            "original_payee": "payee-b",
            "original_description": "desc-b",
            "reference": "ref-a",
            "_ignored": False,
            "_posting_metadata": ["method"],
            "balance": "99.00",
        },
    )


def test_header_omits_payee_slot_when_payee_missing():
    """A payee-less transaction writes `date flag "narration"`, never `""`."""
    txn = Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("10.00"),
        currency="CNY",
        description="desc-a",
        account="Assets:Bank:Test",
        contra_account="Expenses:Test",
        provider="prov-a",
    )
    header = BeancountWriter().format_transaction(txn).split("\n")[0]
    assert header == '2030-01-02 ! "desc-a"'


def test_metadata_emission_characterisation():
    """Pins every metadata line the writer emits; internal `_` keys stay out."""
    output = BeancountWriter().format_transaction(_characterisation_txn())

    assert output.split("\n") == [
        '2030-01-02 ! "payee-a" "desc-a"',
        '    reference: "ref-a"',
        '    source: "prov-a"',
        '    matched_rule: "mr-a"',
        '    method: "m"',
        '    rebate: "1.00"',
        '    rebate_currency: "CNY"',
        '    matched_preset_rule: "pr-a"',
        '    original_description: "desc-b"',
        '    balance: "99.00"',
        "    Assets:Bank:Test  -10.00 CNY",
        '        method: "m"',
        "    Income:Rebate:Test  -1.00 CNY",
        "    Expenses:Test  11.00 CNY",
    ]


def test_metadata_emission_honours_output_metadata_allowlist():
    writer = BeancountWriter(output_metadata=["method", "rebate"])
    output = writer.format_transaction(_characterisation_txn())

    meta_lines = [
        ln
        for ln in output.split("\n")[1:]
        if ln.startswith("    ") and not ln.startswith("        ") and ": " in ln
    ]
    assert meta_lines == ['    method: "m"', '    rebate: "1.00"']


def test_ignored_transactions_never_reach_the_writer():
    from bean_sieve.config.schema import Config, Rule, RuleAction, RuleCondition
    from bean_sieve.core.rules import apply_rules

    config = Config(
        rules=[
            Rule(
                condition=RuleCondition(description="drop-me"),
                action=RuleAction(ignore=True),
            )
        ]
    )
    txn = Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("10.00"),
        currency="CNY",
        description="drop-me",
        provider="prov-a",
    )
    assert apply_rules([txn], config) == []


def _foreign_txn(amount: str, metadata: dict) -> Transaction:
    return Transaction(
        date=date(2030, 1, 2),
        amount=Decimal(amount),
        currency="CNY",
        description="desc-a",
        account="Liabilities:Credit:Test",
        contra_account="Expenses:Test",
        provider="prov-a",
        metadata=metadata,
    )


def test_foreign_expense_prices_contra_posting_in_original_currency():
    writer = BeancountWriter(output_metadata=[])
    txn = _foreign_txn(
        "37.00",
        {"original_amount": Decimal("41.00"), "original_currency": "HKD"},
    )

    assert writer.format_transaction(txn).split("\n")[1:] == [
        "    Liabilities:Credit:Test  -37.00 CNY",
        "    Expenses:Test  41.00 HKD @@ 37.00 CNY",
    ]


def test_foreign_refund_keeps_the_sign_on_the_original_units():
    writer = BeancountWriter(output_metadata=[])
    txn = _foreign_txn(
        "-37.00",
        {"original_amount": Decimal("41.00"), "original_currency": "HKD"},
    )

    assert writer.format_transaction(txn).split("\n")[1:] == [
        "    Liabilities:Credit:Test  37.00 CNY",
        "    Expenses:Test  -41.00 HKD @@ 37.00 CNY",
    ]


def test_original_amount_without_currency_writes_billed_amount():
    writer = BeancountWriter(output_metadata=[])
    txn = _foreign_txn("37.00", {"original_amount": Decimal("41.00")})

    assert writer.format_transaction(txn).split("\n")[1:] == [
        "    Liabilities:Credit:Test  -37.00 CNY",
        "    Expenses:Test  37.00 CNY",
    ]


def _fee_txn(amount: str, **kwargs) -> Transaction:
    return Transaction(
        date=date(2030, 1, 2),
        amount=Decimal(amount),
        currency="CNY",
        description="desc-a",
        account="Assets:Wallet:Test",
        contra_account="Assets:Bank:Test",
        fee=Decimal("0.10"),
        **kwargs,
    )


def test_fee_posting_takes_fee_out_of_an_outflow():
    """The account pays the gross amount; the contra side receives it net of fee."""
    output = BeancountWriter(default_fee="Expenses:Fee").format_transaction(
        _fee_txn("100.00")
    )
    assert output.split("\n")[-3:] == [
        "    Assets:Wallet:Test  -100.00 CNY",
        "    Expenses:Fee  0.10 CNY",
        "    Assets:Bank:Test  99.90 CNY",
    ]


def test_fee_posting_on_an_inflow_grosses_up_the_contra_side():
    """The account receives the net amount; the payer sent it plus the fee."""
    output = BeancountWriter(default_fee="Expenses:Fee").format_transaction(
        _fee_txn("-99.90")
    )
    assert output.split("\n")[-3:] == [
        "    Assets:Wallet:Test  99.90 CNY",
        "    Expenses:Fee  0.10 CNY",
        "    Assets:Bank:Test  -100.00 CNY",
    ]


def test_fee_account_on_the_transaction_overrides_the_default():
    txn = _fee_txn("100.00", metadata={"_fee_account": "Expenses:Fee:Wallet"})
    output = BeancountWriter(default_fee="Expenses:Fee").format_transaction(txn)
    assert "    Expenses:Fee:Wallet  0.10 CNY" in output.split("\n")


def test_fee_account_defaults_to_the_expense_placeholder():
    output = BeancountWriter().format_transaction(_fee_txn("100.00"))
    assert "    Expenses:FIXME  0.10 CNY" in output.split("\n")


def _exchange_txn(amount: str, fee: str | None = None, **kwargs) -> Transaction:
    return Transaction(
        date=date(2030, 1, 2),
        amount=Decimal(amount),
        currency="HKD",
        description="desc-a",
        account="Assets:Bank:Test",
        price_amount=Decimal("12.00"),
        price_currency="USD",
        fee=Decimal(fee) if fee else None,
        **kwargs,
    )


def test_exchange_without_fee_prices_the_sold_leg():
    output = BeancountWriter(output_metadata=[]).format_transaction(
        _exchange_txn("100.00")
    )
    assert output.split("\n")[1:] == [
        "    Assets:Bank:Test  -100.00 HKD @@ 12.00 USD",
        "    Assets:Bank:Test  12.00 USD",
    ]


def test_exchange_fee_comes_out_of_the_sold_amount():
    """The account sells the gross amount; only the net amount buys the target."""
    output = BeancountWriter(default_fee="Expenses:Fee").format_transaction(
        _exchange_txn("100.00", "1.35")
    )
    assert output.split("\n")[-3:] == [
        "    Assets:Bank:Test  -100.00 HKD",
        "    Expenses:Fee  1.35 HKD",
        "    Assets:Bank:Test  12.00 USD @@ 98.65 HKD",
    ]


def test_exchange_fee_on_an_inflow_grosses_up_the_sold_leg():
    """The account receives the net amount; the sold leg covered it plus the fee."""
    output = BeancountWriter(default_fee="Expenses:Fee").format_transaction(
        _exchange_txn("-98.65", "1.35")
    )
    assert output.split("\n")[-3:] == [
        "    Assets:Bank:Test  98.65 HKD",
        "    Expenses:Fee  1.35 HKD",
        "    Assets:Bank:Test  -12.00 USD @@ 100.00 HKD",
    ]


def test_exchange_fee_account_on_the_transaction_overrides_the_default():
    txn = _exchange_txn("100.00", "1.35", metadata={"_fee_account": "Expenses:Fee:Fx"})
    output = BeancountWriter(default_fee="Expenses:Fee").format_transaction(txn)
    assert "    Expenses:Fee:Fx  1.35 HKD" in output.split("\n")


def _rebate_row() -> Transaction:
    return Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("9.00"),
        currency="CNY",
        description="item-a",
        payee="payee-a",
        account="Assets:Wallet",
        contra_account="Expenses:Shopping",
        metadata={"rebate": "1.00"},
    )


def test_rebate_without_mapping_account_posts_to_valid_default():
    from bean_sieve.config.schema import Config

    output = BeancountWriter.from_config(Config()).format_transaction(_rebate_row())

    assert "    Income:Rebate:FIXME  -1.00 CNY" in output


def test_rebate_fallback_follows_defaults_rebate_account(tmp_path):
    from bean_sieve.config.schema import Config, DefaultsConfig
    from bean_sieve.core.output import write_output
    from bean_sieve.core.types import MatchResult, ReconcileResult

    config = Config(defaults=DefaultsConfig(rebate_account="Income:Cashback"))
    result = ReconcileResult(match_result=MatchResult(), processed=[_rebate_row()])
    out = tmp_path / "out.bean"

    write_output(result, out, config=config)

    assert "    Income:Cashback  -1.00 CNY" in out.read_text(encoding="utf-8")
    assert "Income:Cashback" in config.rebate_account_prefixes()


_TRICKY_TEXTS = ['x-"a"', "x\\b", 'x\\"y', "x\\", 'x"\\', "x\\n", "x\\\\"]


@pytest.mark.parametrize("text", _TRICKY_TEXTS)
def test_quoted_strings_round_trip_through_beancount(text):
    txn = Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("10.00"),
        currency="CNY",
        description=text,
        payee=text,
        order_id=text,
        account="Assets:Bank:Test",
        contra_account="Expenses:Test",
        provider=text,
        metadata={"reference": text, "method": text, "_posting_metadata": ["method"]},
    )
    body = BeancountWriter(
        output_metadata=["source", "order_id", "reference", "method"]
    ).format_transaction(txn)
    entries, errors, _ = parser.parse_string(
        "2000-01-01 open Assets:Bank:Test\n2000-01-01 open Expenses:Test\n\n" + body
    )
    assert errors == []
    entry = entries[-1]
    assert entry.payee == text
    assert entry.narration == text
    for key in ("order_id", "source", "reference", "method"):
        assert entry.meta[key] == text
    assert entry.postings[0].meta["method"] == text


_LINE_BREAKS = ["\n", "\r\n", "\r", "\u2028", "\x0b", "\x1c", "\x85"]


def _comment_blocks_parse(output: str) -> None:
    """Every non-blank line of ``output`` outside the entries is a comment and
    the whole text parses."""
    entries, errors, _ = parser.parse_string(
        "2000-01-01 open Assets:Bank:Test\n2000-01-01 open Expenses:Test\n\n" + output
    )
    assert errors == []
    assert [type(e).__name__ for e in entries[2:]] == []


def _comment_lines_start_with_semicolon(output: str) -> None:
    for line in output.splitlines():
        assert line == "" or line.startswith(";"), line


@pytest.mark.parametrize("brk", _LINE_BREAKS)
def test_refund_pair_comment_stays_on_one_line(brk):
    from bean_sieve.core.types import MatchResult, ReconcileResult

    purchase = Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("10.00"),
        currency="CNY",
        payee=f"payee{brk}a",
        description=f"line-a{brk}line-b{brk}{brk}line-c",
    )
    refund = purchase.model_copy(update={"amount": Decimal("-10.00")})
    result = ReconcileResult(
        match_result=MatchResult(ignored_refund_pairs=[(purchase, refund)])
    )

    output = BeancountWriter().format_result(result)

    words = output.splitlines()[-1].split()
    assert words[-5:] == ["payee", "a", "line-a", "line-b", "line-c"]
    _comment_lines_start_with_semicolon(output)
    _comment_blocks_parse(output)


@pytest.mark.parametrize("brk", _LINE_BREAKS)
def test_diagnostic_comments_stay_on_one_line(brk):
    from bean_sieve.core.types import (
        MatchDiagnostic,
        MatchResult,
        MetaDiagnostic,
        ReconcileResult,
    )

    text = f"first{brk}second"
    result = ReconcileResult(
        match_result=MatchResult(
            meta_diagnostics=[
                MetaDiagnostic(
                    severity="warn",
                    file="books/a.bean",
                    line=1,
                    account="Assets:Bank:Test",
                    key="card_last4",
                    expected="1111",
                    actual=text,
                    message=f"books/a.bean:1  warn  ledger {text}",
                )
            ],
            match_diagnostics=[
                MatchDiagnostic(
                    kind=kind,
                    file="books/a.bean",
                    line=2,
                    chosen_account="Assets:Bank:Test",
                    alternatives=1,
                    message=f"matched {text}",
                )
                for kind in ("ambiguous", "other_account")
            ],
        )
    )

    output = BeancountWriter(check_scope=lambda _a: True).format_result(result)

    assert "ledger first second" in output
    assert output.count("matched first second") == 2
    _comment_lines_start_with_semicolon(output)
    _comment_blocks_parse(output)


@pytest.mark.parametrize("brk", _LINE_BREAKS)
def test_source_info_stays_on_one_line(brk):
    header = BeancountWriter().format_transactions([], source_info=f"a{brk}b.csv")

    assert "; Source: a b.csv\n" in header
    _comment_lines_start_with_semicolon(header)
    _comment_blocks_parse(header)


@pytest.mark.parametrize("brk", _LINE_BREAKS)
def test_extra_entry_source_header_stays_on_one_line(brk):
    from types import SimpleNamespace

    entries, errors, _ = parser.parse_string(
        "2000-01-01 open Assets:Bank:Test\n"
        "2000-01-01 open Expenses:Test\n\n"
        '2030-01-02 * "x"\n  Assets:Bank:Test  -1.00 CNY\n  Expenses:Test\n'
    )
    assert errors == []
    txn = entries[-1]._replace(meta={"filename": f"led{brk}ger.bean", "lineno": 99})
    entry = SimpleNamespace(txn=txn)

    first = BeancountWriter()._format_extra_entry(entry).splitlines()[0]

    assert first == "; Source: led ger.bean:99"
    text = BeancountWriter()._format_extra_entry(entry)
    entries, errors, _ = parser.parse_string(
        "2000-01-01 open Assets:Bank:Test\n2000-01-01 open Expenses:Test\n\n" + text
    )
    assert errors == []
    assert [type(e).__name__ for e in entries[2:]] == ["Transaction"]


def test_comment_text_leaves_single_line_text_unchanged():
    from bean_sieve.core.output import comment_text

    assert comment_text("plain text  with  spaces") == "plain text  with  spaces"
    assert comment_text("") == ""
