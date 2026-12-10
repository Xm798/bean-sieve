from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve.core.coverage import Coverage, CoverageEntry, select
from bean_sieve.core.types import Transaction
from tests.helpers import create_bocom_eml

JAN = (date(2030, 1, 1), date(2030, 1, 31))
FEB = (date(2030, 2, 1), date(2030, 2, 28))


def txn(
    day: date, amount: str, card: str = "1111", post: date | None = None
) -> Transaction:
    return Transaction(
        date=day,
        post_date=post,
        amount=Decimal(amount),
        currency="CNY",
        description="payee-a",
        card_last4=card,
        provider="p",
    )


def entry(
    name: str,
    period: tuple[date, date],
    rows: list[Transaction],
    *,
    account: str = "1111",
    itemized: bool = True,
    source: str = "statement",
    clip: bool = False,
    rank: int = 0,
    provider_id: str = "p",
) -> CoverageEntry:
    return CoverageEntry(
        provider_id=provider_id,
        path=Path(name),
        rank=rank,
        coverage=Coverage(
            account=account,
            start=period[0],
            end=period[1],
            rows=rows,
            itemized=itemized,
            source=source,
            clip=clip,
        ),
    )


def kept(entries: list[CoverageEntry]) -> list[Transaction]:
    return select(entries).keep([r for e in entries for r in e.coverage.rows])


def test_no_overlap_keeps_everything() -> None:
    jan = entry("jan.eml", JAN, [txn(date(2030, 1, 5), "10.00")])
    feb = entry("feb.eml", FEB, [txn(date(2030, 2, 5), "20.00")])

    selection = select([jan, feb])

    assert selection.adopted == [jan, feb]
    assert selection.drops == []
    assert kept([jan, feb]) == jan.coverage.rows + feb.coverage.rows


def test_same_rank_overlap_keeps_first_in_order() -> None:
    first = entry("a.eml", JAN, [txn(date(2030, 1, 5), "10.00")])
    second = entry("b.eml", JAN, [txn(date(2030, 1, 5), "10.00")])

    selection = select([first, second])

    assert selection.adopted == [first]
    assert [d.entry for d in selection.drops] == [second]
    assert selection.drops[0].winners == [first]
    assert kept([first, second]) == first.coverage.rows
    assert selection.mismatches == []


def test_rank_beats_order() -> None:
    supplement = entry("sup.eml", JAN, [txn(date(2030, 1, 5), "10.00")], rank=1)
    statement = entry("stm.eml", JAN, [txn(date(2030, 1, 5), "10.00")], rank=0)

    selection = select([supplement, statement])

    assert selection.adopted == [statement]
    assert kept([supplement, statement]) == statement.coverage.rows


def test_summary_only_file_does_not_take_part() -> None:
    summary = entry("summary.eml", JAN, [], itemized=False)
    detail = entry("detail.pdf", JAN, [txn(date(2030, 1, 5), "10.00")], rank=1)

    selection = select([summary, detail])

    assert selection.adopted == [detail]
    assert selection.drops == []
    assert kept([summary, detail]) == detail.coverage.rows


def test_merged_statement_missing_card_keeps_other_card() -> None:
    a_1111 = txn(date(2030, 1, 5), "10.00", card="1111")
    a_2222 = txn(date(2030, 1, 6), "20.00", card="2222")
    b_1111 = txn(date(2030, 1, 5), "10.00", card="1111")
    # b.eml lists only card 1111; it wins that card but says nothing about 2222.
    b = entry("b.eml", JAN, [b_1111], account="1111")
    a1 = entry("a.eml", JAN, [a_1111], account="1111")
    a2 = entry("a.eml", JAN, [a_2222], account="2222")

    assert kept([b, a1, a2]) == [b_1111, a_2222]


