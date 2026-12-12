#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Self-contained Verification Suite for Even Realities G2 Starter Kit.

Tests:
1. FastAPI route & token separation (`CONNECTION_TOKEN` vs `WIDGET_TOKEN`):
   - `/docs` and `/openapi.json` are disabled (not in `app.routes`)
   - `WIDGET_TOKEN` rejected (`401`) by `verify_token`, `CONNECTION_TOKEN` accepted
   - `/v1/widget` accepts `WIDGET_TOKEN` as `?token=` or Bearer, rejects `CONNECTION_TOKEN` as `?token=` (`401`)
2. Voice memo CRUD (`memo: ...`, `delete memo 1`), session state & reset, script whitelist, and `/v1/widget` payload
3. ACP Wrapper (`agy_acp_wrapper.py`) with a mock CLI:
   - Enforces `--sandbox` on CLI launch by default (`EVEN_AGENT_SANDBOX=1`)
   - Injects `session/set_model` on `session/new` before forwarding `session/new` to the client
   - Auto-approves `read` permission requests while keeping `execute` prompts in English by default
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi import HTTPException

KIT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(KIT_DIR))
import server  # noqa: E402


def _run_coro_sync(coro):
    """Drive a non-blocking coroutine (no I/O awaits) to completion without socketpair()."""
    try:
        coro.send(None)
    except StopIteration as exc:
        return exc.value
    raise RuntimeError("Coroutine yielded unexpectedly")


def test_server_and_token_separation() -> None:
    with tempfile.TemporaryDirectory(prefix="even_g2_kit_") as td:
        tmp = Path(td)
        cfg_path = tmp / "config.json"
        status_path = tmp / "status.md"
        safe_script = tmp / "safe_job.py"
        safe_script.write_text("print('ok')\n", encoding="utf-8")
        status_path.write_text("# Status\nBuild: OK\nTasks: 0 running\n", encoding="utf-8")

        conn_tok = "A" * 48
        wid_tok = "B" * 48
        cfg_path.write_text(
            json.dumps(
                {
                    "host": "127.0.0.1",
                    "port": 18789,
                    "model_id": "local-even-agent",
                    "CONNECTION_TOKEN": conn_tok,
                    "WIDGET_TOKEN": wid_tok,
                    "allowed_scripts": [str(safe_script), str(tmp / "not_python.sh")],
                    "data_dir": str(tmp / "data"),
                    "status_file": str(status_path),
                    "backend_url": "",
                }
            ),
            encoding="utf-8",
        )
        os.environ["EVEN_G2_CONFIG"] = str(cfg_path)

        # 1. Docs/OpenAPI routes must be disabled
        paths = {getattr(r, "path", "") for r in server.app.routes}
        assert "/docs" not in paths and "/openapi.json" not in paths and "/redoc" not in paths
        assert {"/v1/models", "/v1/memo", "/v1/widget", "/v1/chat/completions"}.issubset(paths)

        # 2. Token separation on verify_token & /v1/widget
        for bad_hdr in (None, "", f"Bearer {wid_tok}", "Bearer wrong"):
            try:
                server.verify_token(bad_hdr)
                raise AssertionError(f"Expected 401 for header={bad_hdr!r}")
            except HTTPException as exc:
                assert exc.status_code == 401
        assert server.verify_token(f"Bearer {conn_tok}") == conn_tok

        # Query token on /v1/widget only accepts WIDGET_TOKEN, not CONNECTION_TOKEN
        try:
            _run_coro_sync(server.get_widget_data(token=conn_tok, authorization=None))
            raise AssertionError("Expected 401 when CONNECTION_TOKEN is passed as ?token=")
        except HTTPException as exc:
            assert exc.status_code == 401

        w0 = _run_coro_sync(server.get_widget_data(token=wid_tok, authorization=None))
        assert w0["latest_memo"] == "(No memos)"

        # 3. Voice memo CRUD, script whitelist & session reset
        cfg = server.load_or_init_config()
        assert server.is_script_allowed(str(safe_script), cfg) is True
        assert server.is_script_allowed(str(tmp / "not_python.sh"), cfg) is False
        assert server.is_script_allowed(str(tmp / "unlisted.py"), cfg) is False

        memo_body = server._extract_memo_command("memo: Buy milk.")
        assert memo_body == "Buy milk."
        entry = server._add_memo(cfg, memo_body)
        assert entry["text"] == "Buy milk"

        w1 = _run_coro_sync(server.get_widget_data(token=wid_tok, authorization=None))
        assert w1["latest_memo"] == "Buy milk"
        assert "1. Buy milk" in w1["memos_text"]
        assert "Build: OK" in w1["status_summary"]

        del_idx = server._extract_memo_delete_command("delete memo 1")
        assert del_idx == 1
        removed = server._delete_memo_by_index(cfg, del_idx)
        assert removed is not None and removed["text"] == "Buy milk"
        w2 = _run_coro_sync(server.get_widget_data(token=wid_tok, authorization=None))
        assert w2["latest_memo"] == "(No memos)"

        # Session state & reset verification
        st = server.load_session_state(cfg)
        old_sid = st["session_id"]
        st["history"] = [{"role": "user", "content": "hi"}]
        server.save_session_state(cfg, st)
        assert server._is_session_reset_command("reset session.") is True
        resp_reset = _run_coro_sync(
            server.chat_completions(
                server.ChatCompletionRequest(messages=[server.ChatMessage(role="user", content="reset session")])
            )
        )
        assert "Session reset" in resp_reset["choices"][0]["message"]["content"]
        st_after = server.load_session_state(cfg)
        assert st_after["history"] == [] and st_after["session_id"] != old_sid
    print("PASS: Server token separation, /docs disabled, whitelist, session reset, memo CRUD, and /v1/widget")


