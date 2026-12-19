"""Command-line interface for Bean-Sieve."""

from __future__ import annotations

import os
from collections import Counter
from typing import TYPE_CHECKING, NoReturn

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .core.coverage import CoverageEntry, CoverageSelection
    from .core.suggest import SuggestedRule
    from .core.types import DroppedRow
import platform
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import click
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from . import api
from .config import load_config
from .config.schema import Config
from .config.wizard import (
    extract_payment_methods,
    load_accounts_from_ledger,
    smart_sort_accounts,
)
from .core.types import DropReason, diagnostics_by_kind
from .providers import list_providers
from .providers._pdf import PdfPasswordError, pdf_locked, pdf_passwords
from .yaml_text import yaml_scalar

console = Console()


def parse_date_range(date_range: str | None) -> tuple[date, date] | None:
    if not date_range:
        return None

    try:
        start_str, end_str = date_range.split(":")
        start = datetime.strptime(start_str.strip(), "%Y-%m-%d").date()
        end = datetime.strptime(end_str.strip(), "%Y-%m-%d").date()
        return (start, end)
    except ValueError as e:
        raise click.BadParameter(
            f"Invalid date range format. Use YYYY-MM-DD:YYYY-MM-DD. Error: {e}"
        ) from None


DEFAULT_CONFIG_NAME = "bean-sieve.yaml"
XDG_CONFIG_NAME = "config.yaml"


def get_config_search_paths() -> list[Path]:
    """Get config file search paths in priority order.

    Search order:
    1. Current working directory (bean-sieve.yaml)
    2. XDG_CONFIG_HOME/bean-sieve/config.yaml (Linux/macOS)
       or APPDATA/bean-sieve/config.yaml (Windows)
    3. ~/.config/bean-sieve/config.yaml (Linux/macOS fallback)
    """
    paths = [Path.cwd() / DEFAULT_CONFIG_NAME]

    if platform.system() == "Windows":
        appdata = os.environ.get("APPDATA")
        if appdata:
            paths.append(Path(appdata) / "bean-sieve" / XDG_CONFIG_NAME)
    else:
        xdg_config = os.environ.get("XDG_CONFIG_HOME")
        if xdg_config:
            paths.append(Path(xdg_config) / "bean-sieve" / XDG_CONFIG_NAME)
        paths.append(Path.home() / ".config" / "bean-sieve" / XDG_CONFIG_NAME)

    return paths


def resolve_config_path(config_path: str | None) -> Path | None:
    if config_path:
        return Path(config_path)

    for path in get_config_search_paths():
        if path.exists():
            return path

    return None


def resolve_ledger_path(
    ledger: str | None, config: Config | None, config_path: Path | None
) -> Path:
    if ledger:
        return Path(ledger).expanduser()

    if config and config.defaults.ledger:
        ledger_from_config = Path(config.defaults.ledger).expanduser()
        if config_path and not ledger_from_config.is_absolute():
            ledger_from_config = config_path.parent / ledger_from_config
        if not ledger_from_config.exists():
            raise click.UsageError(
                f"Ledger file not found: {ledger_from_config} "
                f"(from config: {config.defaults.ledger})"
            )
        return ledger_from_config

    raise click.UsageError(
        "Ledger path required: use -l/--ledger option or set defaults.ledger in config"
    )


@click.group()
@click.version_option(package_name="beancount-sieve")
def main():
    """Bean-Sieve: Rule-based statement importer and reconciler for Beancount."""
    pass


def _strict_option(fn):
    return click.option(
        "--strict",
        is_flag=True,
        help=(
            "Exit non-zero without writing output if unknown transaction types or "
            "parse errors occur across whole files, independent of --date-range "
            "(only covers providers with drop reporting)"
        ),
    )(fn)


PDF_PASSWORD_ENVVAR = "BEAN_SIEVE_PDF_PASSWORD"
_PROMPT_ATTEMPTS = 3


def _pdf_password_options(fn):
    fn = click.option(
        "--no-input",
        is_flag=True,
        help="Never prompt for the password of an encrypted PDF",
    )(fn)
    return click.option(
        "--pdf-password",
        "pdf_password_values",
        multiple=True,
        help=(
            "Password to try on encrypted PDFs after the config's (repeatable). "
            "A value given here shows in shell history and process listings; "
            f"{PDF_PASSWORD_ENVVAR} or the prompt keeps it off the command line"
        ),
    )(fn)


