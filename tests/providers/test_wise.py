import csv
import io
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from bean_sieve.api import full_reconcile
from bean_sieve.core.metadata_keys import IS_REFUND, REFERENCE
from bean_sieve.core.types import ReconcileContext, Transaction
from bean_sieve.providers import auto_detect_provider
from bean_sieve.providers.banks.debit.wise import HEADER, WiseProvider

HEADER_LINE = (
    '"TransferWise ID",Date,"Date Time",Amount,Currency,Description,'
    '"Payment Reference","Running Balance","Exchange From","Exchange To",'
    '"Exchange Rate","Payer Name","Payee Name","Payee Account Number",Merchant,'
    '"Card Last Four Digits","Card Holder Full Name",Attachment,Note,'
    '"Total fees","Exchange To Amount","Transaction Type",'
    '"Transaction Details Type"'
)


def _row(
    tx_id: str,
    stamp: str,
    amount: str,
    balance: str,
    tx_type: str,
    details: str,
    *,
    currency: str = "EUR",
    description: str = "desc-a",
    total_fees: str = "0.00",
    **cells: str,
) -> dict[str, str]:
    row = dict.fromkeys(HEADER, "")
    row.update(
        {
            "TransferWise ID": tx_id,
            "Date": stamp[:10],
            "Date Time": stamp,
            "Amount": amount,
            "Currency": currency,
            "Description": description,
            "Running Balance": balance,
            "Total fees": total_fees,
            "Transaction Type": tx_type,
            "Transaction Details Type": details,
        }
    )
    for key, value in cells.items():
        row[key.replace("_", " ")] = value
    return row


DEPOSIT = _row(
    "TRANSFER-7000000001",
    "02-03-2031 09:15:20.100",
    "538.08",
    "538.08",
    "CREDIT",
    "DEPOSIT",
    Payment_Reference="ref-a",
    Payer_Name="PAYER A",
)
CONVERSION_FEE = _row(
    "FEE-BALANCE-7100000001",
    "03-03-2031 10:00:00.200",
    "-1.22",
    "536.86",
    "DEBIT",
    "CONVERSION",
    total_fees="0",
)
CONVERSION_SELL = _row(
    "BALANCE-7100000001",
    "03-03-2031 10:00:00.201",
    "-308.31",
    "228.55",
    "DEBIT",
    "CONVERSION",
    total_fees="1.22",
    Exchange_From="EUR",
    Exchange_To="USD",
    Exchange_Rate="1.12000",
    Exchange_To_Amount="345.31",
)
TRANSFER_FEE = _row(
    "FEE-TRANSFER-7000000002",
    "05-03-2031 14:30:10.300",
    "-2.37",
    "226.18",
    "DEBIT",
    "TRANSFER",
    total_fees="0",
    Payee_Name="Wise",
)
TRANSFER_OUT = _row(
    "TRANSFER-7000000002",
    "05-03-2031 14:30:10.301",
    "-143.70",
    "82.48",
    "DEBIT",
    "TRANSFER",
    total_fees="2.37",
    Payee_Name="PAYEE B",
    Payee_Account_Number="XX00 0000 0000 0000 00",
)
TRANSFER_RETURN = _row(
    "TRANSFER-7000000002",
    "06-03-2031 08:00:00.400",
    "146.07",
    "228.55",
    "CREDIT",
    "TRANSFER",
    total_fees="2.37",
    Payee_Name="PAYEE B",
    Payee_Account_Number="XX00 0000 0000 0000 00",
)
TOP_UP = _row(
    "TRANSFER-7000000003",
    "08-03-2031 18:45:00.500",
    "94.69",
    "323.24",
    "CREDIT",
    "MONEY_ADDED",
)
# Oldest first; files list them newest first.
EUR_ROWS = [
    DEPOSIT,
    CONVERSION_FEE,
    CONVERSION_SELL,
    TRANSFER_FEE,
    TRANSFER_OUT,
    TRANSFER_RETURN,
    TOP_UP,
]

