"""Sieve engine for matching and deduplication."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core.amount import Amount
from beancount.core.convert import get_weight
from beancount.core.data import Directive, Posting, TxnPosting
from beancount.core.data import Transaction as BeanTransaction

from .match_groups import eligible_groups, group_sum
from .metadata_keys import REBATE_TOPUP_MATCH
from .types import MatchDiagnostic, MatchResult, MetaDiagnostic, Transaction


@dataclass
class SieveConfig:
    date_tolerance: int = 2  # days
    amount_tolerance: Decimal = Decimal("0.01")
    # Accounts whose postings count as rebate income in the gross-amount match;
    # see _is_rebate_account for how each entry is read.
    rebate_account_prefixes: tuple[str, ...] = ("Income:Rebate:",)


class Sieve:
    """Matches statement rows against ledger postings within the date and
    amount tolerances of its SieveConfig."""

    def __init__(self, config: SieveConfig | None = None):
        self.config = config or SieveConfig()
        self._ledger_entries: list[TxnPosting] = []
        # Every directive the ledger loaded, before any account or date filter.
        self.directives: list[Directive] = []
        self._ledger_index: dict[tuple, list[TxnPosting]] = {}
        self._rebate_index: dict[tuple, list[TxnPosting]] = {}
        self._postings_by_txn: dict[int, list[TxnPosting]] = {}
        self._order_id_index: dict[object, list[TxnPosting]] = {}
        self._rebate_sums: dict[int, dict[str, Decimal]] = {}

    def load_ledger(
        self,
        path: Path,
        account_filter: str | None = None,
        date_range: tuple[date, date] | None = None,
    ) -> None:
        """
        A directory loads its main.bean, else its first *.bean.

        ``account_filter`` (an account prefix) and ``date_range`` bound the
        postings matching sees; ``directives`` keeps every loaded entry.
        """
        if path.is_dir():
            main_file = path / "main.bean"
            if not main_file.exists():
                bean_files = list(path.glob("*.bean"))
                if not bean_files:
                    raise ValueError(f"No .bean files found in {path}")
                main_file = bean_files[0]
            path = main_file

        entries, errors, options = loader.load_file(str(path))

        if errors:
            for error in errors[:5]:
                print(f"Warning: {error}")

        self.directives = entries
        self._process_entries(entries, account_filter, date_range)

    def _process_entries(
        self,
        entries: list[Directive],
        account_filter: str | None,
        date_range: tuple[date, date] | None,
    ) -> None:
        self._ledger_entries = []
        self._ledger_index = {}
        self._rebate_index = {}
        self._postings_by_txn = {}
        self._order_id_index = {}
        self._rebate_sums = {}

        for entry in entries:
            if not isinstance(entry, BeanTransaction):
                continue

            # Beancount generates flag-P entries for `pad`; no statement row
            # stands for them.
            if entry.flag == "P":
                continue

            if date_range and (
                entry.date < date_range[0] or entry.date > date_range[1]
            ):
                continue

            rebate_sums = {
                currency: total
                for currency, total in _rebate_sums(
                    entry, self.config.rebate_account_prefixes
                ).items()
                if total > 0
            }
            if rebate_sums:
                self._rebate_sums[id(entry)] = rebate_sums

            for posting in entry.postings:
                if account_filter and not posting.account.startswith(account_filter):
                    continue

                # Statements report cash flow, which posts to balance-sheet
                # accounts.
                if not (
                    posting.account.startswith("Assets:")
                    or posting.account.startswith("Liabilities:")
                ):
                    continue

                txn_posting = TxnPosting(entry, posting)
                self._ledger_entries.append(txn_posting)
                self._postings_by_txn.setdefault(id(entry), []).append(txn_posting)
                order_id = entry.meta.get("order_id")
                if order_id is not None:
                    self._order_id_index.setdefault(order_id, []).append(txn_posting)

                if posting.units and posting.units.number is not None:
                    key = (entry.date, abs(posting.units.number))
                    if key not in self._ledger_index:
                        self._ledger_index[key] = []
                    self._ledger_index[key].append(txn_posting)

                    # A priced posting is also indexed at its total price
                    # (`-14 USD @@ 98 CNY` under 98), for a statement that
                    # bills in the price currency.
                    if posting.price and posting.price.number is not None:
                        total_cost = abs(posting.units.number * posting.price.number)
                        cost_key = (entry.date, total_cost.quantize(Decimal("0.01")))
                        if cost_key not in self._ledger_index:
                            self._ledger_index[cost_key] = []
                        self._ledger_index[cost_key].append(txn_posting)

                    # A statement row that reports the gross amount of a
                    # rebate-funded payment finds the funding posting under the sum.
                    rebate = rebate_sums.get(posting.units.currency)
                    if rebate:
                        gross_key = (entry.date, abs(posting.units.number) + rebate)
                        self._rebate_index.setdefault(gross_key, []).append(txn_posting)

    def match(
        self,
        transactions: Iterable[Transaction],
        covered_accounts: list[str] | None = None,
        covered_ranges: dict[str, list[tuple[date, date]]] | None = None,
        covered_groups: list[set[str]] | None = None,
        meta_check: bool = True,
        ambiguous_check: bool = True,
    ) -> MatchResult:
        """
        Pair each statement row with at most one ledger posting.

        With ``meta_check``, card_last4 never blocks a match: a missing or
        different ledger value is reported as a MetaDiagnostic. Without it, a
        different card_last4 rejects the posting.

        Extra holds the unmatched postings, limited to ``covered_accounts``
        when given, and for an account listed in ``covered_ranges`` to those
        dated inside its ranges. ``covered_groups`` are the account sets one
        statement speaks for as a whole: an unmatched posting that offsets a
        matched sibling in its group is exempt (``_settled_offsetting_postings``).
        None makes ``covered_accounts`` the single group, or every account
        when that is None too.

        With ``ambiguous_check``, a row without a target account whose match
        had viable candidates in other ledger transactions yields a
        MatchDiagnostic.

        The rows of an eligible group (``core/match_groups.py``) match one
        posting each when every one finds its own, else together one posting
        at their sum, which they then share in ``matched``.
        """
        transactions = list(transactions)
        matched: list[tuple[Transaction, TxnPosting]] = []
        missing: list[Transaction] = []
        diagnostics: list[MetaDiagnostic] = []
        match_diagnostics: list[MatchDiagnostic] = []
        used_ledger_entries: set[int] = set()

        found: list[tuple[TxnPosting | None, int]] = [(None, 0)] * len(transactions)
        groups = eligible_groups(transactions, lambda t: t.account)
        grouped = {i for group in groups for i in group}

        def find(i: int, by_cost: bool) -> None:
            match, n_others = self._find_match(
                transactions[i],
                used_ledger_entries,
                meta_check=meta_check,
                ambiguous_check=ambiguous_check,
                by_cost=by_cost,
            )
            found[i] = (match, n_others)
            if match:
                used_ledger_entries.add(id(match))

        # An order id is the strongest evidence, so group members claim their
        # order postings before any row competes on amount.
        hit_by_order_id = [
            self._match_group_order_ids(
                [transactions[i] for i in group],
                group,
                found,
                used_ledger_entries,
            )
            for group in groups
        ]

        # A rebate top-up row can also fall back to the rebate sums, so it
        # picks after every exact-only row has taken its posting; the results
        # are reported in statement order regardless.
        order = sorted(
            range(len(transactions)),
            key=lambda i: _has_gross_fallback(transactions[i]),
        )
        for i in order:
            if i not in grouped and not _has_gross_fallback(transactions[i]):
                find(i, by_cost=False)

        # A group goes after the ordinary rows: a posting at one member's
        # amount may belong to an unrelated row, while a posting at the
        # group's sum belongs to nobody else.
        for group, order_id_hit in zip(groups, hit_by_order_id, strict=True):
            remaining = [i for i in group if found[i][0] is None]
            if not remaining:
                continue
            if self._match_group_per_row(
                transactions,
                remaining,
                found,
                used_ledger_entries,
                meta_check=meta_check,
                ambiguous_check=ambiguous_check,
            ):
                continue
            if not order_id_hit:
                members = [transactions[i] for i in group]
                match, n_others = self._find_match(
                    group_sum(members),
                    used_ledger_entries,
                    meta_check=meta_check,
                    ambiguous_check=ambiguous_check,
                )
                if match:
                    used_ledger_entries.add(id(match))
                    for k, i in enumerate(group):
                        found[i] = (match, n_others if k == 0 else 0)
                    continue
            for i in remaining:
                find(i, by_cost=False)

        for i in order:
            if i not in grouped and _has_gross_fallback(transactions[i]):
                find(i, by_cost=False)

        # Matching a priced posting by its cost is a fallback for statements
        # that cannot show the units currency. It runs once every row had its
        # chance at a units match, so an exchange posting's cost never takes the
        # posting a same-sized payment in the price currency was booked to.
        for i in order:
            if found[i][0] is None:
                find(i, by_cost=True)

        # Members of a group matched at its sum share one posting, which is
        # diagnosed and settles its siblings once.
        reported: set[int] = set()
        for txn, (match, n_others) in zip(transactions, found, strict=True):
            if not match:
                missing.append(txn)
                continue
            matched.append((txn, match))
            if id(match) in reported:
                continue
            reported.add(id(match))
            if meta_check:
                diag = self._diagnose_meta(txn, match)
                if diag is not None:
                    diagnostics.append(diag)
            if n_others:
                match_diagnostics.append(self._diagnose_ambiguous(txn, match, n_others))
            # Only an order_id match leaves the row's account: _is_match
            # rejects postings on any other.
            if txn.account and match.posting.account != txn.account:
                match_diagnostics.append(self._diagnose_other_account(txn, match))

        exempt = self._settled_offsetting_postings(
            list({id(entry): entry for _, entry in matched}.values()),
            used_ledger_entries,
            covered_accounts,
            covered_groups,
        )

        extra = []
        for entry in self._ledger_entries:
            if id(entry) in used_ledger_entries or id(entry) in exempt:
                continue
            if (
                covered_accounts is not None
                and entry.posting.account not in covered_accounts
            ):
                continue
            if covered_ranges is not None:
                account = entry.posting.account
                entry_date = entry.txn.date
                if account in covered_ranges and not self._in_covered_range(
                    account, entry_date, covered_ranges
                ):
                    continue
            extra.append(entry)

        return MatchResult(
            matched=matched,
            missing=missing,
            extra=extra,
            meta_diagnostics=diagnostics,
            match_diagnostics=match_diagnostics,
        )

    def _settled_offsetting_postings(
        self,
        matched: list[TxnPosting],
        used: set[int],
        covered_accounts: list[str] | None,
        covered_groups: list[set[str]] | None,
    ) -> set[int]:
        """Return ids of unmatched postings settled by a matched sibling posting.

        A transfer between two accounts of one statement-wide provider shows up
        as a single statement row, which consumes one posting; that same row
        also accounts for the offsetting posting. One row settles one two-sided
        transfer, so each matched posting pairs with at most one offsetting
        posting. The two postings of a currency exchange or a `{}` lot trade
        offset each other in the price or cost currency, and a fee or rebate
        booked beside such a conversion closes the gap between them.
        """
        if covered_groups is None and covered_accounts is not None:
            covered_groups = [set(covered_accounts)]

        def same_group(a: str, b: str) -> bool:
            if covered_groups is None:
                return True
            return any(a in group and b in group for group in covered_groups)

        tolerance = self.config.amount_tolerance

        def offsets(
            matched_amounts: dict[str, Decimal],
            sibling: dict[str, Decimal],
            charges: dict[str, Decimal],
        ) -> bool:
            for currency in matched_amounts.keys() & sibling.keys():
                # Opposite signs keep a split payment's second funding posting out:
                # its transaction balances through the expense just as well.
                if matched_amounts[currency] * sibling[currency] >= 0:
                    continue
                net = matched_amounts[currency] + sibling[currency]
                charge = charges.get(currency, Decimal(0))
                if abs(net) <= tolerance or abs(net + charge) <= tolerance:
                    return True
            return False

        exempt: set[int] = set()
        for item in matched:
            matched_amounts = _amounts_by_currency(item.posting)
            if not matched_amounts:
                continue
            charges = _income_statement_sums(item.txn)
            matched_currency = _balance_key(item.posting)[1]
            for sibling in self._postings_by_txn[id(item.txn)]:
                posting = sibling.posting
                # Only a conversion tells a fee or rebate apart: between two
                # postings of one currency an expense of any size balances the
                # transaction, purchase or fee alike.
                converts = _balance_key(posting)[1] != matched_currency
                if (
                    id(sibling) in used
                    or id(sibling) in exempt
                    or _balance_key(posting) == _balance_key(item.posting)
                    or not same_group(posting.account, item.posting.account)
                    or not offsets(
                        matched_amounts,
                        _amounts_by_currency(posting),
                        charges if converts else {},
                    )
                ):
                    continue
                exempt.add(id(sibling))
                break
        return exempt

    def _in_covered_range(
        self,
        account: str,
        entry_date: date,
        covered_ranges: dict[str, list[tuple[date, date]]],
    ) -> bool:
        if account not in covered_ranges:
            return False
        return any(start <= entry_date <= end for start, end in covered_ranges[account])

    def _order_id_match(self, txn: Transaction, used: set[int]) -> TxnPosting | None:
        if not txn.order_id:
            return None
        linked = self._order_id_index.get(txn.order_id, [])
        # A transfer or conversion carries one order id on a posting per
        # account and currency, and the row settles the one on its own
        # account. An order with no posting there was booked elsewhere.
        own = [entry for entry in linked if entry.posting.account == txn.account]
        unused = [entry for entry in own or linked if id(entry) not in used]
        if not unused:
            return None
        return min(unused, key=lambda entry: _currency_rank(txn, entry))

    def _match_group_order_ids(
        self,
        members: list[Transaction],
        indices: list[int],
        found: list[tuple[TxnPosting | None, int]],
        used: set[int],
    ) -> bool:
        """Give each member its unused order-id posting; True when any got one.

        A posting at the group's sum, rather than at its own member's amount,
        books the whole payment under that member's order id, so every member
        still unmatched shares it.
        """
        total = group_sum(members)
        hits: list[tuple[Transaction, TxnPosting]] = []
        for txn, i in zip(members, indices, strict=True):
            entry = self._order_id_match(txn, used)
            if entry is not None:
                found[i] = (entry, 0)
                used.add(id(entry))
                hits.append((txn, entry))
        for txn, entry in hits:
            units = entry.posting.units
            if units is None or not isinstance(units.number, Decimal):
                continue
            if self._amount_matches(
                total, units.number, units.currency, None
            ) and not self._amount_matches(txn, units.number, units.currency, None):
                for i in indices:
                    if found[i][0] is None:
                        found[i] = (entry, 0)
                break
        return bool(hits)

    def _match_group_per_row(
        self,
        transactions: list[Transaction],
        indices: list[int],
        found: list[tuple[TxnPosting | None, int]],
        used: set[int],
        meta_check: bool,
        ambiguous_check: bool,
    ) -> bool:
        """Match every listed member to a distinct posting at its own amount,
        or none of them; True when all matched."""
        taken = set(used)
        picks: list[tuple[int, TxnPosting, int]] = []
        for i in indices:
            chosen, n_others = self._pick(
                transactions[i], taken, meta_check, ambiguous_check, gross=False
            )
            if chosen is None:
                return False
            taken.add(id(chosen))
            picks.append((i, chosen, n_others))
        for i, chosen, n_others in picks:
            found[i] = (chosen, n_others)
            used.add(id(chosen))
        return True

    def _find_match(
        self,
        txn: Transaction,
        used: set[int],
        meta_check: bool = True,
        ambiguous_check: bool = True,
        by_cost: bool = False,
    ) -> tuple[TxnPosting | None, int]:
        """Find a matching ledger entry for the given transaction.

        Returns the chosen match (or None) and the number of other viable
        candidates belonging to *different* ledger transactions. A non-zero
        count means the greedy pick was ambiguous.

        Ambiguity is only reported when the transaction has no target account
        (nothing to disambiguate with). When it is constrained to an account,
        multiple same-amount postings on that account pair up 1:1 and the pick
        is harmless, so the first match short-circuits and the count is 0.
        """
        # order_id is a strong key, so its match is never reported as
        # ambiguous.
        if (entry := self._order_id_match(txn, used)) is not None:
            return entry, 0

        # A flagged gross row tries the rebate sums only after every exact
        # candidate failed: an exact posting is the stronger evidence, and the
        # same-amount statement row it would otherwise steal has no fallback.
        tiers = (False, True) if _has_gross_fallback(txn) else (False,)
        for gross in tiers:
            chosen, n_others = self._pick(
                txn, used, meta_check, ambiguous_check, gross=gross, by_cost=by_cost
            )
            if chosen is not None:
                return chosen, n_others
        return None, 0

    def _pick(
        self,
        txn: Transaction,
        used: set[int],
        meta_check: bool,
        ambiguous_check: bool,
        gross: bool,
        by_cost: bool = False,
    ) -> tuple[TxnPosting | None, int]:
        candidates = (
            candidate
            for candidate in self._get_candidates(txn, gross=gross)
            if id(candidate) not in used
            and self._is_match(
                txn, candidate, meta_check=meta_check, gross=gross, by_cost=by_cost
            )
        )
        # Only scan all candidates to detect ambiguity for unconstrained
        # transactions; otherwise stop at the first match.
        if not (ambiguous_check and txn.account is None):
            return next(candidates, None), 0

        viable = list(candidates)
        if not viable:
            return None, 0

        chosen = viable[0]
        # Only count candidates from a different ledger transaction as
        # ambiguous; multiple postings of the same entry are not a conflict.
        n_others = sum(1 for c in viable[1:] if c.txn is not chosen.txn)
        return chosen, n_others

    def _get_candidates(
        self, txn: Transaction, gross: bool = False
    ) -> list[TxnPosting]:
        index = self._rebate_index if gross else self._ledger_index
        candidates = []
        # Exact amount first, so a posting at the statement amount wins over a
        # fallback amount on any date within tolerance.
        amounts = [abs(txn.amount)]
        for fallback in (txn.original_amount, _net_of_fee(txn)):
            if fallback is not None and fallback not in amounts:
                amounts.append(fallback)

        for amount in amounts:
            for delta in range(self.config.date_tolerance + 1):
                for sign in [0, 1, -1]:
                    if delta == 0 and sign != 0:
                        continue
                    check_date = txn.date + timedelta(days=delta * sign if sign else 0)
                    candidates.extend(index.get((check_date, amount), []))

        return candidates

    def _is_match(
        self,
        txn: Transaction,
        entry: TxnPosting,
        meta_check: bool = True,
        gross: bool = False,
        by_cost: bool = False,
    ) -> bool:
        """With ``gross``, the amount must equal the posting plus its transaction's
        rebates instead of the posting itself. With ``by_cost``, a priced
        posting also matches at its total price.
        """
        posting = entry.posting
        bean_txn = entry.txn

        if txn.account and posting.account != txn.account:
            return False

        if posting.units and posting.units.number is not None:
            units_number = posting.units.number
            units_currency = posting.units.currency
            if gross:
                rebate = self._rebate_sums.get(id(bean_txn), {}).get(units_currency)
                amount_ok = bool(rebate) and self._amount_matches(
                    txn, abs(units_number) + rebate, units_currency, None
                )
            else:
                amount_ok = self._amount_matches(
                    txn,
                    units_number,
                    units_currency,
                    posting.price if by_cost else None,
                ) or self._fallback_amount_matches(txn, units_number, units_currency)
            if not amount_ok:
                return False

            # A statement outflow is positive and its Assets or Liabilities
            # posting negative, so the two signs are opposite.
            if posting.account.startswith("Assets:"):
                stmt_is_income = txn.amount < 0
                posting_is_inflow = units_number > 0
                if stmt_is_income != posting_is_inflow:
                    return False
            elif posting.account.startswith("Liabilities:"):
                stmt_is_expense = txn.amount > 0
                posting_is_credit = units_number < 0
                if stmt_is_expense != posting_is_credit:
                    return False

        date_diff = abs((txn.date - bean_txn.date).days)
        if date_diff > self.config.date_tolerance:
            return False

        # With meta_check, _diagnose_meta reports a card_last4 mismatch
        # instead of rejecting the posting.
        if not meta_check and txn.card_last4:
            meta_card = _read_card_last4(entry)
            if meta_card and meta_card != txn.card_last4:
                return False

        return True

    def _amount_matches(
        self,
        txn: Transaction,
        units_number: Decimal,
        units_currency: str,
        price: Amount | None,
    ) -> bool:
        """Compare the billed amount against the posting's units or its cost.

        The cost counts only in the price's own currency: an exchange posting
        `-630.00 CNY @@ 90.00 USD` is not a 90 USD payment.
        """
        tolerance = self.config.amount_tolerance
        if units_currency == txn.currency and (
            abs(abs(txn.amount) - abs(units_number)) <= tolerance
        ):
            return True
        if price is None or price.number is None or price.currency != txn.currency:
            return False
        return abs(abs(txn.amount) - abs(units_number * price.number)) <= tolerance

    def _fallback_amount_matches(
        self, txn: Transaction, units_number: Decimal, units_currency: str
    ) -> bool:
        return self._original_amount_matches(
            txn, units_number, units_currency
        ) or self._net_of_fee_matches(txn, units_number, units_currency)

    def _net_of_fee_matches(
        self, txn: Transaction, units_number: Decimal, units_currency: str
    ) -> bool:
        """Accept an outflow booked at the amount that arrived, fee left out.

        Hand-written ledgers often record a fee-bearing transfer with the net
        figure on both postings, as bean-sieve itself did before it posted fees.
        """
        net = _net_of_fee(txn)
        if net is None or units_currency != txn.currency:
            return False
        return abs(net - abs(units_number)) <= self.config.amount_tolerance

    def _original_amount_matches(
        self, txn: Transaction, units_number: Decimal, units_currency: str
    ) -> bool:
        """Compare a foreign transaction's original amount against the posting.

        bean-sieve 0.7.0 and earlier wrote the original amount as the card
        posting: BOCOM with its original currency (`20.00 HKD`), CMB labelled
        as the billed currency (`20.00 CNY`), since its statement gives no
        original currency. Accepting both keeps those ledgers matching.
        """
        if txn.original_amount is None:
            return False
        if units_currency != (txn.original_currency or txn.currency):
            return False
        diff = abs(txn.original_amount - abs(units_number))
        return diff <= self.config.amount_tolerance

    def _diagnose_ambiguous(
        self, txn: Transaction, chosen: TxnPosting, n_others: int
    ) -> MatchDiagnostic:
        file, line, account = _entry_location(chosen)
        bean_txn = chosen.txn
        payee = bean_txn.payee or bean_txn.narration or ""
        message = (
            f"Ambiguous match: {txn.date} {txn.amount} {txn.currency} matched "
            f"{account} ({payee}); {n_others} other same-date/amount candidate(s); "
            "statement not constrained to a target account; configure an "
            "`accounts` mapping for this payment method to disambiguate"
        )
        return MatchDiagnostic(
            kind="ambiguous",
            file=file,
            line=line,
            chosen_account=account,
            alternatives=n_others,
            message=message,
        )

    def _diagnose_other_account(
        self, txn: Transaction, chosen: TxnPosting
    ) -> MatchDiagnostic:
        file, line, account = _entry_location(chosen)
        message = (
            f"Order id on another account: {txn.date} {txn.amount} {txn.currency} "
            f"(order_id {txn.order_id}) is on {txn.account} in the statement, but "
            f"the ledger books this order on {account} and has no posting on "
            f"{txn.account}; matched by order_id"
        )
        return MatchDiagnostic(
            kind="other_account",
            file=file,
            line=line,
            chosen_account=account,
            alternatives=0,
            message=message,
        )

    def _diagnose_meta(
        self, txn: Transaction, entry: TxnPosting
    ) -> MetaDiagnostic | None:
        if not txn.card_last4:
            return None
        meta_card = _read_card_last4(entry)
        if meta_card == txn.card_last4:
            return None

        file, line, account = _entry_location(entry)
        expected = txn.card_last4

        if meta_card is None:
            severity = "hint"
            message = (
                f"{file}:{line}  hint  missing posting meta "
                f'`card_last4: "{expected}"` on {account}'
            )
        else:
            severity = "warn"
            message = (
                f"{file}:{line}  warn  posting meta `card_last4` mismatch on "
                f'{account}: ledger "{meta_card}", statement "{expected}"'
            )
        return MetaDiagnostic(
            severity=severity,
            file=file,
            line=line,
            account=account,
            key="card_last4",
            expected=expected,
            actual=meta_card,
            message=message,
        )


def _balance_key(posting: Posting) -> tuple[str, str | None]:
    return posting.account, posting.units.currency if posting.units else None


def _amounts_by_currency(posting: Posting) -> dict[str, Decimal]:
    """The units, plus the weight Beancount balances the posting at: the
    total cost of a `{}` lot, else the total price of `@` / `@@`."""
    units = posting.units
    if units is None or units.number is None:
        return {}
    amounts = {units.currency: units.number}
    weight = get_weight(posting)
    if isinstance(weight.number, Decimal):
        amounts[weight.currency] = weight.number
    return amounts


def _income_statement_sums(txn: BeanTransaction) -> dict[str, Decimal]:
    """Per-currency total of the Expenses/Income postings, such as a fee or a
    rebate booked beside a transfer."""
    sums: dict[str, Decimal] = {}
    for posting in txn.postings:
        if not posting.account.startswith(("Expenses:", "Income:")):
            continue
        for currency, number in _amounts_by_currency(posting).items():
            sums[currency] = sums.get(currency, Decimal(0)) + number
    return sums


def _has_gross_fallback(txn: Transaction) -> bool:
    return bool(txn.metadata.get(REBATE_TOPUP_MATCH))


def _net_of_fee(txn: Transaction) -> Decimal | None:
    """Amount an outflow delivered after its fee; inflows already report it."""
    if not txn.fee or txn.amount <= 0:
        return None
    return txn.amount - txn.fee


def _is_rebate_account(account: str, prefixes: Iterable[str]) -> bool:
    """Whether account is one of prefixes or a sub-account of one.

    A trailing colon is ignored, so ``Income:Rebate:`` and ``Income:Rebate``
    both cover ``Income:Rebate`` and every ``Income:Rebate:*`` account.
    """
    for prefix in prefixes:
        base = prefix.rstrip(":")
        if account == base or account.startswith(base + ":"):
            return True
    return False


def _rebate_sums(entry: BeanTransaction, prefixes: Iterable[str]) -> dict[str, Decimal]:
    # Income postings are negative when earned, so negating them lets a
    # reversal posting reduce the gross rather than add to it.
    sums: dict[str, Decimal] = {}
    for posting in entry.postings:
        if not _is_rebate_account(posting.account, prefixes):
            continue
        if posting.units is None or posting.units.number is None:
            continue
        currency = posting.units.currency
        sums[currency] = sums.get(currency, Decimal(0)) - posting.units.number
    return sums


def _entry_location(entry: TxnPosting) -> tuple[str, int, str]:
    bean_txn = entry.txn
    file = bean_txn.meta.get("filename", "<unknown>")
    line = bean_txn.meta.get("lineno") or 0
    return file, line, entry.posting.account


def _currency_rank(txn: Transaction, entry: TxnPosting) -> int:
    """0 for a posting in the row's currency, 1 for one priced in it, else 2."""
    posting = entry.posting
    if posting.units is not None and posting.units.currency == txn.currency:
        return 0
    if posting.price is not None and posting.price.currency == txn.currency:
        return 1
    return 2


def _read_card_last4(entry: TxnPosting) -> str | None:
    """Read card_last4 metadata, preferring posting-level over transaction-level."""
    posting_meta = entry.posting.meta or {}
    value = posting_meta.get("card_last4")
    if value is None:
        value = entry.txn.meta.get("card_last4")
    return str(value) if value is not None else None


def create_sieve(
    ledger_path: Path,
    account_filter: str | None = None,
    date_range: tuple[date, date] | None = None,
    date_tolerance: int = 2,
) -> Sieve:
    config = SieveConfig(date_tolerance=date_tolerance)
    sieve = Sieve(config)
    sieve.load_ledger(ledger_path, account_filter, date_range)
    return sieve