def _can_prompt() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _pdf_passwords_for_run(
    file_paths: Sequence[Path],
    config: Config | None,
    option_passwords: Sequence[str],
    no_input: bool,
) -> tuple[str, ...]:
    """The passwords to pass on to the API: the option's, the environment
    variable's, then one typed at the prompt for each PDF that no candidate
    opens."""
    extra = list(option_passwords)
    # The variable holds one password, spaces included.
    if env_password := os.environ.get(PDF_PASSWORD_ENVVAR):
        extra.append(env_password)
    if no_input or not _can_prompt():
        return tuple(extra)
    for path in file_paths:
        if path.suffix.lower() != ".pdf":
            continue
        with pdf_passwords(api.pdf_password_candidates(config, extra)):
            locked = pdf_locked(path)
        if locked:
            extra.append(_prompt_pdf_password(path))
    return tuple(extra)


def _prompt_pdf_password(path: Path) -> str:
    for _ in range(_PROMPT_ATTEMPTS):
        try:
            password = click.prompt(
                f"Password for {path}",
                default="",
                show_default=False,
                hide_input=True,
                err=True,
            )
        except click.Abort:
            # Ctrl-C or end of input gives up like an empty answer.
            break
        if not password:
            break
        with pdf_passwords([password]):
            if not pdf_locked(path):
                return password
        click.echo("Wrong password.", err=True)
    raise PdfPasswordError(path)


@main.command()
@click.argument("shell", type=click.Choice(["bash", "zsh", "fish"]))
def completion(shell: str):
    """Generate shell completion script.

    \b
    Setup:
      Bash: eval "$(bean-sieve completion bash)"  # add to ~/.bashrc
      Zsh:  eval "$(bean-sieve completion zsh)"   # add to ~/.zshrc
      Fish: bean-sieve completion fish > ~/.config/fish/completions/bean-sieve.fish
    """
    import importlib.metadata

    from click.shell_completion import get_completion_class

    comp_cls = get_completion_class(shell)
    if comp_cls is None:
        raise click.ClickException(f"Unsupported shell: {shell}")

    try:
        entry_points = importlib.metadata.entry_points(group="console_scripts")
        prog_name = "bean-sieve"
        for ep in entry_points:
            if ep.value == "bean_sieve.cli:main":
                prog_name = ep.name
                break
    except Exception:
        prog_name = "bean-sieve"

    comp = comp_cls(main, {}, prog_name, "_BEAN_SIEVE_COMPLETE")
    click.echo(comp.source())


@main.command()
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True))
@click.option(
    "-l",
    "--ledger",
    type=click.Path(exists=True),
    help="Beancount ledger path (or set defaults.ledger in config)",
)
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(exists=True),
    help="Config file path",
)
@click.option(
    "-o", "--output", default="pending.bean", type=click.Path(), help="Output file path"
)
@click.option("-p", "--provider", help="Provider ID (auto-detect if not specified)")
@click.option("--date-range", help="Date range filter (YYYY-MM-DD:YYYY-MM-DD)")
@click.option("--account-filter", help="Filter ledger to accounts with this prefix")
@click.option("--dry-run", is_flag=True, help="Show results without writing file")
@click.option(
    "--keep-overlap",
    is_flag=True,
    help="Keep every row of overlapping statements of the same account (debug)",
)
@_strict_option
@_pdf_password_options
@click.option("-v", "--verbose", is_flag=True, help="Verbose output")
@click.option("-q", "--quiet", is_flag=True, help="Quiet mode")
def reconcile(
    files,
    ledger,
    config_path,
    output,
    provider,
    date_range,
    account_filter,
    dry_run,
    keep_overlap,
    strict,
    pdf_password_values,
    no_input,
    verbose,
    quiet,
):
    """
    Reconcile statement files against ledger.

    Parse statement files, match against existing ledger entries,
    and generate Beancount entries for missing transactions.
    """
    try:
        file_paths = [Path(f) for f in files]
        config_file = resolve_config_path(config_path)
        config = load_config(config_file) if config_file else None
        ledger_path = resolve_ledger_path(ledger, config, config_file)
        output_path = None if dry_run else Path(output)
        dr = parse_date_range(date_range)
        passwords = _pdf_passwords_for_run(
            file_paths, config, pdf_password_values, no_input
        )

        if not quiet:
            console.print(f"[bold]Processing {len(file_paths)} file(s)...[/bold]")

        result = api.full_reconcile(
            statement_paths=file_paths,
            ledger_path=ledger_path,
            config_path=config_file,
            output_path=output_path,
            provider_id=provider,
            date_range=dr,
            account_filter=account_filter,
            keep_overlap=keep_overlap,
            strict=strict,
            pdf_passwords=passwords,
        )

        if not quiet:
            _display_result(result, verbose)

            if output_path and not dry_run:
                console.print(f"\n[green]Output written to:[/green] {output_path}")

    except api.StrictDropError as e:
        _fail_strict(e)
    except Exception as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise click.Abort() from None


