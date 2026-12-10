"""Opening password-protected PDFs with the configured ``pdf_password``s."""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest
from click.testing import CliRunner

from bean_sieve import api
from bean_sieve import cli as cli_module
from bean_sieve.cli import main
from bean_sieve.config import Config, load_config
from bean_sieve.providers import auto_detect_provider, resolve_providers
from bean_sieve.providers._pdf import (
    PdfPasswordError,
    first_page_text,
    open_pdf,
    pdf_cells,
    pdf_passwords,
    pdf_runs,
    pdf_text,
)
from tests.providers.test_beacn_debit import Statement

PASSWORD = "example-password"
OTHER_PASSWORD = "example-other"
OWNER_PASSWORD = "example-owner"


def _encrypted(path: Path, text: str = "示例文本 sample") -> Path:
    doc = fitz.open()
    doc.new_page().insert_text((50, 100), text, fontname="china-s", fontsize=10)
    doc.save(
        path,
        encryption=fitz.PDF_ENCRYPT_AES_128,
        user_pw=PASSWORD,
        owner_pw=OWNER_PASSWORD,
    )
    doc.close()
    return path


def _encrypted_statement(path: Path) -> Path:
    return Statement().write(
        path,
        encryption=fitz.PDF_ENCRYPT_AES_128,
        user_pw=PASSWORD,
        owner_pw=OWNER_PASSWORD,
    )


def _assert_no_password(message: str) -> None:
    for secret in (PASSWORD, OTHER_PASSWORD, OWNER_PASSWORD):
        assert secret not in message


class TestOpenPdf:
    def test_readers_open_with_the_password(self, tmp_path):
        path = _encrypted(tmp_path / "locked.pdf")
        with pdf_passwords(["wrong-password", PASSWORD]):
            assert "sample" in first_page_text(path)
            assert "sample" in pdf_text(path)
            assert [cell.text for cell in pdf_cells(path)[0]] == ["示例文本 sample"]
            assert [run.text for run in pdf_runs(path)[0]] == ["示例文本 sample"]

    @pytest.mark.parametrize("candidates", [[], ["wrong-password", OTHER_PASSWORD]])
    def test_error_names_the_file_only(self, tmp_path, candidates):
        path = _encrypted(tmp_path / "locked.pdf")
        with pdf_passwords(candidates), pytest.raises(PdfPasswordError) as excinfo:
            open_pdf(path)
        message = str(excinfo.value)
        assert str(path) in message
        assert "providers.<id>.pdf_password" in message
        _assert_no_password(message)

    def test_passwords_hold_inside_the_block_only(self, tmp_path):
        path = _encrypted(tmp_path / "locked.pdf")
        with pdf_passwords([PASSWORD]):
            first_page_text(path)
        with pytest.raises(PdfPasswordError):
            first_page_text(path)

    def test_passwords_reset_when_the_block_raises(self, tmp_path):
        path = _encrypted(tmp_path / "locked.pdf")
        with pytest.raises(RuntimeError), pdf_passwords([PASSWORD]):
            raise RuntimeError
        with pytest.raises(PdfPasswordError):
            open_pdf(path)

    def test_inner_block_restores_the_outer_passwords(self, tmp_path):
        path = _encrypted(tmp_path / "locked.pdf")
        with pdf_passwords([PASSWORD]):
            with pdf_passwords([OTHER_PASSWORD]), pytest.raises(PdfPasswordError):
                open_pdf(path)
            assert "sample" in first_page_text(path)

    def test_owner_password_alone_needs_no_candidate(self, tmp_path):
        doc = fitz.open()
        doc.new_page().insert_text((50, 100), "owner only", fontsize=10)
        path = tmp_path / "owner.pdf"
        doc.save(
            path,
            encryption=fitz.PDF_ENCRYPT_AES_128,
            user_pw="",
            owner_pw=OWNER_PASSWORD,
        )
        doc.close()
        assert "owner only" in first_page_text(path)

    def test_unencrypted_pdf_ignores_passwords(self, tmp_path):
        doc = fitz.open()
        doc.new_page().insert_text((50, 100), "plain", fontsize=10)
        path = tmp_path / "plain.pdf"
        doc.save(path)
        doc.close()
        with pdf_passwords([PASSWORD]):
            assert "plain" in first_page_text(path)
        assert "plain" in first_page_text(path)


