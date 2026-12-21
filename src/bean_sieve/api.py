"""Public API for the CLI and GUI frontends."""

import logging
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .config import Config, load_config
from .config.schema import is_card_key
from .core import (
    BeancountWriter,
    DroppedRow,
    DropReason,
    MatchResult,
    ParseResult,
    PresetRule,
    ReconcileContext,
    ReconcileResult,
    RulesEngine,
    Sieve,
    SieveConfig,
    Transaction,
)
from .core.accounts import (
    resolve_by_keyword_regex,
    resolve_by_method,
)
from .core.coverage import Coverage, CoverageEntry, CoverageSelection, select
from .core.match_groups import eligible_groups, group_sum
from .core.metadata_keys import (
    FEE_ACCOUNT,
    IGNORED,
    MATCH_GROUP,
    MATCHED_PRESET_RULE,
    OUTPUT_METADATA,
    POSTING_METADATA,
    REBATE_TOPUP_MATCH,
    ROW_SEQ,
)
from .core.types import MatchSource
from .providers import (
    PROVIDERS,
    ProviderSet,
    _pdf,
    auto_detect_provider,
    get_provider,
    list_providers,
    resolve_providers,
)
from .providers.base import BaseProvider


class StrictDropError(Exception):
    def __init__(
        self,
        dropped_rows: Sequence[DroppedRow],
        unreported_providers: Sequence[str] = (),
    ) -> None:
        self.dropped_rows = list(dropped_rows)
        self.unreported_providers = list(unreported_providers)
        super().__init__(
            f"Strict mode failed: {len(self.dropped_rows)} dropped row(s) with errors"
        )


def _raise_on_error_drops(
    dropped_rows: Sequence[DroppedRow],
    unreported_providers: Sequence[str] = (),
) -> None:
    error_drops = [row for row in dropped_rows if row.reason.is_error]
    if error_drops:
        raise StrictDropError(error_drops, unreported_providers)


def parse_statement(
    file_path: Path,
    provider_id: str | None = None,
    config: Config | None = None,
    pdf_passwords: Sequence[str] = (),
) -> list[Transaction]:
    """``provider_id=None`` auto-detects the provider; ValueError when none
    recognises the file."""
    return parse_statements([file_path], provider_id, config, pdf_passwords)


def parse_statements(
    file_paths: list[Path],
    provider_id: str | None = None,
    config: Config | None = None,
    pdf_passwords: Sequence[str] = (),
) -> list[Transaction]:
    """A given ``provider_id`` parses every file; None detects each file's."""
    return parse_with_report(
        file_paths, provider_id, config=config, pdf_passwords=pdf_passwords
    ).transactions


def parse_with_report(
    file_paths: list[Path],
    provider_id: str | None = None,
    strict: bool = False,
    config: Config | None = None,
    pdf_passwords: Sequence[str] = (),
) -> ParseResult:
    """``config`` and ``pdf_passwords`` supply the passwords of encrypted PDFs
    (see ``pdf_password_candidates``); without either the caller's
    ``providers._pdf.pdf_passwords`` context, if any, applies."""
    with _run_pdf_passwords(config, pdf_passwords):
        pset = resolve_providers(file_paths, provider_id)
        parsed, dropped_rows, unreported = _parse_files(pset)
    if strict:
        _raise_on_error_drops(dropped_rows, unreported)
    transactions = [txn for path, _ in pset.files for txn in parsed[path]]
    return ParseResult(
        transactions=transactions,
        dropped_rows=dropped_rows,
        unreported_providers=unreported,
    )


def pdf_password_candidates(
    config: Config | None, extra: Iterable[str] = ()
) -> tuple[str, ...]:
    """The passwords tried on every encrypted PDF of a run: the config's
    ``pdf_password``s, then ``extra``, without repeats."""
    configured = config.pdf_passwords() if config else ()
    return tuple(dict.fromkeys((*configured, *extra)))


def _run_pdf_passwords(
    config: Config | None, extra: Sequence[str]
) -> AbstractContextManager[None]:
    if config is None and not extra:
        return nullcontext()
    return _pdf.pdf_passwords(pdf_password_candidates(config, extra))


def _parse_files(
    pset: ProviderSet,
) -> tuple[dict[Path, list[Transaction]], list[DroppedRow], list[str]]:
    parsed: dict[Path, list[Transaction]] = {}
    dropped_rows: list[DroppedRow] = []
    for path, provider in pset.files:
        parsed[path] = provider.parse(path)
        dropped_rows.extend(provider.dropped_rows)
    unreported = [
        provider.provider_id
        for provider in pset.providers
        if not provider.reports_drops
    ]
    return parsed, dropped_rows, unreported


def load_ledger(
    ledger_path: Path,
    account_filter: str | None = None,
    date_range: tuple[date, date] | None = None,
    date_tolerance: int = 2,
    rebate_account_prefixes: tuple[str, ...] | None = None,
) -> Sieve:
    """``rebate_account_prefixes=None`` keeps the SieveConfig default."""
    config = SieveConfig(date_tolerance=date_tolerance)
    if rebate_account_prefixes is not None:
        config.rebate_account_prefixes = rebate_account_prefixes
    sieve = Sieve(config)
    sieve.load_ledger(ledger_path, account_filter, date_range)
    return sieve