@main.command()
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("-p", "--provider", help="Provider ID")
@click.option(
    "-f",
    "--format",
    "output_format",
    type=click.Choice(["table", "json", "csv"]),
    default="table",
    help="Output format",
)
@click.option("-o", "--output", type=click.Path(), help="Output file (default: stdout)")
@_strict_option
@_pdf_password_options
@click.option("-v", "--verbose", is_flag=True, help="Verbose output")
def parse(
    files,
    provider,
    output_format,
    output,
    strict,
    pdf_password_values,
    no_input,
    verbose,
):
    """
    Parse statement files without reconciliation.

    Useful for debugging and testing providers.
    """
    import json

    try:
        file_paths = [Path(f) for f in files]
        passwords = _pdf_passwords_for_run(
            file_paths, None, pdf_password_values, no_input
        )
        parse_result = api.parse_with_report(
            file_paths, provider, strict=strict, pdf_passwords=passwords
        )
        transactions = parse_result.transactions

        if output_format == "table":
            _display_transactions_table(transactions)
        elif output_format == "json":
            data = [t.to_dict() for t in transactions]
            content = json.dumps(data, indent=2, ensure_ascii=False)
            if output:
                Path(output).write_text(content, encoding="utf-8")
            else:
                # Plain echo: rich would wrap long lines and read [..] as markup.
                click.echo(content)
        elif output_format == "csv":
            _output_csv(transactions, Path(output) if output else None)

        # JSON or CSV on stdout stays machine-readable with the count on stderr.
        summary_console = (
            console if output_format == "table" or output else Console(stderr=True)
        )
        summary_console.print(f"\n[bold]Total:[/bold] {len(transactions)} transactions")
        _display_dropped_rows(
            parse_result.dropped_rows,
            parse_result.unreported_providers,
            verbose=verbose,
            target_console=summary_console,
        )

    except api.StrictDropError as e:
        _fail_strict(e)
    except Exception as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise click.Abort() from None


@main.command()
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("-p", "--provider", help="Provider ID (auto-detect if not specified)")
@click.option("-o", "--output", type=click.Path(), help="Output file path")
@click.option(
    "-f",
    "--format",
    "output_format",
    type=click.Choice(["csv", "xlsx"]),
    default="csv",
    help="Output format (default: csv)",
)
@_pdf_password_options
def export(files, provider, output, output_format, pdf_password_values, no_input):
    """
    Export parsed transactions to CSV/XLSX format.

    Pure parsing and export, no reconciliation logic.
    Each input file is exported separately with auto-generated filename if -o not specified.
    """
    from .core.export import export_csv, export_xlsx, generate_export_filename

    try:
        file_paths = [Path(f) for f in files]
        passwords = _pdf_passwords_for_run(
            file_paths, None, pdf_password_values, no_input
        )

        for file_path in file_paths:
            transactions = api.parse_statements(
                [file_path], provider, pdf_passwords=passwords
            )

            if not transactions:
                console.print(f"[yellow]No transactions in {file_path.name}[/yellow]")
                continue

            if output and len(file_paths) == 1:
                out_path = Path(output)
            else:
                out_path = generate_export_filename(file_path, output_format)

            if output_format == "csv":
                export_csv(transactions, out_path)
            else:
                export_xlsx(transactions, out_path)

            console.print(
                f"[green]{file_path.name}[/green] → {out_path.name} "
                f"({len(transactions)} transactions)"
            )

    except Exception as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise click.Abort() from None