def test_accounts_of_different_providers_never_compete() -> None:
    x = entry("x.eml", JAN, [txn(date(2030, 1, 5), "10.00")], provider_id="x")
    y = entry("y.eml", JAN, [txn(date(2030, 1, 5), "10.00")], provider_id="y")

    assert select([x, y]).drops == []


def test_whole_period_loser_drops_rows_outside_overlap_too() -> None:
    # A statement cycle that only partly overlaps the winner is still dropped
    # as a whole: monthly statements are never split by day.
    winner = entry("a.eml", JAN, [txn(date(2030, 1, 20), "10.00")])
    shifted = (date(2030, 1, 15), date(2030, 2, 14))
    loser = entry(
        "b.eml",
        shifted,
        [txn(date(2030, 1, 20), "10.00"), txn(date(2030, 2, 10), "30.00")],
    )

    assert kept([winner, loser]) == winner.coverage.rows


def test_export_is_clipped_by_post_date() -> None:
    statement = entry("stm.eml", JAN, [txn(date(2030, 1, 30), "10.00")])
    inside = txn(date(2030, 1, 30), "10.00", post=date(2030, 1, 31))
    # Traded inside the cycle but posted after it: the statement does not
    # carry it, so the export keeps it.
    posted_after = txn(date(2030, 1, 31), "15.00", post=date(2030, 2, 1))
    outside = txn(date(2030, 2, 10), "20.00")
    export = entry(
        "export.xls",
        (date(2030, 1, 15), date(2030, 2, 15)),
        [inside, posted_after, outside],
        source="export",
        clip=True,
        rank=1,
    )

    selection = select([export, statement])

    assert selection.adopted == [export, statement]
    assert selection.drops[0].rows == [inside]
    assert kept([export, statement]) == [
        posted_after,
        outside,
        *statement.coverage.rows,
    ]


def test_export_yields_to_statements_of_any_rank() -> None:
    # A monthly statement cannot be split, so an export never knocks one out:
    # the February supplement stays whole and the export fills no gap here.
    statement = entry("stm.eml", JAN, [txn(date(2030, 1, 20), "10.00")])
    in_jan = txn(date(2030, 1, 20), "10.00")
    in_feb = txn(date(2030, 2, 10), "20.00")
    export = entry(
        "export.xls",
        (date(2030, 1, 15), date(2030, 2, 15)),
        [in_jan, in_feb],
        source="export",
        clip=True,
        rank=1,
    )
    supplement = entry("sup.pdf", FEB, [txn(date(2030, 2, 10), "20.00")], rank=2)

    entries = [statement, export, supplement]

    expected = statement.coverage.rows + supplement.coverage.rows
    assert [id(r) for r in kept(entries)] == [id(r) for r in expected]


def test_mismatch_reports_count_and_total_over_overlap() -> None:
    first = entry(
        "a.eml", JAN, [txn(date(2030, 1, 5), "10.00"), txn(date(2030, 1, 6), "5.00")]
    )
    second = entry("b.eml", JAN, [txn(date(2030, 1, 5), "10.00")])

    selection = select([first, second])

    [mismatch] = selection.mismatches
    assert mismatch.loser is second
    assert mismatch.winner is first
    assert (mismatch.start, mismatch.end) == JAN
    assert (mismatch.winner_count, mismatch.winner_total) == (2, Decimal("15.00"))
    assert (mismatch.loser_count, mismatch.loser_total) == (1, Decimal("10.00"))


def bocom_eml(tmp_path: Path, name: str, cycle: str, rows: list[str]) -> Path:
    """Write a legacy-layout BOCOM eml for card 1111 with spending rows."""
    body = "".join(
        f"<tr><td></td><td>{d}</td><td>{d}</td><td>1111</td><td>{desc}</td>"
        f"<td>CNY{amt}</td><td>CNY{amt}</td></tr>"
        for d, desc, amt in (r.split(",") for r in rows)
    )
    html = (
        "<html><body><table><tr><td>交通银行信用卡电子账单 6222****1111</td></tr>"
        f"<tr><td>账单周期 {cycle}</td></tr></table>"
        "<table><tr><td>消费、取现、其他费用明细</td></tr>"
        f"<tr><td><table>{body}</table></td></tr></table></body></html>"
    )
    path = tmp_path / name
    path.write_text(create_bocom_eml(html), encoding="utf-8")
    return path


