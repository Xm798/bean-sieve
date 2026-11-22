from decimal import Decimal
from pathlib import Path

from bean_sieve.api import full_reconcile
from bean_sieve.providers.banks.debit.boc import BOCDebitProvider

HEADER = [
    "交易日期",
    "业务摘要",
    "对方账户名称",
    "对方账户账号",
    "币种",
    "钞/汇",
    "收入金额",
    "支出金额",
    "余额",
    "交易渠道",
    "网点名称",
    "附言",
]


def _row(
    date: str = "2030/01/02",
    summary: str = "summary-a",
    counterparty: str = "payee-a",
    account: str = "X100******999N",
    currency: str = "人民币元",
    cash_remit: str = "-",
    income: str = "",
    expense: str = "",
    balance: str = "1,000.00",
    channel: str = "channel-a",
    branch: str = "-",
    remarks: str = "-",
) -> list[str]:
    def quoted(value: str) -> str:
        return f'"{value}"' if value else ""

    return [
        quoted(date),
        summary,
        counterparty,
        account,
        currency,
        cash_remit,
        quoted(income),
        quoted(expense),
        quoted(balance),
        channel,
        branch,
        remarks,
    ]


def _write(
    tmp_path: Path, rows: list[list[str]], preamble: list[str] | None = None
) -> Path:
    lines = [*(preamble or []), "\t".join(HEADER), *("\t".join(r) for r in rows)]
    path = tmp_path / "中国银行.csv"
    path.write_bytes(("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-16-le"))
    return path


def _parse(tmp_path: Path, rows: list[list[str]]):
    return BOCDebitProvider().parse(_write(tmp_path, rows))