@main.command()
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True))
@click.option(
    "-l",
    "--ledger",
    type=click.Path(exists=True),
    help="Beancount ledger path (or set defaults.ledger in config)",
)
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(exists=True),
    help="Config file path",
)
@click.option("-p", "--provider", help="Provider ID")
@click.option("--date-range", help="Date range filter (YYYY-MM-DD:YYYY-MM-DD)")
@_strict_option
@_pdf_password_options
@click.option("-v", "--verbose", is_flag=True, help="Verbose output")
def check(
    files,
    ledger,
    config_path,
    provider,
    date_range,
    strict,
    pdf_password_values,
    no_input,
    verbose,
):
    """
    Check reconciliation status without generating output.

    Shows matched, missing, and extra transactions.
    """
    try:
        file_paths = [Path(f) for f in files]
        config_file = resolve_config_path(config_path)
        config = load_config(config_file) if config_file else None
        ledger_path = resolve_ledger_path(ledger, config, config_file)
        dr = parse_date_range(date_range)
        passwords = _pdf_passwords_for_run(
            file_paths, config, pdf_password_values, no_input
        )
        parse_result = api.parse_with_report(
            file_paths,
            provider,
            strict=strict,
            config=config,
            pdf_passwords=passwords,
        )
        transactions = parse_result.transactions

        if dr:
            transactions = [t for t in transactions if dr[0] <= t.date <= dr[1]]

        sieve = api.load_ledger(
            ledger_path,
            date_range=dr,
            date_tolerance=config.defaults.date_tolerance if config else 2,
            rebate_account_prefixes=(
                config.rebate_account_prefixes() if config else None
            ),
        )
        match_result = sieve.match(transactions)

        _display_check_result(
            match_result,
            dropped_rows=parse_result.dropped_rows,
            unreported_providers=parse_result.unreported_providers,
            verbose=verbose,
        )

    except api.StrictDropError as e:
        _fail_strict(e)
    except Exception as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise click.Abort() from None


@main.command()
@click.option(
    "-l",
    "--ledger",
    type=click.Path(exists=True),
    help="Ledger path prefilled on the page (default: defaults.ledger in config)",
)
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(exists=True),
    help="Config file path",
)
@click.option(
    "--port", type=int, default=8765, show_default=True, help="Port (0: any free)"
)
@click.option("--no-browser", is_flag=True, help="Do not open a browser")
def serve(ledger, config_path, port, no_browser):
    """
    Open a local web page for reconciling statements.

    The server listens on 127.0.0.1 only; statements are processed on this
    machine.
    """
    import webbrowser

    from .web import create_server

    config_file = resolve_config_path(config_path)
    try:
        config = load_config(config_file) if config_file else None
    except Exception as e:
        console.print(f"[red]Error:[/red] {config_file}: {escape(str(e))}")
        raise click.Abort() from None
    try:
        ledger_path = resolve_ledger_path(ledger, config, config_file).resolve()
    except click.UsageError:
        ledger_path = None

    try:
        server = create_server(config_file, ledger_path, port)
    except OSError as e:
        console.print(f"[red]Error:[/red] cannot listen on port {port}: {e}")
        raise click.Abort() from None

    if config_file:
        console.print(f"Config: {config_file}")
    console.print(f"[bold]Bean-Sieve is running at[/bold] {server.url}")
    console.print("Press Ctrl+C to stop.")
    if not no_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@main.command("providers")
def list_providers_cmd():
    """List available statement providers."""
    providers = list_providers()

    if not providers:
        console.print("[yellow]No providers registered.[/yellow]")
        console.print("Providers will be available after implementation.")
        return

    table = Table(title="Available Providers")
    table.add_column("ID", style="cyan")
    table.add_column("Name", style="green")
    table.add_column("Formats", style="yellow")

    for p in providers:
        table.add_row(p["id"], p["name"], p["formats"])

    console.print(table)


@main.command("suggest-rules")
@click.option(
    "-l",
    "--ledger",
    type=click.Path(exists=True),
    help="Beancount ledger path (or set defaults.ledger in config)",
)
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(exists=True),
    help="Config file path (for deduplication against existing rules)",
)
@click.option("-o", "--output", type=click.Path(), help="Output file (merge into YAML)")
@click.option(
    "--min-count", default=3, show_default=True, help="Minimum occurrence threshold"
)
@click.option(
    "--min-ratio",
    default=0.9,
    show_default=True,
    help="Minimum ratio of dominant account",
)
def suggest_rules_cmd(ledger, config_path, output, min_count, min_ratio):
    """
    Auto-generate rules from ledger history.

    Scans existing ledger transactions to find high-frequency
    payee → account mappings and generates YAML rule snippets.
    """
    from .core.suggest import format_rules_yaml, suggest_rules

    try:
        config_file = resolve_config_path(config_path)
        config = load_config(config_file) if config_file else None
        ledger_path = resolve_ledger_path(ledger, config, config_file)

        suggestions = suggest_rules(
            ledger_path,
            min_count=min_count,
            min_ratio=min_ratio,
            existing_config=config,
        )

        if not suggestions:
            console.print("[yellow]No rule suggestions found.[/yellow]")
            console.print(
                "[dim]Try lowering --min-count or --min-ratio thresholds.[/dim]"
            )
            return

        console.print(f"[bold]Found {len(suggestions)} rule suggestion(s)[/bold]\n")

        yaml_snippet = format_rules_yaml(suggestions)

        if output:
            _merge_rules_to_file(Path(output), suggestions)
            console.print(f"[green]Rules written to:[/green] {output}")
        else:
            console.print(yaml_snippet)

    except Exception as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise click.Abort() from None


