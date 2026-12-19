"""Auto-generate rules from ledger history."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from beancount import loader
from beancount.core.data import Transaction as BeanTransaction

from ..config.schema import Config
from ..yaml_text import yaml_scalar
from .output import comment_text


@dataclass
class SuggestedRule:
    """`ratio` is the share of the payee's `count` transactions booked to
    `contra_account`."""

    payee: str
    contra_account: str
    count: int
    ratio: float


def suggest_rules(
    ledger_path: Path,
    min_count: int = 3,
    min_ratio: float = 0.9,
    existing_config: Config | None = None,
) -> list[SuggestedRule]:
    """
    Suggest a rule for each payee with at least `min_count` transactions of
    which at least `min_ratio` book their one Expenses/Income posting to the
    same account.

    Sorted by count, descending. A payee that a description regex of
    `existing_config` already matches gets no suggestion.
    """
    # A directory loads its main.bean, else its first *.bean.
    if ledger_path.is_dir():
        main_file = ledger_path / "main.bean"
        if not main_file.exists():
            bean_files = list(ledger_path.glob("*.bean"))
            if not bean_files:
                return []
            main_file = bean_files[0]
        ledger_path = main_file

    entries, _errors, _options = loader.load_file(str(ledger_path))

    payee_accounts: dict[str, list[str]] = defaultdict(list)

    for entry in entries:
        if not isinstance(entry, BeanTransaction):
            continue
        if not entry.payee:
            continue

        contra_postings = [
            p for p in entry.postings if p.account.startswith(("Expenses:", "Income:"))
        ]

        # A split over several Expenses/Income postings names no single account.
        if len(contra_postings) != 1:
            continue

        payee_accounts[entry.payee].append(contra_postings[0].account)

    suggestions: list[SuggestedRule] = []

    for payee, accounts in payee_accounts.items():
        total = len(accounts)
        if total < min_count:
            continue

        account_counts: dict[str, int] = defaultdict(int)
        for acc in accounts:
            account_counts[acc] += 1

        dominant_account = max(account_counts, key=account_counts.get)  # type: ignore[arg-type]
        ratio = account_counts[dominant_account] / total

        if ratio < min_ratio:
            continue

        suggestions.append(
            SuggestedRule(
                payee=payee,
                contra_account=dominant_account,
                count=total,
                ratio=ratio,
            )
        )

    suggestions.sort(key=lambda s: s.count, reverse=True)

    if existing_config and existing_config.rules:
        suggestions = _deduplicate(suggestions, existing_config)

    return suggestions


def _deduplicate(
    suggestions: list[SuggestedRule],
    config: Config,
) -> list[SuggestedRule]:
    """Drop suggestions whose payee an existing rule's description regex
    matches; an invalid regex is skipped."""
    patterns: list[re.Pattern] = []
    for rule in config.rules:
        if rule.condition.description:
            try:
                patterns.append(re.compile(rule.condition.description, re.IGNORECASE))
            except re.error:
                continue

    if not patterns:
        return suggestions

    result = []
    for suggestion in suggestions:
        if not any(p.search(suggestion.payee) for p in patterns):
            result.append(suggestion)

    return result


def format_rules_yaml(suggestions: list[SuggestedRule]) -> str:
    if not suggestions:
        return ""

    lines: list[str] = []
    for suggestion in suggestions:
        escaped = re.escape(suggestion.payee)
        lines.append(
            f"  # {comment_text(suggestion.payee)} "
            f"({suggestion.count} transactions, "
            f"{suggestion.ratio:.0%})"
        )
        lines.append(f"  - description: {yaml_scalar(f'.*{escaped}.*')}")
        lines.append(f"    target_payee: {yaml_scalar(suggestion.payee)}")
        lines.append(
            f"    contra_account: {yaml_scalar(suggestion.contra_account, quoted=False)}"
        )
        lines.append("")

    return "\n".join(lines)