def reconcile(
    transactions: list[Transaction],
    sieve: Sieve,
    config: Config | None = None,
    preset_rules: list[PresetRule] | None = None,
    covered_accounts: list[str] | None = None,
    covered_ranges: dict[str, list[tuple[date, date]]] | None = None,
    covered_groups: list[set[str]] | None = None,
    providers: dict[str, BaseProvider] | None = None,
) -> ReconcileResult:
    """
    Match the rows against the ledger, then run the rules over the missing
    ones: ignored rows are dropped, full refund pairs are paired and dropped
    when enabled, and a row no rule gave a contra account gets the default
    expense or income account. The ``covered_*`` arguments go to ``Sieve.match``.
    """
    config = config or Config()

    match_result = sieve.match(
        transactions,
        covered_accounts=covered_accounts,
        covered_ranges=covered_ranges,
        covered_groups=covered_groups,
        meta_check=config.diagnostics.meta_check,
        ambiguous_check=config.diagnostics.ambiguous_match,
    )

    # Sieve judged the groups on these rows, so the entry follows its verdict.
    missing = match_result.missing
    eligible_ids = {
        _group_id(missing[i])
        for group in eligible_groups(missing, _account)
        for i in group
    }

    rules_engine = RulesEngine(config, preset_rules=preset_rules)
    ruled = [rules_engine.apply(txn) for txn in missing]

    # A group no ledger entry matched becomes one pending entry, so its rows
    # are kept or dropped together: a rule ignoring only some items leaves
    # them in the entry for review, since the account still moved the group's
    # total at once. An ignored row skips the account mapping, so only the
    # kept rows must agree on the funding account.
    kept_accounts: dict[object, set[str | None]] = {}
    for txn in ruled:
        if (group_id := _group_id(txn)) in eligible_ids:
            accounts = kept_accounts.setdefault(group_id, set())
            if not txn.metadata.get(IGNORED):
                accounts.add(txn.account)
    pending_ids = {gid for gid, accounts in kept_accounts.items() if len(accounts) == 1}

    processed: list[Transaction] = []
    dropped_rows: list[DroppedRow] = []
    for txn in ruled:
        if txn.metadata.get(IGNORED) and _group_id(txn) not in pending_ids:
            dropped_rows.append(_ignored_row_to_dropped(txn))
        else:
            processed.append(txn)

    held = {id(t) for t in processed if _group_id(t) in pending_ids}
    processed = _ignore_refund_pairs(processed, match_result, config, providers, held)

    # A refund that paired left its group, which is then written per row; the
    # rows a rule ignored stayed only for the group's entry.
    members: dict[object, list[Transaction]] = {}
    for txn in processed:
        if (group_id := _group_id(txn)) in pending_ids:
            members.setdefault(group_id, []).append(txn)
    broken = {
        group_id
        for group_id, rows in members.items()
        if len(rows) != rows[0].metadata[MATCH_GROUP][1]
    }
    dropped_rows.extend(
        _ignored_row_to_dropped(t)
        for t in processed
        if _group_id(t) in broken and t.metadata.get(IGNORED)
    )
    processed = [
        t for t in processed if not (_group_id(t) in broken and t.metadata.get(IGNORED))
    ]

    processed = _apply_fixme_fallback(processed, config)

    pending_groups = [
        rows for group_id, rows in members.items() if group_id not in broken
    ]

    return ReconcileResult(
        match_result=match_result,
        processed=processed,
        dropped_rows=dropped_rows,
        pending_groups=pending_groups,
    )


def _account(txn: Transaction) -> str | None:
    return txn.account


def _group_id(txn: Transaction) -> object:
    tag = txn.metadata.get(MATCH_GROUP)
    return None if tag is None else tag[0]


def _row_seq(txn: Transaction) -> tuple[int, ...]:
    return txn.metadata.get(ROW_SEQ, ())


def _pick_refund_purchase(
    candidates: list[Transaction], refund: Transaction
) -> Transaction:
    """Choose the nearest preceding purchase; on the same date, prefer rows
    ordered before the refund in statement order, then the latest row."""
    r_seq = _row_seq(refund)

    def rank(p: Transaction) -> tuple[date, bool, tuple[int, ...]]:
        p_seq = _row_seq(p)
        before = p_seq < r_seq if p.date == refund.date and r_seq else True
        return (p.date, before, p_seq)

    return max(candidates, key=rank)


def _refund_account_key(
    provider: BaseProvider, txn: Transaction
) -> tuple[str | None, str | None, str | None]:
    method = None if txn.account is not None else provider.refund_method(txn)
    return (txn.account, method, txn.card_last4)


def _same_refund_account(
    provider: BaseProvider,
    purchase: Transaction,
    refund: Transaction,
) -> bool:
    # Some statements (such as Alipay) leave the payment method blank on refund
    # rows; when an exact refund_key links the order, an unattributed refund
    # still pairs with its purchase, whereas two explicit accounts must match.
    refund_account_key = _refund_account_key(provider, refund)
    if refund_account_key == (None, None, None):
        return True
    return _refund_account_key(provider, purchase) == refund_account_key


def _format_warning_tx(txn: Transaction) -> str:
    return f"{txn.date} {txn.amount} {txn.currency} ({txn.payee_and_description()})"


def _ignored_row_to_dropped(txn: Transaction) -> DroppedRow:
    ignored_by = txn.metadata.get(IGNORED)
    detail = ignored_by if isinstance(ignored_by, str) else ""
    return DroppedRow(
        reason=DropReason.IGNORE_RULE,
        raw=_format_warning_tx(txn),
        provider=txn.provider,
        source_file=txn.source_file,
        source_line=txn.source_line,
        detail=detail,
    )


