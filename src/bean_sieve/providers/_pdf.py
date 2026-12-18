"""Shared PyMuPDF readers for PDF statement providers."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, cast

if TYPE_CHECKING:
    import pymupdf

# A cell whose top lies within this many points of a line's first cell joins that line.
_LINE_TOLERANCE = 2.0
_LETTER_RE = re.compile(r"[A-Za-z]")


def _is_horizontal(line: dict[str, Any]) -> bool:
    return tuple(line["dir"]) == (1.0, 0.0)


# Detection reads a PDF before any provider is chosen, so every configured
# password is a candidate for every file.
_PASSWORDS: ContextVar[tuple[str, ...]] = ContextVar("pdf_passwords", default=())


class PdfPasswordError(ValueError):
    """A password-protected PDF that none of the candidate passwords opens."""

    def __init__(self, file_path: Path) -> None:
        super().__init__(
            f"{file_path} is a password-protected PDF that no given "
            "password opens; set providers.<id>.pdf_password in the config, "
            "or pass --pdf-password / BEAN_SIEVE_PDF_PASSWORD on the command line"
        )


@contextmanager
def pdf_passwords(passwords: Iterable[str]) -> Iterator[None]:
    """Make ``passwords`` the candidates ``open_pdf`` tries within the block."""
    token = _PASSWORDS.set(tuple(passwords))
    try:
        yield
    finally:
        _PASSWORDS.reset(token)


def open_pdf(file_path: Path) -> pymupdf.Document:
    """Open a PDF, unlocking it with the first candidate password that fits.

    Raises:
        PdfPasswordError: If the PDF needs a password and no candidate opens it.
    """
    import pymupdf

    doc = pymupdf.open(file_path)
    if doc.needs_pass and not any(doc.authenticate(pw) for pw in _PASSWORDS.get()):
        doc.close()
        raise PdfPasswordError(file_path)
    return doc


def pdf_locked(file_path: Path) -> bool:
    """Whether the file is a PDF that no candidate password opens."""
    try:
        open_pdf(file_path).close()
    except PdfPasswordError:
        return True
    except Exception:
        return False
    return False


def pdf_layouts(file_path: Path) -> Iterator[dict[str, Any]]:
    """Yield each page's ``rawdict`` layout, which keeps per-character boxes."""
    with open_pdf(file_path) as doc:
        for page in doc:
            yield cast(dict[str, Any], page.get_text("rawdict"))


def first_page_text(file_path: Path) -> str:
    with open_pdf(file_path) as doc:
        return str(doc[0].get_text()) if doc.page_count else ""


def pdf_text(file_path: Path) -> str:
    with open_pdf(file_path) as doc:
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


def join_wrapped(lines: list[str]) -> str:
    """Join the lines of a cell wrapped at its width.

    Chinese text and numbers wrap between any two characters, so their
    lines join directly; a break between two Latin letters is taken to fall
    on a space, which the printed lines drop.
    """
    text = ""
    for line in lines:
        if text and _LETTER_RE.match(text[-1]) and _LETTER_RE.match(line[0]):
            text += " "
        text += line
    return text


@dataclass(frozen=True)
class PdfCell:
    """One printed cell: a span run, as span_runs() cuts it.

    ``x1`` is the right edge of the run's last non-blank character, the stable
    edge of a right-aligned amount.
    """

    top: float
    x0: float
    size: float
    text: str
    x1: float


_SIZE_TOLERANCE = 0.25


def is_size(cell: PdfCell, size: float, tolerance: float = _SIZE_TOLERANCE) -> bool:
    return abs(cell.size - size) <= tolerance


@dataclass(frozen=True)
class PdfWord:
    """One printed word, as word_lines() cuts it."""

    top: float
    x0: float
    text: str


class _Placed(Protocol):
    @property
    def top(self) -> float: ...
    @property
    def x0(self) -> float: ...
    @property
    def text(self) -> str: ...


_PlacedT = TypeVar("_PlacedT", bound=_Placed)


@dataclass(frozen=True)
class PdfRun:
    """One span run placed by its baseline, its text unstripped."""

    baseline: float
    x0: float
    size: float
    text: str


