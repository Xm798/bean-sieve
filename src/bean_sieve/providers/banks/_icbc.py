"""Readers shared by icbc_debit and icbc_credit.

Online banking's 明细查询文件下载 (CSV or ^-separated text) and the history
PDF exports (借记账户历史明细 / 信用卡历史明细) come in one layout family for
debit and credit cards.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .._pdf import span_runs
from .._tabular import find_header_line, header_columns, read_text_lines

ICBC_DETAIL_TITLE = "明细查询文件下载"

HISTORY_RANGE_RE = re.compile(
    r"起止日期[:：]\s*(\d{4}-\d{2}-\d{2})\s*[—–-]+\s*(\d{4}-\d{2}-\d{2})"
)
# A history export draws its table rotated a quarter turn: text runs up the
# page, a row is a band of x and a column a band of y.
ROTATED_DIR = (0.0, -1.0)
# Rows of a history export sit 18pt apart, which bounds a page's last row when
# the page has no second row to measure.
_ROW_PITCH = 18.0
# A wrapped cell's first line starts up to this far before its row's date.
_X_SLACK = 1.0
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LETTER_RE = re.compile(r"[A-Za-z]")


def _layout(header: str) -> str | None:
    # Only the debit layout has a 钞/汇 column and only the credit one a
    # 记账日期 column; a header with both or neither is neither layout.
    debit = "钞/汇" in header
    if debit == ("记账日期" in header):
        return None
    return "debit" if debit else "credit"


def icbc_detail_layout(head: str) -> str | None:
    """Return "debit" or "credit" for a download's leading text, else None.

    Debit and credit cards share the title, so the header's columns tell the
    two layouts apart.
    """
    lines = head.splitlines()
    if not lines or ICBC_DETAIL_TITLE not in lines[0]:
        return None
    header = next((line for line in lines if "交易日期" in line), None)
    return None if header is None else _layout(header)


@dataclass(frozen=True)
class IcbcDetail:
    """An ICBC 明细查询文件下载 split into the lines above its table and the table.

    ``columns`` maps each requested field to its cell index; ``rows`` pairs
    each line after the header with its stripped cells, the blank line and
    the totals trailer included.
    """

    preamble: list[str]
    columns: dict[str, int]
    rows: list[tuple[int, list[str]]]


def read_icbc_detail(path: Path, layout: str, fields: Mapping[str, str]) -> IcbcDetail:
    """Read the download as CSV, or as the ``^``-separated text export.

    ``fields`` maps each field to its column title. Raises ValueError unless
    the header has every title and is of ``layout``. The text export starts
    every line with a ``^`` after its indent, so its first field is blank and
    dropped; the totals trailer starts with a label instead and keeps it.
    """
    lines = read_text_lines(path)
    header_idx = find_header_line(lines, ("交易日期",))
    if header_idx is None:
        raise ValueError(f"Cannot find header row in {path}")
    body = lines[header_idx:]
    if "^" in body[0]:
        table = []
        for line in body:
            cells = line.split("^")
            if not cells[0].strip():
                cells = cells[1:]
            table.append(cells)
    else:
        table = list(csv.reader(body))
    stripped = [[cell.strip() for cell in row] for row in table]
    header = stripped[0]
    columns = header_columns(header, fields.values())
    if columns is None or _layout(",".join(header)) != layout:
        raise ValueError(f"Not an ICBC {layout} card download in {path}: {header}")
    return IcbcDetail(
        preamble=lines[:header_idx],
        columns={field: columns[name.lower()] for field, name in fields.items()},
        rows=list(enumerate(stripped[1:], header_idx + 2)),
    )


@dataclass(frozen=True)
class HistoryCell:
    """A run of text on one baseline, as one table cell prints it."""

    text: str
    x0: float
    y_mid: float
    size: float
    direction: tuple[float, float]


def history_cells(page: dict[str, Any]) -> list[HistoryCell]:
    """Split the page's text lines into cells, in content order.

    PyMuPDF joins neighbouring cells on one baseline into a single line when
    they are written one after another, so a line is cut wherever its
    characters leave a gap wider than the font size.
    """
    cells: list[HistoryCell] = []
    for block in page.get("blocks", []):
        for line in block.get("lines", []):
            dx, dy = line["dir"]
            direction = (round(dx, 3), round(dy, 3))
            for span in line["spans"]:
                cells.extend(
                    _cell(run, span["size"], direction)
                    for run in span_runs(span, (dx, dy))
                )
    return [cell for cell in cells if cell.text]


def _cell(
    chars: list[dict[str, Any]], size: float, direction: tuple[float, float]
) -> HistoryCell:
    text = "".join(char["c"] for char in chars).strip()
    x0 = min((char["bbox"][0] for char in chars), default=0.0)
    y0 = min((char["bbox"][1] for char in chars), default=0.0)
    y1 = max((char["bbox"][3] for char in chars), default=0.0)
    return HistoryCell(text, x0, (y0 + y1) / 2, size, direction)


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
class HistoryTable:
    """One page of a history export's table.

    ``headers`` are the cells whose text is a column label; ``rows`` hold
    each row's lines per field, in x order; ``unplaced`` are the cells right
    of the header row that fall in no row band, such as the page footer.
    """

    headers: list[HistoryCell]
    rows: list[dict[str, list[str]]]
    unplaced: list[HistoryCell]


def history_table(cells: list[HistoryCell], columns: Mapping[str, str]) -> HistoryTable:
    """Group a page's rotated cells, sorted by x, into rows of named fields.

    ``columns`` maps each header label to its field; the label mapped to
    "date" heads the column that starts every row, at the row's left edge. A
    wrapped cell spreads around that edge but stays short of the next row's.
    The last row on a page is bounded by the usual row pitch, which keeps the
    footer out of it.
    """
    headers = [cell for cell in cells if cell.text in columns]
    if "date" not in {columns[cell.text] for cell in headers}:
        return HistoryTable(headers, [], [])
    header_x = max(cell.x0 for cell in headers)

    def column(cell: HistoryCell) -> str:
        nearest = min(headers, key=lambda h: abs(h.y_mid - cell.y_mid))
        return columns[nearest.text]

    body = [(cell, column(cell)) for cell in cells if cell.x0 > header_x + _X_SLACK]
    starts = [
        cell.x0 for cell, col in body if col == "date" and _DATE_RE.match(cell.text)
    ]
    if not starts:
        return HistoryTable(headers, [], [cell for cell, _ in body])
    pitch = min((b - a for a, b in zip(starts, starts[1:])), default=_ROW_PITCH)
    bounds = [*starts[1:], starts[-1] + pitch]

    rows: list[dict[str, list[str]]] = [{} for _ in starts]
    unplaced: list[HistoryCell] = []
    for cell, col in body:
        for fields, start, stop in zip(rows, starts, bounds, strict=True):
            if start - _X_SLACK <= cell.x0 < stop - _X_SLACK:
                fields.setdefault(col, []).append(cell.text)
                break
        else:
            unplaced.append(cell)
    return HistoryTable(headers, rows, unplaced)