def _pair_provider_refunds(
    provider: BaseProvider, batch: list[Transaction], held: set[int]
) -> list[tuple[Transaction, Transaction]]:
    """
    ``held`` rows belong to a pending group entry. A held purchase is no
    candidate, since the entry books the group's total, and a refund keyed to
    one stays, since dropping the refund alone would leave the item
    unreturned. A held refund pairs as any refund does and leaves its group,
    unless a rule ignored it: it stays only as an item of the group's entry.
    """
    held_keys = {
        key
        for t in batch
        if id(t) in held
        and not provider.is_refund(t)
        and (key := provider.refund_key(t)) is not None
    }
    refunds = sorted(
        (
            t
            for t in batch
            if t.is_income
            and provider.is_refund(t)
            and not t.metadata.get(IGNORED)
            and provider.refund_key(t) not in held_keys
        ),
        key=lambda t: (t.date, _row_seq(t)),
    )
    purchases = [
        t
        for t in batch
        if t.is_expense and not provider.is_refund(t) and id(t) not in held
    ]
    if not refunds or not purchases:
        return []

    used_purchases: set[int] = set()
    pairs: list[tuple[Transaction, Transaction]] = []
    keyed_refunds: list[tuple[Transaction, str]] = []
    unkeyed_refunds: list[Transaction] = []
    for r in refunds:
        if (rkey := provider.refund_key(r)) is not None:
            keyed_refunds.append((r, rkey))
        else:
            unkeyed_refunds.append(r)

    def match_one(
        refund: Transaction, candidates: list[Transaction]
    ) -> tuple[Transaction | None, int]:
        eligible = [
            p
            for p in candidates
            if id(p) not in used_purchases and p.date <= refund.date
        ]
        if not eligible:
            return None, 0
        purchase = _pick_refund_purchase(eligible, refund)
        used_purchases.add(id(purchase))
        pairs.append((purchase, refund))
        return purchase, len(eligible)

    if keyed_refunds:
        purchases_by_key: dict[str, list[Transaction]] = defaultdict(list)
        for p in purchases:
            if (pkey := provider.refund_key(p)) is not None:
                purchases_by_key[pkey].append(p)
        for refund, rkey in keyed_refunds:
            candidates = [
                p
                for p in purchases_by_key.get(rkey, [])
                if p.amount == -refund.amount
                and _same_refund_account(provider, p, refund)
            ]
            match_one(refund, candidates)

    # A refund carrying an authoritative key only pairs with its own
    # order, never by amount against an unrelated purchase.
    if unkeyed_refunds:
        fallback_by_key: dict[
            tuple[Decimal, tuple[str | None, str | None, str | None]],
            list[Transaction],
        ] = defaultdict(list)
        for p in purchases:
            if id(p) not in used_purchases and provider.is_refunded(p) is not False:
                fallback_by_key[(p.amount, _refund_account_key(provider, p))].append(p)
        for refund in unkeyed_refunds:
            candidates = fallback_by_key.get(
                (-refund.amount, _refund_account_key(provider, refund)), []
            )
            purchase, count = match_one(refund, candidates)
            if purchase is not None and count > 1:
                logger.warning(
                    "Ambiguous ignore_refund_pairs match (%d candidates) for "
                    "refund %s; paired with purchase %s.",
                    count,
                    _format_warning_tx(refund),
                    _format_warning_tx(purchase),
                )

    return pairs


def _ignore_refund_pairs(
    processed: list[Transaction],
    match_result: MatchResult,
    config: Config,
    providers: dict[str, BaseProvider] | None = None,
    held: set[int] | None = None,
) -> list[Transaction]:
    """``held`` names the rows of pending group entries; see
    `_pair_provider_refunds` for which of them pair."""
    if not config.defaults.ignore_refund_pairs and not any(
        p.ignore_refund_pairs for p in config.providers.values()
    ):
        return processed

    provider_map: dict[str, BaseProvider | None] = dict(providers or {})
    for txn in processed:
        if txn.provider and txn.provider not in provider_map:
            provider_map[txn.provider] = (
                get_provider(txn.provider) if txn.provider in PROVIDERS else None
            )

    active_providers: dict[str, BaseProvider] = {}
    for pid, provider in provider_map.items():
        if provider is not None and provider.supports_refund_pairing():
            if config.should_ignore_refund_pairs(pid):
                active_providers[pid] = provider
        elif provider is None or not provider.refunds_netted:
            cfg = config.providers.get(pid)
            if cfg is not None and cfg.ignore_refund_pairs is True:
                logger.warning(
                    "Provider '%s' does not support ignore_refund_pairs; "
                    "refund pairs will not be ignored.",
                    pid,
                )

    if not active_providers:
        return processed

    groups: dict[tuple[str, str], list[Transaction]] = defaultdict(list)
    for txn in processed:
        if txn.provider in active_providers:
            groups[(txn.provider, txn.currency)].append(txn)

    pairs = [
        pair
        for (pid, _currency), batch in groups.items()
        for pair in _pair_provider_refunds(active_providers[pid], batch, held or set())
    ]

    if not pairs:
        return processed

    pairs.sort(
        key=lambda pair: (
            pair[0].date,
            _row_seq(pair[0]),
            pair[1].date,
            _row_seq(pair[1]),
        )
    )
    dropped = {id(t) for pair in pairs for t in pair}
    match_result.ignored_refund_pairs = pairs
    match_result.missing = [t for t in match_result.missing if id(t) not in dropped]
    return [t for t in processed if id(t) not in dropped]


