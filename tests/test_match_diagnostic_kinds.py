from bean_sieve.core.types import MatchDiagnostic, diagnostics_by_kind


def _diagnostic(kind: str, line: int) -> MatchDiagnostic:
    return MatchDiagnostic.model_validate(
        {
            "kind": kind,
            "file": "statement-x.csv",
            "line": line,
            "chosen_account": "Assets:Fake",
            "alternatives": 1,
            "message": f"message-{line}",
        }
    )


def test_diagnostics_by_kind_keeps_order_and_lists_every_kind() -> None:
    first, second = _diagnostic("ambiguous", 2), _diagnostic("ambiguous", 1)

    assert diagnostics_by_kind([first, second]) == {
        "ambiguous": [first, second],
        "other_account": [],
    }


def test_diagnostics_by_kind_splits_the_kinds() -> None:
    ambiguous, other = _diagnostic("ambiguous", 1), _diagnostic("other_account", 2)

    grouped = diagnostics_by_kind([other, ambiguous])

    assert grouped["ambiguous"] == [ambiguous]
    assert grouped["other_account"] == [other]
