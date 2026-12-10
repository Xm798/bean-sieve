"""Choose one statement per account and period when statement files overlap.

A bank delivers the same period through several sources (the mailed
statement, a reissue, an online-banking export). Rows from two of them are
duplicates no per-row key can pair safely: same-day same-amount purchases are
real, and formats disagree on which date and currency a row carries. So the
choice is made per file: within one provider and account, overlapping sources
compete and only one is adopted for the overlap.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from .types import Transaction


@dataclass(eq=False)
class Coverage:
    """
    The span one statement file reports for one account.

    Attributes:
        account: The provider's own key for the account (e.g. card suffix);
            it only has to tell accounts of the same provider apart.
        start, end: The period the file speaks for, inclusive.
        rows: The file's transactions on this account.
        itemized: False for a summary-only file, which never displaces a file
            that lists the transactions.
        source: Provider-defined source kind, ranked by the provider's
            ``coverage_priority``.
        clip: True for a source with arbitrary bounds, such as an export:
            losing trims its rows by booked date to outside the adopted periods
            instead of dropping the whole file.
        start_at, end_at: Optional instants where a printed range starts
            and stops, both inclusive: ``start_at`` on ``start``, ``end_at``
            on ``end`` or at midnight after it. Statement selection reads the
            range by them, so a midnight ``end_at`` also covers that instant
            of the next day, while ``start`` and ``end`` stay the period's
            days. A row whose time belongs to its booked date lies inside
            only when that instant does; without them the first and last day
            count whole.
    """

    account: str
    start: date
    end: date
    rows: list[Transaction] = field(default_factory=list)
    itemized: bool = True
    source: str = "statement"
    clip: bool = False
    start_at: datetime | None = None
    end_at: datetime | None = None


def with_rows(
    kept: Sequence[Coverage], transactions: Sequence[Transaction]
) -> list[Coverage]:
    """``kept``, each given the transactions whose card_last4 is its account."""
    return [
        replace(cov, rows=[t for t in transactions if t.card_last4 == cov.account])
        for cov in kept
    ]


@dataclass(eq=False)
class CoverageEntry:
    """A coverage in the run, with the precedence its provider gives its source."""

    provider_id: str
    path: Path
    coverage: Coverage
    rank: int = 0


@dataclass(eq=False)
class CoverageDrop:
    """
    Rows of an entry discarded because adopted entries cover them.

    Attributes:
        unpaired: The discarded rows no row of the winners pairs with (see
            select()), which only this entry listed.
    """

    entry: CoverageEntry
    winners: list[CoverageEntry]
    rows: list[Transaction]
    unpaired: list[Transaction] = field(default_factory=list)


@dataclass(eq=False)
class CoverageMismatch:
    """Two itemized sources disagree on the transactions of their overlap."""

    winner: CoverageEntry
    loser: CoverageEntry
    start: date
    end: date
    winner_count: int
    winner_total: Decimal
    loser_count: int
    loser_total: Decimal


@dataclass
class CoverageSelection:
    """The outcome of select(): adopted entries, what lost, and disagreements."""

    adopted: list[CoverageEntry] = field(default_factory=list)
    drops: list[CoverageDrop] = field(default_factory=list)
    mismatches: list[CoverageMismatch] = field(default_factory=list)

    def keep(self, transactions: list[Transaction]) -> list[Transaction]:
        """Filter out the discarded rows.

        Rows are told apart by identity, so this takes the objects that were
        selected on, not model_copy results of them.
        """
        dropped = {id(row) for drop in self.drops for row in drop.rows}
        return [t for t in transactions if id(t) not in dropped]


class _Span(NamedTuple):
    start: date
    end: date
    start_at: datetime | None = None
    end_at: datetime | None = None


def _span(cov: Coverage) -> _Span:
    return _Span(
        cov.start_at.date() if cov.start_at else cov.start,
        cov.end_at.date() if cov.end_at else cov.end,
        cov.start_at,
        cov.end_at,
    )


def _intersection(a: Coverage, b: Coverage) -> _Span:
    spans = (_span(a), _span(b))
    start = max(s.start for s in spans)
    end = min(s.end for s in spans)
    # A span without an instant on the boundary day spans all of it.
    starts = [s.start_at for s in spans if s.start == start and s.start_at]
    ends = [s.end_at for s in spans if s.end == end and s.end_at]
    return _Span(start, end, max(starts, default=None), min(ends, default=None))


def _overlaps(a: Coverage, b: Coverage) -> bool:
    span = _intersection(a, b)
    if span.start > span.end:
        return False
    if span.start_at is None or span.end_at is None:
        return True
    if span.start_at != span.end_at:
        return span.start_at < span.end_at
    # Consecutive exports share only their meeting instant, so they compete
    # just when a row sits on it.
    return any(_within(r, span) for r in (*a.rows, *b.rows))


def _instant(row: Transaction) -> datetime | None:
    # A row's time is the time of its trade date, which says nothing about
    # a later posting date.
    if row.time is None or row.booked_date != row.date:
        return None
    return datetime.combine(row.date, row.time)


def _within(row: Transaction, span: _Span) -> bool:
    if not span.start <= row.booked_date <= span.end:
        return False
    at = _instant(row)
    if at is None:
        return True
    return (span.start_at is None or span.start_at <= at) and (
        span.end_at is None or at <= span.end_at
    )


def _tally(entry: CoverageEntry, span: _Span) -> tuple[int, Decimal]:
    rows = [r for r in entry.coverage.rows if _within(r, span)]
    return len(rows), sum((r.amount for r in rows), Decimal(0))


def _compare(winner: CoverageEntry, loser: CoverageEntry) -> CoverageMismatch | None:
    span = _intersection(winner.coverage, loser.coverage)
    won, lost = _tally(winner, span), _tally(loser, span)
    if won == lost:
        return None
    return CoverageMismatch(winner, loser, span.start, span.end, *won, *lost)


def _covered_rows(
    entry: CoverageEntry, winners: list[CoverageEntry]
) -> list[Transaction]:
    """The rows of a losing entry that its winners account for."""
    if not entry.coverage.clip:
        return list(entry.coverage.rows)
    spans = [_span(w.coverage) for w in winners]
    return [r for r in entry.coverage.rows if any(_within(r, s) for s in spans)]


# Sources disagree on trade versus posting date, and a posting date can trail
# the trade by a day.
_PAIR_SLACK = timedelta(days=1)


def _pairs(row: Transaction, other: Transaction) -> bool:
    if (row.amount, row.currency) != (other.amount, other.currency):
        return False
    if row.order_id and other.order_id:
        same = row.order_id == other.order_id
    elif row.time and other.time:
        same = (row.date, row.time) == (other.date, other.time)
    else:
        same = True
    return same and any(
        abs(a - b) <= _PAIR_SLACK
        for a in (row.date, row.booked_date)
        for b in (other.date, other.booked_date)
    )


def _classes(rows: list[Transaction]) -> list[tuple[Transaction, list[int]]]:
    """Group rows that _pairs() cannot tell apart, each with its indices."""
    groups: dict[tuple, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        key = (r.amount, r.currency, r.date, r.booked_date, r.order_id or None, r.time)
        groups[key].append(i)
    return [(rows[ix[0]], ix) for ix in groups.values()]


def _exact_keys(row: Transaction) -> list[tuple]:
    money = (row.amount, row.currency)
    keys: list[tuple] = []
    if row.order_id:
        keys.append(("order", *money, row.order_id))
    if row.time:
        keys.append(("time", *money, row.date, row.time))
    return keys


def _index_keys(row: Transaction) -> list[tuple]:
    flags = (bool(row.order_id), bool(row.time))
    days = {row.date, row.booked_date}
    money = (row.amount, row.currency)
    return _exact_keys(row) + [("day", *money, *flags, d) for d in days]


def _query_keys(row: Transaction) -> list[tuple]:
    """Keys of the buckets the winner rows _pairs() accepts for ``row`` sit in.

    Every such winner shares one of these among its _index_keys(), so
    candidates come from a few buckets instead of every row.
    """
    # Outside the exact keys, a winner pairs only on what one side lacks.
    orders = (False,) if row.order_id else (False, True)
    times = (False,) if row.time else (False, True)
    days = sorted(
        {d + k * _PAIR_SLACK for d in (row.date, row.booked_date) for k in (-1, 0, 1)}
    )
    money = (row.amount, row.currency)
    return _exact_keys(row) + [
        ("day", *money, o, t, d) for o in orders for t in times for d in days
    ]


def _augmenting_path(
    i: int,
    edges: list[list[int]],
    room: list[int],
    flow: list[dict[int, int]],
    dead: set[int],
) -> list[tuple[int, int, int]] | None:
    """A shortest path from pool ``i`` to a winner pool with room, as steps.

    Each step is (dropped pool, winner pool it moves onto, winner pool it
    leaves or -1). Winner pools seen by a failed search join ``dead``.
    """
    via: dict[int, int] = {}
    reached: dict[int, int] = {i: -1}
    queue = [i]
    while queue:
        nxt = []
        for a in queue:
            for j in edges[a]:
                if j in via or j in dead:
                    continue
                via[j] = a
                if room[j]:
                    steps = []
                    while j != -1:
                        a = via[j]
                        steps.append((a, j, reached[a]))
                        j = reached[a]
                    return steps
                for b in flow[j]:
                    if b not in reached:
                        reached[b] = j
                        nxt.append(b)
        queue = nxt
    dead.update(via)
    return None


def _unpaired(
    rows: list[Transaction], winners: list[CoverageEntry]
) -> list[Transaction]:
    """The rows left over by a largest one-to-one pairing with the winners' rows.

    A greedy pairing could hand a row's only counterpart to a row that had
    another, reporting a row that has one. Rows _pairs() cannot tell apart
    are pooled into one node, so the pairing is a flow between such pools,
    which keeps thousands of same-amount rows of a day cheap.
    """
    lost = _classes(rows)
    found = _classes([r for w in winners for r in w.coverage.rows])
    index: dict[tuple, list[int]] = defaultdict(list)
    for j, (rep, _) in enumerate(found):
        for key in _index_keys(rep):
            index[key].append(j)
    edges = [
        [
            j
            for j in dict.fromkeys(j for key in _query_keys(rep) for j in index[key])
            if _pairs(rep, found[j][0])
        ]
        for rep, _ in lost
    ]
    supply = [len(ix) for _, ix in lost]
    room = [len(ix) for _, ix in found]
    # flow[j][i]: rows of dropped pool i paired into winner pool j.
    flow: list[dict[int, int]] = [{} for _ in found]

    def move(i: int, j: int, units: int) -> None:
        flow[j][i] = flow[j].get(i, 0) + units
        if not flow[j][i]:
            del flow[j][i]

    for i, cands in enumerate(edges):
        for j in cands:
            if units := min(supply[i], room[j]):
                move(i, j, units)
                supply[i] -= units
                room[j] -= units

    # A search that fails cannot succeed through the pools it saw until some
    # search succeeds and changes the flow.
    dead: set[int] = set()
    for i in range(len(lost)):
        while supply[i] and (steps := _augmenting_path(i, edges, room, flow, dead)):
            sink = steps[0][1]
            units = min(
                supply[i],
                room[sink],
                *(flow[left][a] for a, _, left in steps if left != -1),
            )
            for a, j, left in steps:
                move(a, j, units)
                if left != -1:
                    move(a, left, -units)
            supply[i] -= units
            room[sink] -= units
            dead.clear()

    rest = {
        ix
        for (_, members), n in zip(lost, supply, strict=True)
        for ix in members[len(members) - n :]
    }
    return [r for i, r in enumerate(rows) if i in rest]


def select(entries: Sequence[CoverageEntry]) -> CoverageSelection:
    """
    Adopt one source per provider, account and overlapping period.

    Entries compete by rank, ties going to the earlier entry. An entry
    overlapping one already adopted loses as a whole, unless it clips, in
    which case it keeps the rows booked outside every adopted period.

    Whole-period entries compete first and clipping ones only fill the gaps
    they leave: a clipping source can give up part of its span, a statement
    only all of it, so letting an export win would discard statement days the
    export never covered.

    Periods are whole days unless a coverage carries instants. A discarded
    row is paired one-to-one with a winner's row of the same amount and
    currency dated within a day of it (trade or posting date on either
    side), with an equal order id when both carry one, else with an equal
    date and time when both carry a time. A row left unpaired is one the
    adopted files never list, and its drop records it.
    """
    groups: dict[tuple[str, str], list[CoverageEntry]] = defaultdict(list)
    for entry in entries:
        if entry.coverage.itemized:
            groups[(entry.provider_id, entry.coverage.account)].append(entry)

    selection = CoverageSelection()
    adopted_all: set[CoverageEntry] = set()
    for group in groups.values():
        adopted: list[CoverageEntry] = []
        for entry in sorted(group, key=lambda e: (e.coverage.clip, e.rank)):
            winners = [a for a in adopted if _overlaps(a.coverage, entry.coverage)]
            if not winners:
                adopted.append(entry)
                continue
            covered = _covered_rows(entry, winners)
            selection.drops.append(
                CoverageDrop(entry, winners, covered, _unpaired(covered, winners))
            )
            # A clipping entry keeps its uncovered rows, so it still stands for
            # its span against the entries ranked after it.
            if entry.coverage.clip:
                adopted.append(entry)
            selection.mismatches.extend(
                m for w in winners if (m := _compare(w, entry)) is not None
            )
        adopted_all.update(adopted)

    selection.adopted = [e for e in entries if e in adopted_all]
    return selection