def _apply_fixme_fallback(
    transactions: list[Transaction], config: Config
) -> list[Transaction]:
    for txn in transactions:
        if not txn.contra_account:
            if txn.is_expense:
                txn.contra_account = config.defaults.expense_account
            else:
                txn.contra_account = config.defaults.income_account
            txn.match_source = MatchSource.FIXME
            txn.confidence = 0.0
            txn.flag = "!"  # Mark for review
    return transactions


def generate_output(
    result: ReconcileResult,
    output_path: Path | None = None,
    source_info: str | None = None,
    config: Config | None = None,
) -> str:
    writer = BeancountWriter.from_config(config or Config())

    content = writer.format_result(result, source_info=source_info)

    if output_path:
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(content)

    return content


def full_reconcile(
    statement_paths: list[Path],
    ledger_path: Path,
    config_path: Path | None = None,
    output_path: Path | None = None,
    provider_id: str | None = None,
    date_range: tuple[date, date] | None = None,
    account_filter: str | None = None,
    keep_overlap: bool = False,
    strict: bool = False,
    pdf_passwords: Sequence[str] = (),
) -> ReconcileResult:
    """
    The ``reconcile`` command: parse, select statements, match, apply rules
    and write the output, running each provider's ``pre_reconcile`` before
    matching and ``post_output`` on the generated text.

    ``keep_overlap`` keeps every row of overlapping statement files instead of
    adopting one file per account and period. ``strict`` raises
    ``StrictDropError`` without writing ``output_path`` when any error-class
    dropped row (``DropReason.is_error``) occurs. Without ``date_range``, the
    ledger loads over every row date and statement period, widened by
    ``date_tolerance``. ``pdf_passwords`` are tried on encrypted PDFs after
    the config's own.
    """
    config = load_config(config_path) if config_path else Config()
    # Hooks may read the statements again, so the passwords hold for the run.
    with _pdf.pdf_passwords(pdf_password_candidates(config, pdf_passwords)):
        return _full_reconcile(
            config,
            statement_paths,
            ledger_path,
            output_path=output_path,
            provider_id=provider_id,
            date_range=date_range,
            account_filter=account_filter,
            keep_overlap=keep_overlap,
            strict=strict,
        )


def _full_reconcile(
    config: Config,
    statement_paths: list[Path],
    ledger_path: Path,
    *,
    output_path: Path | None,
    provider_id: str | None,
    date_range: tuple[date, date] | None,
    account_filter: str | None,
    keep_overlap: bool,
    strict: bool,
) -> ReconcileResult:
    pset = resolve_providers(statement_paths, provider_id)

    parsed, parse_drops, unreported_providers = _parse_files(pset)

    context = ReconcileContext(
        statement_paths=statement_paths,
        ledger_path=ledger_path,
        config=config,
        date_range=date_range,
        account_filter=account_filter,
        output_path=output_path,
        parsed=parsed,
        provider_ids={path: provider.provider_id for path, provider in pset.files},
    )

    _stamp_row_order(pset, context.parsed)
    kept_rows = {
        path: _filter_provider_cards(rows, config)
        for path, rows in context.parsed.items()
    }
    transactions = [txn for path, _ in pset.files for txn in kept_rows[path]]

    # Runs on the parse output itself, ahead of the model_copy steps below:
    # keep() tells rows apart by identity.
    coverage = None if keep_overlap else _select_coverage(pset, kept_rows, config)
    if coverage is not None:
        transactions = coverage.keep(transactions)
        discarded_paths = {d.entry.path for d in coverage.drops} - {
            e.path for e in coverage.adopted
        }
        if discarded_paths:
            parse_drops = [
                d for d in parse_drops if d.source_file not in discarded_paths
            ]

    # Error-class drops come only from parsing; fail before loading the ledger.
    if strict:
        _raise_on_error_drops(parse_drops, unreported_providers)

    # An explicit date_range drops the rows outside it, so a statement lying
    # wholly outside speaks for none of the run.
    adopted = [
        e
        for e in (coverage.adopted if coverage is not None else [])
        if not date_range
        or (e.coverage.start <= date_range[1] and date_range[0] <= e.coverage.end)
    ]
    # A statement without rows still speaks for its period.
    covered = [(e.coverage.start, e.coverage.end) for e in adopted]

    # Extra reaches as far as the statements' periods; the ledger also loads
    # back to rows traded before their period, which still need to match.
    extra_window = date_range
    if not date_range and (transactions or covered):
        tolerance = timedelta(days=config.defaults.date_tolerance)
        periods = [t.statement_period for t in transactions if t.statement_period]
        periods += covered
        spans = [t.statement_period or (t.date, t.date) for t in transactions] + covered
        extra_window = (
            min(start for start, _ in spans) - tolerance,
            max(end for _, end in spans) + tolerance,
        )
        days = [t.date for t in transactions] + [day for p in periods for day in p]
        date_range = (min(days) - tolerance, max(days) + tolerance)

    if date_range:
        transactions = [
            t for t in transactions if date_range[0] <= t.date <= date_range[1]
        ]

    # A printed balance belongs to the row the statement lists it on, so the
    # balance directives read the rows before a hook merges or drops any.
    balance_rows = [
        t for t in transactions if config.get_provider_config(t.provider).balance
    ]
    transactions = _apply_pre_reconcile_hooks(transactions, context, pset)

    sole_accounts = _sole_accounts(transactions, pset, config)
    transactions = _carry_sole_card_key(transactions, config, sole_accounts)

    transactions = _apply_provider_output_config(transactions, config)

    preset_rules = _collect_preset_rules(transactions, pset)

    transactions = _apply_negate_rules(transactions, preset_rules)

    transactions = _deduplicate_cross_statements(transactions, config, sole_accounts)

    transactions = _set_target_accounts(
        transactions, config, preset_rules, sole_accounts
    )

    scopes = _coverage_scopes(transactions, pset, adopted)
    covered_groups = _collect_covered_groups(scopes, config)
    covered_accounts = sorted(set().union(*covered_groups))
    covered_ranges = _collect_covered_ranges(scopes, config)
    if extra_window is not None:
        covered_ranges = _bound_range_less_accounts(
            covered_accounts, covered_ranges, extra_window
        )

    sieve = load_ledger(
        ledger_path,
        account_filter=account_filter,
        date_range=date_range,
        date_tolerance=config.defaults.date_tolerance,
        rebate_account_prefixes=config.rebate_account_prefixes(),
    )
    context.ledger_directives = sieve.directives

    result = reconcile(
        transactions,
        sieve,
        config=config,
        preset_rules=preset_rules,
        covered_accounts=covered_accounts,
        covered_ranges=covered_ranges,
        covered_groups=covered_groups,
        providers={p.provider_id: p for p in pset.providers},
    )
    result.coverage = coverage
    result.dropped_rows = [*parse_drops, *result.dropped_rows]
    result.unreported_providers = unreported_providers

    if output_path:
        source_info = ", ".join(p.name for p in statement_paths)
        content = generate_output(result, source_info=source_info, config=config)

        for provider in pset.providers:
            content = provider.post_output(content, result, context)

        # context.date_range is the caller's range; date_range may by now be
        # the window inferred from the rows.
        content += _generate_balance_directives(
            _set_target_accounts(balance_rows, config, preset_rules, sole_accounts),
            config,
            context.date_range,
        )

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(content)

        # config=True reads the project's .beanfmt.toml; set fields override it.
        if config.format and config.format.enabled:
            import beanfmt

            content = beanfmt.format_file(  # type: ignore[attr-defined]
                str(output_path), config=True, **config.format.to_beanfmt_kwargs()
            )
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(content)

    return result


