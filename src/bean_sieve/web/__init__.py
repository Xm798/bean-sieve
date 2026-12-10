"""Local web interface for ``bean-sieve serve``.

The server binds to the loopback address only. Statements arrive in the
request body and are written to a temporary directory for the run, so nothing
leaves the machine.
"""

from __future__ import annotations

import base64
import binascii
import json
import tempfile
import threading
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, cast

from .. import api
from ..core.coverage import CoverageSelection
from ..core.types import (
    DroppedRow,
    MatchDiagnostic,
    MatchResult,
    ReconcileResult,
    Transaction,
    diagnostics_by_kind,
)

HOST = "127.0.0.1"
MAX_BODY = 256 * 1024 * 1024


class RequestError(Exception):
    """A request the user can correct; its message is shown on the page."""


class SieveServer(ThreadingHTTPServer):
    """Each connection gets a thread, so a browser's idle preconnect socket
    cannot hold up the page; reconciliations still run one at a time."""

    daemon_threads = True

    def __init__(
        self, port: int, config_path: Path | None, ledger_path: Path | None
    ) -> None:
        super().__init__((HOST, port), _Handler)
        self.config_path = config_path
        self.ledger_path = ledger_path
        self.reconcile_lock = threading.Lock()

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/"

    def trusted_hosts(self) -> set[str]:
        return {f"{HOST}:{self.port}", f"localhost:{self.port}"}


def create_server(
    config_path: Path | None = None,
    ledger_path: Path | None = None,
    port: int = 0,
) -> SieveServer:
    """``port=0`` picks a free port; read it back from ``server.port``."""
    return SieveServer(port, config_path, ledger_path)


def reconcile_request(body: dict[str, Any], config_path: Path | None) -> dict[str, Any]:
    """Run ``full_reconcile`` on the statements in ``body`` and describe the
    result in the categories of the CLI summary."""
    ledger_text = str(body.get("ledger") or "").strip()
    if not ledger_text:
        raise RequestError("Ledger path required")
    ledger_path = Path(ledger_text).expanduser()
    if not ledger_path.exists():
        raise RequestError(f"Ledger file not found: {ledger_path}")

    files = body.get("files") or []
    if not files:
        raise RequestError("Choose at least one statement file")

    with tempfile.TemporaryDirectory(prefix="bean-sieve-") as tmp:
        root = Path(tmp)
        statement_paths = []
        # One directory per file keeps two uploads of the same name apart,
        # and the original name still drives provider detection.
        for index, item in enumerate(files):
            name = Path(str(item.get("name") or "")).name
            if not name:
                raise RequestError("A statement file has no name")
            try:
                content = base64.b64decode(item.get("content") or "", validate=True)
            except (binascii.Error, ValueError):
                raise RequestError(f"{name}: content is not base64") from None
            path = root / str(index) / name
            path.parent.mkdir()
            path.write_bytes(content)
            statement_paths.append(path)

        output_path = root / "pending.bean"
        result = api.full_reconcile(
            statement_paths=statement_paths,
            ledger_path=ledger_path,
            config_path=config_path,
            output_path=output_path,
        )
        payload = describe_result(result)
        payload["output"] = output_path.read_text(encoding="utf-8")
    return payload


def describe_result(result: ReconcileResult) -> dict[str, Any]:
    mr = result.match_result
    diagnostics = {
        kind: [_match_diagnostic(d) for d in found]
        for kind, found in diagnostics_by_kind(mr.match_diagnostics).items()
    }
    return {
        "summary": _summary(result, diagnostics),
        "matched": [
            {**_transaction(txn), "ledger": _posting(posting)}
            for txn, posting in mr.matched
        ],
        "missing": [_transaction(txn) for txn in result.processed],
        "extra": [_posting(posting) for posting in mr.extra],
        "ambiguous": diagnostics["ambiguous"],
        "other_account": diagnostics["other_account"],
        "dropped": [_dropped(row) for row in result.dropped_rows],
        "unreported_providers": list(result.unreported_providers),
        "selection": _selection(result.coverage) if result.coverage else None,
    }


