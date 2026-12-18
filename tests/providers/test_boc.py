from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf
import pytest

from bean_sieve.core.metadata_keys import STATEMENT_CYCLE
from bean_sieve.providers import get_provider
from bean_sieve.providers._pdf import pdf_cells
from bean_sieve.providers.banks.credit.boc import BOCCreditProvider

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "boc_credit"


class TestBOCCreditProvider:
    def test_provider_registration(self):
        provider = get_provider("boc_credit")
        assert isinstance(provider, BOCCreditProvider)
        assert provider.provider_id == "boc_credit"
        assert provider.provider_name == "中国银行信用卡"
        assert ".pdf" in provider.supported_formats

    def test_can_handle(self):
        assert not BOCCreditProvider.can_handle(Path("boc_statement.csv"))
        assert not BOCCreditProvider.can_handle(Path("statement.pdf"))

    @pytest.mark.parametrize(
        "name",
        ["statement.pdf", "BOC_交易流水明细清单_20300403.pdf", "中国银行.PDF"],
    )
    def test_statement_is_claimed_whatever_its_file_name(self, tmp_path, name):
        [example] = EXAMPLE.glob("*.pdf")
        path = tmp_path / name
        path.write_bytes(example.read_bytes())

        assert BOCCreditProvider.can_handle(path)

    def test_pdf_named_with_the_bank_needs_the_title(self, tmp_path):
        path = tmp_path / "中国银行信用卡电子合并账单2030年01月账单.pdf"
        doc = pymupdf.open()
        doc.new_page().insert_text((40, 40), "statement 2030-01-02")
        doc.save(path)
        doc.close()

        assert not BOCCreditProvider.can_handle(path)

    @staticmethod
    def _can_handle_first_page(tmp_path: Path, text: str) -> bool:
        mock_page = MagicMock()
        mock_page.get_text.return_value = text
        mock_doc = MagicMock()
        mock_doc.page_count = 1
        mock_doc.needs_pass = 0
        mock_doc.__getitem__ = MagicMock(return_value=mock_page)
        mock_doc.__enter__.return_value = mock_doc

        file_path = tmp_path / "2030-01_statement.pdf"
        file_path.write_bytes(b"%PDF-1.4")
        with patch("pymupdf.open", return_value=mock_doc):
            return BOCCreditProvider.can_handle(file_path)

    def test_can_handle_by_first_page_title(self, tmp_path):
        assert self._can_handle_first_page(tmp_path, "中国银行信用卡账单\n2030-01-02")

    def test_rejects_other_bank_credit_card_statement(self, tmp_path):
        assert not self._can_handle_first_page(
            tmp_path, "浦发银行信用卡账单\n2030-01-02"
        )

    def test_per_card_statement_flag(self):
        provider = BOCCreditProvider()
        assert provider.per_card_statement is True


class TestBOCDateParsing:
    def test_parse_date_valid(self):
        provider = BOCCreditProvider()
        result = provider._parse_date("2025-12-15")
        assert result == date(2025, 12, 15)

    def test_parse_date_invalid(self):
        provider = BOCCreditProvider()
        assert provider._parse_date("invalid") is None
        assert provider._parse_date("") is None
        assert provider._parse_date(None) is None

    def test_parse_date_malformed(self):
        provider = BOCCreditProvider()
        assert provider._parse_date("2025-13-01") is None
        assert provider._parse_date("2025-12-32") is None