def _merge_rules_to_file(output_path: Path, suggestions: list[SuggestedRule]) -> None:
    """Append the suggestions to the file's ``rules``, after copying an
    existing file to ``<stem>.yaml.bak``."""
    import re
    import shutil

    from .config.schema import get_yaml

    yaml = get_yaml()

    config_data: dict = {}
    if output_path.exists():
        backup_path = output_path.with_suffix(".yaml.bak")
        shutil.copy2(output_path, backup_path)
        console.print(f"[dim]Backup saved to {backup_path}[/dim]")

        with open(output_path, encoding="utf-8") as f:
            config_data = yaml.load(f) or {}

    if "rules" not in config_data:
        config_data["rules"] = []

    for s in suggestions:
        config_data["rules"].append(
            {
                "description": f".*{re.escape(s.payee)}.*",
                "target_payee": s.payee,
                "contra_account": s.contra_account,
            }
        )

    with open(output_path, "w", encoding="utf-8") as f:
        yaml.dump(config_data, f)


@main.command("extract-accounts")
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True))
@click.option(
    "-l",
    "--ledger",
    type=click.Path(exists=True),
    help="Beancount ledger path (or set defaults.ledger in config)",
)
@click.option("-p", "--provider", help="Provider ID")
@click.option(
    "-o",
    "--output",
    type=click.Path(),
    default="bean-sieve.yaml",
    help="Output YAML file",
)
@click.option("--non-interactive", is_flag=True, help="Skip interactive selection")
@_pdf_password_options
def extract_accounts(
    files, ledger, provider, output, non_interactive, pdf_password_values, no_input
):
    """
    Extract payment methods and generate account mappings interactively.

    Parses statement files, extracts unique payment methods (e.g., "建设银行信用卡(1234)"),
    and lets you select corresponding accounts using fzf fuzzy search.
    """
    try:
        file_paths = [Path(f) for f in files]
        output_path = Path(output)

        existing_config = load_config(output_path) if output_path.exists() else None
        ledger_path = resolve_ledger_path(ledger, existing_config, output_path)

        existing_patterns: set[str] = set()
        if existing_config:
            existing_patterns = {m.pattern for m in existing_config.account_mappings}
            if existing_patterns:
                console.print(
                    f"[dim]已有 {len(existing_patterns)} 个配置，将跳过[/dim]"
                )

        passwords = _pdf_passwords_for_run(
            file_paths, existing_config, pdf_password_values, no_input
        )
        console.print(f"[bold]Parsing {len(file_paths)} file(s)...[/bold]")
        transactions = api.parse_statements(
            file_paths, provider, existing_config, passwords
        )

        if not transactions:
            console.print("[yellow]No transactions found.[/yellow]")
            return

        methods = extract_payment_methods(transactions, existing_patterns)

        if not methods:
            console.print("[yellow]No new payment methods to configure.[/yellow]")
            return

        console.print(
            Panel(
                f"发现 [bold cyan]{len(methods)}[/bold cyan] 个新的支付方式",
                title="Account Extraction",
            )
        )

        accounts, closed = load_accounts_from_ledger(ledger_path)
        if not accounts:
            console.print("[red]No accounts found in ledger.[/red]")
            return

        console.print(f"Loaded [cyan]{len(accounts)}[/cyan] accounts from ledger\n")

        if non_interactive:
            _output_template(methods, output)
            return

        mappings = _interactive_select(methods, accounts, closed)

        if not mappings:
            console.print("[yellow]No mappings created.[/yellow]")
            return

        import shutil

        from .config.schema import get_yaml

        yaml = get_yaml()

        config_data: dict = {}
        if output_path.exists():
            backup_path = output_path.with_suffix(".yaml.bak")
            shutil.copy2(output_path, backup_path)
            console.print(f"[dim]Backup saved to {backup_path}[/dim]")

            with open(output_path, encoding="utf-8") as f:
                config_data = yaml.load(f) or {}

        if "account_mappings" not in config_data:
            config_data["account_mappings"] = []

        for pattern, account in mappings:
            config_data["account_mappings"].append(
                {"pattern": pattern, "account": account}
            )

        with open(output_path, "w", encoding="utf-8") as f:
            yaml.dump(config_data, f)
        console.print(f"\n[green]Config written to:[/green] {output}")

    except Exception as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise click.Abort() from None