def pdf_runs(file_path: Path) -> list[list[PdfRun]]:
    """Return each page's horizontal span runs, top to bottom, then left to right.

    Unlike ``pdf_cells``, a run sits on its baseline, which every font on one
    printed line shares while their tops differ, and keeps the edge spaces a
    wrapped phrase may end on. Whitespace-only runs are left out.
    """
    return [
        sorted(
            (
                PdfRun(run[0]["origin"][1], run[0]["bbox"][0], span["size"], text)
                for span, run, text in _page_runs(layout, horizontal_only=True)
                if not text.isspace()
            ),
            key=_baseline_order,
        )
        for layout in pdf_layouts(file_path)
    ]


def run_lines(runs: Iterable[PdfRun], tolerance: float) -> list[list[PdfRun]]:
    """Group runs into printed lines by baseline, each read left to right.

    A run more than ``tolerance`` below the first run of the current line
    starts the next one, as ``cell_lines`` does by top.
    """
    lines: list[list[PdfRun]] = []
    for run in sorted(runs, key=_baseline_order):
        if not lines or run.baseline - lines[-1][0].baseline > tolerance:
            lines.append([])
        lines[-1].append(run)
    return [sorted(line, key=lambda run: run.x0) for line in lines]


def _baseline_order(run: PdfRun) -> tuple[float, float]:
    return run.baseline, run.x0


def pdf_cells(file_path: Path, *, horizontal_only: bool = False) -> list[list[PdfCell]]:
    """Return each page's cells, top to bottom, then left to right.

    ``horizontal_only`` leaves out rotated text, such as a machine string
    printed up a page margin, which would otherwise join the printed lines
    it crosses.
    """
    return [
        sorted(
            (
                PdfCell(
                    span["bbox"][1],
                    run[0]["bbox"][0],
                    span["size"],
                    stripped,
                    next(c["bbox"][2] for c in reversed(run) if not c["c"].isspace()),
                )
                for span, run, text in _page_runs(
                    layout, horizontal_only=horizontal_only
                )
                if (stripped := text.strip())
            ),
            key=_reading_order,
        )
        for layout in pdf_layouts(file_path)
    ]


def _page_runs(
    layout: dict[str, Any], *, horizontal_only: bool
) -> Iterator[tuple[dict[str, Any], list[dict[str, Any]], str]]:
    """Each span run of a page, with its span and its unstripped text."""
    for block in layout["blocks"]:
        for line in block.get("lines", []):
            if horizontal_only and not _is_horizontal(line):
                continue
            for span in line["spans"]:
                for run in span_runs(span):
                    if run:
                        yield span, run, "".join(char["c"] for char in run)


def cell_lines(cells: Iterable[_PlacedT]) -> list[list[_PlacedT]]:
    """Group one page's cells (or words) into printed lines, each read left to right.

    Filtering the cells first keeps a column whose cells sit a hair off this
    page's other lines from merging into them.
    """
    lines: list[list[_PlacedT]] = []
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


def word_lines(layout: dict[str, Any], gap: float = 2.0) -> list[list[PdfWord]]:
    """Return a page's horizontal text as printed lines of words, top to bottom.

    A word ends at whitespace or at a gap wider than ``gap`` between two
    characters, so a fixed-pitch body whose columns are one blank apart still
    splits into its fields; ``pdf_lines`` would join them, as it only cuts at
    gaps wider than the font size. Words are ordered left to right.
    """
    return cell_lines(
        word
        for block in layout["blocks"]
        for line in block.get("lines", [])
        if _is_horizontal(line)
        for span in line["spans"]
        for word in _span_words(span, gap)
    )


def _span_words(span: dict[str, Any], gap: float) -> list[PdfWord]:
    top = span["bbox"][1]
    runs: list[list[dict[str, Any]]] = [[]]
    for char in span["chars"]:
        if char["c"].isspace():
            runs.append([])
            continue
        if runs[-1] and char["bbox"][0] - runs[-1][-1]["bbox"][2] > gap:
            runs.append([])
        runs[-1].append(char)
    return [
        PdfWord(top, run[0]["bbox"][0], "".join(char["c"] for char in run))
        for run in runs
        if run
    ]


def _reading_order(cell: _Placed) -> tuple[float, float, str]:
    return cell.top, cell.x0, cell.text


def _cell_x(cell: _Placed) -> float:
    return cell.x0