class TestBOCStatementPeriodExtraction:
    def test_filename_period_spans_two_months(self, tmp_path):
        """Filename fallback: span the whole previous-and-current months."""
        file_path = tmp_path / "中国银行信用卡电子合并账单2025年12月账单.PDF"

        assert BOCCreditProvider._filename_period(file_path) == (
            date(2025, 11, 1),
            date(2025, 12, 31),
        )

    def test_closing_date_read_from_the_summary_line(self, tmp_path):
        """Due date then closing date on one line, as the summary prints them."""
        path = _write_pdf(
            tmp_path / "s.pdf",
            [
                [
                    (65, 100, "2030-12-25"),
                    (205, 100, "2030-12-04"),
                    (355, 100, "95.00"),
                    (65, 120, "2030-12-31"),
                ]
            ],
        )
        [first_page] = pdf_cells(path)

        assert BOCCreditProvider()._find_closing_date(first_page) == date(2030, 12, 4)

    def test_cycle_starts_the_day_after_the_closing_a_month_earlier(self):
        [pdf] = EXAMPLE.glob("*.pdf")

        transactions = BOCCreditProvider().parse(pdf)

        assert transactions[0].metadata[STATEMENT_CYCLE] == (
            date(2030, 2, 5),
            date(2030, 3, 4),
        )

    @staticmethod
    def quiet_statement(path: Path, closing: str, card: str) -> Path:
        """A statement printing its closing date and one card without rows."""
        return _write_pdf(
            path,
            [
                [
                    (30, 90, "2030-02-28"),
                    (170, 90, closing),
                    (310, 90, "0.00"),
                    (30, 200, f"(卡号：000000000000{card})"),
                ]
            ],
        )

    @pytest.mark.parametrize(
        ("card", "start"),
        [("1234", date(2030, 2, 21)), ("9999", date(2030, 2, 5))],
    )
    @pytest.mark.parametrize("reverse", [False, True])
    def test_a_quiet_statement_anchors_only_its_own_card(
        self, tmp_path, card, start, reverse
    ):
        """BOC bills per card: the billing day moved for card 1234 only."""
        [example] = EXAMPLE.glob("*.pdf")
        previous = self.quiet_statement(tmp_path / "previous.pdf", "2030-02-20", card)
        provider = BOCCreditProvider()
        paths = [previous, example]
        parsed = {p: provider.parse(p) for p in (paths[::-1] if reverse else paths)}

        by_card = {t.card_last4: t.metadata[STATEMENT_CYCLE] for t in parsed[example]}
        assert by_card["1234"] == (start, date(2030, 3, 4))


def _write_pdf(path: Path, pages: list[list[tuple[float, float, str]]]) -> Path:
    """Write each page's ``(x, baseline, text)`` cells in an 8 pt Chinese font."""
    doc = pymupdf.open()
    for cells in pages:
        page = doc.new_page(width=595, height=842)
        for x, y, text in cells:
            page.insert_text((x, y), text, fontname="china-s", fontsize=8)
    doc.save(path)
    doc.close()
    return path


def _row(
    y: float,
    description: str,
    *,
    expense: str = "",
    deposit: str = "",
    card: str = "1111",
    day: str = "2031-01-02",
) -> list[tuple[float, float, str]]:
    """One table row, its cells at the bank's column positions."""
    cells = [(42, y, day), (135, y, day), (241, y, card), (300, y, description)]
    if deposit:
        cells.append((425, y, deposit))
    if expense:
        cells.append((520, y, expense))
    return [cell for cell in cells if cell[2]]


def _section(y: float, card: str) -> list[tuple[float, float, str]]:
    """A card's section heading and its table header, ending above ``y + 60``."""
    return [
        (20, y, f"卡片(卡号：00000000{card})"),
        (52, y + 20, "交易日"),
        (520, y + 20, "支出"),
        (30, y + 32, "Transaction Date"),
        (508, y + 32, "Expenditure"),
        (230, y + 46, "of Card"),
    ]


def _parse(tmp_path: Path, pages: list[list[tuple[float, float, str]]]):
    path = _write_pdf(tmp_path / "中国银行信用卡电子合并账单2031年01月账单.pdf", pages)
    return BOCCreditProvider().parse(path)


_CARD_A_TABLE = [*_section(100, "1111"), *_row(200, "payee-a", expense="30.00")]