class TestConfig:
    def test_passwords_in_config_order_without_repeats(self):
        config = Config.from_dict(
            {
                "providers": {
                    "beacn_debit": {"pdf_password": OTHER_PASSWORD},
                    "cmbc_debit": {"pdf_password": PASSWORD},
                    "boc_debit": {"pdf_password": OTHER_PASSWORD},
                    "webank_debit": {},
                }
            }
        )
        assert config.pdf_passwords() == (OTHER_PASSWORD, PASSWORD)

    def test_password_stays_out_of_repr(self):
        config = Config.from_dict(
            {"providers": {"beacn_debit": {"pdf_password": PASSWORD}}}
        )
        _assert_no_password(repr(config))
        _assert_no_password(str(config))
        _assert_no_password(repr(config.get_provider_config("beacn_debit")))

    @pytest.mark.parametrize("value", ["99999999", "[99999999]"])
    def test_unquoted_password_is_rejected_without_its_value(self, tmp_path, value):
        path = tmp_path / "bean-sieve.yaml"
        path.write_text(
            f"providers:\n  beacn_debit:\n    pdf_password: {value}\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="quoted string") as excinfo:
            load_config(path)
        assert "99999999" not in str(excinfo.value)


class TestDetection:
    def test_detects_encrypted_statement_once_unlocked(self, tmp_path):
        path = _encrypted_statement(tmp_path / "statement.pdf")
        with pdf_passwords([OTHER_PASSWORD, PASSWORD]):
            provider = auto_detect_provider(path)
        assert provider is not None
        assert provider.provider_id == "beacn_debit"

    def test_locked_pdf_is_claimed_by_no_provider(self, tmp_path):
        path = _encrypted_statement(tmp_path / "statement.pdf")
        assert auto_detect_provider(path) is None

    def test_locked_pdf_names_the_missing_password(self, tmp_path):
        path = _encrypted_statement(tmp_path / "statement.pdf")
        with pytest.raises(PdfPasswordError) as excinfo:
            resolve_providers([path])
        assert str(path) in str(excinfo.value)
        _assert_no_password(str(excinfo.value))

    def test_explicit_provider_fails_on_locked_pdf(self, tmp_path):
        path = _encrypted_statement(tmp_path / "statement.pdf")
        with pytest.raises(PdfPasswordError):
            api.parse_statements([path], "beacn_debit")


CONFIG = f"""
providers:
  beacn_debit:
    accounts:
      "0090": Assets:Bank:BEACN
    pdf_password: "{PASSWORD}"
"""

LEDGER = """
2030-01-01 open Assets:Bank:BEACN CNY
2030-01-01 open Assets:Bank:CMB CNY

2030-02-18 * "payee-a" "transfer in"
  Assets:Bank:BEACN  3690.25 CNY
  Assets:Bank:CMB
"""


class TestEntryPoints:
    def test_full_reconcile_uses_configured_password(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        config_path = tmp_path / "bean-sieve.yaml"
        config_path.write_text(CONFIG, encoding="utf-8")
        ledger_path = tmp_path / "main.bean"
        ledger_path.write_text(LEDGER, encoding="utf-8")
        output_path = tmp_path / "pending.bean"

        result = api.full_reconcile(
            statement_paths=[statement],
            ledger_path=ledger_path,
            config_path=config_path,
            output_path=output_path,
        )

        assert [str(t.amount) for t, _ in result.match_result.matched] == ["-3690.25"]
        assert [str(t.amount) for t in result.processed] == ["514.72"]
        _assert_no_password(output_path.read_text(encoding="utf-8"))
        # The passwords apply for the run only.
        with pytest.raises(PdfPasswordError):
            first_page_text(statement)

    def test_parse_with_report_takes_config(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        config = Config.from_dict(
            {"providers": {"beacn_debit": {"pdf_password": PASSWORD}}}
        )
        result = api.parse_with_report([statement], config=config)
        assert len(result.transactions) == 2
        with pytest.raises(PdfPasswordError):
            api.parse_with_report([statement])

    def test_check_command_uses_its_config(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        config_path = tmp_path / "bean-sieve.yaml"
        config_path.write_text(CONFIG, encoding="utf-8")
        ledger_path = tmp_path / "main.bean"
        ledger_path.write_text(LEDGER, encoding="utf-8")
        args = ["check", str(statement), "-l", str(ledger_path)]

        res = CliRunner().invoke(main, [*args, "-c", str(config_path)])
        assert res.exit_code == 0, res.output

        bare = tmp_path / "bare.yaml"
        bare.write_text("defaults:\n  currency: CNY\n", encoding="utf-8")
        res = CliRunner().invoke(main, [*args, "-c", str(bare)])
        assert res.exit_code != 0
        assert "pdf_password" in res.output
        _assert_no_password(res.output)

    def test_extract_accounts_keeps_the_password_in_the_config(
        self, tmp_path, monkeypatch
    ):
        examples = Path(__file__).parent.parent / "examples" / "wechat"
        config_path = tmp_path / "bean-sieve.yaml"
        config_path.write_text(CONFIG, encoding="utf-8")
        monkeypatch.setattr(
            cli_module,
            "_interactive_select",
            lambda *_: [("pattern-a", "Assets:Bank:BEACN")],
        )

        res = CliRunner().invoke(
            main,
            [
                "extract-accounts",
                str(examples / "wechat.csv"),
                "-l",
                str(examples / "ledger.bean"),
                "-o",
                str(config_path),
            ],
        )

        assert res.exit_code == 0, res.output
        _assert_no_password(res.output)
        written = config_path.read_text(encoding="utf-8")
        assert f'pdf_password: "{PASSWORD}"' in written
        assert "pattern-a" in written
        assert load_config(config_path).pdf_passwords() == (PASSWORD,)