def _stamp_row_order(pset: ProviderSet, parsed: dict[Path, list[Transaction]]) -> None:
    """
    Record each row's place in the run: file order, then the parse order.

    parse() lists a file's rows in booking order, so this decides which of
    the rows booked at one moment comes last in the balance column, however
    the steps after parsing regroup the rows.
    """
    for file_index, (path, _) in enumerate(pset.files):
        for row_index, txn in enumerate(parsed[path]):
            txn.metadata[ROW_SEQ] = (file_index, row_index)


def _select_coverage(
    pset: ProviderSet, parsed: dict[Path, list[Transaction]], config: Config
) -> CoverageSelection:
    """Adopt one statement file per provider, account and overlapping period."""
    entries: list[CoverageEntry] = []
    for path, provider in pset.files:
        ranks = {kind: i for i, kind in enumerate(provider.coverage_priority)}
        provider_config = config.get_provider_config(provider.provider_id)
        entries.extend(
            CoverageEntry(
                provider_id=provider.provider_id,
                path=path,
                coverage=coverage,
                rank=ranks.get(coverage.source, len(ranks)),
            )
            for coverage in provider.coverage(path, parsed[path])
            if provider_config.keeps_key(coverage.account)
        )
    return select(entries)


def _apply_pre_reconcile_hooks(
    transactions: list[Transaction],
    context: ReconcileContext,
    pset: ProviderSet,
) -> list[Transaction]:
    """
    Apply each provider's pre_reconcile hook to its own transactions.

    The hooked batches are concatenated, so in auto-detect mode the result is
    ordered by provider rather than by statement file.
    """
    return [
        txn
        for provider, batch in pset.group(transactions)
        for txn in provider.pre_reconcile(batch, context)
    ]


def _apply_provider_output_config(
    transactions: list[Transaction],
    config: Config,
) -> list[Transaction]:
    """
    Copy the provider's ``fee_account``, ``posting_metadata`` and
    ``output_metadata`` (appended to the global list) into each row's internal
    metadata, where BeancountWriter reads them.
    """
    result = []
    for txn in transactions:
        provider_config = config.get_provider_config(txn.provider)

        if txn.fee and provider_config.fee_account:
            txn.metadata[FEE_ACCOUNT] = provider_config.fee_account

        if provider_config.posting_metadata:
            txn.metadata[POSTING_METADATA] = provider_config.posting_metadata

        if provider_config.output_metadata:
            global_meta = config.defaults.output_metadata or []
            merged = list(global_meta) + [
                m for m in provider_config.output_metadata if m not in global_meta
            ]
            txn.metadata[OUTPUT_METADATA] = merged

        result.append(txn)

    return result


def _collect_preset_rules(
    transactions: list[Transaction],
    pset: ProviderSet,
) -> list[PresetRule]:
    return [
        rule
        for provider, _batch in pset.group(transactions)
        for rule in provider.get_preset_rules()
    ]