CLOSED_MARKER = "[CLOSED]"


def _fzf_executable() -> str | None:
    """Return the fzf binary path (bundled with iterfzf), or None if unavailable."""
    try:
        from iterfzf import BUNDLED_EXECUTABLE, EXECUTABLE_NAME
    except ImportError:
        return None
    return str(BUNDLED_EXECUTABLE or EXECUTABLE_NAME)


def _fzf_pick(
    exe: str, options: list[str], header: str, prompt: str
) -> tuple[str | None, str | None]:
    """Run fzf with hotkey support, returning (key, selection).

    key is "" when Enter is pressed, or the bound key name ("esc"/"ctrl-q").
    Returns ("ctrl-q", None) when fzf is aborted (e.g. Ctrl-C), and
    (None, None) when fzf cannot be launched.
    """
    cmd = [
        exe,
        f"--prompt={prompt}",
        "--height=50%",
        "--no-sort",
        f"--header={header}",
        "--expect=esc,ctrl-q",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input="\n".join(options),
            stdout=subprocess.PIPE,
            text=True,
        )
    except (FileNotFoundError, OSError):
        return None, None

    # fzf exits 1 when nothing matched; any other code (130 for Ctrl-C) is an
    # abort and quits.
    if proc.returncode not in (0, 1):
        return "ctrl-q", None

    # With --expect, line 0 is the key ("" for Enter), line 1 is the selection.
    # str.split always yields a non-empty list, so lines[0] is safe.
    lines = proc.stdout.split("\n")
    key = lines[0]
    selection = lines[1] if len(lines) > 1 and lines[1] else None
    return key, selection


def _interactive_select(methods, accounts, closed: set[str]) -> list[tuple[str, str]]:
    """Interactive account selection using fzf with hotkeys.

    Enter selects an account; Esc skips the current method; Ctrl-Q quits and
    keeps mappings chosen so far.
    """
    exe = _fzf_executable()
    if exe is None:
        console.print("[red]iterfzf not installed. Run: pip install iterfzf[/red]")
        console.print("[yellow]Also ensure fzf is installed on your system.[/yellow]")
        return []

    mappings = []
    total = len(methods)

    for i, method in enumerate(methods, 1):
        header_lines = [f"[{i}/{total}] {method.raw}"]
        if method.is_credit is not None:
            card_type = "信用卡" if method.is_credit else "借记卡"
            header_lines.append(f"  → {card_type}")
        # The hotkeys are always shown so skipping and quitting are discoverable.
        header_lines.append("  ↵ 选中账户 · Esc 跳过此项 · Ctrl-Q 退出")
        header = "\n".join(header_lines)

        sorted_accounts = smart_sort_accounts(accounts, method, closed)

        display_accounts = [
            acc + CLOSED_MARKER if acc in closed else acc for acc in sorted_accounts
        ]

        key, selected = _fzf_pick(exe, display_accounts, header, "选择账户 → ")

        if key is None:
            console.print("[red]Failed to launch fzf.[/red]")
            break
        if key == "ctrl-q":
            console.print("[yellow]已退出[/yellow]")
            break
        if key == "esc" or selected is None:
            console.print(f"[dim]{escape(method.raw)} → 已跳过[/dim]", emoji=False)
            continue

        account = selected.removesuffix(CLOSED_MARKER)
        mappings.append((method.raw, account))
        console.print(
            f"[green]{escape(method.raw)} → {escape(account)}[/green]", emoji=False
        )

    return mappings


def _output_template(methods, output_path):
    lines = ["# 发现以下支付方式，请补充对应账户：", "account_mappings:"]

    for method in methods:
        lines.append(f"  - pattern: {yaml_scalar(method.raw)}")
        lines.append(f'    account: ""  # 出现 {method.count} 次')

    content = "\n".join(lines)

    if output_path:
        Path(output_path).write_text(content, encoding="utf-8")
        console.print(f"[green]Template written to:[/green] {output_path}")
    else:
        console.print(content)


