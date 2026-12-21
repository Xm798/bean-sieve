"""Beancount output generator."""

import datetime as dt
import linecache
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING

from beancount.parser import printer

from .metadata_keys import (
    FEE_ACCOUNT,
    IGNORED,
    MATCHED_RULE,
    ORIGINAL_PAYEE,
    OUTPUT_METADATA,
    POSTING_METADATA,
    REBATE_ACCOUNT,
    REFERENCE,
)
from .types import (
    MatchDiagnosticKind,
    MatchSource,
    ReconcileResult,
    Transaction,
    diagnostics_by_kind,
)

if TYPE_CHECKING:
    from ..config import Config

_ITEM_COUNT_SUFFIX = re.compile(r"\s*等(?:(?:多|\d+)件)?\s*$")

# Each item's description under its contra posting of a group entry, whose
# own narration names only the first item.
ITEM_NARRATION = "narration"


def quote_string(text: str) -> str:
    """Render text as a Beancount string literal.

    The lexer unescapes `\\\\` and `\\"` and turns sequences such as `\\b` or
    `\\n` into control characters, so a backslash must be doubled as well as a
    quote escaped for the text to read back unchanged.
    """
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def comment_text(text: str) -> str:
    """Render text for a ``;`` comment line, joining its lines with spaces.

    Beancount ends a comment only at ``\\n``, but editors and line-based tools
    also split at ``\\r``, U+2028 and the other ``str.splitlines`` boundaries,
    so a break of any kind is collapsed to keep the comment on one line.
    """
    return " ".join(text.splitlines())


_BARE_METADATA_TYPES = (bool, int, float, Decimal)


def _metadata_line(key: str, value: object) -> str:
    """Render a ``key: value`` line; values other than numbers and booleans are strings."""
    if isinstance(value, bool):
        return f"{key}: {str(value).upper()}"
    if isinstance(value, int | float | Decimal):
        return f"{key}: {value}"
    return f"{key}: {quote_string(str(value))}"


def _sort_key(t: Transaction) -> tuple:
    return (t.date, t.time or dt.time.min)


def _common_lines(per_member: list[list[str]]) -> list[str]:
    """Lines every member has, in the first member's order."""
    first, *others = per_member
    return [line for line in first if all(line in lines for lines in others)]


