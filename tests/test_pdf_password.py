"""Opening password-protected PDFs with the configured ``pdf_password``s."""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf
import pytest
from click.testing import CliRunner

from bean_sieve import api
from bean_sieve import cli as cli_module
from bean_sieve.cli import main
from bean_sieve.config import Config, load_config
from bean_sieve.core.types import ParseResult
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
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 100), text, fontname="china-s", fontsize=10)
    doc.save(
        path,
        encryption=pymupdf.PDF_ENCRYPT_AES_128,
        user_pw=PASSWORD,
        owner_pw=OWNER_PASSWORD,
    )
    doc.close()
    return path


def _encrypted_statement(path: Path) -> Path:
    return Statement().write(
        path,
        encryption=pymupdf.PDF_ENCRYPT_AES_128,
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
        assert "--pdf-password" in message
        assert "BEAN_SIEVE_PDF_PASSWORD" in message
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
        doc = pymupdf.open()
        doc.new_page().insert_text((50, 100), "owner only", fontsize=10)
        path = tmp_path / "owner.pdf"
        doc.save(
            path,
            encryption=pymupdf.PDF_ENCRYPT_AES_128,
            user_pw="",
            owner_pw=OWNER_PASSWORD,
        )
        doc.close()
        assert "owner only" in first_page_text(path)

    def test_unencrypted_pdf_ignores_passwords(self, tmp_path):
        doc = pymupdf.open()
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

    def test_parse_with_report_keeps_the_callers_passwords(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        with pdf_passwords([PASSWORD]):
            assert len(api.parse_with_report([statement]).transactions) == 2
            with pytest.raises(PdfPasswordError):
                api.parse_with_report([statement], pdf_passwords=[OTHER_PASSWORD])
            assert len(api.parse_statements([statement])) == 2

    def test_parse_with_report_takes_extra_passwords(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        result = api.parse_with_report(
            [statement], pdf_passwords=[OTHER_PASSWORD, PASSWORD]
        )
        assert len(result.transactions) == 2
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


PROMPT = "Password for"


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(cli_module, "_can_prompt", lambda: True)


def _invoke(args: list[str], **kwargs):
    res = CliRunner().invoke(main, args, **kwargs)
    _assert_no_password(res.output)
    return res


class TestCliPasswords:
    def test_parse_takes_the_option(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(
            ["parse", str(statement), "-f", "json", "-v", "--pdf-password", PASSWORD]
        )
        assert res.exit_code == 0, res.output
        assert "Total: 2 transactions" in res.output

    def test_parse_tries_every_option_value(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(
            [
                "parse",
                str(statement),
                "--pdf-password",
                OTHER_PASSWORD,
                "--pdf-password",
                PASSWORD,
            ]
        )
        assert res.exit_code == 0, res.output

    def test_export_takes_the_option(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        out_path = tmp_path / "out.csv"
        res = _invoke(
            ["export", str(statement), "-o", str(out_path), "--pdf-password", PASSWORD]
        )
        assert res.exit_code == 0, res.output
        assert "2 transactions" in res.output
        _assert_no_password(out_path.read_text(encoding="utf-8"))

    def test_parse_reads_the_environment_variable(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(
            ["parse", str(statement)], env={cli_module.PDF_PASSWORD_ENVVAR: PASSWORD}
        )
        assert res.exit_code == 0, res.output
        assert "Total: 2 transactions" in res.output

    def test_option_and_environment_variable_are_both_candidates(
        self, tmp_path, monkeypatch
    ):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        monkeypatch.setenv(cli_module.PDF_PASSWORD_ENVVAR, PASSWORD)
        res = _invoke(["parse", str(statement), "--pdf-password", OTHER_PASSWORD])
        assert res.exit_code == 0, res.output

    def test_values_pass_on_verbatim(self, tmp_path, monkeypatch):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        seen = []

        def parse_with_report(*_args, pdf_passwords, **_kwargs):
            seen.append(pdf_passwords)
            return ParseResult()

        monkeypatch.setattr(api, "parse_with_report", parse_with_report)
        env_value = f"{PASSWORD} {OTHER_PASSWORD}"
        res = _invoke(
            [
                "parse",
                str(statement),
                "--pdf-password",
                f" -{OTHER_PASSWORD} ",
                "--pdf-password",
                "",
            ],
            env={cli_module.PDF_PASSWORD_ENVVAR: env_value},
        )
        assert res.exit_code == 0, res.output
        assert seen == [(f" -{OTHER_PASSWORD} ", "", env_value)]

    def test_empty_environment_variable_counts_as_unset(self, monkeypatch):
        monkeypatch.setenv(cli_module.PDF_PASSWORD_ENVVAR, "")
        assert cli_module._pdf_passwords_for_run([], None, (), True) == ()

    def test_help_shows_no_password(self):
        res = _invoke(
            ["parse", "--help"], env={cli_module.PDF_PASSWORD_ENVVAR: PASSWORD}
        )
        assert res.exit_code == 0
        assert cli_module.PDF_PASSWORD_ENVVAR in res.output

    @pytest.mark.parametrize(
        ("stdin", "stderr", "expected"),
        [(True, True, True), (True, False, False), (False, True, False)],
    )
    def test_prompt_needs_terminal_input_and_error_output(
        self, monkeypatch, stdin, stderr, expected
    ):
        monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin)
        monkeypatch.setattr(sys.stderr, "isatty", lambda: stderr)
        assert cli_module._can_prompt() is expected

    def test_reconcile_joins_option_and_config(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        config_path = tmp_path / "bean-sieve.yaml"
        config_path.write_text(CONFIG.replace(PASSWORD, OTHER_PASSWORD), "utf-8")
        ledger_path = tmp_path / "main.bean"
        ledger_path.write_text(LEDGER, encoding="utf-8")
        output_path = tmp_path / "pending.bean"
        args = [
            "reconcile",
            str(statement),
            "-l",
            str(ledger_path),
            "-c",
            str(config_path),
            "-o",
            str(output_path),
            "-v",
        ]

        res = _invoke(args)
        assert res.exit_code != 0
        assert "pdf_password" in res.output

        res = _invoke([*args, "--pdf-password", PASSWORD])
        assert res.exit_code == 0, res.output
        output = output_path.read_text(encoding="utf-8")
        assert "514.72" in output
        _assert_no_password(output)

    def test_candidates_put_the_config_first(self):
        config = Config.from_dict(
            {"providers": {"beacn_debit": {"pdf_password": OTHER_PASSWORD}}}
        )
        candidates = api.pdf_password_candidates(config, [PASSWORD, OTHER_PASSWORD])
        assert candidates == (OTHER_PASSWORD, PASSWORD)

    @pytest.mark.usefixtures("tty")
    def test_prompt_unlocks_the_file(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(["parse", str(statement)], input=f"{PASSWORD}\n")
        assert res.exit_code == 0, res.output
        assert res.output.count(PROMPT) == 1
        assert str(statement) in res.output
        assert "Total: 2 transactions" in res.output

    @pytest.mark.usefixtures("tty")
    def test_prompt_asks_again_after_a_wrong_password(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(
            ["parse", str(statement)], input=f"{OTHER_PASSWORD}\n{PASSWORD}\n"
        )
        assert res.exit_code == 0, res.output
        assert res.output.count(PROMPT) == 2
        assert res.output.count("Wrong password.") == 1

    @pytest.mark.usefixtures("tty")
    def test_prompt_gives_up_after_three_wrong_passwords(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(["parse", str(statement)], input=f"{OTHER_PASSWORD}\n" * 4)
        assert res.exit_code != 0
        assert res.output.count(PROMPT) == 3
        assert "providers.<id>.pdf_password" in res.output

    @pytest.mark.usefixtures("tty")
    def test_empty_input_aborts(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(["parse", str(statement)], input="\n")
        assert res.exit_code != 0
        assert res.output.count(PROMPT) == 1
        assert "providers.<id>.pdf_password" in res.output

    @pytest.mark.usefixtures("tty")
    def test_end_of_input_aborts_cleanly(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(["parse", str(statement)], input="")
        assert res.exit_code != 0
        assert res.output.count(PROMPT) == 1
        assert "providers.<id>.pdf_password" in res.output
        assert "Traceback" not in res.output

    def test_no_prompt_without_a_terminal(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(["parse", str(statement)], input=f"{PASSWORD}\n")
        assert res.exit_code != 0
        assert PROMPT not in res.output
        assert "providers.<id>.pdf_password" in res.output

    @pytest.mark.usefixtures("tty")
    def test_no_input_disables_the_prompt(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(["parse", str(statement), "--no-input"], input=f"{PASSWORD}\n")
        assert res.exit_code != 0
        assert PROMPT not in res.output

    @pytest.mark.usefixtures("tty")
    def test_no_prompt_when_a_candidate_opens_the_file(self, tmp_path):
        statement = _encrypted_statement(tmp_path / "statement.pdf")
        res = _invoke(["parse", str(statement), "--pdf-password", PASSWORD])
        assert res.exit_code == 0, res.output
        assert PROMPT not in res.output

    @pytest.mark.usefixtures("tty")
    def test_one_prompt_serves_every_file(self, tmp_path):
        first = _encrypted_statement(tmp_path / "first.pdf")
        second = _encrypted_statement(tmp_path / "second.pdf")
        res = _invoke(["export", str(first), str(second)], input=f"{PASSWORD}\n")
        assert res.exit_code == 0, res.output
        assert res.output.count(PROMPT) == 1
        for path in (tmp_path / "first_export.csv", tmp_path / "second_export.csv"):
            _assert_no_password(path.read_text(encoding="utf-8"))