CONVERSION_BUY = _row(
    "BALANCE-7100000001",
    "03-03-2031 10:00:00.201",
    "345.31",
    "345.31",
    "CREDIT",
    "CONVERSION",
    currency="USD",
    Exchange_From="EUR",
    Exchange_To="USD",
    Exchange_Rate="1.12000",
    Exchange_To_Amount="345.31",
)
DIRECT_DEBIT = _row(
    "DIRECT_DEBIT-71000002",
    "07-03-2031 07:20:30.600",
    "-23.45",
    "321.86",
    "DEBIT",
    "DIRECT_DEBIT",
    currency="USD",
    Payment_Reference="dd-ref-c",
    Merchant="MERCHANT C",
)
USD_TRANSFER = _row(
    "TRANSFER-7000000004",
    "09-03-2031 22:10:05.700",
    "-97.85",
    "224.01",
    "DEBIT",
    "TRANSFER",
    currency="USD",
    Payee_Name="PAYEE D",
)
USD_ROWS = [CONVERSION_BUY, DIRECT_DEBIT, USD_TRANSFER]


def _write(path: Path, rows: list[dict[str, str]], header: str = HEADER_LINE) -> Path:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in reversed(rows):
        writer.writerow(row[name] for name in HEADER)
    path.write_text(header + "\n" + buffer.getvalue(), encoding="utf-8")
    return path


def _parse(tmp_path: Path, rows: list[dict[str, str]]) -> list[Transaction]:
    return WiseProvider().parse(_write(tmp_path / "Wise_EUR.csv", rows))


def _with(row: dict[str, str], **cells: str) -> dict[str, str]:
    return {**row, **{key.replace("_", " "): value for key, value in cells.items()}}


class TestDetection:
    def test_claims_the_balance_statement_by_header(self, tmp_path: Path) -> None:
        path = _write(tmp_path / "export.csv", EUR_ROWS)
        assert WiseProvider.can_handle(path)
        provider = auto_detect_provider(path)
        assert provider is not None and provider.provider_id == "wise"

    def test_header_only_file_is_claimed(self, tmp_path: Path) -> None:
        assert WiseProvider.can_handle(_write(tmp_path / "a.csv", []))

    def test_rejects_other_headers_and_names(self, tmp_path: Path) -> None:
        renamed = HEADER_LINE.replace('"Running Balance"', '"Balance"')
        assert not WiseProvider.can_handle(_write(tmp_path / "a.csv", [], renamed))
        other = tmp_path / "otherwise_wise.csv"
        other.write_text("ID,Status,Direction\n", encoding="utf-8")
        assert not WiseProvider.can_handle(other)

    def test_pdf_is_not_claimed(self, tmp_path: Path) -> None:
        path = tmp_path / "Wise_EUR_20310301-20310331.pdf"
        path.write_text(HEADER_LINE + "\n", encoding="utf-8")
        assert not WiseProvider.can_handle(path)