def _apply_negate_rules(
    transactions: list[Transaction],
    preset_rules: list[PresetRule],
) -> list[Transaction]:
    """
    Make the rows a ``negate`` preset rule matches inflows.

    The sign decides which postings a row can match, so this runs before
    matching. A row the parser already made negative (an Alipay ``收入`` row)
    stays negative, and RulesEngine applies the same rule again to the
    missing rows without changing them.
    """
    negate_rules = [r for r in preset_rules if r.action.negate]
    if not negate_rules:
        return transactions

    for rule in negate_rules:
        rule.compile_patterns()

    result = []
    for txn in transactions:
        for rule in negate_rules:
            if rule.matches(txn):
                txn = txn.model_copy(update={"amount": -abs(txn.amount)})
                break
        result.append(txn)

    return result


def _sole_accounts(
    transactions: list[Transaction],
    pset: ProviderSet,
    config: Config,
) -> dict[str, str]:
    """Map each provider whose unkeyed rows share an account to that account."""
    result: dict[str, str] = {}
    for provider, batch in pset.group(transactions):
        if not provider.unkeyed_rows_share_account:
            continue
        if account := provider.sole_account(config):
            result[provider.provider_id] = account
            continue
        accounts = config.get_provider_config(provider.provider_id).accounts
        distinct = len(set(accounts.values()))
        if distinct < 2:
            continue
        unkeyed = Counter(txn.source_file for txn in batch if not txn.card_last4)
        for path, count in unkeyed.items():
            logger.warning(
                "%d %s rows in %s carry no card and %d accounts are "
                "configured; map every key to one account to assign them.",
                count,
                provider.provider_id,
                path,
                distinct,
            )
    return result


def _carry_sole_card_key(
    transactions: list[Transaction],
    config: Config,
    sole_accounts: dict[str, str],
) -> list[Transaction]:
    """
    Give unkeyed rows the sole key as card_last4 when it is a card suffix.

    A single four-digit key names the card, so rules, the card check in Sieve
    and the output see the rows as if the statement printed it. Any other key,
    such as "default", is only a label, and with several keys the row belongs
    to the account rather than to any one card, so neither reaches them.
    """
    card_keys: dict[str, str] = {}
    for provider_id in sole_accounts:
        keys = list(config.get_provider_config(provider_id).accounts)
        if len(keys) == 1 and is_card_key(keys[0]):
            card_keys[provider_id] = keys[0]
    return [
        txn.model_copy(update={"card_last4": card_keys[txn.provider]})
        if not txn.card_last4 and txn.provider in card_keys
        else txn
        for txn in transactions
    ]


def _provider_account(
    txn: Transaction, config: Config, sole_accounts: dict[str, str]
) -> str | None:
    """Return the account the row's own statement places it on, if any."""
    if txn.card_last4:
        return config.get_provider_config(txn.provider).accounts.get(txn.card_last4)
    return sole_accounts.get(txn.provider)


def _filter_provider_cards(
    transactions: list[Transaction],
    config: Config,
) -> list[Transaction]:
    """Drop statement rows outside each provider's card_filter.

    Filtering happens before coverage selection and matching, so a dropped row
    produces no Missing entry, never constrains which ledger account another
    row may match, and does not pull filtered-out cards into Extra.
    """
    return [
        txn
        for txn in transactions
        if config.get_provider_config(txn.provider).keeps_card(txn.card_last4)
    ]


def _set_target_accounts(
    transactions: list[Transaction],
    config: Config,
    preset_rules: list[PresetRule] | None = None,
    sole_accounts: dict[str, str] | None = None,
) -> list[Transaction]:
    """
    Give each row without an account the one ledger account it may match,
    taken from the first source that names one:

    1. A matching preset rule's ``account_keyword``, resolved against
       ``account_mappings``.
    2. The account the row's own statement places it on
       (``_provider_account``), else its ``method`` as a key of the provider's
       ``accounts``.
    3. Its ``method`` resolved against ``account_mappings``.
    """
    preset_rules = preset_rules or []
    sole_accounts = sole_accounts or {}
    result = []

    for txn in transactions:
        if txn.account:
            result.append(txn)
            continue

        for preset in preset_rules:
            if preset.matches(txn) and preset.action.account_keyword:
                account = resolve_by_keyword_regex(
                    config.account_mappings, preset.action.account_keyword
                )
                if account:
                    txn = txn.model_copy(
                        update={
                            "account": account,
                            "metadata": {
                                **txn.metadata,
                                MATCHED_PRESET_RULE: preset.rule_id,
                            },
                        }
                    )
                    break

        if txn.account:
            result.append(txn)
            continue

        provider_config = config.get_provider_config(txn.provider)

        if account := _provider_account(txn, config, sole_accounts):
            txn = txn.model_copy(update={"account": account})
        elif (
            method := txn.metadata.get("method")
        ) and method in provider_config.accounts:
            txn = txn.model_copy(update={"account": provider_config.accounts[method]})

        if not txn.account:
            method = txn.metadata.get("method", "")
            if method:
                mapping = resolve_by_method(config.account_mappings, method)
                if mapping:
                    txn = txn.model_copy(update={"account": mapping.account})

        result.append(txn)

    return result


