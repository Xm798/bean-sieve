"""China Construction Bank (Asia) (建行(亞洲)) credit card statement provider."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ....core.coverage import Coverage
from ....core.metadata_keys import ORIGINAL_AMOUNT, ORIGINAL_CURRENCY, REFERENCE
from ....core.types import Transaction
from ... import register_provider
from ..._pdf import PdfCell, cell_lines, pdf_cells, pdf_text
from ..._tabular import ENGLISH_MONTHS
from ...base import BaseProvider, ClosingStatement

_FIRST_PAGE_MARKERS = (
    "Credit Card Statement 信用卡月結單",
    "Statement Date 月結單截數日",
    "Combined Credit Limit綜合信用額",
    "閣下之信用卡進支記錄",
)
# Page 1 never names the bank (its logo is an image); later notices do.
_BANK_MARKER = "CCB (Asia) Credit Card"

_PRODUCTS = ("TRAVO World Mastercard",)

_AMOUNT = r"\d{1,3}(?:,\d{3})*\.\d{2}"
_CARD = r"(\d{4} \d{4} \d{4} \d{4})"
_PAGE_RE = re.compile(r"^Page (\d+) of (\d+)$")
_STATEMENT_DATE_RE = re.compile(r"^Statement Date 月結單截數日：(.*)$")
_DATE_RE = re.compile(r"^([A-Z][a-z]{2}) (\d{2}),(\d{4})$")
_PLAIN_AMOUNT_RE = re.compile(rf"^({_AMOUNT})$")
_HKD_AMOUNT_RE = re.compile(rf"^HKD ({_AMOUNT})( CR)?$")
_RMB_AMOUNT_RE = re.compile(rf"^RMB ({_AMOUNT})$")
_FOREIGN_AMOUNT_RE = re.compile(rf"^([A-Z]{{3}}) ({_AMOUNT})( CR)?$")
_RATE_RE = re.compile(r"^EXCHANGE RATE \*\(INCL\. FEES\): (\d+\.\d{4})$")
_REFERENCE_RE = re.compile(r"^\d{23}$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_DASHED_CARD_RE = re.compile(r"^(\d{4})-(\d{4})-(\d{4})-(\d{4})$")
_CAPTION_RE = re.compile(rf"^7-11\(CMC\){_CARD} \d{{3}}$")
_PRODUCT_CARD_RE = re.compile(rf"^(.+) {_CARD}$")
_CARDHOLDER_RE = re.compile(rf"^{_CARD} \S")
_SUMMARY_TITLE_RE = re.compile(rf"^Transaction Summary 交易摘要 {_CARD}$")
_FEES_TITLE_RE = re.compile(
    rf"^Fees & Charges, Finance Charges Summary 收費及費用、財務費用摘要 {_CARD}$"
)

_TOTAL_OUTSTANDING = "Total Outstanding Balance總結欠："
_ACCOUNT_TITLE = "Summary of Your Credit Card Account (s) 閣下之信用卡戶口總覽"
_POINTS_TITLE = "Summary of Your Consolidated Bonus Points 閣下之綜合積分總覽"
_ACTIVITIES_TITLE = "Your Card Activities 閣下之信用卡進支記錄"
_FOREIGN_LABEL = "FOREIGN CURRENCY AMOUNT"
_END = "*** End of Statement***"
_HEADER_EN = ["Trans Date", "Post Date", "New Activity", "Reference No.", "Amount(HKD)"]
_HEADER_ZH = ["交易日期", "過賬日期", "本月之賬項", "參考編號", "金額（港幣）"]
_SUMMARY_HEADER = [
    ["Purchase/ Other", "BALANCE TO BE"],
    ["Previous Balance", "Payment/Credit", "Cash Advance", "Finance Charges", "New Balance"],
    ["-", "+", "Charges", "+", "+", "=", "PAID"],
    ["上次月結單結欠", "已繳付款額/進賬", "現金透支", "財務費用", "本月結餘"],
    ["消費/其他費用", "應付結欠"],
]  # fmt: skip

# Left edges of the card activity columns, and of the notices below them.
_TRANS_X = 63.0
_POST_X = 120.0
_ACTIVITY_X = 176.0
_REFERENCE_X = 384.0
_AMOUNT_X = 487.0
_NOTICE_X = 57.0
_X_TOLERANCE = 3.0
# The Transaction Summary amounts are centred under their headings.
_SUMMARY_CENTRES = (87.0, 164.5, 244.5, 321.0, 395.0, 468.5, 532.0)
_CENTRE_TOLERANCE = 15.0

# The New Activity cell is fixed-width: merchant, city, then country.
_ACTIVITY_WIDTH = 40
_MERCHANT = slice(0, 25)
_CITY = slice(25, 38)
_COUNTRY = slice(38, 40)


@dataclass
class _Line:
    page: int
    cells: list[PdfCell]

    @property
    def texts(self) -> list[str]:
        # The bank pads labels with runs of spaces inside one cell.
        return [" ".join(cell.text.split()) for cell in self.cells]

    @property
    def single(self) -> str | None:
        return self.texts[0] if len(self.cells) == 1 else None


@dataclass
class _Row:
    number: int
    trans: date
    post: date
    merchant: str
    city: str
    country: str
    reference: str
    amount: Decimal
    credit: bool
    foreign: tuple[str, Decimal, bool] | None = None
    rate: str | None = None


@dataclass
class _Summary:
    previous: Decimal
    payments: Decimal
    purchases: Decimal
    cash_advance: Decimal
    finance_charges: Decimal
    new_balance: Decimal
    to_be_paid: Decimal


@dataclass
class _Statement:
    closing: date
    card: str
    rows: list[_Row]


def _at(cell: PdfCell, x: float) -> bool:
    return abs(cell.x0 - x) <= _X_TOLERANCE


def _amount(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


class _Reader:
    """Reads one statement and checks it against its own printed totals."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path
        self.card: str | None = None

    def error(self, message: str) -> ValueError:
        return ValueError(
            f"CCB (Asia) credit card statement {self.file_path}: {message}"
        )

    def read(self) -> _Statement:
        lines = self.read_pages()
        closing = self.statement_date(lines)
        account = self.index(lines, _ACCOUNT_TITLE)
        points = self.index(lines, _POINTS_TITLE)
        activities = self.index(lines, _ACTIVITIES_TITLE)
        summary = next(
            (
                i
                for i, line in enumerate(lines)
                if line.single and _SUMMARY_TITLE_RE.match(line.single)
            ),
            None,
        )
        if summary is None:
            raise self.error("no Transaction Summary")
        if not account < points < activities < summary:
            raise self.error("sections are not in the expected order")

        outstanding = self.total_outstanding(lines[:account])
        statement_balance = self.account_summary(lines[account + 1 : points])
        rows = self.activities(lines[activities + 1 : summary], closing)
        totals = self.transaction_summary(lines[summary:])
        self.check_totals(rows, totals, outstanding, statement_balance)
        assert self.card is not None
        return _Statement(closing, self.card[-4:], rows)

    def read_pages(self) -> list[_Line]:
        pages = [cell_lines(cells) for cells in pdf_cells(self.file_path)]
        lines: list[_Line] = []
        for number, page in enumerate(pages, start=1):
            marker = (
                _PAGE_RE.match(" ".join(page[0][0].text.split()))
                if page and len(page[0]) == 1
                else None
            )
            if not marker or marker.groups() != (str(number), str(len(pages))):
                raise self.error(
                    f"page {number} is not marked 'Page {number} of {len(pages)}'"
                )
            lines.extend(_Line(number, cells) for cells in page[1:])
        return lines

    def statement_date(self, lines: list[_Line]) -> date:
        found = [
            match.group(1)
            for line in lines
            for text in line.texts
            if (match := _STATEMENT_DATE_RE.match(text))
        ]
        if len(found) != 1:
            raise self.error(f"expected one Statement Date, found {len(found)}")
        return self.date(found[0], "Statement Date")

    def date(self, text: str, label: str) -> date:
        match = _DATE_RE.match(text)
        if match and match.group(1) in ENGLISH_MONTHS:
            try:
                return date(
                    int(match.group(3)),
                    ENGLISH_MONTHS[match.group(1)],
                    int(match.group(2)),
                )
            except ValueError:
                pass
        raise self.error(f"invalid {label}")

    def index(self, lines: list[_Line], title: str) -> int:
        found = [i for i, line in enumerate(lines) if line.single == title]
        if len(found) != 1:
            raise self.error(f"expected one '{title}' title, found {len(found)}")
        return found[0]

    def match_card(self, digits: str, where: str) -> None:
        digits = digits.replace(" ", "").replace("-", "")
        if self.card is None:
            self.card = digits
        elif digits != self.card:
            raise self.error(
                f"the card number on the {where} differs from the account summary"
            )

    def total_outstanding(self, header: list[_Line]) -> Decimal:
        """Read the HKD Total Outstanding Balance; the RMB one below it must be zero."""
        values = [
            line.cells[i + 1]
            for line in header
            for i, text in enumerate(line.texts[:-1])
            if text == _TOTAL_OUTSTANDING
        ]
        hkd = _HKD_AMOUNT_RE.match(values[0].text) if len(values) == 1 else None
        if hkd is None or hkd.group(2):
            raise self.error("no HKD Total Outstanding Balance")
        rmb = [
            match
            for line in header
            for cell in line.cells
            if _at(cell, values[0].x0)
            and cell.top > values[0].top
            and (match := _RMB_AMOUNT_RE.match(cell.text))
        ]
        if len(rmb) != 1:
            raise self.error("no RMB Total Outstanding Balance")
        if _amount(rmb[0].group(1)) != 0:
            raise self.error("an RMB card account with a balance is not supported")
        return _amount(hkd.group(1))

    def account_summary(self, block: list[_Line]) -> Decimal:
        """Check the single card account entry and return its Statement Balance.

        The block holds three column-header lines, then the product line, the
        values line (currency, Statement Balance, Balance to be paid, Minimum
        Payment, Autopay Amount, Payment Due Date) and the dashed card number.
        """
        if len(block) != 6:
            raise self.error(
                "the account summary does not list exactly one card account"
            )
        product, values, card = block[3:]
        if product.single not in _PRODUCTS:
            raise self.error("unsupported card product in the account summary")
        texts = values.texts
        if (
            len(texts) != 6
            or texts[0] != "HKD"
            or not all(_PLAIN_AMOUNT_RE.match(t) for t in texts[1:5])
        ):
            raise self.error("unrecognised account summary values")
        self.date(texts[5], "Payment Due Date")
        number = _DASHED_CARD_RE.match(card.single or "")
        if number is None:
            raise self.error("no card number in the account summary")
        self.match_card("".join(number.groups()), "account summary")
        balance, to_be_paid = _amount(texts[1]), _amount(texts[2])
        if balance != to_be_paid:
            raise self.error("Statement Balance differs from Balance to be paid")
        return balance

    def activities(self, block: list[_Line], closing: date) -> list[_Row]:
        k = 0
        if k < len(block) and (caption := _CAPTION_RE.match(block[k].single or "")):
            self.match_card(caption.group(1), "payment slip caption")
            k += 1
        heading = (
            _PRODUCT_CARD_RE.match(block[k].single or "") if k < len(block) else None
        )
        if heading is None or heading.group(1) not in _PRODUCTS:
            raise self.error("no supported product line above the card activities")
        self.match_card(heading.group(2), "card activities heading")
        k += 1
        if [line.texts for line in block[k : k + 2]] != [_HEADER_EN, _HEADER_ZH]:
            raise self.error("unrecognised card activities column header")
        k += 2
        number = self.cardholder(block[k]) if k < len(block) else None
        if number is None:
            raise self.error("no cardholder line in the card activities")
        self.match_card(number, "cardholder line")
        return self.rows(block[k + 1 :], block[k].page, closing)

    @staticmethod
    def cardholder(line: _Line) -> str | None:
        """Return the card number of a cardholder line (card number, then the name)."""
        if not (line.single and _at(line.cells[0], _ACTIVITY_X)):
            return None
        match = _CARDHOLDER_RE.match(line.single)
        return match.group(1) if match else None

    def rows(self, body: list[_Line], page: int, closing: date) -> list[_Row]:
        """Read the card activity rows, each a main line and its sub-lines.

        A page break may fall anywhere in the table, even inside a row; each
        continuation page repeats the column header first.
        """
        rows: list[_Row] = []
        current: _Row | None = None
        notices = False
        k = 0
        while k < len(body):
            line = body[k]
            if line.page != page:
                page = line.page
                if [b.texts for b in body[k : k + 2]] == [_HEADER_EN, _HEADER_ZH]:
                    k += 2
                    continue
                if not notices:
                    raise self.error(
                        f"page {page} continues the card activities without the column header"
                    )
            k += 1
            if _at(line.cells[0], _NOTICE_X):
                notices = True
                continue
            if notices:
                raise self.error(
                    f"unexpected line below the card activity notices on page {page}"
                )
            if self.main_line(line):
                if current is not None:
                    rows.append(self.complete(current))
                current = self.parse_main(line, len(rows) + 1, closing)
            elif foreign := self.foreign_line(line):
                if current is None or current.foreign is not None:
                    raise self.error(
                        f"foreign-currency line out of place on page {page}"
                    )
                currency, amount, credit = foreign.groups()
                current.foreign = (currency, _amount(amount), bool(credit))
            elif rate := self.rate_line(line):
                if (
                    current is None
                    or current.foreign is None
                    or current.rate is not None
                ):
                    raise self.error(f"exchange-rate line out of place on page {page}")
                current.rate = rate.group(1)
            elif self.cardholder(line):
                raise self.error(
                    "a second cardholder line (supplementary card) is not supported"
                )
            else:
                raise self.error(
                    f"unrecognised line in the card activities on page {page}"
                )
        if current is not None:
            rows.append(self.complete(current))
        if not rows:
            raise self.error("a statement without card activities is not supported")
        return rows

    @staticmethod
    def main_line(line: _Line) -> bool:
        return len(line.cells) == 5 and _at(line.cells[0], _TRANS_X)

    @staticmethod
    def foreign_line(line: _Line) -> re.Match[str] | None:
        texts = line.texts
        if (
            len(texts) == 2
            and texts[0] == _FOREIGN_LABEL
            and _at(line.cells[0], _ACTIVITY_X)
            and _at(line.cells[1], _REFERENCE_X)
        ):
            return _FOREIGN_AMOUNT_RE.match(texts[1])
        return None

    @staticmethod
    def rate_line(line: _Line) -> re.Match[str] | None:
        if line.single and _at(line.cells[0], _ACTIVITY_X):
            return _RATE_RE.match(line.single)
        return None

    def parse_main(self, line: _Line, number: int, closing: date) -> _Row:
        cells = line.cells
        texts = line.texts
        activity = cells[2].text
        amount = _HKD_AMOUNT_RE.match(texts[4])
        if not (
            all(
                _at(c, x)
                for c, x in zip(
                    cells,
                    (_TRANS_X, _POST_X, _ACTIVITY_X, _REFERENCE_X, _AMOUNT_X),
                    strict=True,
                )
            )
            and len(activity) == _ACTIVITY_WIDTH
            and _COUNTRY_RE.match(activity[_COUNTRY])
            and _REFERENCE_RE.match(texts[3])
            and amount
        ):
            raise self.error(f"unrecognised transaction row {number}")
        trans = self.date(texts[0], f"Trans Date in row {number}")
        post = self.date(texts[1], f"Post Date in row {number}")
        if not trans <= post <= closing:
            raise self.error(
                f"row {number} is not dated Trans Date <= Post Date <= Statement Date"
            )
        value = _amount(amount.group(1))
        if value == 0:
            raise self.error(f"row {number} has a zero amount")
        return _Row(
            number=number,
            trans=trans,
            post=post,
            merchant=activity[_MERCHANT].strip(),
            city=activity[_CITY].strip(),
            country=activity[_COUNTRY],
            reference=texts[3],
            amount=value,
            credit=bool(amount.group(2)),
        )

    def complete(self, row: _Row) -> _Row:
        if row.foreign is None:
            raise self.error(
                f"row {row.number}: a transaction row without foreign-currency "
                "lines is not a layout this parser has seen"
            )
        if row.rate is None:
            raise self.error(f"row {row.number} has no exchange-rate line")
        currency, _, credit = row.foreign
        if currency == "HKD":
            raise self.error(f"row {row.number} has an HKD foreign-currency amount")
        if credit != row.credit:
            raise self.error(
                f"row {row.number}: CR on the HKD amount and the foreign amount disagree"
            )
        return row

    def transaction_summary(self, block: list[_Line]) -> _Summary:
        """Read the Transaction Summary values; its title and header may repeat on the next page."""
        summary: _Summary | None = None
        k = 0
        while k < len(block):
            line = block[k]
            title = _SUMMARY_TITLE_RE.match(line.single or "")
            if title:
                self.match_card(title.group(1), "Transaction Summary")
                if [b.texts for b in block[k + 1 : k + 6]] != _SUMMARY_HEADER:
                    raise self.error("unrecognised Transaction Summary header")
                k += 6
                if k < len(block) and not _SUMMARY_TITLE_RE.match(
                    block[k].single or ""
                ):
                    if summary is not None:
                        raise self.error(
                            "more than one Transaction Summary values line"
                        )
                    summary = self.summary_values(block[k])
                    k += 1
                continue
            if summary is None:
                raise self.error(
                    f"unrecognised line in the Transaction Summary on page {line.page}"
                )
            if line.single == _END:
                return summary
            if fees := _FEES_TITLE_RE.match(line.single or ""):
                self.match_card(fees.group(1), "Fees & Charges summary")
            k += 1
        if summary is None:
            raise self.error("the Transaction Summary has no values")
        raise self.error("no '*** End of Statement***' marker")

    def summary_values(self, line: _Line) -> _Summary:
        if len(line.cells) != len(_SUMMARY_CENTRES) or not all(
            _PLAIN_AMOUNT_RE.match(text)
            and abs((cell.x0 + cell.x1) / 2 - centre) <= _CENTRE_TOLERANCE
            for cell, text, centre in zip(line.cells, line.texts, _SUMMARY_CENTRES)
        ):
            raise self.error("unrecognised Transaction Summary values")
        return _Summary(*(_amount(text) for text in line.texts))

    def check_totals(
        self,
        rows: list[_Row],
        totals: _Summary,
        outstanding: Decimal,
        statement_balance: Decimal,
    ) -> None:
        if totals.cash_advance or totals.finance_charges:
            raise self.error("cash advances and finance charges are not supported")
        if totals.previous - totals.payments + totals.purchases != totals.new_balance:
            raise self.error(
                "the Transaction Summary does not add up to its New Balance"
            )
        if not (
            totals.new_balance == totals.to_be_paid == statement_balance == outstanding
        ):
            raise self.error(
                "New Balance, Balance to be paid, Statement Balance and Total Outstanding Balance differ"
            )
        debits = sum((r.amount for r in rows if not r.credit), Decimal(0))
        credits = sum((r.amount for r in rows if r.credit), Decimal(0))
        if debits != totals.purchases or credits != totals.payments:
            raise self.error(
                "the card activities do not add up to the Transaction Summary"
            )