class TestParse:
    def test_rows_oldest_first_with_fees_folded(self, tmp_path: Path) -> None:
        txns = _parse(tmp_path, EUR_ROWS)

        assert [t.order_id for t in txns] == [
            "TRANSFER-7000000001",
            "BALANCE-7100000001",
            "TRANSFER-7000000002",
            "TRANSFER-7000000002:CREDIT",
            "TRANSFER-7000000003",
        ]
        deposit, exchange, sent, returned, top_up = txns

        assert deposit.date == date(2031, 3, 2)
        assert deposit.time == time(9, 15, 20)
        assert deposit.amount == Decimal("-538.08")
        assert deposit.payee == "PAYER A"
        assert deposit.fee is None
        assert deposit.metadata[REFERENCE] == "ref-a"
        assert deposit.metadata["type"] == "DEPOSIT"
        assert deposit.metadata["balance"] == "538.08"

        assert exchange.amount == Decimal("309.53")
        assert exchange.fee == Decimal("1.22")
        assert exchange.price_amount == Decimal("345.31")
        assert exchange.price_currency == "USD"
        assert exchange.description == "Currency Exchange (EUR→USD)"
        assert exchange.metadata["exchange_rate"] == "1.12000"
        assert exchange.metadata["balance"] == "228.55"
        assert exchange.payee is None

        assert sent.amount == Decimal("146.07")
        assert sent.fee == Decimal("2.37")
        assert sent.payee == "PAYEE B"
        assert sent.metadata["balance"] == "82.48"
        assert IS_REFUND not in sent.metadata

        assert returned.amount == Decimal("-146.07")
        assert returned.fee is None
        assert returned.metadata[IS_REFUND] is True
        assert returned.metadata["balance"] == "228.55"

        assert top_up.amount == Decimal("-94.69")
        assert top_up.payee is None
        assert top_up.metadata["type"] == "MONEY_ADDED"

        for txn in txns:
            assert txn.currency == "EUR"
            assert txn.card_last4 == "EUR"
            assert txn.statement_period == (date(2031, 3, 2), date(2031, 3, 8))
            assert "Payee Account Number" not in txn.metadata

    @pytest.mark.parametrize("fee_newer", [False, True])
    def test_folded_row_keeps_the_balance_after_both_rows(
        self, tmp_path: Path, fee_newer: bool
    ) -> None:
        rows = (
            [
                DEPOSIT,
                _with(CONVERSION_SELL, Running_Balance="229.77"),
                _with(
                    CONVERSION_FEE,
                    Date_Time="03-03-2031 10:00:00.202",
                    Running_Balance="228.55",
                ),
            ]
            if fee_newer
            else [DEPOSIT, CONVERSION_FEE, CONVERSION_SELL]
        )

        _, exchange = _parse(tmp_path, rows)

        assert exchange.fee == Decimal("1.22")
        assert exchange.metadata["balance"] == "228.55"

    def test_other_currency_rows(self, tmp_path: Path) -> None:
        txns = WiseProvider().parse(_write(tmp_path / "usd.csv", USD_ROWS))

        buy, direct_debit, transfer = txns
        assert buy.amount == Decimal("-345.31")
        assert buy.price_amount is None
        assert buy.order_id == "BALANCE-7100000001"
        assert direct_debit.amount == Decimal("23.45")
        assert direct_debit.payee == "MERCHANT C"
        assert direct_debit.metadata[REFERENCE] == "dd-ref-c"
        assert transfer.amount == Decimal("97.85")
        assert transfer.payee == "PAYEE D"
        assert {t.card_last4 for t in txns} == {"USD"}

    def test_header_only_file(self, tmp_path: Path) -> None:
        provider = WiseProvider()
        path = _write(tmp_path / "a.csv", [])
        assert provider.parse(path) == []
        assert provider.coverage(path, []) == []

    def test_coverage_is_a_clipped_export_per_currency(self, tmp_path: Path) -> None:
        provider = WiseProvider()
        path = _write(tmp_path / "eur.csv", EUR_ROWS)
        txns = provider.parse(path)

        (cov,) = provider.coverage(path, txns)
        assert (cov.account, cov.start, cov.end) == (
            "EUR",
            date(2031, 3, 2),
            date(2031, 3, 8),
        )
        assert cov.rows == txns
        assert cov.source == "export"
        assert cov.clip


