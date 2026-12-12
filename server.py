#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Portable OpenAI-Compatible Custom Agent & Even Hub Widget Server for Even Realities G2.

Features:
- OpenAI-compatible endpoints (`GET /v1/models`, `POST /v1/chat/completions`)
- Persistent session state (`session_state.json`, resettable via voice) & 45s timeout
- Smart-glasses HUD prompt control (<=150 chars default; unlimited when "detailed"/"詳しく" is requested)
- Voice memo CRUD (`memo: ...` / `メモして...`, `delete memo N` / `メモ削除 N`, `clear memos` / `メモ全削除`) + REST API (`/v1/memo`)
- Explicit `.py` script whitelist validation (`allowed_scripts`)
- Read-only widget endpoint (`GET /v1/widget`) designed for Tailscale Funnel path-restricted exposure
- Strict token separation: `CONNECTION_TOKEN` (full API) vs `WIDGET_TOKEN` (`/v1/widget` read-only)
- Swagger/ReDoc/OpenAPI disabled (`docs_url=None, redoc_url=None, openapi_url=None`)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import string
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"

_SYSTEM_INSTRUCTION_TEMPLATE = (
    "You are an assistant displaying answers on smart glasses (Even Realities G2). "
    "{length_instruction} "
    "Do not use markdown code blocks, long URLs, or decorative symbols."
)

