"""Reader for ICBC online banking's 明细查询文件下载, shared by icbc_debit and icbc_credit."""

from __future__ import annotations

import csv
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .._tabular import find_header_line, header_columns, read_text_lines

ICBC_DETAIL_TITLE = "明细查询文件下载"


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