def test_bocom_coverage_uses_statement_cycle(tmp_path: Path) -> None:
    from bean_sieve.providers.banks.credit.bocom import BOCOMCreditProvider

    # The 12/28 row is a settlement delayed from before the cycle; coverage
    # still reports the printed cycle so neighbouring months do not overlap.
    path = bocom_eml(
        tmp_path,
        "jan.eml",
        "2030/01/01-2030/01/31",
        ["01/05,payee-a,10.00", "12/28,payee-b,20.00"],
    )
    provider = BOCOMCreditProvider()

    [coverage] = provider.coverage(path, provider.parse(path))

    assert (coverage.account, coverage.start, coverage.end) == ("1111", *JAN)
    assert len(coverage.rows) == 2


CONFIG = """
defaults:
  currency: CNY
  date_tolerance: 0
providers:
  bocom_credit:
    accounts:
      "1111": Liabilities:CreditCard:BOCOM:1111
"""

LEDGER = """
2030-01-01 open Liabilities:CreditCard:BOCOM:1111 CNY
2030-01-01 open Expenses:Food CNY

2030-01-05 * "payee-a"
  Liabilities:CreditCard:BOCOM:1111  -10.00 CNY
  Expenses:Food
"""


def write_original_and_reissue(tmp_path: Path) -> tuple[Path, Path]:
    """Write config, ledger and two January statements; the reissue adds a row."""
    original = bocom_eml(
        tmp_path, "original.eml", "2030/01/01-2030/01/31", ["01/05,payee-a,10.00"]
    )
    reissue = bocom_eml(
        tmp_path,
        "reissue.eml",
        "2030/01/01-2030/01/31",
        ["01/05,payee-a,10.00", "01/06,payee-c,5.00"],
    )
    (tmp_path / "bean-sieve.yaml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "main.bean").write_text(LEDGER, encoding="utf-8")
    return original, reissue


def _reconcile(tmp_path: Path, keep_overlap: bool):
    from bean_sieve.api import full_reconcile

    original, reissue = write_original_and_reissue(tmp_path)
    return full_reconcile(
        statement_paths=[original, reissue],
        ledger_path=tmp_path / "main.bean",
        config_path=tmp_path / "bean-sieve.yaml",
        keep_overlap=keep_overlap,
    )


def test_full_reconcile_adopts_one_statement_per_period(tmp_path: Path) -> None:
    result = _reconcile(tmp_path, keep_overlap=False)

    assert result.match_result.missing == []
    assert len(result.match_result.matched) == 1
    selection = result.coverage
    assert selection is not None
    assert [e.path.name for e in selection.adopted] == ["original.eml"]
    assert [d.entry.path.name for d in selection.drops] == ["reissue.eml"]
    [mismatch] = selection.mismatches
    assert (mismatch.winner_count, mismatch.loser_count) == (1, 2)


def test_keep_overlap_skips_selection(tmp_path: Path) -> None:
    result = _reconcile(tmp_path, keep_overlap=True)

    assert result.coverage is None
    assert len(result.match_result.missing) == 2


def test_cli_reports_adopted_dropped_and_mismatch(tmp_path: Path) -> None:
    from click.testing import CliRunner

    from bean_sieve.cli import main

    original, reissue = write_original_and_reissue(tmp_path)

    out = (
        CliRunner()
        .invoke(
            main,
            [
                "reconcile",
                str(original),
                str(reissue),
                "-l",
                str(tmp_path / "main.bean"),
                "-c",
                str(tmp_path / "bean-sieve.yaml"),
                "--dry-run",
            ],
            terminal_width=200,
        )
        .output
    )

    assert "Adopted:" in out and "original.eml" in out
    assert "Dropped:" in out and "reissue.eml: 2 row(s)" in out
    assert "Mismatch:" in out
    assert "Unpaired:" in out
    assert (
        "1 dropped row(s) of reissue.eml have no counterpart in original.eml"
        in " ".join(out.split())
    )
    assert "payee-c" not in out


def test_cli_verbose_lists_unpaired_rows(tmp_path: Path) -> None:
    from click.testing import CliRunner

    from bean_sieve.cli import main

    original, reissue = write_original_and_reissue(tmp_path)

    out = (
        CliRunner()
        .invoke(
            main,
            [
                "reconcile",
                str(original),
                str(reissue),
                "-l",
                str(tmp_path / "main.bean"),
                "-c",
                str(tmp_path / "bean-sieve.yaml"),
                "--dry-run",
                "--verbose",
            ],
            terminal_width=200,
        )
        .output
    )

    assert "2030-01-06 5.00 CNY payee-c (reissue.eml:" in " ".join(out.split())


def at(row: Transaction, **update: object) -> Transaction:
    return row.model_copy(update=update)


def unpaired(selection) -> list[Transaction]:
    return [r for d in selection.drops for r in d.unpaired]


def same(rows: list[Transaction], expected: list[Transaction]) -> bool:
    return [id(r) for r in rows] == [id(r) for r in expected]


class TestPairing:
    """A dropped row is reported when no winner row is its counterpart."""

    def _drop(self, winner_rows, loser_rows) -> list[Transaction]:
        winner = entry("a.eml", JAN, winner_rows)
        loser = entry("b.eml", JAN, loser_rows)
        return unpaired(select([winner, loser]))

    def test_equal_amount_same_day_pairs(self) -> None:
        assert (
            self._drop(
                [txn(date(2030, 1, 5), "10.00")], [txn(date(2030, 1, 5), "10.00")]
            )
            == []
        )

    def test_other_amount_is_unpaired(self) -> None:
        row = txn(date(2030, 1, 5), "11.00")
        assert same(self._drop([txn(date(2030, 1, 5), "10.00")], [row]), [row])

    def test_other_currency_is_unpaired(self) -> None:
        row = at(txn(date(2030, 1, 5), "10.00"), currency="USD")
        assert same(self._drop([txn(date(2030, 1, 5), "10.00")], [row]), [row])

    def test_a_day_apart_pairs_two_days_do_not(self) -> None:
        winner = [txn(date(2030, 1, 5), "10.00")]
        assert self._drop(winner, [txn(date(2030, 1, 6), "10.00")]) == []
        far = txn(date(2030, 1, 7), "10.00")
        assert same(self._drop(winner, [far]), [far])

    def test_posting_date_on_either_side_counts(self) -> None:
        # Traded 1/3, posted 1/5: within a day of a row dated 1/6 by posting.
        winner = [txn(date(2030, 1, 3), "10.00", post=date(2030, 1, 5))]
        assert self._drop(winner, [txn(date(2030, 1, 6), "10.00")]) == []

    def test_order_ids_must_agree_when_both_carry_one(self) -> None:
        winner = [at(txn(date(2030, 1, 5), "10.00"), order_id="id-a")]
        assert (
            self._drop(winner, [at(txn(date(2030, 1, 5), "10.00"), order_id="id-a")])
            == []
        )
        other = at(txn(date(2030, 1, 5), "10.00"), order_id="id-b")
        assert same(self._drop(winner, [other]), [other])
        # One side without an id falls back to the date rule.
        assert self._drop(winner, [txn(date(2030, 1, 5), "10.00")]) == []

    def test_times_must_agree_when_both_carry_one(self) -> None:
        winner = [at(txn(date(2030, 1, 5), "10.00"), time=time(9, 0))]
        assert (
            self._drop(winner, [at(txn(date(2030, 1, 5), "10.00"), time=time(9, 0))])
            == []
        )
        later = at(txn(date(2030, 1, 5), "10.00"), time=time(15, 0))
        assert same(self._drop(winner, [later]), [later])

    def test_order_id_decides_before_time(self) -> None:
        winner = [at(txn(date(2030, 1, 5), "10.00"), order_id="id-a", time=time(9, 0))]
        row = at(txn(date(2030, 1, 5), "10.00"), order_id="id-a", time=time(9, 1))
        assert self._drop(winner, [row]) == []

    def test_each_winner_row_pairs_once(self) -> None:
        rows = [txn(date(2030, 1, 5), "10.00"), txn(date(2030, 1, 5), "10.00")]
        assert len(self._drop([txn(date(2030, 1, 5), "10.00")], rows)) == 1

    def test_pairing_is_the_largest_one(self) -> None:
        # Row 1/5 could take 1/4 or 1/6; row 1/3 only 1/4. Both pair.
        winner = [txn(date(2030, 1, 4), "10.00"), txn(date(2030, 1, 6), "10.00")]
        loser = [txn(date(2030, 1, 5), "10.00"), txn(date(2030, 1, 3), "10.00")]
        assert self._drop(winner, loser) == []

    def test_a_row_takes_over_a_pooled_rows_counterpart(self) -> None:
        # The two 1/5 rows first take 1/4 and one 1/6; 1/3 only fits 1/4, so
        # a 1/5 row moves over to the other 1/6.
        winner = [txn(date(2030, 1, 4), "10.00")] + [
            txn(date(2030, 1, 6), "10.00") for _ in range(2)
        ]
        loser = [txn(date(2030, 1, 5), "10.00") for _ in range(2)]
        loser.append(txn(date(2030, 1, 3), "10.00"))
        assert self._drop(winner, loser) == []

    def test_thousands_of_equal_rows_of_a_day(self) -> None:
        winner = [txn(date(2030, 1, 5), "10.00") for _ in range(2716)]
        loser = [txn(date(2030, 1, 5), "10.00") for _ in range(2717)]
        assert same(self._drop(winner, loser), loser[-1:])

    def test_whole_period_loser_reports_rows_the_winner_lacks(self) -> None:
        extra = txn(date(2030, 1, 20), "30.00")
        assert same(
            self._drop(
                [txn(date(2030, 1, 5), "10.00")],
                [txn(date(2030, 1, 5), "10.00"), extra],
            ),
            [extra],
        )


class TestBoundaryDay:
    """Clipped exports meeting a statement or each other on one day."""

    def test_late_row_on_the_statement_closing_day_is_unpaired(self) -> None:
        stmt = entry(
            "stmt.eml",
            JAN,
            [txn(date(2030, 1, 5), "10.00"), txn(date(2030, 1, 31), "20.00")],
        )
        late = txn(date(2030, 1, 31), "30.00")
        export = entry(
            "export.csv",
            (date(2030, 1, 25), date(2030, 2, 3)),
            [txn(date(2030, 1, 31), "20.00"), late, txn(date(2030, 2, 2), "40.00")],
            source="export",
            clip=True,
            rank=1,
        )

        selection = select([stmt, export])

        assert same(unpaired(selection), [late])
        [mismatch] = selection.mismatches
        assert (mismatch.winner_count, mismatch.loser_count) == (1, 2)

    def test_equal_amount_same_day_rows_without_ids_or_times_stay_silent(self) -> None:
        # Known limitation: a second purchase of the statement's last-day
        # amount, listed only by the export, pairs with the statement's row,
        # so neither a mismatch nor an unpaired row names the lost row.
        stmt = entry("stmt.eml", JAN, [txn(date(2030, 1, 31), "10.00")])
        late = txn(date(2030, 1, 31), "10.00")
        export = entry(
            "export.csv",
            (date(2030, 1, 31), date(2030, 2, 3)),
            [late, txn(date(2030, 2, 2), "40.00")],
            source="export",
            clip=True,
            rank=1,
        )

        selection = select([stmt, export])

        assert not any(r is late for r in kept([stmt, export]))
        assert selection.mismatches == []
        assert unpaired(selection) == []

    def test_statement_row_before_its_period_survives_beside_the_export(self) -> None:
        # The rule itself is unchanged: a statement whose coverage starts
        # after a row it lists leaves that day to the export. Providers that
        # estimate a cycle start move it back (ClosingStatement.coverage_start).
        feb_row = txn(date(2030, 1, 31), "10.00")
        stmt = entry("feb.eml", FEB, [feb_row, txn(date(2030, 2, 5), "5.00")])
        exp_row = txn(date(2030, 1, 31), "10.00")
        export = entry(
            "export.csv",
            (date(2030, 1, 31), date(2030, 2, 5)),
            [exp_row, txn(date(2030, 2, 5), "5.00")],
            source="export",
            clip=True,
            rank=1,
        )

        selection = select([stmt, export])

        assert same(kept([stmt, export]), [feb_row, stmt.coverage.rows[1], exp_row])
        assert selection.mismatches == []
        assert unpaired(selection) == []


def _instants(
    name: str, start: datetime, end: datetime, rows: list[Transaction]
) -> CoverageEntry:
    last = (end - timedelta(seconds=1)).date()
    result = entry(name, (start.date(), last), rows, source="export", clip=True)
    result.coverage.start_at, result.coverage.end_at = start, end
    return result


class TestInstants:
    NOON = datetime(2030, 3, 10, 12, 0)

    def _row(self, hour: int) -> Transaction:
        return at(txn(date(2030, 3, 10), "10.00"), time=time(hour, 0))

    @pytest.mark.parametrize("later_first", [False, True])
    def test_exports_meeting_during_a_day_keep_their_own_rows(
        self, later_first: bool
    ) -> None:
        morning, afternoon = self._row(9), self._row(15)
        first = _instants("e1.xlsx", datetime(2030, 3, 1), self.NOON, [morning])
        second = _instants("e2.xlsx", self.NOON, datetime(2030, 3, 20), [afternoon])
        entries = [second, first] if later_first else [first, second]

        selection = select(entries)

        assert selection.drops == []
        assert selection.mismatches == []
        assert len(kept(entries)) == 2

    def test_row_on_the_winners_side_of_the_instant_is_dropped_once(self) -> None:
        dup = self._row(9)
        first = _instants("e1.xlsx", datetime(2030, 3, 1), self.NOON, [self._row(9)])
        second = _instants(
            "e2.xlsx",
            datetime(2030, 3, 10, 8),
            datetime(2030, 3, 20),
            [dup, self._row(15)],
        )

        selection = select([first, second])

        [drop] = selection.drops
        assert same(drop.rows, [dup])
        assert drop.unpaired == []
        assert selection.mismatches == []

    def test_tally_counts_the_rows_the_clip_drops(self) -> None:
        # The loser lists a 10:00 row the winner lacks: dropped, counted in
        # the overlap and unpaired; its 15:00 row lies outside both.
        lost = self._row(10)
        first = _instants("e1.xlsx", datetime(2030, 3, 1), self.NOON, [self._row(9)])
        second = _instants(
            "e2.xlsx",
            datetime(2030, 3, 10, 8),
            datetime(2030, 3, 20),
            [self._row(9), lost, self._row(15)],
        )

        selection = select([first, second])

        [drop] = selection.drops
        assert len(drop.rows) == 2
        assert same(drop.unpaired, [lost])
        [mismatch] = selection.mismatches
        assert (mismatch.winner_count, mismatch.loser_count) == (1, 2)

    def test_row_without_time_uses_the_whole_day(self) -> None:
        untimed = txn(date(2030, 3, 10), "10.00")
        first = _instants(
            "e1.xlsx", datetime(2030, 3, 1), datetime(2030, 3, 10, 14), []
        )
        second = _instants("e2.xlsx", self.NOON, datetime(2030, 3, 20), [untimed])

        assert same(select([first, second]).drops[0].rows, [untimed])

    def test_coverage_without_instants_uses_the_whole_day(self) -> None:
        afternoon = self._row(15)
        first = entry(
            "e1.csv",
            (date(2030, 3, 1), date(2030, 3, 10)),
            [],
            source="export",
            clip=True,
        )
        second = _instants("e2.xlsx", self.NOON, datetime(2030, 3, 20), [afternoon])

        assert same(select([first, second]).drops[0].rows, [afternoon])


class TestMeetingInstant:
    """Two exports sharing an instant, which both ranges include."""

    T = datetime(2030, 3, 10, 12, 0)

    def _row(self, stamp: datetime, order_id: str) -> Transaction:
        return at(txn(stamp.date(), "10.00"), time=stamp.time(), order_id=order_id)

    def _pair(self, end_rows, start_rows, later_first: bool):
        first = _instants("e1.xlsx", datetime(2030, 3, 1), self.T, end_rows)
        second = _instants("e2.xlsx", self.T, datetime(2030, 3, 20), start_rows)
        entries = [second, first] if later_first else [first, second]
        return entries, select(entries)

    @pytest.mark.parametrize("later_first", [False, True])
    def test_row_listed_by_both_is_kept_once(self, later_first: bool) -> None:
        entries, selection = self._pair(
            [self._row(self.T, "id-a")], [self._row(self.T, "id-a")], later_first
        )

        [drop] = selection.drops
        assert drop.entry is entries[1]
        assert len(drop.rows) == 1
        assert drop.unpaired == []
        assert selection.mismatches == []
        assert len(kept(entries)) == 1

    @pytest.mark.parametrize("later_first", [False, True])
    def test_distinct_rows_on_the_instant_report_the_losers(
        self, later_first: bool
    ) -> None:
        entries, selection = self._pair(
            [self._row(self.T, "id-a")], [self._row(self.T, "id-b")], later_first
        )

        [drop] = selection.drops
        assert same(drop.unpaired, entries[1].coverage.rows)
        # Equal counts and totals: only the pairing names the lost row.
        assert selection.mismatches == []
        assert len(kept(entries)) == 1

    def test_no_row_on_the_instant_means_no_competition(self) -> None:
        before = self._row(self.T - timedelta(seconds=1), "id-a")
        after = self._row(self.T + timedelta(seconds=1), "id-b")
        entries, selection = self._pair([before], [after], False)

        assert selection.drops == []
        assert len(kept(entries)) == 2

    @pytest.mark.parametrize("later_first", [False, True])
    def test_row_at_a_midnight_meeting_is_kept_once(self, later_first: bool) -> None:
        # The first export's last covered day is 3/31, but its range still
        # includes the 4/1 00:00 instant the second one starts at.
        midnight = datetime(2030, 4, 1)
        first = _instants(
            "e1.xlsx", datetime(2030, 3, 1), midnight, [self._row(midnight, "id-a")]
        )
        second = _instants(
            "e2.xlsx",
            midnight,
            datetime(2030, 5, 1),
            [self._row(midnight, "id-a"), self._row(midnight.replace(hour=9), "id-c")],
        )
        assert first.coverage.end == date(2030, 3, 31)
        entries = [second, first] if later_first else [first, second]

        selection = select(entries)

        [drop] = selection.drops
        assert drop.entry is entries[1]
        assert len(drop.rows) == 1
        assert drop.unpaired == []
        assert len(kept(entries)) == 2
