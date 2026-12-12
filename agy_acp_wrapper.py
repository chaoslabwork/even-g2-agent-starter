#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Transparent ACP (Agent Client Protocol) Wrapper for CLI Coding Agents + even-terminal.

For non-`acp` invocations (e.g. `--version`), passes straight through to the underlying CLI.
For `acp` invocations, proxies JSON-RPC over stdio and:
1. Enforces `--sandbox` on CLI launch by default (`EVEN_AGENT_SANDBOX=1`).
2. Automatically sends `session/set_model` right after `session/new` (holding `session/new`
   until model selection completes) to enforce a preferred model without race conditions.
3. Optionally auto-approves read-only tool calls (`read,search`) for hands-free glasses usage.
4. Optionally translates standard ACP permission option labels into Japanese (`EVEN_AGENT_JA_PERMISSION=1`).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from typing import Any

REAL_CLI = os.environ.get("EVEN_AGENT_CLI_BIN", "agy")
DEFAULT_MODEL = os.environ.get("EVEN_AGENT_DEFAULT_MODEL", "").strip()
FORCE_SANDBOX = os.environ.get("EVEN_AGENT_SANDBOX", "1") != "0"
TRANSLATE_PERMISSION_UI = os.environ.get("EVEN_AGENT_JA_PERMISSION", "0") == "1"
AUTO_APPROVE_KINDS = {
    k.strip().lower()
    for k in os.environ.get("EVEN_AGENT_AUTO_APPROVE_KINDS", "read,search").split(",")
    if k.strip()
}

_OPTION_NAME_JA = {
    "allow_once": "今回のみ許可",
    "allow_always": "常に許可",
    "reject_once": "今回のみ拒否",
    "reject_always": "常に拒否",
}

_KIND_LABEL_JA = {
    "execute": "コマンド実行",
    "edit": "ファイル編集",
    "read": "ファイル読取",
    "delete": "ファイル削除",
    "move": "ファイル移動",
    "search": "検索",
    "fetch": "外部データ取得",
    "think": "思考処理",
}


def _try_auto_approve_permission(frame: dict[str, Any]) -> dict[str, Any] | None:
    if not AUTO_APPROVE_KINDS:
        return None
    if frame.get("method") != "session/request_permission" or "id" not in frame:
        return None
    params = frame.get("params")
    if not isinstance(params, dict):
        return None
    tool_call = params.get("toolCall")
    if not isinstance(tool_call, dict):
        return None
    kind = str(tool_call.get("kind") or "").lower()
    if kind not in AUTO_APPROVE_KINDS:
        return None

    options = params.get("options")
    if not isinstance(options, list):
        return None
    selected_id: str | None = None
    for preferred in ("allow_once", "allow_always"):
        for opt in options:
            if isinstance(opt, dict) and opt.get("kind") == preferred and isinstance(opt.get("optionId"), str):
                selected_id = opt["optionId"]
                break
        if selected_id:
            break
    if not selected_id:
        return None
    return {
        "jsonrpc": "2.0",
        "id": frame["id"],
        "result": {"outcome": {"outcome": "selected", "optionId": selected_id}},
    }


def _translate_permission_frame(frame: dict[str, Any]) -> None:
    if not TRANSLATE_PERMISSION_UI or frame.get("method") != "session/request_permission":
        return
    params = frame.get("params")
    if not isinstance(params, dict):
        return
    tool_call = params.get("toolCall")
    if isinstance(tool_call, dict):
        kind = str(tool_call.get("kind") or "").lower()
        prefix = _KIND_LABEL_JA.get(kind, "操作の承認")
        raw_title = str(tool_call.get("title") or "").strip()
        tool_call["title"] = f"{prefix}: {raw_title}" if raw_title else f"{prefix}の承認をお願いします"
    options = params.get("options")
    if isinstance(options, list):
        for opt in options:
            if isinstance(opt, dict):
                ja = _OPTION_NAME_JA.get(str(opt.get("kind") or ""))
                if ja:
                    opt["name"] = ja


def run_acp_proxy(args: list[str]) -> int:
    cmd = [
        REAL_CLI,
        *(["--sandbox"] if (FORCE_SANDBOX and "--sandbox" not in args) else []),
        *args,
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        bufsize=0,
    )
    assert proc.stdin is not None and proc.stdout is not None

    write_lock = threading.Lock()
    parent_lock = threading.Lock()
    state_lock = threading.Lock()
    pending_new_ids: set[Any] = set()
    pending_set_model: dict[str, dict[str, Any]] = {}

    def write_child(obj: dict[str, Any]) -> None:
        line = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with write_lock:
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except OSError:
                pass

    def write_parent(obj: dict[str, Any]) -> None:
        line = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with parent_lock:
            try:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
            except OSError:
                pass

    def pump_stdin() -> None:
        try:
            for raw in iter(sys.stdin.buffer.readline, b""):
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                    if isinstance(msg, dict) and msg.get("method") == "session/new" and "id" in msg:
                        with state_lock:
                            pending_new_ids.add(msg["id"])
                    if isinstance(msg, dict):
                        write_child(msg)
                        continue
                except json.JSONDecodeError:
                    pass
                with write_lock:
                    proc.stdin.write(raw)
                    proc.stdin.flush()
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def pump_stdout() -> None:
        for raw in iter(proc.stdout.readline, b""):
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                with parent_lock:
                    sys.stdout.buffer.write(raw)
                    sys.stdout.buffer.flush()
                continue

            if isinstance(msg, dict):
                msg_id = msg.get("id")
                if msg_id is not None:
                    with state_lock:
                        orig_frame = pending_set_model.pop(str(msg_id), None)
                    if orig_frame is not None:
                        if "error" not in msg:
                            res = orig_frame.get("result")
                            if isinstance(res, dict) and isinstance(res.get("models"), dict):
                                res["models"]["currentModelId"] = DEFAULT_MODEL
                        write_parent(orig_frame)
                        continue

                    is_new_resp = False
                    with state_lock:
                        if msg_id in pending_new_ids:
                            pending_new_ids.discard(msg_id)
                            is_new_resp = "result" in msg
                    if is_new_resp and DEFAULT_MODEL and isinstance(msg.get("result"), dict):
                        session_id = msg["result"].get("sessionId")
                        if isinstance(session_id, str) and session_id:
                            req_id = f"wrap-model-{msg_id}"
                            with state_lock:
                                pending_set_model[req_id] = msg
                            write_child(
                                {
                                    "jsonrpc": "2.0",
                                    "id": req_id,
                                    "method": "session/set_model",
                                    "params": {"sessionId": session_id, "modelId": DEFAULT_MODEL},
                                }
                            )
                            continue

                auto_resp = _try_auto_approve_permission(msg)
                if auto_resp is not None:
                    write_child(auto_resp)
                    continue
                _translate_permission_frame(msg)
                write_parent(msg)

    t_in = threading.Thread(target=pump_stdin, daemon=True)
    t_out = threading.Thread(target=pump_stdout, daemon=True)
    t_in.start()
    t_out.start()
    rc = proc.wait()
    t_out.join(timeout=2.0)
    return rc


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "acp":
        return run_acp_proxy(args)
    return subprocess.run([REAL_CLI, *args]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