class TestRejects:
    @pytest.mark.parametrize(
        ("rows", "message"),
        [
            ([_with(TOP_UP, TransferWise_ID="CARD-7000000009")], "unsupported row"),
            ([_with(TOP_UP, Transaction_Details_Type="CARD")], "unsupported row"),
            ([_with(TOP_UP, Transaction_Details_Type="ACCRUAL_CHARGE")], "unsupported"),
            ([_with(TOP_UP, TransferWise_ID="FEE-TRANSFER-1")], "unsupported row"),
            ([_with(TOP_UP, Card_Last_Four_Digits="0000")], "card rows"),
            (
                [_with(TRANSFER_OUT, Amount="143.70", Total_fees="0.00")],
                "contradicts",
            ),
            ([_with(TOP_UP, Amount="-94.69", Running_Balance="-94.69")], "contradicts"),
            ([_with(TOP_UP, Date="09-03-2031")], "Date"),
            ([_with(TOP_UP, Date_Time="2031-03-08 18:45:00")], "Date"),
            ([_with(TOP_UP, Amount="n/a")], "not a number"),
            ([_with(TOP_UP, Amount="NaN")], "not a number"),
            ([_with(TOP_UP, Amount="95e0")], "not a number"),
            ([_with(TOP_UP, Running_Balance="Infinity")], "not a number"),
            ([_with(CONVERSION_BUY, Exchange_To_Amount="n/a")], "Exchange To Amount"),
            (
                [
                    DEPOSIT,
                    CONVERSION_FEE,
                    _with(CONVERSION_SELL, Exchange_To_Amount=""),
                ],
                "exchange columns",
            ),
            (
                [
                    DEPOSIT,
                    CONVERSION_FEE,
                    _with(CONVERSION_SELL, Exchange_To_Amount="x"),
                ],
                "Exchange To Amount",
            ),
            (
                [DEPOSIT, CONVERSION_FEE, _with(CONVERSION_SELL, Exchange_Rate="x")],
                "Exchange Rate",
            ),
            ([_with(TOP_UP, Currency="")], "Currency is empty"),
            ([_with(TOP_UP, Exchange_Rate="1.00000")], "exchange columns"),
            ([_with(CONVERSION_SELL, Exchange_To="")], "exchange columns"),
            ([_with(CONVERSION_SELL, Exchange_From="USD")], "does not fit"),
            ([_with(CONVERSION_BUY, Exchange_To_Amount="1.00")], "does not fit"),
            ([_with(TOP_UP, Total_fees="1.00")], "Total fees"),
            ([DEPOSIT, _with(TOP_UP, Currency="USD")], "mixes currencies"),
            ([DEPOSIT, _with(TOP_UP, Running_Balance="574.95")], "Running Balance"),
            ([TOP_UP, DEPOSIT], "newest first"),
            ([DEPOSIT, TOP_UP, TOP_UP], "repeated"),
            (
                [DEPOSIT, _with(TRANSFER_FEE, Running_Balance="535.71")],
                "has no TRANSFER-7000000002",
            ),
            (
                [
                    DEPOSIT,
                    CONVERSION_FEE,
                    CONVERSION_SELL,
                    _with(TRANSFER_OUT, Running_Balance="84.85"),
                ],
                "has no fee row",
            ),
            (
                [
                    DEPOSIT,
                    _with(TRANSFER_FEE, Amount="-2.00", Running_Balance="536.08"),
                    _with(TRANSFER_OUT, Running_Balance="392.38"),
                ],
                "does not match",
            ),
        ],
    )
    def test_raises_naming_the_file(
        self, tmp_path: Path, rows: list[dict[str, str]], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message) as err:
            _parse(tmp_path, rows)
        assert "Wise_EUR.csv" in str(err.value)

    def test_wrong_header(self, tmp_path: Path) -> None:
        renamed = HEADER_LINE.replace("Merchant", "Shop")
        path = _write(tmp_path / "a.csv", [TOP_UP], renamed)
        with pytest.raises(ValueError, match="not a Wise balance statement"):
            WiseProvider().parse(path)

    def test_short_row(self, tmp_path: Path) -> None:
        path = _write(tmp_path / "a.csv", [])
        path.write_text(path.read_text() + "TRANSFER-1,02-03-2031\n")
        with pytest.raises(ValueError, match="expected 23 cells"):
            WiseProvider().parse(path)


class TestConversionMerge:
    def _batch(self, tmp_path: Path) -> tuple[list[Transaction], list[Transaction]]:
        provider = WiseProvider()
        eur = provider.parse(_write(tmp_path / "eur.csv", EUR_ROWS))
        usd = provider.parse(_write(tmp_path / "usd.csv", USD_ROWS))
        return eur, usd

    def test_buy_row_dropped_when_sell_row_present(self, tmp_path: Path) -> None:
        eur, usd = self._batch(tmp_path)
        merged = WiseProvider().pre_reconcile(
            eur + usd, ReconcileContext(statement_paths=[])
        )
        assert len(merged) == 7
        assert usd[0] not in merged
        assert merged == eur + usd[1:]

    def test_lone_buy_row_kept(self, tmp_path: Path) -> None:
        _, usd = self._batch(tmp_path)
        assert (
            WiseProvider().pre_reconcile(usd, ReconcileContext(statement_paths=[]))
            == usd
        )

    def test_inconsistent_legs_raise(self, tmp_path: Path) -> None:
        eur, usd = self._batch(tmp_path)
        usd[0] = usd[0].model_copy(update={"amount": Decimal("-1.00")})
        with pytest.raises(ValueError, match="BALANCE-7100000001"):
            WiseProvider().pre_reconcile(
                eur + usd, ReconcileContext(statement_paths=[])
            )