class TestBOCDebitProvider:
    def test_parse_expense(self, tmp_path: Path) -> None:
        txns = _parse(
            tmp_path,
            [
                _row(
                    summary="网上快捷支付",
                    expense="2,500.00",
                    balance="50,000.00",
                    remarks="remark-a",
                )
            ],
        )

        assert len(txns) == 1
        assert txns[0].date.isoformat() == "2030-01-02"
        assert txns[0].time is None
        assert txns[0].amount == Decimal("2500.00")
        assert txns[0].currency == "CNY"
        assert txns[0].payee == "payee-a"
        assert txns[0].description == "网上快捷支付 | remark-a"
        assert txns[0].provider == "boc_debit"
        assert txns[0].source_line == 2
        assert txns[0].metadata["channel"] == "channel-a"
        assert txns[0].metadata["balance"] == "50,000.00"

    def test_parse_income(self, tmp_path: Path) -> None:
        txns = _parse(tmp_path, [_row(income="3,000.00")])

        assert txns[0].amount == Decimal("-3000.00")

    def test_parse_interest(self, tmp_path: Path) -> None:
        txns = _parse(
            tmp_path,
            [_row(summary="结息", counterparty="", account="", income="1.23",
                  channel="", remarks="")],
        )  # fmt: skip

        assert txns[0].amount == Decimal("-1.23")
        assert txns[0].payee is None
        assert txns[0].description == "结息"

    def test_parse_foreign_currency(self, tmp_path: Path) -> None:
        txns = _parse(
            tmp_path, [_row(currency="港币", cash_remit="现汇", income="0.88")]
        )

        assert txns[0].currency == "HKD"
        assert txns[0].amount == Decimal("-0.88")
        assert txns[0].metadata["cash_remit"] == "现汇"

    def test_unknown_currency_passthrough(self, tmp_path: Path) -> None:
        txns = _parse(tmp_path, [_row(currency="澳元", income="0.50")])

        assert txns[0].currency == "AUD"

    def test_empty_file(self, tmp_path: Path) -> None:
        assert _parse(tmp_path, []) == []

    def test_skip_invalid_rows(self, tmp_path: Path) -> None:
        txns = _parse(
            tmp_path,
            [_row(date="not-a-date", expense="10.00"), _row(expense="100.00")],
        )

        assert len(txns) == 1
        assert txns[0].amount == Decimal("100.00")

    def test_remarks_dash_prefix_stripped(self, tmp_path: Path) -> None:
        txns = _parse(
            tmp_path, [_row(expense="10.00", summary="summary-a", remarks="--remark-a")]
        )

        assert txns[0].description == "summary-a | remark-a"

    def test_remarks_double_dash_excluded(self, tmp_path: Path) -> None:
        txns = _parse(
            tmp_path, [_row(expense="10.00", summary="summary-a", remarks="--")]
        )

        assert txns[0].description == "summary-a"

    def test_both_income_and_expense(self, tmp_path: Path) -> None:
        txns = _parse(tmp_path, [_row(income="200.00", expense="300.00")])

        assert txns[0].amount == Decimal("300.00")

    def test_header_after_preamble(self, tmp_path: Path) -> None:
        path = _write(tmp_path, [_row(expense="100.00")], preamble=["title", "note"])

        txns = BOCDebitProvider().parse(path)

        assert len(txns) == 1
        assert txns[0].source_line == 4

    def test_missing_column_skips_file(self, tmp_path: Path) -> None:
        path = tmp_path / "中国银行.csv"
        header = "\t".join(c for c in HEADER if c != "余额")
        path.write_bytes(("\ufeff" + header + "\r\n").encode("utf-16-le"))

        assert BOCDebitProvider().parse(path) == []

    def test_can_handle_csv(self, tmp_path: Path) -> None:
        assert BOCDebitProvider.can_handle(_write(tmp_path, [_row(expense="10.00")]))

    def test_no_handle_pdf(self, tmp_path: Path) -> None:
        """BOC credit statements are the PDFs."""
        pdf_file = tmp_path / "中国银行.pdf"
        pdf_file.write_bytes(b"%PDF-1.4")

        assert not BOCDebitProvider.can_handle(pdf_file)

    def test_rows_come_out_oldest_first(self, tmp_path: Path) -> None:
        """The download lists the newest row first."""
        txns = _parse(
            tmp_path,
            [
                _row(date="2030/01/09", expense="30.00"),
                _row(date="2030/01/05", expense="20.00"),
                _row(date="2030/01/02", expense="10.00"),
            ],
        )

        assert [t.date.isoformat() for t in txns] == [
            "2030-01-02",
            "2030-01-05",
            "2030-01-09",
        ]
        assert [t.amount for t in txns] == [
            Decimal("10.00"),
            Decimal("20.00"),
            Decimal("30.00"),
        ]

    def test_same_day_rows_come_out_in_booking_order(self, tmp_path: Path) -> None:
        txns = _parse(
            tmp_path,
            [
                _row(date="2030/01/09", expense="30.00", balance="940.00"),
                _row(date="2030/01/09", expense="20.00", balance="970.00"),
                _row(date="2030/01/09", expense="10.00", balance="990.00"),
            ],
        )

        assert [t.metadata["balance"] for t in txns] == ["990.00", "970.00", "940.00"]


def test_balance_takes_the_last_booked_row_of_the_last_day(tmp_path: Path) -> None:
    statement = _write(
        tmp_path,
        [
            _row(date="2030/01/09", expense="30.00", balance="940.00"),
            _row(date="2030/01/09", expense="20.00", balance="970.00"),
            _row(date="2030/01/09", expense="10.00", balance="990.00"),
            _row(date="2030/01/05", expense="10.00", balance="1,000.00"),
        ],
    )
    (tmp_path / "bean-sieve.yaml").write_text(
        "providers:\n"
        "  boc_debit:\n"
        "    balance: true\n"
        "    accounts:\n"
        '      "1234": Assets:Bank:BOC\n',
        encoding="utf-8",
    )
    (tmp_path / "main.bean").write_text(
        "2029-01-01 open Assets:Bank:BOC\n", encoding="utf-8"
    )
    out = tmp_path / "pending.bean"
    full_reconcile(
        statement_paths=[statement],
        ledger_path=tmp_path / "main.bean",
        config_path=tmp_path / "bean-sieve.yaml",
        output_path=out,
    )

    assert "2030-01-10 balance Assets:Bank:BOC  940.00 CNY" in out.read_text(
        encoding="utf-8"
    )
