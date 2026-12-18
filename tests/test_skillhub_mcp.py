"""Offline checks for the local client and web controls."""

import importlib.util
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MCP = ROOT / "tools" / "skillhub_mcp"
STATIC = ROOT / "server" / "static"


def test_reader_sdk():
    subprocess.run(
        [
            "uv",
            "run",
            "--offline",
            "--frozen",
            "--project",
            str(MCP),
            "python",
            "-I",
            "-B",
            str(MCP / "check_reader.py"),
        ],
        check=True,
        timeout=30,
    )


def test_local_approval_does_not_print_ticket_or_credential(capsys):
    spec = importlib.util.spec_from_file_location("pair", ROOT / "ops" / "pair.py")
    pair = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pair)
    public = "a" * 12
    ticket = "Z" * 43
    with (
        patch.object(pair, "credential", return_value=b"demo-only"),
        patch.object(pair.http.client, "HTTPConnection") as http,
        patch.object(pair, "open_local") as launch,
    ):
        response = http.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(
            {"actor": "reader", "ticket": ticket}
        ).encode()
        assert pair.main([]) == 0
        launch.assert_called_once_with(ticket)
        assert http.return_value.request.call_args.args[:3] == (
            "POST",
            "/v1/pair/ticket",
            "{}",
        )
        response.read.return_value = b'{"approved":true}'
        assert pair.main(["reader", public]) == 0
        assert http.return_value.request.call_args.args[:2] == (
            "POST",
            "/v1/pair/approve",
        )
        assert pair.main(["invalid"]) == 2
        response.status = 307
        assert pair.main(["reader"]) == 1
        launch.assert_called_once()
        logs = capsys.readouterr()
        assert ticket not in str(logs) and "demo-only" not in str(logs)
    with patch.object(pair.ctypes, "CDLL") as lib:
        lib.return_value.LSOpenCFURLRef.return_value = 0
        pair.open_local(ticket)
        url = lib.return_value.CFURLCreateWithBytes.call_args.args[1]
        assert url == b"http://127.0.0.1:18770/#ticket=" + ticket.encode()
        lib.return_value.CFRelease.assert_called_once()


def test_static_actions():
    html = (STATIC / "index.html").read_text()
    assert "<title>SkillHub</title>" in html and "Blender 技能庫" not in html
    assert 'id="token"' not in html
    js = (STATIC / "ui.js").read_text()
    assert not any(
        word in js
        for word in (
            "Authorization",
            "localStorage",
            "sessionStorage",
            "innerHTML",
            "console.log",
        )
    )
    assert js.index("history.replaceState") < js.index("api('pair/redeem'")
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    for script in ["ui.js", "import.js"]:
        subprocess.run(["node", "--check", str(STATIC / script)], check=True)
        assert set(
            re.findall(r"\$\('([^']+)'\)", (STATIC / script).read_text())
        ) <= set(ids)


def test_mock_dom_login_search_logout_and_switch():
    subprocess.run(["node", str(MCP / "check_ui.cjs")], check=True, timeout=10)
