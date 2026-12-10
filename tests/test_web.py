"""End-to-end tests of ``bean-sieve serve`` over HTTP, on the synthetic
``examples/alipay`` statement."""

import base64
import http.client
import json
import os
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from bean_sieve.core import output
from bean_sieve.web import create_server

EXAMPLE_DIR = Path(__file__).resolve().parent.parent / "examples" / "alipay"


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ARG003
        return cls(2000, 1, 1, 0, 0, 0)


@pytest.fixture
def server() -> Iterator[str]:
    srv = create_server(
        config_path=EXAMPLE_DIR / "bean-sieve.yaml",
        ledger_path=EXAMPLE_DIR / "ledger.bean",
        port=0,
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    host, port = srv.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        srv.shutdown()
        srv.server_close()


def _request(
    url: str, body: dict | None = None, headers: dict[str, str] | None = None
) -> tuple[int, bytes]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _statement(path: Path) -> dict[str, str]:
    return {"name": path.name, "content": base64.b64encode(path.read_bytes()).decode()}


def test_listens_on_loopback_only(server: str) -> None:
    assert server.startswith("http://127.0.0.1:")


def test_serves_the_page(server: str) -> None:
    status, body = _request(server + "/")
    assert status == 200
    assert b"<form" in body


def test_defaults_offer_the_configured_ledger(server: str) -> None:
    status, body = _request(server + "/api/defaults")
    assert status == 200
    assert json.loads(body)["ledger"] == str(EXAMPLE_DIR / "ledger.bean")


def test_reconcile_returns_cli_categories_and_output(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(output, "datetime", _FrozenDatetime)
    status, body = _request(
        server + "/api/reconcile",
        {
            "ledger": str(EXAMPLE_DIR / "ledger.bean"),
            "files": [_statement(EXAMPLE_DIR / "alipay.csv")],
        },
    )
    assert status == 200, body
    result = json.loads(body)

    assert result["summary"] == {
        "matched": 1,
        "missing": 9,
        "extra": 1,
        "ignored_refund_pairs": 1,
        "ambiguous": 0,
        "other_account": 0,
        "dropped": {"status_filter": 1},
        "categorization": {"fixme": 4, "rule": 5},
    }
    assert len(result["matched"]) == 1
    assert len(result["missing"]) == 9
    assert len(result["extra"]) == 1
    assert [row["reason"] for row in result["dropped"]] == ["status_filter"]

    expected = (EXAMPLE_DIR / "expected.bean").read_text(encoding="utf-8")
    actual = result["output"].replace(str(EXAMPLE_DIR) + os.sep, "")
    assert actual == expected


def test_reconcile_reports_a_missing_ledger(server: str, tmp_path: Path) -> None:
    status, body = _request(
        server + "/api/reconcile",
        {
            "ledger": str(tmp_path / "absent.bean"),
            "files": [_statement(EXAMPLE_DIR / "alipay.csv")],
        },
    )
    assert status == 400
    assert "absent.bean" in json.loads(body)["error"]


def test_rejects_a_foreign_host_header(server: str) -> None:
    status, _ = _request(server + "/api/defaults", headers={"Host": "evil.example"})
    assert status == 403


def test_rejects_a_cross_origin_post(server: str) -> None:
    status, _ = _request(
        server + "/api/reconcile",
        {"ledger": "", "files": []},
        headers={"Origin": "https://evil.example"},
    )
    assert status == 403


@pytest.mark.parametrize("length", ["-1", "abc"])
def test_rejects_a_malformed_content_length(server: str, length: str) -> None:
    host, port = server.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5)
    conn.putrequest("POST", "/api/reconcile")
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", length)
    conn.endheaders()
    assert conn.getresponse().status == 400
    conn.close()


def test_answers_while_another_connection_sits_idle(server: str) -> None:
    host, port = server.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port))):
        status, _ = _request(server + "/api/defaults")
    assert status == 200


def test_describe_result_reports_statement_selection(tmp_path: Path) -> None:
    from bean_sieve.api import full_reconcile
    from bean_sieve.web import describe_result
    from tests.test_coverage import write_original_and_reissue

    original, reissue = write_original_and_reissue(tmp_path)
    result = full_reconcile(
        statement_paths=[original, reissue],
        ledger_path=tmp_path / "main.bean",
        config_path=tmp_path / "bean-sieve.yaml",
    )

    selection = describe_result(result)["selection"]

    [drop] = selection["drops"]
    assert {k: v for k, v in drop.items() if k != "unpaired"} == {
        "file": "reissue.eml",
        "provider": "bocom_credit",
        "account": "1111",
        "start": "2030-01-01",
        "end": "2030-01-31",
        "whole_period": True,
        "winners": ["original.eml"],
        "rows": 2,
    }
    [row] = drop["unpaired"]
    assert {k: v for k, v in row.items() if k != "source"} == {
        "date": "2030-01-06",
        "amount": "5.00",
        "currency": "CNY",
        "description": "payee-c",
    }
    assert row["source"].startswith("reissue.eml")
    assert selection["mismatches"] == [
        {
            "account": "1111",
            "start": "2030-01-01",
            "end": "2030-01-31",
            "winner": "original.eml",
            "winner_count": 1,
            "winner_total": "10.00",
            "loser": "reissue.eml",
            "loser_count": 2,
            "loser_total": "15.00",
        }
    ]


def test_describe_result_without_selection(tmp_path: Path) -> None:
    from bean_sieve.api import full_reconcile
    from bean_sieve.web import describe_result
    from tests.test_coverage import write_original_and_reissue

    original, reissue = write_original_and_reissue(tmp_path)
    result = full_reconcile(
        statement_paths=[original, reissue],
        ledger_path=tmp_path / "main.bean",
        config_path=tmp_path / "bean-sieve.yaml",
        keep_overlap=True,
    )

    assert describe_result(result)["selection"] is None
