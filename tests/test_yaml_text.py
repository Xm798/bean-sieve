"""Hand-laid-out YAML snippets load back to the values they were built from."""

from __future__ import annotations

import re

import pytest
from ruamel.yaml import YAML

from bean_sieve import cli
from bean_sieve.config.schema import Config
from bean_sieve.config.wizard import PaymentMethod, generate_yaml_config
from bean_sieve.core.suggest import SuggestedRule, format_rules_yaml
from bean_sieve.yaml_text import yaml_scalar

TRICKY = [
    "plain",
    'payee-"a"',
    "shop\\b",
    "ends-with\\",
    'both\\"x\\',
    " lead",
    "trail ",
    "key: value",
    "#hash",
    "a #b",
    "a.b*c+d(e)[f]{g}|h$^",
    "- dash",
    "null",
    "12",
    "'single'",
    "line1\nline2",
    "支付-“a”",
]


def _load(text: str):
    return YAML(typ="safe").load(text)


@pytest.mark.parametrize("value", TRICKY)
@pytest.mark.parametrize("quoted", [True, False])
def test_yaml_scalar_round_trips(value, quoted):
    text = yaml_scalar(value, quoted=quoted)
    assert "\n" not in text
    assert _load(f"k: {text}")["k"] == value


def test_yaml_scalar_keeps_ordinary_text_unchanged():
    assert yaml_scalar("payee-a") == '"payee-a"'
    assert yaml_scalar("Assets:Bank:A", quoted=False) == "Assets:Bank:A"


@pytest.mark.parametrize("payee", TRICKY)
def test_suggested_rules_round_trip(payee):
    text = format_rules_yaml([SuggestedRule(payee, "Expenses:Food:A", 3, 0.9)])
    data = _load("rules:\n" + text)
    (rule,) = data["rules"]
    assert rule["target_payee"] == payee
    assert rule["contra_account"] == "Expenses:Food:A"
    assert re.search(rule["description"], payee, re.DOTALL)
    Config.from_dict(data)


@pytest.mark.parametrize("pattern", TRICKY)
def test_wizard_config_round_trips(pattern):
    text = generate_yaml_config([(pattern, "Assets:Bank:A")])
    data = _load(text)
    assert data["account_mappings"] == [
        {"pattern": pattern, "account": "Assets:Bank:A"}
    ]
    Config.from_dict(data)


@pytest.mark.parametrize("raw", TRICKY)
def test_extract_accounts_template_round_trips(raw, tmp_path):
    out = tmp_path / "template.yaml"
    cli._output_template([PaymentMethod(raw=raw, count=2)], str(out))
    data = _load(out.read_text(encoding="utf-8"))
    assert [m["pattern"] for m in data["account_mappings"]] == [raw]