def _print_match_counts(match_result):
    console.print(f"  [green]✅ Matched:[/green] {len(match_result.matched)}")
    console.print(f"  [yellow]⚠️  Missing:[/yellow] {len(match_result.missing)}")
    console.print(f"  [red]❓ Extra:[/red] {len(match_result.extra)}")
    if match_result.ignored_refund_pairs:
        console.print(
            f"  [cyan]↩️  Ignored refund pairs:[/cyan] "
            f"{len(match_result.ignored_refund_pairs)}"
        )
    by_kind = diagnostics_by_kind(match_result.match_diagnostics)
    if by_kind["ambiguous"]:
        console.print(f"  [yellow]⚠️  Ambiguous:[/yellow] {len(by_kind['ambiguous'])}")
    if by_kind["other_account"]:
        console.print(
            f"  [yellow]⚠️  Order id on another account:[/yellow] "
            f"{len(by_kind['other_account'])}"
        )


def _coverage_label(entry: CoverageEntry) -> str:
    cov = entry.coverage
    return f"{entry.provider_id} {cov.account} {cov.start}..{cov.end}"


def _display_coverage(selection: CoverageSelection, verbose: bool = False):
    """Without ``verbose``, only adopted files that displaced another are listed."""
    if not selection.drops and not (verbose and selection.adopted):
        return

    console.print("\n[bold]Statement selection:[/bold]")
    winners = {w for d in selection.drops for w in d.winners}
    for entry in selection.adopted:
        if not verbose and entry not in winners:
            continue
        console.print(
            f"  [green]✅ Adopted:[/green] {escape(_coverage_label(entry))}  "
            f"{escape(entry.path.name)}"
        )
    for drop in selection.drops:
        whole = "" if drop.entry.coverage.clip else " (whole period)"
        console.print(
            f"  [yellow]✂️  Dropped:[/yellow] {escape(_coverage_label(drop.entry))}  "
            f"{escape(drop.entry.path.name)}: {len(drop.rows)} row(s){whole}"
        )
    for m in selection.mismatches:
        console.print(
            f"  [red]⚠️  Mismatch:[/red] {escape(m.winner.coverage.account)} "
            f"{m.start}..{m.end}  {escape(m.winner.path.name)} "
            f"{m.winner_count} row(s) / {m.winner_total} vs "
            f"{escape(m.loser.path.name)} {m.loser_count} row(s) / {m.loser_total}"
        )
    for drop in selection.drops:
        if not drop.unpaired:
            continue
        names = ", ".join(w.path.name for w in drop.winners)
        console.print(
            f"  [red]⚠️  Unpaired:[/red] {len(drop.unpaired)} dropped row(s) of "
            f"{escape(drop.entry.path.name)} have no counterpart in {escape(names)}"
        )
        if verbose:
            for row in drop.unpaired:
                loc = _format_location(row.source_file, row.source_line)
                console.print(
                    f"      {row.date}  {row.amount} {row.currency}  "
                    f"{escape(row.description)}" + (f"  ({escape(loc)})" if loc else "")
                )


def _format_location(source_file: Path | None, source_line: int | None) -> str:
    if source_file and source_line is not None:
        return f"{source_file.name}:{source_line}"
    if source_file:
        return source_file.name
    if source_line is not None:
        return f"line {source_line}"
    return ""


def _print_dropped_row_details(
    rows: Sequence[DroppedRow], out: Console, indent: str = "    "
) -> None:
    for row in rows:
        loc = _format_location(row.source_file, row.source_line)
        loc_part = f" {escape(loc)}" if loc else ""
        detail_part = f" ({escape(row.detail)})" if row.detail else ""
        tag = escape(f"[{row.reason.value}]")
        out.print(
            f"{indent}[dim]{tag}{loc_part}{detail_part}[/dim]  {escape(row.raw)}",
            highlight=False,
        )


def _print_unreported_note(
    unreported_providers: Sequence[str], out: Console, prefix: str = "  "
) -> None:
    if not unreported_providers:
        return
    names = escape(", ".join(unreported_providers))
    out.print(
        f"{prefix}[dim]Note: parse-stage drop reporting not implemented for: {names}[/dim]"
    )


def _fail_strict(error: api.StrictDropError) -> NoReturn:
    err_console = Console(stderr=True)
    err_console.print(f"[red]Error:[/red] {escape(str(error))}:")
    _print_dropped_row_details(error.dropped_rows, err_console, indent="  ")
    _print_unreported_note(error.unreported_providers, err_console, prefix="  ")
    raise SystemExit(1)


