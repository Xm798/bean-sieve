"""Small helpers providers share: amount and month tables, PDF line grouping."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import Path

import pymupdf
import pytest

from bean_sieve.core.types import Transaction
from bean_sieve.providers._pdf import PdfCell, PdfRun, is_size, run_lines
from bean_sieve.providers._tabular import (
    ENGLISH_MONTHS,
    ENGLISH_MONTHS_UPPER,
    grouped_decimal,
)
from bean_sieve.providers.banks._hk_deposit import at, right_of
from bean_sieve.providers.banks._icbc import rotated_cells
from bean_sieve.providers.base import BaseProvider


@pytest.mark.parametrize(
    ("text", "value"),
    [("1,234.50", Decimal("1234.50")), ("-10.00", Decimal("-10.00")), ("7", 7)],
)
def test_grouped_decimal_drops_separators(text: str, value: Decimal) -> None:
    assert grouped_decimal(text) == value


@pytest.mark.parametrize("text", ["", "abc", "1 000.00"])
def test_grouped_decimal_rejects_other_text(text: str) -> None:
    with pytest.raises(InvalidOperation):
        grouped_decimal(text)


def test_month_tables_list_the_months_in_order() -> None:
    assert list(ENGLISH_MONTHS) == [
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    ]
    assert list(ENGLISH_MONTHS.values()) == list(range(1, 13))
    assert {k.upper(): v for k, v in ENGLISH_MONTHS.items()} == ENGLISH_MONTHS_UPPER


class _FakeMarkedBank(BaseProvider):
    """Not registered, so it never affects auto-detection."""

    provider_id = "fake_marked_bank"
    provider_name = "Fake Marked Bank"
    supported_formats = [".pdf"]

    def parse(self, file_path: Path) -> list[Transaction]:  # noqa: ARG002
        return []


def _pdf(path: Path, text: str, **save_options: object) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 100), text, fontsize=10)
    doc.save(path, **save_options)
    doc.close()
    return path


def test_first_page_with_returns_the_text_holding_every_marker(tmp_path: Path) -> None:
    path = _pdf(tmp_path / "statement.pdf", "title-a site-b")

    text = _FakeMarkedBank._first_page_with(path, ("title-a", "site-b"))

    assert text is not None and "title-a" in text
    assert _FakeMarkedBank._first_page_with(path, ("title-a", "other-c")) is None


def test_first_page_with_reads_an_unreadable_file_as_no_match(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    locked = _pdf(
        tmp_path / "locked.pdf",
        "title-a",
        encryption=pymupdf.PDF_ENCRYPT_AES_128,
        user_pw="example-password",
        owner_pw="example-owner",
    )

    assert _FakeMarkedBank._first_page_with(broken, ()) is None
    assert _FakeMarkedBank._first_page_with(locked, ("title-a",)) is None


def test_is_size_takes_a_tolerance() -> None:
    cell = PdfCell(top=0.0, x0=0.0, size=9.25, text="cell-a", x1=1.0)

    assert is_size(cell, 9.0)
    assert not is_size(cell, 9.0, 0.2)
    assert is_size(cell, 9.0, 0.25)


def test_run_lines_group_by_baseline_and_read_left_to_right() -> None:
    right = PdfRun(baseline=100.4, x0=200.0, size=9.0, text="right-b")
    left = PdfRun(baseline=100.0, x0=50.0, size=9.0, text="left-a")
    below = PdfRun(baseline=101.0, x0=10.0, size=9.0, text="below-c")

    assert run_lines([right, below, left], 0.6) == [[left, right], [below]]
    assert run_lines([right, below, left], 1.0) == [[below, left, right]]


def _line(direction: tuple[float, float], x0: float, text: str) -> dict:
    chars = [
        {"c": c, "bbox": (x0, 100.0 - 6 * (i + 1), x0 + 5, 100.0 - 6 * i)}
        for i, c in enumerate(text)
    ]
    return {"dir": direction, "spans": [{"size": 5.0, "chars": chars}]}


def test_rotated_cells_keep_the_rotated_text_sorted_by_x() -> None:
    page = {
        "blocks": [
            {
                "lines": [
                    _line((0.0, -1.0), 80.0, "cell-b"),
                    _line((1.0, 0.0), 10.0, "flat-c"),
                    _line((0.0, -1.0), 40.0, "cell-a"),
                ]
            }
        ]
    }

    assert [cell.text for cell in rotated_cells(page)] == ["cell-a", "cell-b"]


def _cell(x0: float, text: str) -> PdfCell:
    return PdfCell(top=0.0, x0=x0, size=9.0, text=text, x1=x0 + 10)


def test_at_allows_the_column_tolerance() -> None:
    assert at(_cell(103.0, "cell-a"), 100.0)
    assert not at(_cell(103.5, "cell-a"), 100.0)


def test_right_of_reads_each_cell_after_the_label() -> None:
    lines = [
        [_cell(10, "label-a"), _cell(50, "value-1")],
        [_cell(10, "other-b"), _cell(50, "label-a")],
        [_cell(10, "label-a"), _cell(50, "value-2"), _cell(90, "label-a")],
    ]

    assert right_of(lines, "label-a") == ["value-1", "value-2"]