class TestRefunds:
    def test_return_pairs_with_its_transfer(self, tmp_path: Path) -> None:
        provider = WiseProvider()
        txns = provider.parse(_write(tmp_path / "eur.csv", EUR_ROWS))
        sent, returned = txns[2], txns[3]
        assert provider.is_refund(returned)
        assert not provider.is_refund(sent)
        assert provider.refund_key(sent) == provider.refund_key(returned)
        assert provider.refund_key(sent) == "TRANSFER-7000000002"
        assert provider.refund_key(txns[0]) is None
        assert provider.refund_key(txns[1]) is None


CONFIG = """\
defaults:
  currency: EUR
providers:
  wise:
    accounts:
      EUR: Assets:Bank:Wise
      USD: Assets:Bank:Wise
"""


def _reconcile(
    tmp_path: Path,
    paths: list[Path],
    config: str = CONFIG,
    keep_overlap: bool = False,
    date_range: tuple[date, date] | None = None,
):
    config_path = tmp_path / "bean-sieve.yaml"
    config_path.write_text(config, encoding="utf-8")
    ledger = tmp_path / "ledger.bean"
    ledger.write_text("2031-01-01 open Assets:Bank:Wise\n", encoding="utf-8")
    out = tmp_path / "out.bean"
    result = full_reconcile(
        paths,
        ledger,
        config_path=config_path,
        output_path=out,
        keep_overlap=keep_overlap,
        date_range=date_range,
    )
    return result, out.read_text(encoding="utf-8")