def _deduplicate_cross_statements(
    transactions: list[Transaction],
    config: Config,
    sole_accounts: dict[str, str] | None = None,
) -> list[Transaction]:
    """
    Drop the indirect copy of a payment two statements both list.

    A payment through Alipay with a bank card appears in the bank statement
    (direct: ``_provider_account`` places it) and in the Alipay statement
    (indirect: only its ``method``, such as "XX银行储蓄卡(1234)", names the
    card). Each indirect row pairs with at most one unused direct row on the
    same target account and date, within 5 minutes when both carry a time:
    first at the same absolute amount, then, for a rebate top-up row left
    unpaired, the largest direct row of smaller amount. The members of an
    eligible group (``core/match_groups.py``) pair together: each on its own
    direct row, or all on one direct row of their sum. Paired indirect rows
    are dropped; 1:1 pairing keeps genuine same-day same-amount payments.
    """
    if len(transactions) <= 1:
        return transactions
    sole_accounts = sole_accounts or {}

    direct_records: list[Transaction] = []
    indirect_records: list[Transaction] = []

    for txn in transactions:
        priority = _get_dedup_priority(txn, config, sole_accounts)
        if priority >= 100:
            direct_records.append(txn)
        elif priority <= 10:
            indirect_records.append(txn)
        else:
            # A row with neither is kept like a direct one.
            direct_records.append(txn)

    accounts = {
        id(t): _resolve_target_account(t, config, sole_accounts)
        for t in (*direct_records, *indirect_records)
    }
    used_direct: set[int] = set()
    paired_indirect: set[int] = set()

    def pairable(indirect: Transaction, direct: Transaction) -> bool:
        if id(direct) in used_direct:
            return False
        if accounts[id(direct)] != accounts[id(indirect)]:
            return False
        if indirect.date != direct.date:
            return False
        t1, t2 = indirect.tx_datetime, direct.tx_datetime
        return t1 is None or t2 is None or abs(t1 - t2) <= timedelta(minutes=5)

    def pair_exact(indirect: Transaction) -> Transaction | None:
        for direct in direct_records:
            if pairable(indirect, direct) and abs(indirect.amount) == abs(
                direct.amount
            ):
                return direct
        return None

    groups = eligible_groups(indirect_records, lambda t: accounts[id(t)])
    grouped = {i for group in groups for i in group}

    for i, indirect in enumerate(indirect_records):
        if i not in grouped and (direct := pair_exact(indirect)) is not None:
            used_direct.add(id(direct))
            paired_indirect.add(id(indirect))

    # A group's bank debit may be one row per item or one row at the sum, as
    # in Sieve.match: each member on its own direct row, else all members on
    # one row of the sum, else whatever members pair on their own.
    for group in groups:
        members = [indirect_records[i] for i in group]
        taken: list[Transaction] = []
        for member in members:
            direct = pair_exact(member)
            if direct is None:
                break
            taken.append(direct)
            used_direct.add(id(direct))
        if len(taken) == len(members):
            paired_indirect.update(id(m) for m in members)
            continue
        used_direct.difference_update(id(d) for d in taken)
        total = group_sum(members)
        accounts[id(total)] = accounts[id(members[0])]
        if (direct := pair_exact(total)) is not None:
            used_direct.add(id(direct))
            paired_indirect.update(id(m) for m in members)
            continue
        for member in members:
            if (direct := pair_exact(member)) is not None:
                used_direct.add(id(direct))
                paired_indirect.add(id(member))

    # A rebate-funded repayment reports the gross amount while the bank debits
    # only the net, and the ledger has a single funding posting for both rows to
    # compete for. Pairing runs after every exact pair is taken so a gross row
    # never claims a direct row that an equal-amount indirect row owns, and the
    # largest smaller row is the closest net candidate.
    for indirect in indirect_records:
        if id(indirect) in paired_indirect or not indirect.metadata.get(
            REBATE_TOPUP_MATCH
        ):
            continue
        best: Transaction | None = None
        for direct in direct_records:
            if (
                pairable(indirect, direct)
                and 0 < direct.amount < indirect.amount
                and (best is None or direct.amount > best.amount)
            ):
                best = direct
        if best is not None:
            used_direct.add(id(best))
            paired_indirect.add(id(indirect))

    result = [i for i in indirect_records if id(i) not in paired_indirect]

    result.extend(direct_records)

    return result


def _resolve_target_account(
    txn: Transaction, config: Config, sole_accounts: dict[str, str]
) -> str | None:
    """
    The account dedup pairs on: the one the row's statement places it on,
    else its ``method`` in ``account_mappings``, else its card_last4 in any
    provider's ``accounts``.
    """
    if account := _provider_account(txn, config, sole_accounts):
        return account

    method = txn.metadata.get("method", "")
    if method:
        mapping = resolve_by_method(config.account_mappings, method)
        if mapping:
            return mapping.account

    if txn.card_last4:
        for pconfig in config.providers.values():
            if txn.card_last4 in pconfig.accounts:
                return pconfig.accounts[txn.card_last4]

    return None


def _get_dedup_priority(
    txn: Transaction, config: Config, sole_accounts: dict[str, str]
) -> int:
    """
    100 for a direct row (its own statement places it on an account), 10 for
    an indirect one (only a ``method`` names the account), 50 otherwise.
    """
    if _provider_account(txn, config, sole_accounts):
        return 100

    method = txn.metadata.get("method", "")
    if method:
        return 10

    return 50


_Scope = tuple[BaseProvider, list[Transaction], list[Coverage]]