class TestBOCRows:
    def test_adjacent_rows_stay_apart(self, tmp_path):
        """Two rows closer together than a wrapped description's lines."""
        transactions = _parse(
            tmp_path,
            [
                [
                    *_section(100, "1111"),
                    *_row(200, "payee-a", expense="10.00"),
                    *_row(216, "payee-b", expense="20.00"),
                ]
            ],
        )

        assert [(t.description, t.amount) for t in transactions] == [
            ("payee-a", Decimal("10.00")),
            ("payee-b", Decimal("20.00")),
        ]

    def test_wrapped_description_reads_in_printed_order(self, tmp_path):
        """A description wrapped around its row's line joins top to bottom.

        The bank wraps at a fixed width, inside words too, so the lines join
        without a space.
        """
        transactions = _parse(
            tmp_path,
            [
                [
                    *_section(100, "1111"),
                    (300, 190, "PAYEE *SHOP"),
                    *_row(200, "-A /LOC", expense="10.00"),
                    (300, 203, "[汇率1.00]"),
                    *_row(230, "payee-b", deposit="20.00"),
                ]
            ],
        )

        assert [(t.description, t.amount) for t in transactions] == [
            ("PAYEE *SHOP-A /LOC[汇率1.00]", Decimal("10.00")),
            ("payee-b", Decimal("-20.00")),
        ]

    def test_amounts_and_dates(self, tmp_path):
        [txn] = _parse(
            tmp_path,
            [
                [
                    *_section(100, "1111"),
                    (42, 200, "2031-01-02"),
                    (135, 200, "2031-01-03"),
                    (241, 200, "1111"),
                    (300, 200, "payee-a"),
                    (515, 200, "12,000.00"),
                ]
            ],
        )

        assert txn.date == date(2031, 1, 2)
        assert txn.post_date == date(2031, 1, 3)
        assert txn.amount == Decimal("12000.00")
        assert txn.card_last4 == "1111"


class TestBOCTableBoundaries:
    def test_next_card_header_ends_table(self, tmp_path):
        transactions = _parse(
            tmp_path,
            [
                [
                    *_CARD_A_TABLE,
                    (20, 240, "卡片(卡号：00002222)"),
                    (500, 300, "Available Balance"),
                    (40, 330, "外币/USD"),
                    (240, 330, "0.00"),
                    (520, 330, "40.00"),
                ]
            ],
        )

        assert [(t.amount, t.description, t.card_last4) for t in transactions] == [
            (Decimal("30.00"), "payee-a", "1111")
        ]

    def test_trailing_summary_without_loyalty_section_is_dropped(self, tmp_path):
        transactions = _parse(
            tmp_path,
            [
                [
                    *_CARD_A_TABLE,
                    (500, 300, "Available Balance"),
                    (40, 330, "外币/USD"),
                    (240, 330, "0.00"),
                    (520, 330, "40.00"),
                ]
            ],
        )

        assert [(t.amount, t.description) for t in transactions] == [
            (Decimal("30.00"), "payee-a")
        ]


class TestBOCPageBreaks:
    def test_table_continues_on_a_page_without_header(self, tmp_path):
        transactions = _parse(
            tmp_path,
            [
                [*_CARD_A_TABLE, (270, 826, "第 1 页/共 2 页")],
                [
                    (300, 100, "payee-b"),
                    *_row(110, "", expense="40.00", day="2031-01-05"),
                    (300, 113, "loc-b"),
                    (270, 826, "第 2 页/共 2 页"),
                ],
            ],
        )

        assert [(t.amount, t.card_last4) for t in transactions] == [
            (Decimal("30.00"), "1111"),
            (Decimal("40.00"), "1111"),
        ]
        assert transactions[1].description == "payee-bloc-b"

    def test_loyalty_section_closes_the_table_before_the_page_break(self, tmp_path):
        transactions = _parse(
            tmp_path,
            [
                [*_CARD_A_TABLE, (20, 400, "积分奖励计划 Loyalty Plan")],
                [*_row(110, "pts", expense="40.00", day="2031-01-05")],
            ],
        )

        assert [t.amount for t in transactions] == [Decimal("30.00")]


class TestBOCDeviceCardNumber:
    def test_section_card_owns_a_device_token_row(self, tmp_path):
        transactions = _parse(
            tmp_path,
            [
                [
                    *_CARD_A_TABLE,
                    *_row(230, "payee-b", expense="40.00", card="9999"),
                ],
            ],
        )

        assert [t.card_last4 for t in transactions] == ["1111", "1111"]
        assert "device_last4" not in transactions[0].metadata
        assert transactions[1].metadata["device_last4"] == "9999"