class BeancountWriter:
    def __init__(
        self,
        default_expense: str = "Expenses:FIXME",
        default_income: str = "Income:FIXME",
        default_rebate: str = "Income:Rebate:FIXME",
        default_fee: str = "Expenses:FIXME",
        output_metadata: list[str] | None = None,
        sort_by_time: str | None = "asc",
        default_flag: str = "!",
        check_scope: Callable[[str], bool] | None = None,
    ):
        self.default_expense = default_expense
        self.default_income = default_income
        self.default_rebate = default_rebate
        self.default_fee = default_fee
        # None writes every metadata field.
        self.output_metadata = output_metadata
        # "asc", "desc", or None to keep the input order.
        self.sort_by_time = sort_by_time
        # Flag of rows no rule matched; rule-matched rows keep the rule's flag.
        self.default_flag = default_flag
        # True for accounts in the meta_check scope: their card_last4 goes on
        # the posting, and only their metadata diagnostics are written.
        self.check_scope: Callable[[str], bool] = check_scope or (lambda _: False)

    @classmethod
    def from_config(cls, config: "Config") -> "BeancountWriter":
        defaults = config.defaults
        return cls(
            default_expense=defaults.expense_account,
            default_income=defaults.income_account,
            default_rebate=defaults.rebate_account,
            default_fee=defaults.fee_account,
            output_metadata=defaults.output_metadata,
            sort_by_time=defaults.sort_by_time,
            default_flag=defaults.flag,
            check_scope=build_check_scope(config),
        )

    def format_transaction(self, txn: Transaction) -> str:
        lines = []

        flag = self._flag(txn)

        # A single quoted string is the narration; the payee slot is omitted
        # rather than written as "" (Beancount convention).
        header = f"{txn.date} {flag}"
        if txn.payee:
            header += f" {quote_string(txn.payee)}"
        header += f" {quote_string(txn.description)}"
        if txn.tags:
            header += " " + " ".join(f"#{tag}" for tag in txn.tags)
        if txn.links:
            header += " " + " ".join(f"^{link}" for link in txn.links)
        lines.append(header)

        meta_lines = self._format_metadata(txn)
        for meta in meta_lines:
            lines.append(f"    {meta}")

        postings = self._format_postings(txn)
        for posting in postings:
            lines.append(f"    {posting}")

        return "\n".join(lines)

    def _format_metadata(self, txn: Transaction) -> list[str]:
        meta = []
        # Rows of a provider with its own output_metadata carry the global list
        # merged with it.
        allowed = txn.metadata.get(OUTPUT_METADATA, self.output_metadata)
        # An unmapped row always shows its method, so the account can be filled
        # in by hand.
        force_method = not txn.account

        def should_include(key: str) -> bool:
            if key == "method" and force_method:
                return True
            return allowed is None or key in allowed

        def is_empty_value(value: str) -> bool:
            if not value:
                return True
            stripped = value.strip()
            return stripped == "" or stripped == "/" or stripped == "-"

        if should_include("time") and txn.time:
            meta.append(_metadata_line("time", txn.time.strftime("%H:%M:%S")))

        if should_include("order_id") and txn.order_id:
            meta.append(_metadata_line("order_id", txn.order_id))

        if (
            should_include("card_last4")
            and txn.card_last4
            and not (txn.account and self.check_scope(txn.account))
        ):
            meta.append(_metadata_line("card_last4", txn.card_last4))

        if should_include(REFERENCE):
            ref = txn.metadata.get(REFERENCE)
            if ref and not is_empty_value(ref):
                meta.append(_metadata_line("reference", ref))

        if should_include("source") and txn.provider:
            meta.append(_metadata_line("source", txn.provider))

        if should_include(MATCHED_RULE) and txn.metadata.get(MATCHED_RULE):
            meta.append(_metadata_line(MATCHED_RULE, txn.metadata[MATCHED_RULE]))

        # MATCHED_RULE and REFERENCE have their slots above; ORIGINAL_PAYEE is
        # kept in memory only, to audit a rule's payee override.
        skip_keys = {MATCHED_RULE, REFERENCE, ORIGINAL_PAYEE}
        for key, value in txn.metadata.items():
            # Beancount metadata keys must start with a lowercase letter, so an
            # internal `_` key would make the generated ledger fail bean-check.
            if key.startswith("_") or key in skip_keys:
                continue
            if not should_include(key):
                continue
            if isinstance(value, str):
                if is_empty_value(value):
                    continue
            elif not isinstance(value, _BARE_METADATA_TYPES):
                continue
            meta.append(_metadata_line(key, value))

        return meta

    def _flag(self, txn: Transaction) -> str:
        return txn.flag if txn.match_source == MatchSource.RULE else self.default_flag

    def _format_postings(self, txn: Transaction) -> list[str]:
        account = txn.account or "Assets:FIXME"
        amount = -txn.amount  # Statement shows outflow as positive

        # Currency exchange within one account: the sold amount buys
        # price_amount of price_currency. With a fee only the net amount buys
        # it, so the general path prices the bought posting instead.
        if txn.price_amount is not None and txn.price_currency and not txn.fee:
            return [
                f"{account}  {amount} {txn.currency}"
                f" @@ {txn.price_amount} {txn.price_currency}",
                f"{account}  {txn.price_amount} {txn.price_currency}",
            ]
        return [*self._funding_posting(txn), *self._side_postings(txn)]

    def _funding_posting(self, txn: Transaction) -> list[str]:
        account = txn.account or "Assets:FIXME"
        return [
            f"{account}  {-txn.amount} {txn.currency}",
            *(f"    {line}" for line in self._funding_metadata(txn)),
        ]

    def _funding_metadata(self, txn: Transaction) -> list[str]:
        posting_meta_keys = list(txn.metadata.get(POSTING_METADATA, []))
        if (
            txn.account
            and txn.card_last4
            and self.check_scope(txn.account)
            and "card_last4" not in posting_meta_keys
        ):
            posting_meta_keys.append("card_last4")

        lines = []
        for key in posting_meta_keys:
            # Beancount metadata keys must start with a lowercase letter, so an
            # internal `_` key would make the generated ledger fail bean-check.
            if key.startswith("_"):
                continue
            value = getattr(txn, key, None) or txn.metadata.get(key)
            if value:
                lines.append(_metadata_line(key, value))
        return lines

    def _contra_account(self, txn: Transaction) -> str:
        return txn.contra_account or (
            self.default_expense if txn.is_expense else self.default_income
        )

    def _side_postings(self, txn: Transaction) -> list[str]:
        postings = []

        rebate_str = txn.metadata.get("rebate")
        rebate = Decimal(rebate_str) if rebate_str else Decimal("0")
        rebate_currency = txn.metadata.get("rebate_currency") or txn.currency

        if rebate:
            rebate_account = txn.metadata.get(REBATE_ACCOUNT) or self.default_rebate
            postings.append(f"{rebate_account}  -{rebate} {rebate_currency}")
            # The contra side books the gross: the amount paid plus the rebate.
            contra_amount = txn.amount + rebate
        else:
            contra_amount = txn.amount

        if txn.fee:
            fee_account = txn.metadata.get(FEE_ACCOUNT) or self.default_fee
            postings.append(f"{fee_account}  {txn.fee} {txn.currency}")
            contra_amount -= txn.fee

        if txn.price_amount is not None and txn.price_currency:
            contra = txn.account or "Assets:FIXME"
            foreign_amount, foreign_currency = txn.price_amount, txn.price_currency
        else:
            contra = self._contra_account(txn)
            foreign_amount = txn.original_amount
            foreign_currency = txn.original_currency
        if (
            foreign_amount is not None
            and foreign_currency
            and foreign_currency != txn.currency
            and contra_amount
        ):
            # The primary account moves txn.currency, so the conversion sits on
            # the contra side and the primary posting keeps its own amount.
            units = foreign_amount.copy_sign(contra_amount)
            postings.append(
                f"{contra}  {units} {foreign_currency}"
                f" @@ {abs(contra_amount)} {txn.currency}"
            )
        else:
            postings.append(f"{contra}  {contra_amount} {txn.currency}")

        return postings

    def format_group(self, members: Sequence[Transaction]) -> str:
        """One entry for the rows one account movement settled, a payment or
        a credit: a funding posting at their sum and a contra posting per row.

        Each contra posting carries its item's own description and the
        metadata lines the items do not share; a partly ignored group flags
        its ignored items' postings for review.
        """
        first = members[0]
        currency = first.currency

        flags = {self._flag(m) for m in members}
        if any(m.metadata.get(IGNORED) for m in members):
            flag = "!"
        elif len(flags) == 1:
            flag = flags.pop()
        elif "!" in flags:
            flag = "!"
        else:
            flag = self.default_flag

        header = f"{first.date} {flag}"
        payees = list(dict.fromkeys(m.payee for m in members if m.payee))
        if payees:
            header += f" {quote_string(' '.join(payees))}"
        # Without any description the payee slot already names the shops, so
        # the narration only counts the items.
        description = next((m.description for m in members if m.description), "")
        # Taobao already ends a multi-item description with such a count, or
        # with a bare 等 where it truncated one; 等N件 puts the 等 back.
        description = _ITEM_COUNT_SUFFIX.sub("", description)
        header += f" {quote_string(f'{description}等{len(members)}件')}"
        tags = list(dict.fromkeys(tag for m in members for tag in m.tags))
        links = list(dict.fromkeys(link for m in members for link in m.links))
        if tags:
            header += " " + " ".join(f"#{tag}" for tag in tags)
        if links:
            header += " " + " ".join(f"^{link}" for link in links)
        lines = [header]

        metadata = [self._format_metadata(m) for m in members]
        shared = _common_lines(metadata)
        lines.extend(f"    {line}" for line in shared)

        funding_metadata = [self._funding_metadata(m) for m in members]
        funding_shared = _common_lines(funding_metadata)
        total = sum((m.amount for m in members), Decimal(0))
        # An ignored item skipped the account mapping; a kept one did not.
        funding = next((m for m in members if not m.metadata.get(IGNORED)), first)
        lines.append(f"    {funding.account or 'Assets:FIXME'}  {-total} {currency}")
        lines.extend(f"        {line}" for line in funding_shared)

        fees: dict[str, Decimal] = {}
        for m in members:
            if m.fee:
                fee_account = m.metadata.get(FEE_ACCOUNT) or self.default_fee
                fees[fee_account] = fees.get(fee_account, Decimal(0)) + m.fee
        lines.extend(
            f"    {account}  {fee} {currency}" for account, fee in fees.items()
        )

        for m, meta, funding_meta in zip(
            members, metadata, funding_metadata, strict=True
        ):
            posting_flag = "! " if m.metadata.get(IGNORED) else ""
            amount = m.amount - (m.fee or Decimal(0))
            lines.append(
                f"    {posting_flag}{self._contra_account(m)}  {amount} {currency}"
            )
            own = [
                _metadata_line(ITEM_NARRATION, m.description),
                *(line for line in meta if line not in shared),
                *(line for line in funding_meta if line not in funding_shared),
            ]
            lines.extend(f"        {line}" for line in dict.fromkeys(own))

        return "\n".join(lines)

    def format_transactions(
        self,
        transactions: list[Transaction],
        source_info: str | None = None,
        groups: Sequence[Sequence[Transaction]] = (),
    ) -> str:
        """``groups`` lists rows of ``transactions`` written as one entry each
        (``format_group``), placed where their first row sorts."""
        output = StringIO()

        output.write("; " + "=" * 60 + "\n")
        output.write("; Generated by Bean-Sieve\n")
        output.write(f"; Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        if source_info:
            output.write(f"; Source: {comment_text(source_info)}\n")
        output.write("; " + "=" * 60 + "\n\n")

        group_of = {id(m): group for group in groups for m in group}
        listed = {id(txn) for txn in transactions}
        for group in groups:
            if id(group[0]) not in listed:
                raise ValueError(
                    "A group's first row is not among the transactions to write"
                )
        units: list[Sequence[Transaction]] = []
        for txn in transactions:
            group = group_of.get(id(txn))
            if group is None:
                units.append((txn,))
            elif txn is group[0]:
                units.append(group)
        if self.sort_by_time:
            units.sort(
                key=lambda unit: _sort_key(unit[0]),
                reverse=self.sort_by_time == "desc",
            )

        for unit in units:
            if len(unit) == 1 and id(unit[0]) not in group_of:
                output.write(self.format_transaction(unit[0]) + "\n\n")
            else:
                output.write(self.format_group(unit) + "\n\n")

        return output.getvalue()

    @staticmethod
    def format_balance(
        balance_date: dt.date,
        account: str,
        amount: Decimal,
        currency: str,
    ) -> str:
        return f"{balance_date} balance {account}  {amount} {currency}"

    def format_result(
        self, result: ReconcileResult, source_info: str | None = None
    ) -> str:
        output = StringIO()

        output.write(
            self.format_transactions(
                result.processed,
                source_info=source_info,
                groups=result.pending_groups,
            )
        )

        output.write("; --- Summary ---\n")
        output.write(f"; {comment_text(result.match_result.summary)}\n")

        self._write_comment_section(
            output,
            "Ignored refund pairs",
            [
                self._format_ignored_refund_pair(purchase, refund)
                for purchase, refund in result.match_result.ignored_refund_pairs
            ],
        )

        if result.match_result.extra:
            output.write("\n")
            output.write("; " + "=" * 60 + "\n")
            output.write(
                f"; Extra entries in ledger ({len(result.match_result.extra)})\n"
            )
            output.write("; These exist in ledger but not found in statement\n")
            output.write("; " + "=" * 60 + "\n\n")

            for entry in result.match_result.extra:
                output.write(self._format_extra_entry(entry) + "\n\n")

        diagnostics = sorted(
            (
                d
                for d in result.match_result.meta_diagnostics
                if self.check_scope(d.account)
            ),
            key=lambda d: (d.file, d.line, d.severity),
        )
        self._write_comment_section(
            output, "Metadata diagnostics", [d.message for d in diagnostics]
        )

        # Match diagnostics are not gated by check_scope: the chosen account
        # (e.g. a clearing account) often falls outside the meta_check scope.
        by_kind = diagnostics_by_kind(
            sorted(
                result.match_result.match_diagnostics, key=lambda d: (d.file, d.line)
            )
        )
        titles: dict[MatchDiagnosticKind, str] = {
            "ambiguous": "Ambiguous matches",
            "other_account": "Order ids booked on another account",
        }
        for kind, title in titles.items():
            self._write_comment_section(
                output, title, [d.message for d in by_kind[kind]]
            )

        return output.getvalue()

    @staticmethod
    def _format_ignored_refund_pair(purchase: Transaction, refund: Transaction) -> str:
        return (
            f"{purchase.date} -> {refund.date}  "
            f"{purchase.amount} {purchase.currency}  {purchase.payee_and_description()}"
        )

    @staticmethod
    def _write_comment_section(
        output: StringIO,
        title: str,
        lines: Sequence[str],
    ) -> None:
        if not lines:
            return
        output.write("\n")
        output.write("; " + "=" * 60 + "\n")
        output.write(f"; {title} ({len(lines)})\n")
        output.write("; " + "=" * 60 + "\n")
        for line in lines:
            output.write(f"; {comment_text(line)}\n")

    def _extract_entry_source(self, filename: str, lineno: int) -> str | None:
        """The source text from 1-based ``lineno`` up to the next non-blank line
        starting in column 0 (the next directive or comment) or EOF; None when
        the file is unreadable or ``lineno`` lies outside it."""
        src = linecache.getlines(filename)
        if not src or lineno < 1 or lineno > len(src):
            return None
        start = lineno - 1
        end = start + 1
        while end < len(src):
            line = src[end]
            if line and not line[0].isspace() and line.strip():
                break
            end += 1
        return "".join(src[start:end]).rstrip()

    def _format_extra_entry(self, entry) -> str:
        """The entry's source text, else Beancount's printing of it."""
        txn = entry.txn
        filename = txn.meta.get("filename")
        lineno = txn.meta.get("lineno")

        if filename and lineno:
            body = self._extract_entry_source(filename, lineno)
            if body is not None:
                return f"; Source: {comment_text(str(filename))}:{lineno}\n{body}"

        # Without readable source text, print the parsed entry.
        body = printer.format_entry(txn).rstrip()
        if filename and lineno:
            return f"; Source: {comment_text(str(filename))}:{lineno}\n{body}"
        return body


def build_check_scope(config: "Config") -> Callable[[str], bool]:
    """An account is in the card_last4 check scope when its name contains a
    ``diagnostics.meta_check_accounts`` entry."""
    keywords = tuple(config.diagnostics.meta_check_accounts)
    if not keywords:
        return lambda _account: False
    return lambda account: any(kw in account for kw in keywords)


def write_output(
    result: ReconcileResult,
    output_path: Path,
    source_info: str | None = None,
    config: "Config | None" = None,
) -> None:
    from ..config import Config

    writer = BeancountWriter.from_config(config or Config())
    content = writer.format_result(result, source_info=source_info)

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)
