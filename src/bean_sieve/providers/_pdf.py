"""Shared PyMuPDF readers for PDF statement providers."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

# A cell whose top lies within this many points of a line's first cell joins that line.
_LINE_TOLERANCE = 2.0


def pdf_layouts(file_path: Path) -> Iterator[dict[str, Any]]:
    """Yield each page's ``rawdict`` layout, which keeps per-character boxes."""
    import fitz

    with fitz.open(file_path) as doc:
        for page in doc:
            yield cast(dict[str, Any], page.get_text("rawdict"))


def first_page_text(file_path: Path) -> str:
    import fitz

    with fitz.open(file_path) as doc:
        return str(doc[0].get_text()) if doc.page_count else ""


def pdf_text(file_path: Path) -> str:
    import fitz

    with fitz.open(file_path) as doc:
        return "\n".join(str(page.get_text()) for page in doc)


def span_runs(
    span: dict[str, Any], direction: tuple[float, float] = (1.0, 0.0)
) -> list[list[dict[str, Any]]]:
    """Cut a rawdict span's characters into runs at gaps wider than its font size.

    PyMuPDF joins neighbouring table cells written one after another into a
    single span, so each run is one cell. Gaps are measured along
    ``direction``, the span's writing direction.
    """
    dx, dy = direction
    runs: list[list[dict[str, Any]]] = [[]]
    last_end: float | None = None
    for char in span["chars"]:
        x0, y0, x1, y1 = char["bbox"]
        a, b = x0 * dx + y0 * dy, x1 * dx + y1 * dy
        if last_end is not None and min(a, b) - last_end > span["size"]:
            runs.append([])
        runs[-1].append(char)
        last_end = max(a, b)
    return runs


@dataclass(frozen=True)
class PdfCell:
    """One printed cell: a span run, as span_runs() cuts it."""

    top: float
    x0: float
    size: float
    text: str


def pdf_cells(file_path: Path) -> list[list[PdfCell]]:
    """Return each page's cells, top to bottom, then left to right."""
    return [
        sorted(
            (
                PdfCell(span["bbox"][1], run[0]["bbox"][0], span["size"], text)
                for block in layout["blocks"]
                for line in block.get("lines", [])
                for span in line["spans"]
                for run in span_runs(span)
                if run and (text := "".join(char["c"] for char in run).strip())
            ),
            key=_reading_order,
        )
        for layout in pdf_layouts(file_path)
    ]


def cell_lines(cells: Iterable[PdfCell]) -> list[list[PdfCell]]:
    """Group one page's cells into printed lines, each read left to right.

    Filtering the cells first keeps a column whose cells sit a hair off this
    page's other lines from merging into them.
    """
    lines: list[list[PdfCell]] = []
    for cell in sorted(cells, key=_reading_order):
        if not lines or cell.top - lines[-1][0].top > _LINE_TOLERANCE:
            lines.append([])
        lines[-1].append(cell)
    return [sorted(line, key=_cell_x) for line in lines]


def pdf_lines(file_path: Path) -> list[list[str]]:
    """Return the PDF's printed lines, each as its cells read left to right.

    Cells are taken top to bottom; a line never continues onto the next page.
    """
    return [line for page in pdf_page_lines(file_path) for line in page]


def pdf_page_lines(file_path: Path) -> list[list[list[str]]]:
    """Return each page's printed lines, as ``pdf_lines`` reads them."""
    return [
        [[cell.text for cell in line] for line in cell_lines(page)]
        for page in pdf_cells(file_path)
    ]


def _reading_order(cell: PdfCell) -> tuple[float, float, str]:
    return cell.top, cell.x0, cell.text


def _cell_x(cell: PdfCell) -> float:
    return cell.x0