def _coverage_scopes(
    transactions: list[Transaction],
    pset: ProviderSet,
    adopted: list[CoverageEntry],
) -> list[_Scope]:
    """
    Pair each provider with its rows and the coverages adopted for its files.

    A provider whose adopted statements list no rows still takes part: its
    coverages alone say which accounts and periods it speaks for.
    """
    coverages: dict[str, list[Coverage]] = defaultdict(list)
    for entry in adopted:
        coverages[entry.provider_id].append(entry.coverage)
    groups = pset.group(transactions)
    seen = {provider.provider_id for provider, _ in groups}
    return [
        (provider, batch, coverages.get(provider.provider_id, []))
        for provider, batch in groups
    ] + [
        (provider, [], coverages[provider.provider_id])
        for provider in pset.providers
        if provider.provider_id in coverages and provider.provider_id not in seen
    ]


def _collect_covered_groups(
    scopes: list[_Scope],
    config: Config,
) -> list[set[str]]:
    """
    Collect the account groups whose offsetting postings one statement row can
    account for.

    A statement-wide provider (payment platform, household bank) reports a
    transfer between two of its accounts as one row, so all its accounts form
    one group. A per-card provider tracks each card independently, so each
    account must show its own statement row and stands alone.
    """
    groups: list[set[str]] = []
    for provider, batch, coverages in scopes:
        accounts = provider.get_covered_accounts(batch, config, coverages)
        if provider.per_card_statement:
            groups.extend({account} for account in accounts)
        elif accounts:
            groups.append(set(accounts))
    return groups


def _collect_covered_ranges(
    scopes: list[_Scope],
    config: Config,
) -> dict[str, list[tuple[date, date]]] | None:
    """Every provider's covered ranges per account; None when no provider
    reports any."""
    all_ranges: dict[str, list[tuple[date, date]]] = defaultdict(list)
    has_ranges = False

    for provider, batch, coverages in scopes:
        ranges = provider.get_covered_ranges(batch, config, coverages)
        if ranges is not None:
            has_ranges = True
            for account, periods in ranges.items():
                all_ranges[account].extend(periods)

    return dict(all_ranges) if has_ranges else None


def _bound_range_less_accounts(
    covered_accounts: list[str],
    covered_ranges: dict[str, list[tuple[date, date]]] | None,
    window: tuple[date, date],
) -> dict[str, list[tuple[date, date]]] | None:
    """Bound Extra on every covered account without a range by the window."""
    ranges = dict(covered_ranges or {})
    for account in covered_accounts:
        ranges.setdefault(account, [window])
    return ranges or None


logger = logging.getLogger(__name__)


def _generate_balance_directives(
    transactions: list[Transaction],
    config: Config,
    date_range: tuple[date, date] | None = None,
) -> str:
    """
    Balance directives for providers configured with ``balance: true``.

    Per provider, account and balance currency, the ``balance`` metadata of
    the last row in booking order is asserted the day after its statement
    period ends, or after its booking date when it has no period. An explicit
    ``date_range`` has dropped the rows traded after it, so the directive is
    dated no later than the day after the range's end, or after the row's
    booking date when that is later.
    """
    # A row billed in a foreign currency still reports the account's balance
    # in balance_currency, so it belongs with that currency's rows.
    account_txns: dict[tuple[str, str, str], list[Transaction]] = defaultdict(list)
    for txn in transactions:
        if txn.account and txn.provider:
            provider_config = config.get_provider_config(txn.provider)
            if provider_config.balance:
                currency = txn.metadata.get("balance_currency", txn.currency)
                account_txns[(txn.provider, txn.account, currency)].append(txn)

    if not account_txns:
        return ""

    lines: list[str] = []
    for (_provider_id, account, currency), txns in sorted(account_txns.items()):
        # The balance column runs in booking order; rows booked at the same
        # moment follow the order their statement lists them in.
        txns.sort(
            key=lambda t: (
                t.booked_date,
                t.time or time.min,
                _row_seq(t),
            )
        )
        last_txn = txns[-1]

        balance = last_txn.metadata.get("balance")
        if balance is None or balance == "":
            continue

        try:
            balance_amount = Decimal(str(balance).replace(",", "").strip())
        except (ValueError, InvalidOperation):
            logger.warning("Cannot parse balance '%s' for account %s", balance, account)
            continue

        # Without a statement period, the day after the last booking: no row is
        # booked before it trades, so every row's trade date falls before it.
        if last_txn.statement_period:
            balance_date = last_txn.statement_period[1] + timedelta(days=1)
        else:
            balance_date = last_txn.booked_date + timedelta(days=1)
        if date_range:
            balance_date = min(
                balance_date,
                max(date_range[1], last_txn.booked_date) + timedelta(days=1),
            )

        lines.append(
            BeancountWriter.format_balance(
                balance_date, account, balance_amount, currency
            )
        )

    if not lines:
        return ""

    return "\n" + "\n".join(lines) + "\n"


__all__ = [
    "parse_statement",
    "parse_statements",
    "parse_with_report",
    "load_ledger",
    "reconcile",
    "generate_output",
    "full_reconcile",
    "load_config",
    "list_providers",
    "get_provider",
    "auto_detect_provider",
    "Transaction",
    "DropReason",
    "DroppedRow",
    "StrictDropError",
    "ParseResult",
    "MatchResult",
    "ReconcileResult",
    "ReconcileContext",
    "Config",
]