def _summary(
    result: ReconcileResult, diagnostics: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    mr: MatchResult = result.match_result
    categorization = Counter(
        t.match_source.value if t.match_source else "unknown" for t in result.processed
    )
    return {
        "matched": len(mr.matched),
        "missing": len(mr.missing),
        "extra": len(mr.extra),
        "ignored_refund_pairs": len(mr.ignored_refund_pairs),
        "ambiguous": len(diagnostics["ambiguous"]),
        "other_account": len(diagnostics["other_account"]),
        "dropped": dict(Counter(row.reason.value for row in result.dropped_rows)),
        "categorization": dict(sorted(categorization.items())),
    }


def _transaction(txn: Transaction) -> dict[str, Any]:
    return {
        "date": txn.date.isoformat(),
        "amount": str(txn.amount),
        "currency": txn.currency,
        "payee": txn.payee or "",
        "description": txn.description,
        "account": txn.account or "",
        "contra_account": txn.contra_account or "",
        "source": _location(txn.source_file, txn.source_line),
    }


def _posting(entry: Any) -> dict[str, Any]:
    txn, posting = entry.txn, entry.posting
    units = posting.units
    meta = txn.meta or {}
    return {
        "date": txn.date.isoformat(),
        "account": posting.account,
        "amount": f"{units.number} {units.currency}" if units else "",
        "payee": txn.payee or "",
        "narration": txn.narration or "",
        "source": _location(meta.get("filename"), meta.get("lineno")),
    }


def _match_diagnostic(diagnostic: MatchDiagnostic) -> dict[str, Any]:
    return {
        "source": _location(diagnostic.file, diagnostic.line),
        "chosen_account": diagnostic.chosen_account,
        "alternatives": diagnostic.alternatives,
        "message": diagnostic.message,
    }


def _dropped(row: DroppedRow) -> dict[str, Any]:
    return {
        "reason": row.reason.value,
        "error": row.reason.is_error,
        "source": _location(row.source_file, row.source_line),
        "detail": row.detail,
        "raw": row.raw,
    }


def _selection(selection: CoverageSelection) -> dict[str, Any]:
    return {
        "drops": [
            {
                "file": drop.entry.path.name,
                "provider": drop.entry.provider_id,
                "account": drop.entry.coverage.account,
                "start": drop.entry.coverage.start.isoformat(),
                "end": drop.entry.coverage.end.isoformat(),
                "whole_period": not drop.entry.coverage.clip,
                "winners": [w.path.name for w in drop.winners],
                "rows": len(drop.rows),
                "unpaired": [
                    {
                        "date": row.date.isoformat(),
                        "amount": str(row.amount),
                        "currency": row.currency,
                        "description": row.description,
                        "source": _location(row.source_file, row.source_line),
                    }
                    for row in drop.unpaired
                ],
            }
            for drop in selection.drops
        ],
        "mismatches": [
            {
                "account": m.winner.coverage.account,
                "start": m.start.isoformat(),
                "end": m.end.isoformat(),
                "winner": m.winner.path.name,
                "winner_count": m.winner_count,
                "winner_total": str(m.winner_total),
                "loser": m.loser.path.name,
                "loser_count": m.loser_count,
                "loser_total": str(m.loser_total),
            }
            for m in selection.mismatches
        ],
    }


def _location(file: Path | str | None, line: int | None) -> str:
    name = Path(file).name if file else ""
    if name and line is not None:
        return f"{name}:{line}"
    return name


class _Handler(BaseHTTPRequestHandler):
    @property
    def sieve(self) -> SieveServer:
        return cast(SieveServer, self.server)

    def do_GET(self) -> None:
        if not self._trusted():
            return
        if self.path == "/":
            page = resources.files(__package__).joinpath("index.html").read_bytes()
            self._send(HTTPStatus.OK, page, "text/html; charset=utf-8")
        elif self.path == "/api/defaults":
            ledger = self.sieve.ledger_path
            self._send_json(HTTPStatus.OK, {"ledger": str(ledger) if ledger else ""})
        else:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        if not self._trusted():
            return
        if self.path != "/api/reconcile":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        # A JSON body cannot come from a plain cross-site form, and a
        # cross-origin fetch of one needs a preflight this server never grants.
        if self.headers.get_content_type() != "application/json":
            self._send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Expected JSON"}
            )
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Bad Content-Length"})
            return
        if length > MAX_BODY:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Request too large"}
            )
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise RequestError("Expected a JSON object")
            with self.sieve.reconcile_lock:
                payload = reconcile_request(body, self.sieve.config_path)
        except json.JSONDecodeError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
        except Exception as e:  # shown on the page, as the CLI prints it
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(e)})
        else:
            self._send_json(HTTPStatus.OK, payload)

    def _trusted(self) -> bool:
        """Accept only requests addressed to this server by its loopback name.

        The Host check defeats DNS rebinding, where a remote page resolves its
        own name to 127.0.0.1; the Origin check refuses requests other sites'
        pages send.
        """
        hosts = self.sieve.trusted_hosts()
        origin = self.headers.get("Origin")
        if self.headers.get("Host") in hosts and (
            origin is None or origin in {f"http://{h}" for h in hosts}
        ):
            return True
        self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
        return False

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: ARG002
        pass