@register_provider
class CCBAsiaCreditProvider(BaseProvider):
    """
    China Construction Bank (Asia) credit card PDF statement.

    One HKD card account per statement. Every row prints a Trans Date, a Post
    Date, a fixed-width merchant / city / country cell, a 23-digit reference
    and an HKD amount (``CR`` for credits), followed by the foreign-currency
    amount and the exchange rate. Only the closing Statement Date is printed,
    so the cycle starts after the previous statement of the run.
    """

    provider_id = "ccbasia_credit"
    provider_name = "建银亚洲信用卡"
    supported_formats = [".pdf"]
    # The statement asks for each card account to be settled on its own.
    per_card_statement = True

    def __init__(self) -> None:
        super().__init__()
        self._statements: dict[Path, tuple[ClosingStatement, str]] = {}

    @classmethod
    def _match_content(cls, file_path: Path) -> bool:
        try:
            first = cls._read_pdf_first_page(file_path)
            if not all(marker in first for marker in _FIRST_PAGE_MARKERS):
                return False
            return _BANK_MARKER in pdf_text(file_path)
        except Exception:
            return False

    def parse(self, file_path: Path) -> list[Transaction]:
        statement = _Reader(file_path).read()
        transactions = sorted(
            (
                self._transaction(row, statement.card, file_path)
                for row in statement.rows
            ),
            key=lambda txn: txn.booked_date,
        )
        card = statement.card
        record = self.stamp_closing_cycle(transactions, statement.closing, cards=[card])
        self._statements[file_path] = (record, card)
        return transactions

    def coverage(
        self, file_path: Path, transactions: list[Transaction]
    ) -> list[Coverage]:
        """Cover the card for the cycle ending on the printed Statement Date.

        Requires parse() of file_path on this provider, and of every file of
        the run before the cycle is final: reads the statement it kept.
        """
        if file_path not in self._statements:
            raise RuntimeError(f"coverage() of {file_path} before parse()")
        statement, card = self._statements[file_path]
        assert statement.cycle is not None
        # Every row posted after the previous statement closed, so a row
        # posted before an estimated cycle start moves the start back to it.
        start = min([statement.cycle[0], *(t.booked_date for t in statement.rows)])
        rows = [t for t in transactions if t.card_last4 == card]
        return [Coverage(card, start, statement.cycle[1], rows=rows)]

    def _transaction(self, row: _Row, card: str, file_path: Path) -> Transaction:
        assert row.foreign is not None
        currency, foreign_amount, _ = row.foreign
        return Transaction(
            date=row.trans,
            post_date=row.post,
            amount=-row.amount if row.credit else row.amount,
            currency="HKD",
            description=self.clean_text(f"{row.merchant} {row.city} {row.country}"),
            payee=row.merchant,
            card_last4=card,
            provider=self.provider_id,
            source_file=file_path,
            source_line=row.number,
            metadata={
                REFERENCE: row.reference,
                "country": row.country,
                ORIGINAL_AMOUNT: foreign_amount,
                ORIGINAL_CURRENCY: currency,
                "exchange_rate": row.rate,
            },
        )