app = FastAPI(
    title="Even G2 Custom Agent & Widget Adapter",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
_session_lock = asyncio.Lock()


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    messages: list[ChatMessage]
    model: str | None = None


class MemoCreateRequest(BaseModel):
    text: str


def _generate_token(length: int = 48) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def get_config_path() -> Path:
    env_path = os.environ.get("EVEN_G2_CONFIG", "").strip()
    return Path(env_path) if env_path else DEFAULT_CONFIG_PATH


def load_or_init_config() -> dict[str, Any]:
    cfg_path = get_config_path()
    config: dict[str, Any] = {}
    if cfg_path.exists():
        config = json.loads(cfg_path.read_text(encoding="utf-8"))

    changed = False
    for key in ("CONNECTION_TOKEN", "WIDGET_TOKEN"):
        val = config.get(key, "")
        if not isinstance(val, str) or len(val) < 32 or not val.isalnum():
            config[key] = _generate_token(48)
            changed = True

    defaults: dict[str, Any] = {
        "host": "0.0.0.0",
        "port": 18789,
        "timeout_seconds": 45,
        "model_id": "local-even-agent",
        "allowed_scripts": [],
        "data_dir": str(BASE_DIR / "data"),
        "status_file": str(BASE_DIR / "data" / "status.md"),
        "backend_url": "",
        "backend_api_key": "",
        "backend_model": "default",
    }
    for k, v in defaults.items():
        if k not in config:
            config[k] = v
            changed = True

    if changed or not cfg_path.exists():
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return config


def get_validated_allowed_scripts(config: dict[str, Any]) -> list[str]:
    """Return normalized paths of explicitly whitelisted .py scripts from config."""
    raw = config.get("allowed_scripts", [])
    if not isinstance(raw, list):
        return []
    allowed: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            continue
        p = Path(item.strip())
        if p.suffix.lower() != ".py":
            continue
        allowed.append(str(p.resolve()))
    return allowed


def is_script_allowed(script_path: str, config: dict[str, Any]) -> bool:
    """Check whether a given .py script path is explicitly whitelisted."""
    p = Path(script_path.strip())
    if p.suffix.lower() != ".py":
        return False
    return str(p.resolve()) in get_validated_allowed_scripts(config)


def _data_dir(config: dict[str, Any]) -> Path:
    d = Path(config.get("data_dir") or (BASE_DIR / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _session_state_path(config: dict[str, Any]) -> Path:
    return _data_dir(config) / "session_state.json"


def load_session_state(config: dict[str, Any]) -> dict[str, Any]:
    sp = _session_state_path(config)
    if sp.exists():
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("history"), list):
                return data
        except Exception:
            pass
    state: dict[str, Any] = {"session_id": str(uuid.uuid4()), "history": []}
    save_session_state(config, state)
    return state


def save_session_state(config: dict[str, Any], state: dict[str, Any]) -> None:
    _session_state_path(config).write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _is_session_reset_command(user_text: str) -> bool:
    cleaned = user_text.strip().rstrip("。.").lower()
    return cleaned in ("reset session", "new session", "セッションリセット")


def _memo_path(config: dict[str, Any]) -> Path:
    return _data_dir(config) / "memo.json"


def _load_memos(config: dict[str, Any]) -> list[dict[str, Any]]:
    mp = _memo_path(config)
    if not mp.exists():
        return []
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_memos(config: dict[str, Any], memos: list[dict[str, Any]]) -> None:
    _memo_path(config).write_text(json.dumps(memos, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _add_memo(config: dict[str, Any], text: str) -> dict[str, Any]:
    memos = _load_memos(config)
    cleaned = text.strip().rstrip("。.")
    entry = {
        "id": uuid.uuid4().hex[:8],
        "text": cleaned,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    memos.insert(0, entry)
    _save_memos(config, memos[:100])
    return entry


def _extract_memo_command(user_text: str) -> str | None:
    stripped = user_text.strip()
    for prefix in ("メモして", "メモ追加", "メモを保存", "memo:", "note:"):
        if stripped.lower().startswith(prefix):
            body = stripped[len(prefix) :].lstrip("：:、, 　").strip()
            return body if body else None
    return None


def _extract_memo_delete_command(user_text: str) -> int | str | None:
    stripped = user_text.strip().rstrip("。.")
    if stripped.lower() in ("メモ全削除", "メモ全部消して", "clear memos", "delete all memos"):
        return "all"
    m = re.match(r"^(?:メモ削除|メモ消して|delete memo)[：:、, 　]*([0-9０-９]+)(?:番)?$", stripped, re.I)
    if not m:
        m = re.match(r"^([0-9０-９]+)番(?:目)?のメモ(?:を)?(?:削除|消して)$", stripped)
    if m:
        num_str = m.group(1).translate(str.maketrans("０１２３４５６７８９", "0123456789"))
        return int(num_str)
    return None


def _delete_memo_by_index(config: dict[str, Any], index_1based: int) -> dict[str, Any] | None:
    memos = _load_memos(config)
    idx = index_1based - 1
    if idx < 0 or idx >= len(memos):
        return None
    removed = memos.pop(idx)
    _save_memos(config, memos)
    return removed


def verify_token(authorization: str | None = Header(default=None)) -> str:
    config = load_or_init_config()
    expected = config["CONNECTION_TOKEN"]
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    provided = authorization[len("Bearer ") :].strip()
    if not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return provided


def _build_system_instruction(user_text: str) -> str:
    detailed = any(tok in user_text.lower() for tok in ("詳しく", "詳細", "detailed", "in detail"))
    length_instruction = (
        "Provide a thorough answer without strict length truncation."
        if detailed
        else "Keep your response concise (under 150 characters / 2 short sentences)."
    )
    return _SYSTEM_INSTRUCTION_TEMPLATE.format(length_instruction=length_instruction)


@app.get("/v1/models", dependencies=[Depends(verify_token)])
async def list_models() -> dict[str, Any]:
    config = load_or_init_config()
    return {"object": "list", "data": [{"id": config.get("model_id", "local-even-agent")}]}


@app.get("/v1/memo", dependencies=[Depends(verify_token)])
async def get_memos(limit: int = 20) -> dict[str, Any]:
    config = load_or_init_config()
    memos = _load_memos(config)
    return {"memos": memos[: max(1, min(limit, 100))]}


@app.post("/v1/memo", dependencies=[Depends(verify_token)])
async def create_memo(req: MemoCreateRequest) -> dict[str, Any]:
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Memo text is empty")
    config = load_or_init_config()
    return {"memo": _add_memo(config, text)}


@app.delete("/v1/memo/{memo_id}", dependencies=[Depends(verify_token)])
async def delete_memo(memo_id: str) -> dict[str, Any]:
    config = load_or_init_config()
    memos = _load_memos(config)
    filtered = [m for m in memos if m.get("id") != memo_id]
    if len(filtered) == len(memos):
        raise HTTPException(status_code=404, detail="Memo not found")
    _save_memos(config, filtered)
    return {"deleted": memo_id}


@app.get("/v1/widget")
async def get_widget_data(
    token: str | None = None,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    config = load_or_init_config()
    expected_conn = config.get("CONNECTION_TOKEN", "")
    expected_widget = config.get("WIDGET_TOKEN", "")
    bearer = authorization[len("Bearer ") :].strip() if authorization and authorization.startswith("Bearer ") else ""
    header_ok = bool(bearer) and (
        secrets.compare_digest(bearer, expected_conn) or secrets.compare_digest(bearer, expected_widget)
    )
    query_ok = bool(token) and secrets.compare_digest(token, expected_widget)
    if not (header_ok or query_ok):
        raise HTTPException(status_code=401, detail="Invalid or missing token")

    memos = _load_memos(config)[:5]
    latest_memo = memos[0]["text"] if memos else "(No memos)"
    memos_text = "\n".join(f"{i + 1}. {m['text']}" for i, m in enumerate(memos)) if memos else "(No memos)"

    status_summary = ""
    status_path = Path(config.get("status_file") or (BASE_DIR / "data" / "status.md"))
    if status_path.exists():
        lines = [
            ln.strip()
            for ln in status_path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        status_summary = "\n".join(lines[:6])

    return {
        "latest_memo": latest_memo,
        "memos_text": memos_text,
        "memos": memos,
        "status_summary": status_summary,
    }


@app.post("/v1/chat/completions", dependencies=[Depends(verify_token)])
async def chat_completions(req: ChatCompletionRequest) -> dict[str, Any]:
    user_messages = [m.content for m in req.messages if m.role == "user"]
    if not user_messages:
        raise HTTPException(status_code=400, detail="No user message provided")
    user_text = user_messages[-1]
    config = load_or_init_config()

    async with _session_lock:
        if _is_session_reset_command(user_text):
            save_session_state(config, {"session_id": str(uuid.uuid4()), "history": []})
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Session reset. Ready for a new conversation.",
                        }
                    }
                ]
            }

        memo_body = _extract_memo_command(user_text)
        if memo_body is not None:
            entry = _add_memo(config, memo_body)
            return {"choices": [{"message": {"role": "assistant", "content": f"Saved memo: {entry['text']}"}}]}

        del_target = _extract_memo_delete_command(user_text)
        if del_target == "all":
            _save_memos(config, [])
            return {"choices": [{"message": {"role": "assistant", "content": "Cleared all memos."}}]}
        if isinstance(del_target, int):
            removed = _delete_memo_by_index(config, del_target)
            msg = f"Deleted memo #{del_target}: {removed['text']}" if removed else f"Memo #{del_target} not found."
            return {"choices": [{"message": {"role": "assistant", "content": msg}}]}

        state = load_session_state(config)
        history: list[dict[str, str]] = list(state.get("history", []))[-20:]
        sys_prompt = _build_system_instruction(user_text)

        backend_url = str(config.get("backend_url") or "").strip()
        if not backend_url:
            reply = f"[Echo] {user_text[:100]} (mode={'detailed' if 'thorough' in sys_prompt else 'hud_150'})"
            history.extend([{"role": "user", "content": user_text}, {"role": "assistant", "content": reply}])
            state["history"] = history[-20:]
            save_session_state(config, state)
            return {"choices": [{"message": {"role": "assistant", "content": reply}}]}

        headers = {"Content-Type": "application/json"}
        if config.get("backend_api_key"):
            headers["Authorization"] = f"Bearer {config['backend_api_key']}"
        payload = {
            "model": config.get("backend_model", "default"),
            "messages": [
                {"role": "system", "content": sys_prompt},
                *history,
                {"role": "user", "content": user_text},
            ],
        }
        timeout_sec = float(config.get("timeout_seconds", 45))
        try:
            async with httpx.AsyncClient(timeout=timeout_sec) as client:
                resp = await client.post(backend_url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                reply = data["choices"][0]["message"]["content"]
        except httpx.TimeoutException as exc:
            raise HTTPException(status_code=504, detail=f"Execution timed out ({int(timeout_sec)}s)") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Backend unavailable: {exc}") from exc

        history.extend([{"role": "user", "content": user_text}, {"role": "assistant", "content": reply}])
        state["history"] = history[-20:]
        save_session_state(config, state)
        return {"choices": [{"message": {"role": "assistant", "content": reply}}]}


if __name__ == "__main__":
    import uvicorn

    cfg = load_or_init_config()
    uvicorn.run(app, host=cfg.get("host", "0.0.0.0"), port=int(cfg.get("port", 18789)), reload=False)