class TestReconcile:
    def test_exchange_books_fee_and_bought_currency(self, tmp_path: Path) -> None:
        eur = _write(tmp_path / "eur.csv", EUR_ROWS)
        usd = _write(tmp_path / "usd.csv", USD_ROWS)
        result, text = _reconcile(tmp_path, [eur, usd])

        assert len(result.match_result.missing) == 7
        assert "Assets:Bank:Wise  -309.53 EUR" in text
        assert "Expenses:FIXME  1.22 EUR" in text
        assert "Assets:Bank:Wise  345.31 USD @@ 308.31 EUR" in text

    def test_refund_pair_ignored(self, tmp_path: Path) -> None:
        eur = _write(tmp_path / "eur.csv", EUR_ROWS)
        config = CONFIG + "    ignore_refund_pairs: true\n"
        result, _ = _reconcile(tmp_path, [eur], config)

        ((purchase, refund),) = result.match_result.ignored_refund_pairs
        assert purchase.order_id == "TRANSFER-7000000002"
        assert refund.order_id == "TRANSFER-7000000002:CREDIT"

    @pytest.mark.parametrize("later_first", [False, True])
    def test_overlapping_exports_are_clipped(
        self, tmp_path: Path, later_first: bool
    ) -> None:
        full = _write(tmp_path / "full.csv", EUR_ROWS)
        tail_rows = [
            _with(row, Description="描述-a")
            for row in (TRANSFER_FEE, TRANSFER_OUT, TRANSFER_RETURN, TOP_UP)
        ]
        tail = _write(tmp_path / "tail.csv", tail_rows)
        paths = [tail, full] if later_first else [full, tail]
        result, _ = _reconcile(tmp_path, paths)

        missing = result.match_result.missing
        assert len(missing) == 5
        assert sorted(t.order_id or "" for t in missing) == sorted(
            [
                "TRANSFER-7000000001",
                "BALANCE-7100000001",
                "TRANSFER-7000000002",
                "TRANSFER-7000000002:CREDIT",
                "TRANSFER-7000000003",
            ]
        )
        from_tail = {t.order_id for t in missing if t.source_file == tail}
        if later_first:
            assert from_tail == {
                "TRANSFER-7000000002",
                "TRANSFER-7000000002:CREDIT",
                "TRANSFER-7000000003",
            }
        else:
            assert from_tail == set()
        assert result.coverage is not None
        assert not result.coverage.mismatches

    def test_repeated_exports_kept_price_every_sell_and_drop_every_buy(
        self, tmp_path: Path
    ) -> None:
        paths = [
            _write(tmp_path / name, rows)
            for name, rows in (
                ("eur-a.csv", EUR_ROWS),
                ("usd-a.csv", USD_ROWS),
                ("eur-b.csv", EUR_ROWS),
                ("usd-b.csv", USD_ROWS),
            )
        ]
        result, text = _reconcile(tmp_path, paths, keep_overlap=True)

        exchanges = [
            t for t in result.match_result.missing if t.order_id == "BALANCE-7100000001"
        ]
        assert len(exchanges) == 2
        assert all(t.price_amount == Decimal("345.31") for t in exchanges)
        assert text.count("Assets:Bank:Wise  345.31 USD @@ 308.31 EUR") == 2
        assert "Assets:Bank:Wise  345.31 USD\n" not in text

    @pytest.mark.parametrize("sell_file_first", [False, True])
    def test_conversion_split_across_clipped_exports_is_booked_once(
        self, tmp_path: Path, sell_file_first: bool
    ) -> None:
        eur_head = _write(
            tmp_path / "eur-head.csv", [DEPOSIT, CONVERSION_FEE, CONVERSION_SELL]
        )
        eur_full = _write(tmp_path / "eur-full.csv", EUR_ROWS)
        usd_full = _write(tmp_path / "usd-full.csv", USD_ROWS)
        usd_head = _write(tmp_path / "usd-head.csv", [CONVERSION_BUY, DIRECT_DEBIT])
        paths = (
            [eur_head, usd_full, eur_full, usd_head]
            if sell_file_first
            else [usd_head, eur_full, usd_full, eur_head]
        )
        result, text = _reconcile(tmp_path, paths)

        missing = result.match_result.missing
        assert len(missing) == 7
        assert [t.order_id for t in missing].count("BALANCE-7100000001") == 1
        assert text.count("Assets:Bank:Wise  345.31 USD @@ 308.31 EUR") == 1


