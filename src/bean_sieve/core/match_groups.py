"""Statement rows one account movement may have settled together.

A provider tags such rows with `MATCH_GROUP` = (group id, member count). The
ledger may book them one transaction per row or one transaction at their sum,
so matching tries both. A group takes part as a whole only when it is
complete and its rows could share one funding posting; any other tagged row
is an ordinary row.
"""

from collections.abc import Callable, Sequence
from decimal import Decimal

from .metadata_keys import MATCH_GROUP, ORIGINAL_AMOUNT, ORIGINAL_CURRENCY
from .types import Transaction


def eligible_groups(
    transactions: Sequence[Transaction],
    account_of: Callable[[Transaction], str | None],
) -> list[list[int]]:
    """Index lists of the complete, eligible groups in ``transactions``.

    Groups come in the order of their first member, members in list order.
    ``account_of`` gives the account a row settles, which before
    `_set_target_accounts` has to be resolved rather than read. Members share
    one method, so a group whose method maps to no account (None) still pays
    from one account, matched like an unmapped single row.
    """
    members: dict[object, list[int]] = {}
    sizes: dict[object, int] = {}
    for i, txn in enumerate(transactions):
        tag = txn.metadata.get(MATCH_GROUP)
        if tag is None:
            continue
        group_id, size = tag
        members.setdefault(group_id, []).append(i)
        sizes[group_id] = size

    groups = []
    for group_id, indices in members.items():
        rows = [transactions[i] for i in indices]
        accounts = {account_of(t) for t in rows}
        if (
            len(indices) == sizes[group_id]
            and len(accounts) == 1
            and len({t.currency for t in rows}) == 1
            and len({t.amount > 0 for t in rows}) == 1
            and all(_summable(t) for t in rows)
        ):
            groups.append(indices)
    return groups


def _summable(txn: Transaction) -> bool:
    # A sum of flows in one direction and currency is one funding posting; a
    # conversion or a rebate posting would not add up to it.
    return (
        txn.amount != 0
        and txn.price_amount is None
        and txn.metadata.get(ORIGINAL_AMOUNT) is None
        and not txn.metadata.get("rebate")
    )


def group_sum(members: Sequence[Transaction]) -> Transaction:
    """One row standing for the whole group, for matching its sum."""
    fees = [t.fee for t in members if t.fee]
    first = members[0]
    metadata = {
        key: value
        for key, value in first.metadata.items()
        if key not in (ORIGINAL_AMOUNT, ORIGINAL_CURRENCY)
    }
    return first.model_copy(
        update={
            "amount": sum((t.amount for t in members), Decimal(0)),
            "fee": sum(fees, Decimal(0)) if fees else None,
            "order_id": None,
            "price_amount": None,
            "price_currency": None,
            "metadata": metadata,
        }
    )