def _display_dropped_rows(
    dropped_rows: Sequence[DroppedRow],
    unreported_providers: Sequence[str] = (),
    verbose: bool = False,
    target_console: Console | None = None,
) -> None:
    out = target_console or console
    if dropped_rows:
        counts = Counter(row.reason for row in dropped_rows)
        out.print(f"\n[bold]Dropped rows ({len(dropped_rows)}):[/bold]")
        for reason in DropReason:
            count = counts.get(reason, 0)
            if not count:
                continue
            marker = "[red]⚠️ [/red]" if reason.is_error else "[dim]•[/dim]"
            out.print(f"  {marker} {reason.value}: {count}")
        if verbose:
            _print_dropped_row_details(dropped_rows, out)
    _print_unreported_note(
        unreported_providers, out, prefix="  " if dropped_rows else "\n"
    )


def _display_result(result, verbose: bool = False):
    mr = result.match_result

    if result.coverage is not None:
        _display_coverage(result.coverage, verbose)

    console.print("\n[bold]Summary:[/bold]")
    _print_match_counts(mr)

    _display_dropped_rows(
        result.dropped_rows, result.unreported_providers, verbose=verbose
    )

    if result.processed:
        by_source = {}
        for t in result.processed:
            source = t.match_source.value if t.match_source else "unknown"
            by_source[source] = by_source.get(source, 0) + 1

        console.print("\n[bold]Categorization:[/bold]")
        for source, count in sorted(by_source.items()):
            icon = "✅" if source == "rule" else "❓"
            console.print(f"  {icon} {source}: {count}")

    if verbose and mr.missing:
        console.print(f"\n[bold]Missing transactions ({len(mr.missing)}):[/bold]")
        for txn in sorted(mr.missing, key=lambda t: t.date)[:20]:
            console.print(
                f"  {txn.date}  {txn.amount:>10} {txn.currency}  {txn.description[:40]}"
            )
        if len(mr.missing) > 20:
            console.print(f"  ... and {len(mr.missing) - 20} more")


def _display_check_result(
    match_result,
    dropped_rows: Sequence[DroppedRow] = (),
    unreported_providers: Sequence[str] = (),
    verbose: bool = False,
):
    console.print("\n[bold]Reconciliation Check:[/bold]")
    _print_match_counts(match_result)

    _display_dropped_rows(dropped_rows, unreported_providers, verbose=verbose)

    if match_result.missing:
        console.print("\n[bold]Missing transactions:[/bold]")
        for txn in sorted(match_result.missing, key=lambda t: t.date)[:10]:
            console.print(
                f"  {txn.date}  {txn.amount:>10} {txn.currency}  {txn.description[:40]}"
            )
        if len(match_result.missing) > 10:
            console.print(f"  ... and {len(match_result.missing) - 10} more")

    if match_result.extra:
        console.print("\n[bold]Extra entries in ledger:[/bold]")
        for entry in match_result.extra[:10]:
            txn = entry.txn
            posting = entry.posting
            amount = posting.units.number if posting.units else "?"
            console.print(f"  {txn.date}  {amount:>10}  {posting.account}")
        if len(match_result.extra) > 10:
            console.print(f"  ... and {len(match_result.extra) - 10} more")


def _display_transactions_table(transactions):
    table = Table(title="Parsed Transactions")
    table.add_column("Date", style="cyan")
    table.add_column("Amount", justify="right", style="green")
    table.add_column("Description", style="white")
    table.add_column("Payee", style="yellow")

    for txn in transactions[:50]:
        table.add_row(
            str(txn.date),
            f"{txn.amount} {txn.currency}",
            txn.description[:40],
            txn.payee or "",
        )

    console.print(table)
    if len(transactions) > 50:
        console.print(f"[dim]... and {len(transactions) - 50} more[/dim]")


def _output_csv(transactions, output_path):
    import contextlib
    import csv
    import sys

    fieldnames = ["date", "amount", "currency", "description", "payee", "card_last4"]

    @contextlib.contextmanager
    def open_output():
        if output_path:
            with open(output_path, "w", newline="", encoding="utf-8") as f:
                yield f
        else:
            yield sys.stdout

    with open_output() as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for txn in transactions:
            writer.writerow(
                {
                    "date": txn.date.isoformat(),
                    "amount": str(txn.amount),
                    "currency": txn.currency,
                    "description": txn.description,
                    "payee": txn.payee or "",
                    "card_last4": txn.card_last4 or "",
                }
            )


if __name__ == "__main__":
    main()
