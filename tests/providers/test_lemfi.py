from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve.core.coverage import CoverageEntry, select
from bean_sieve.providers import PROVIDERS, get_provider
from bean_sieve.providers.banks.debit.lemfi import LemfiProvider

HEADER = "Date,Description,Details,Money out (USD),Money in (USD),Balance (USD)"

ROWS = [
    '"Jan 03, 2031 09:15","Topup via BANK A, CO. *0000",Via Apple Pay,,318.70,350.30',
    '"Jan 03, 2031 21:47",Sent money to PAYEE A,"WalletPay, +10000000000",96.85,,253.45',
    '"Jan 07, 2031 18:42",Received cash back,,,3.95,257.40',
    '"Feb 11, 2031 07:05",Topup via BANK B *0000,Via Apple Pay,,"1,392.80","1,650.20"',
    '"Feb 11, 2031 07:05",Sent money to PAYEE B,"Bank, 000000000000, Purpose",712.35,,937.85',
    '"Feb 11, 2031 07:05",Sent money to PAYEE B,"Bank, 000000000000, Purpose",468.40,,469.45',
]


def write_csv(
    tmp_path: Path,
    rows: list[str],
    header: str = HEADER,
    name: str = "statement.csv",
) -> Path:
    path = tmp_path / name
    path.write_text("\ufeff" + "\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def parse(path: Path) -> list:
    return LemfiProvider().parse(path)


class TestDetection:
    def test_registered(self) -> None:
        provider = get_provider("lemfi")
        assert isinstance(provider, LemfiProvider)
        assert provider.supported_formats == [".csv"]

    def test_claims_header_under_any_name(self, tmp_path: Path) -> None:
        path = write_csv(tmp_path, ROWS, name="renamed.csv")
        assert LemfiProvider.can_handle(path)

    def test_claims_header_without_bom(self, tmp_path: Path) -> None:
        path = tmp_path / "statement.csv"
        path.write_text(HEADER + "\n" + ROWS[0] + "\n", encoding="utf-8")
        assert LemfiProvider.can_handle(path)

    def test_claims_other_currency(self, tmp_path: Path) -> None:
        path = write_csv(tmp_path, [], header=HEADER.replace("USD", "EUR"))
        assert LemfiProvider.can_handle(path)

    @pytest.mark.parametrize(
        "header",
        [
            HEADER.replace("(USD),Balance", "(EUR),Balance"),
            HEADER.replace("USD", "usd"),
            HEADER.replace("Details,", ""),
            HEADER + ",Extra",
            HEADER.replace("Money in", "Money In"),
            "Date,Amount,Balance",
        ],
    )
    def test_rejects_other_headers(self, tmp_path: Path, header: str) -> None:
        assert not LemfiProvider.can_handle(write_csv(tmp_path, [], header=header))

    def test_lemfi_name_alone_is_not_enough(self, tmp_path: Path) -> None:
        path = tmp_path / "Lemfi_20310101-20310131.csv"
        path.write_text("a,b,c\n", encoding="utf-8")
        assert not LemfiProvider.can_handle(path)

    def test_no_other_provider_claims_it(self, tmp_path: Path) -> None:
        path = write_csv(tmp_path, ROWS, name="Lemfi_20310103-20310211.csv")
        claimants = [pid for pid, cls in PROVIDERS.items() if cls.can_handle(path)]
        assert claimants == ["lemfi"]


class TestParse:
    def test_rows(self, tmp_path: Path) -> None:
        txns = parse(write_csv(tmp_path, ROWS))
        assert [(t.amount, t.metadata["balance"]) for t in txns] == [
            (Decimal("-318.70"), "350.30"),
            (Decimal("96.85"), "253.45"),
            (Decimal("-3.95"), "257.40"),
            (Decimal("-1392.80"), "1650.20"),
            (Decimal("712.35"), "937.85"),
            (Decimal("468.40"), "469.45"),
        ]
        first = txns[0]
        assert first.date == date(2031, 1, 3)
        assert first.time == time(9, 15)
        assert first.description == "Topup via BANK A, CO. *0000"
        assert first.source_line == 2
        assert txns[-1].source_line == 7
        for txn in txns:
            assert txn.currency == "USD"
            assert txn.card_last4 == "USD"
            assert txn.order_id is None
            assert txn.payee is None
            assert txn.fee is None
            assert txn.post_date is None
            assert txn.provider == "lemfi"
            assert set(txn.metadata) == {"balance"}
            assert txn.statement_period == (date(2031, 1, 3), date(2031, 2, 11))

    def test_details_not_emitted(self, tmp_path: Path) -> None:
        txns = parse(write_csv(tmp_path, ROWS))
        dumped = " ".join(str(t.model_dump()) for t in txns)
        assert "WalletPay" not in dumped
        assert "Apple Pay" not in dumped

    def test_crlf_line_endings(self, tmp_path: Path) -> None:
        path = tmp_path / "statement.csv"
        path.write_bytes(
            ("\ufeff" + "\r\n".join([HEADER, *ROWS]) + "\r\n").encode("utf-8")
        )
        assert LemfiProvider.can_handle(path)
        lf = parse(write_csv(tmp_path, ROWS, name="lf.csv"))
        assert parse(path) == [t.model_copy(update={"source_file": path}) for t in lf]

    def test_header_only(self, tmp_path: Path) -> None:
        path = write_csv(tmp_path, [])
        assert parse(path) == []
        assert LemfiProvider().coverage(path, []) == []

    def test_every_english_month(self, tmp_path: Path) -> None:
        months = [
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
        rows = [
            f'"{m} 0{1 + i % 9}, 2031 10:00",Received cash back,,,3.00,{3 * (i + 1)}.00'
            for i, m in enumerate(months)
        ]
        txns = parse(write_csv(tmp_path, rows))
        assert [t.date.month for t in txns] == list(range(1, 13))


class TestCoverage:
    def test_export_over_row_span(self, tmp_path: Path) -> None:
        path = write_csv(tmp_path, ROWS)
        txns = parse(path)
        [coverage] = LemfiProvider().coverage(path, txns)
        assert (coverage.account, coverage.start, coverage.end) == (
            "USD",
            date(2031, 1, 3),
            date(2031, 2, 11),
        )
        assert coverage.rows == txns
        assert (coverage.source, coverage.clip, coverage.itemized) == (
            "export",
            True,
            True,
        )

    def test_overlapping_export_keeps_only_new_days(self, tmp_path: Path) -> None:
        provider = LemfiProvider()
        first = write_csv(tmp_path, ROWS[:3], name="first.csv")
        second = write_csv(
            tmp_path,
            [*ROWS[2:3], '"Jan 09, 2031 08:00",Received cash back,,,2.30,259.70'],
            name="second.csv",
        )
        entries = [
            CoverageEntry(provider.provider_id, path, coverage)
            for path in (first, second)
            for coverage in provider.coverage(path, parse(path))
        ]
        rows = [row for entry in entries for row in entry.coverage.rows]
        kept = select(entries).keep(rows)
        assert [(t.source_file.name, t.date) for t in kept] == [
            ("first.csv", date(2031, 1, 3)),
            ("first.csv", date(2031, 1, 3)),
            ("first.csv", date(2031, 1, 7)),
            ("second.csv", date(2031, 1, 9)),
        ]

    def test_overlap_in_either_order_keeps_each_row_once(self, tmp_path: Path) -> None:
        provider = LemfiProvider()
        first = write_csv(tmp_path, ROWS[:3], name="first.csv")
        second = write_csv(tmp_path, ROWS[2:], name="second.csv")
        for order in ((first, second), (second, first)):
            entries = [
                CoverageEntry(provider.provider_id, path, coverage)
                for path in order
                for coverage in provider.coverage(path, parse(path))
            ]
            rows = [row for entry in entries for row in entry.coverage.rows]
            kept = select(entries).keep(rows)
            assert sorted(t.metadata["balance"] for t in kept) == sorted(
                t.metadata["balance"] for t in parse(write_csv(tmp_path, ROWS))
            )


def _bad_row(tmp_path: Path, row: str) -> Path:
    rows = list(ROWS)
    rows[1] = row
    return write_csv(tmp_path, rows)


class TestIntegrity:
    def test_not_a_header(self, tmp_path: Path) -> None:
        path = write_csv(tmp_path, ROWS, header="Date,Amount,Balance")
        with pytest.raises(ValueError, match="not a Lemfi statement header"):
            parse(path)

    def test_empty_file(self, tmp_path: Path) -> None:
        path = tmp_path / "statement.csv"
        path.write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match="not a Lemfi statement header"):
            parse(path)

    def test_unsupported_currency(self, tmp_path: Path) -> None:
        path = write_csv(tmp_path, [], header=HEADER.replace("USD", "EUR"))
        with pytest.raises(ValueError, match=r"Lemfi EUR export not supported"):
            parse(path)

    def test_mixed_currencies(self, tmp_path: Path) -> None:
        header = HEADER.replace("(USD),Balance", "(EUR),Balance")
        path = write_csv(tmp_path, ROWS, header=header)
        with pytest.raises(ValueError, match="different currencies"):
            parse(path)

    @pytest.mark.parametrize(
        ("row", "message"),
        [
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,96.85,,253.45,', "6 cells"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,96.85,,253.45', "6 cells"),
            ('"Jan 3, 2031 21:47",Sent money to PAYEE A,x,96.85,,253.45', "date"),
            ('"Jan 03, 2031 21:47:30",Sent money to PAYEE A,x,96.85,,253.45', "date"),
            ('"JAN 03, 2031 21:47",Sent money to PAYEE A,x,96.85,,253.45', "date"),
            ('"Jun 31, 2031 21:47",Sent money to PAYEE A,x,96.85,,253.45', "date"),
            ('"Jan 03, 2031 24:00",Sent money to PAYEE A,x,96.85,,253.45', "date"),
            ('"Jan 03, 2031 21:47",,x,96.85,,253.45', "Description"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,96.85,5.00,253.45', "exactly one"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,,,253.45', "exactly one"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,-96.85,,253.45', "amount"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,$96.85,,253.45', "amount"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,96.8,,253.45', "amount"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,1392.80,,253.45', "amount"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,0.00,,350.30', "zero amount"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,96.85,,', "amount"),
            ('"Jan 03, 2031 21:47",Sent money to PAYEE A,x,96.85,,253.44', "balance"),
            ('"Jan 03, 2031 09:14",Sent money to PAYEE A,x,96.85,,253.45', "before"),
        ],
    )  # fmt: skip
    def test_bad_row(self, tmp_path: Path, row: str, message: str) -> None:
        path = _bad_row(tmp_path, row)
        with pytest.raises(ValueError, match=message) as excinfo:
            parse(path)
        assert f"{path} row 3" in str(excinfo.value)

    def test_first_row_sets_no_opening_requirement(self, tmp_path: Path) -> None:
        rows = ['"Jan 03, 2031 09:15",Received cash back,,,6.00,"7,420.00"']
        assert parse(write_csv(tmp_path, rows))[0].metadata["balance"] == "7420.00"
