"""How ``BaseProvider`` keeps the coverages parse() read for coverage()."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve.core.coverage import Coverage
from bean_sieve.core.types import Transaction
from bean_sieve.providers.base import BaseProvider

FILE = Path("statement-x.pdf")
PERIOD = (date(2030, 1, 1), date(2030, 1, 31))


class FakeKeepingBank(BaseProvider):
    """Not registered, so it never affects auto-detection."""

    provider_id = "fake_keeping_bank"
    provider_name = "Fake Keeping Bank"
    supported_formats = [".pdf"]

    def parse(self, file_path: Path) -> list[Transaction]:  # noqa: ARG002
        return []


def _row(card: str | None) -> Transaction:
    return Transaction(
        date=date(2030, 1, 2),
        amount=Decimal("10.00"),
        currency="CNY",
        description="row",
        card_last4=card,
        provider=FakeKeepingBank.provider_id,
    )


def test_kept_coverages_before_parse_raises() -> None:
    with pytest.raises(RuntimeError, match=r"coverage\(\) of .* before parse\(\)"):
        FakeKeepingBank()._kept_coverages(FILE, [])


def test_kept_coverages_take_the_rows_of_their_card() -> None:
    provider = FakeKeepingBank()
    provider._keep_coverages(
        FILE, [Coverage("1111", *PERIOD), Coverage("2222", *PERIOD)]
    )
    a, b, other = _row("1111"), _row("2222"), _row(None)

    covered = provider._kept_coverages(FILE, [a, b, other])

    assert [(c.account, c.rows) for c in covered] == [("1111", [a]), ("2222", [b])]


def test_kept_coverages_take_every_row_when_not_by_card() -> None:
    provider = FakeKeepingBank()
    provider._keep_coverages(FILE, [Coverage("", *PERIOD, source="history")])
    rows = [_row("1111"), _row(None)]

    (covered,) = provider._kept_coverages(FILE, rows, by_card=False)

    assert covered.rows is rows
    assert covered.source == "history"


def test_kept_coverages_leave_the_kept_ones_without_rows() -> None:
    provider = FakeKeepingBank()
    provider._keep_coverages(FILE, [Coverage("1111", *PERIOD)])

    provider._kept_coverages(FILE, [_row("1111")])

    assert provider._kept_coverages(FILE, [])[0].rows == []


def test_forgotten_file_raises_again() -> None:
    provider = FakeKeepingBank()
    provider._keep_coverages(FILE, [])
    assert provider._kept_coverages(FILE, [_row("1111")]) == []

    provider._forget_coverages(FILE)

    with pytest.raises(RuntimeError):
        provider._kept_coverages(FILE, [])