def test_acp_wrapper_mock() -> None:
    with tempfile.TemporaryDirectory(prefix="even_acp_kit_") as td:
        tmp = Path(td)
        mock_cli = tmp / "mock_agy.py"
        mock_cli.write_text(
            """import json, sys
for line in iter(sys.stdin.readline, ""):
    if not line.strip():
        continue
    msg = json.loads(line)
    m = msg.get("method")
    if m == "session/new":
        print(json.dumps({
            "jsonrpc": "2.0",
            "id": msg["id"],
            "result": {"sessionId": "sess-1", "argv": sys.argv[1:], "models": {"currentModelId": "default"}}
        }), flush=True)
    elif m == "session/set_model":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": True}}), flush=True)
        print(json.dumps({
            "jsonrpc": "2.0", "id": "perm-r", "method": "session/request_permission",
            "params": {"toolCall": {"kind": "read", "title": "README.md"}, "options": [{"kind": "allow_once", "optionId": "o1"}]}
        }), flush=True)
        print(json.dumps({
            "jsonrpc": "2.0", "id": "perm-x", "method": "session/request_permission",
            "params": {"toolCall": {"kind": "execute", "title": "pytest"}, "options": [{"kind": "allow_once", "optionId": "o2", "name": "Allow once"}]}
        }), flush=True)
    elif msg.get("id") == "perm-r":
        print(json.dumps({"jsonrpc": "2.0", "method": "note", "params": {"auto_approved": msg["result"]["outcome"]["optionId"]}}), flush=True)
        break
""",
            encoding="utf-8",
        )
        wrapper_bin = tmp / ("mock_bin.cmd" if os.name == "nt" else "mock_bin.sh")
        if os.name == "nt":
            wrapper_bin.write_text(f'@echo off\r\n"{sys.executable}" -B "{mock_cli}" %*\r\n', encoding="utf-8")
        else:
            wrapper_bin.write_text(f'#!/bin/sh\n"{sys.executable}" -B "{mock_cli}" "$@"\n', encoding="utf-8")
            wrapper_bin.chmod(0o755)

        env = dict(os.environ)
        env["EVEN_AGENT_CLI_BIN"] = str(wrapper_bin)
        env["EVEN_AGENT_DEFAULT_MODEL"] = "test-model-fast"
        env.pop("EVEN_AGENT_SANDBOX", None)
        env.pop("EVEN_AGENT_JA_PERMISSION", None)
        env["EVEN_AGENT_AUTO_APPROVE_KINDS"] = "read,search"

        proc = subprocess.Popen(
            [sys.executable, "-B", str(KIT_DIR / "agy_acp_wrapper.py"), "acp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {}}) + "\n")
        proc.stdin.flush()

        frames = []
        for _ in range(3):
            ln = proc.stdout.readline()
            if not ln:
                break
            frames.append(json.loads(ln))
        proc.stdin.close()
        rc = proc.wait(timeout=5)
        assert rc == 0, proc.stderr.read()
        assert len(frames) == 3, f"Expected 3 frames, got {frames}"
        assert frames[0]["result"]["sessionId"] == "sess-1"
        assert "--sandbox" in frames[0]["result"]["argv"]
        assert frames[0]["result"]["models"]["currentModelId"] == "test-model-fast"
        assert frames[1]["method"] == "session/request_permission"
        assert frames[1]["params"]["toolCall"]["title"] == "pytest"
        assert frames[1]["params"]["options"][0]["name"] == "Allow once"
        assert frames[2]["params"]["auto_approved"] == "o1"
    print("PASS: ACP wrapper --sandbox enforcement, ordered model injection, read auto-approval, and EN passthrough")


if __name__ == "__main__":
    test_server_and_token_separation()
    test_acp_wrapper_mock()
    print("ALL STARTER KIT TESTS PASSED.")