class TestBalance:
    """`balance: true` asserts each currency file's last Running Balance."""

    CONFIG = CONFIG + "    balance: true\n"
    LAYOUTS = (
        "last_of_bought",
        "last_of_sold",
        "last_of_both",
        "last_of_both_after_earlier_rows",
        "in_the_middle",
        "fee",
    )

    @staticmethod
    def _chain(rows: list[dict[str, str]]) -> list[dict[str, str]]:
        """Fill in Running Balance, oldest row first."""
        balance = Decimal(0)
        chained = []
        for row in rows:
            balance += Decimal(row["Amount"])
            chained.append(_with(row, Running_Balance=f"{balance:.2f}"))
        return chained

    @staticmethod
    def _deposit(n: int, stamp: str, amount: str, currency: str) -> dict[str, str]:
        return _row(
            f"TRANSFER-75000000{n}",
            stamp,
            amount,
            "",
            "CREDIT",
            "DEPOSIT",
            currency=currency,
        )

    @staticmethod
    def _payment(n: int, stamp: str, amount: str, currency: str) -> dict[str, str]:
        return _row(
            f"TRANSFER-76000000{n}",
            stamp,
            amount,
            "",
            "DEBIT",
            "TRANSFER",
            currency=currency,
        )

    @staticmethod
    def _conversion(
        fee: str | None = None,
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str] | None]:
        """Sell 400.00 EUR (fee included) for 480.00 USD on 2032-05-10."""
        exchange = {
            "Exchange_From": "EUR",
            "Exchange_To": "USD",
            "Exchange_Rate": "1.20000",
            "Exchange_To_Amount": "480.00",
        }
        stamp = "10-05-2032 10:00:00.201"
        sold = Decimal("400.00") - Decimal(fee or 0)
        sell = _row(
            "BALANCE-7700000001",
            stamp,
            f"-{sold:.2f}",
            "",
            "DEBIT",
            "CONVERSION",
            total_fees=fee or "0.00",
            **exchange,
        )
        buy = _row(
            "BALANCE-7700000001",
            stamp,
            "480.00",
            "",
            "CREDIT",
            "CONVERSION",
            currency="USD",
            **exchange,
        )
        fee_row = (
            _row(
                "FEE-BALANCE-7700000001",
                "10-05-2032 10:00:00.200",
                f"-{fee}",
                "",
                "DEBIT",
                "CONVERSION",
                total_fees="0",
            )
            if fee
            else None
        )
        return sell, buy, fee_row

    @classmethod
    def _files(cls, layout: str) -> tuple[list[dict], list[dict]]:
        sell, buy, fee_row = cls._conversion("4.00" if layout == "fee" else None)
        eur_before = cls._deposit(1, "02-05-2032 09:00:00.100", "1000.00", "EUR")
        usd_before = cls._deposit(2, "01-05-2032 09:00:00.100", "100.00", "USD")
        eur_after = cls._payment(1, "15-05-2032 09:00:00.100", "-50.00", "EUR")
        usd_after = cls._payment(2, "16-05-2032 09:00:00.100", "-20.00", "USD")
        eur, usd = {
            "last_of_bought": ([eur_before, sell, eur_after], [usd_before, buy]),
            "last_of_sold": ([eur_before, sell], [buy, usd_after]),
            "last_of_both": ([eur_before, sell], [buy]),
            "last_of_both_after_earlier_rows": ([eur_before, sell], [usd_before, buy]),
            "in_the_middle": (
                [eur_before, sell, eur_after],
                [usd_before, buy, usd_after],
            ),
            "fee": ([eur_before, fee_row, sell], [usd_before, buy]),
        }[layout]
        return cls._chain(eur), cls._chain(usd)

    @staticmethod
    def _directives(text: str) -> dict[str, tuple[str, str]]:
        return {
            currency: (day, amount)
            for day, amount, currency in re.findall(
                r"^(\S+) balance Assets:Bank:Wise\s+(\S+) (\S+)$", text, re.M
            )
        }

    @staticmethod
    def _closing(rows: list[dict[str, str]]) -> tuple[str, str]:
        last = rows[-1]
        day = datetime.strptime(last["Date"], "%d-%m-%Y").date()
        return (day + timedelta(days=1)).isoformat(), last["Running Balance"]

    @pytest.mark.parametrize("layout", LAYOUTS)
    def test_each_currency_asserts_its_file_closing_balance(
        self, tmp_path: Path, layout: str
    ) -> None:
        eur, usd = self._files(layout)
        paths = [
            _write(tmp_path / "eur.csv", eur),
            _write(tmp_path / "usd.csv", usd),
        ]
        result, text = _reconcile(tmp_path, paths, self.CONFIG)

        assert [t.order_id for t in result.processed].count("BALANCE-7700000001") == 1
        assert self._directives(text) == {
            "EUR": self._closing(eur),
            "USD": self._closing(usd),
        }

    @pytest.mark.parametrize(
        ("date_range", "expected"),
        [
            # The file runs past the range: the balance before the cut row,
            # asserted the day after the range ends.
            ((date(2032, 5, 1), date(2032, 5, 20)), ("2032-05-21", "1000.00")),
            # The file lies inside the range: as without a range.
            ((date(2032, 5, 1), date(2032, 5, 31)), ("2032-05-26", "950.00")),
        ],
    )
    def test_explicit_date_range(
        self,
        tmp_path: Path,
        date_range: tuple[date, date],
        expected: tuple[str, str],
    ) -> None:
        rows = self._chain(
            [
                self._deposit(1, "02-05-2032 09:00:00.100", "1000.00", "EUR"),
                self._payment(1, "25-05-2032 09:00:00.100", "-50.00", "EUR"),
            ]
        )
        _, text = _reconcile(
            tmp_path,
            [_write(tmp_path / "eur.csv", rows)],
            self.CONFIG,
            date_range=date_range,
        )

        assert self._directives(text) == {"EUR": expected}
