"""Shanghai Pudong Development Bank (浦发银行) debit card statement provider."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfWord, open_pdf, word_lines
from ..._tabular import parse_stamp, to_decimal
from ...base import BaseProvider

_TITLE = "上海浦东发展银行个人客户交易流水专用回单"
_ACCOUNT_RE = re.compile(r"账号:\s*(\d+)")
_PERIOD_RE = re.compile(r"起止日期:\s*(\d{8})-(\d{8})")
_CURRENCY_RE = re.compile(r"Currency:\s*([A-Z]{3})")

_DATE = "交易日期"
_TIME = "交易时间"
_ACCOUNT = "交易账号"
_NAME = "交易名称"
_AMOUNT = "交易金额"
_BALANCE = "账户余额"
_COUNTERPARTY = "对手姓名"
_COUNTERPARTY_ACCOUNT = "对手账号"
_SUMMARY = "交易摘要"
_HEADERS = (
    _DATE,
    _TIME,
    _ACCOUNT,
    _NAME,
    _AMOUNT,
    _BALANCE,
    _COUNTERPARTY,
    _COUNTERPARTY_ACCOUNT,
    _SUMMARY,
)
# (x0, y0, x1, y1) of one drawn table cell.
_Box = tuple[float, float, float, float]


def _inside(box: _Box, word: PdfWord) -> bool:
    x0, y0, x1, y1 = box
    return x0 <= word.x0 < x1 and y0 <= word.top < y1


def _cell_of(word: PdfWord, boxes: list[_Box]) -> _Box | None:
    """Return the smallest drawn box holding ``word``.

    A table border or row frame drawn around the cells holds their words too;
    only the innermost box is the word's cell.
    """
    return min(
        (box for box in boxes if _inside(box, word)),
        key=lambda box: (box[2] - box[0]) * (box[3] - box[1]),
        default=None,
    )


def _cell_boxes(page: Any) -> list[_Box]:
    return [
        (item[1].x0, item[1].y0, item[1].x1, item[1].y1)
        for drawing in page.get_drawings()
        for item in drawing["items"]
        if item[0] == "re"
    ]


def _split_name(lines: list[str]) -> tuple[str, str]:
    """Split 交易名称 into the name and the trailing all-digit reference lines.

    Transfers append a serial number and card repayments the card suffix,
    each wrapped onto lines of their own below the name.
    """
    name = lines[:1]
    ref: list[str] = []
    for line in lines[1:]:
        if line.isdigit():
            ref.append(line)
        elif not ref:
            name.append(line)
    return "".join(name), "".join(ref)


@dataclass
class _Row:
    page: int
    cells: dict[str, list[str]] = field(default_factory=dict)

    def text(self, header: str) -> str:
        # SPDB prints cell text without spaces and breaks it at the cell width,
        # inside Latin words too, so the lines of a cell join directly.
        return "".join(self.cells.get(header, []))


@register_provider
class SPDBDebitProvider(BaseProvider):
    """
    Provider for SPDB debit card transaction statements (交易流水专用回单, PDF).

    File format:
    - Title: 上海浦东发展银行个人客户交易流水专用回单
    - Header block: 户名, 账号, 起止日期 (YYYYMMDD-YYYYMMDD), 币种 / Currency
    - Ruled table, header row on the first page only: 交易日期 (YYYYMMDD),
      交易时间 (HHMMSS), 交易账号, 交易名称, 交易金额 (signed, negative =
      outflow), 账户余额, 对手姓名, 对手账号, 交易摘要
    - Each cell is a drawn rectangle, and the cells of a row share its height;
      text wraps at the cell width onto extra lines. A row cut by a page break
      continues at the top of the next page under an empty 交易日期 cell
    """

    provider_id = "spdb_debit"
    provider_name = "浦发银行借记卡"
    supported_formats = [".pdf"]
    content_keywords = [_TITLE]
    per_card_statement = True  # SPDB issues one statement per account
    refund_by_description = True
    REFUND_DESCRIPTION_RE = re.compile("退款")

    def parse(self, file_path: Path) -> list[Transaction]:
        with open_pdf(file_path) as doc:
            header = str(doc[0].get_text()) if doc.page_count else ""
            if _TITLE not in header:
                raise ValueError(f"{file_path}: no SPDB statement title")
            rows = _read_rows(
                file_path,
                [
                    (
                        word_lines(cast(dict[str, Any], page.get_text("rawdict"))),
                        _cell_boxes(page),
                    )
                    for page in doc
                ],
            )

        account = _ACCOUNT_RE.search(header)
        card_last4 = account.group(1)[-4:] if account else None
        currency_match = _CURRENCY_RE.search(header)
        currency = currency_match.group(1) if currency_match else "CNY"
        transactions = [
            self._transaction(row, index, card_last4, currency, file_path)
            for index, row in enumerate(rows, 1)
        ]

        period = _PERIOD_RE.search(header)
        cycle = None
        if period:
            start = parse_stamp(period.group(1), "%Y%m%d")
            end = parse_stamp(period.group(2), "%Y%m%d")
            if start and end:
                cycle = (start.date(), end.date())
        if transactions:
            self.assign_statement_periods(transactions, cycle)
        return transactions

    def _transaction(
        self,
        row: _Row,
        index: int,
        card_last4: str | None,
        currency: str,
        file_path: Path,
    ) -> Transaction:
        where = f"{file_path}: page {row.page}, row {index}"
        tx_date = parse_stamp(row.text(_DATE), "%Y%m%d")
        if tx_date is None:
            raise ValueError(f"{where}: unreadable {_DATE}")
        value = to_decimal(row.text(_AMOUNT))
        if value is None:
            raise ValueError(f"{where}: unreadable {_AMOUNT}")

        # 交易名称 keeps its lines apart: they separate the name from its reference.
        name, reference = _split_name(row.cells.get(_NAME, []))
        tx_time = parse_stamp(row.text(_TIME), "%H%M%S")
        account = row.text(_ACCOUNT)
        metadata = {
            "balance": row.text(_BALANCE),
            "counterparty_account": row.text(_COUNTERPARTY_ACCOUNT),
            "reference": reference,
            "summary": row.text(_SUMMARY),
        }

        return Transaction(
            date=tx_date.date(),
            time=tx_time.time() if tx_time else None,
            # The statement signs outflows negative; expenses are positive here.
            amount=-value,
            currency=currency,
            description=name,
            payee=row.text(_COUNTERPARTY) or None,
            card_last4=account[-4:] if account else card_last4,
            provider=self.provider_id,
            source_file=file_path,
            source_line=index,
            metadata={key: val for key, val in metadata.items() if val},
        )


def _read_rows(
    file_path: Path, pages: list[tuple[list[list[PdfWord]], list[_Box]]]
) -> list[_Row]:
    """Assemble the table rows from each page's lines of words and cell boxes.

    Only words inside a drawn cell belong to the table, which leaves out the
    header block and the page footer. Each column spans the cell holding its
    header label, and each row the height of its 交易日期 cell, since a cell's
    text may sit anywhere within it (vertically centred, say). Words above a
    page's first dated row continue the last row of the previous page.
    """
    columns: dict[str, tuple[float, float]] = {}
    rows: list[_Row] = []
    for page_num, (lines, boxes) in enumerate(pages, 1):
        table = [
            [(word, cell) for word in line if (cell := _cell_of(word, boxes))]
            for line in lines
        ]
        if page_num == 1:
            columns = _columns(file_path, table)
        body_top = max(
            (cell[3] for line in table for word, cell in line if word.text in _HEADERS),
            default=float("-inf"),
        )
        body = [
            [
                (word, column, cell)
                for word, cell in line
                if word.top >= body_top
                and (column := _column_of(columns, word)) is not None
            ]
            for line in table
        ]
        spans = sorted(
            {
                (cell[1], cell[3])
                for line in body
                for _, column, cell in line
                if column == _DATE
            }
        )
        page_rows = [_Row(page_num) for _ in spans]
        carried = rows[-1] if rows else None
        rows.extend(page_rows)
        for line in body:
            texts: dict[tuple[int | None, str], list[str]] = {}
            for word, column, _ in line:
                index = next(
                    (i for i, (y0, y1) in enumerate(spans) if y0 <= word.top < y1),
                    None,
                )
                if index is None and spans and word.top >= spans[0][0]:
                    raise ValueError(
                        f"{file_path}: page {page_num}: a {column} cell lies "
                        f"outside every row with a {_DATE}"
                    )
                texts.setdefault((index, column), []).append(word.text)
            for (index, column), words in texts.items():
                row = carried if index is None else page_rows[index]
                if row is not None:
                    row.cells.setdefault(column, []).append(" ".join(words))
    return rows


def _column_of(columns: dict[str, tuple[float, float]], word: PdfWord) -> str | None:
    return next((h for h, (x0, x1) in columns.items() if x0 <= word.x0 < x1), None)


def _columns(
    file_path: Path, table: list[list[tuple[PdfWord, _Box]]]
) -> dict[str, tuple[float, float]]:
    """Map each header label of the first page to the x span of its cell."""
    columns: dict[str, tuple[float, float]] = {}
    for line in table:
        for word, cell in line:
            if word.text in _HEADERS:
                columns[word.text] = (cell[0], cell[2])
    missing = [header for header in _HEADERS if header not in columns]
    if missing:
        raise ValueError(f"{file_path}: no {', '.join(missing)} column header")
    ordered = sorted(columns.items(), key=lambda item: item[1])
    for (left, (_, left_x1)), (right, (right_x0, _)) in pairwise(ordered):
        if left_x1 > right_x0:
            raise ValueError(
                f"{file_path}: the {left} and {right} column cells overlap"
            )
    return columns
