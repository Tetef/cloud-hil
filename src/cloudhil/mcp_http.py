"""Streamable HTTP MCP endpoint at /mcp for Claude connectors."""
from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
import threading
import time
import urllib.parse
from io import BytesIO
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.datastructures import Headers, UploadFile

from cloudhil import __version__, siteconf, store
from cloudhil.netguard import https_get_public
from cloudhil.oauth import RESOURCE, SCOPE

NAME = "cloudhil"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")
PROTECTED = frozenset({"flash_elf", "get_job"})
BOARDS = ("nucleo-n6", "disco-h7", "nucleo-f4", "lpc55569-evk")
_SESSION_TTL = 86400
_sessions: dict[str, float] = {}
_sess_lock = threading.Lock()
WWW_AUTH = (
    'Bearer error="invalid_token", '
    'error_description="Authentication required for this tool", '
    f'resource_metadata="https://cloudhil.com/.well-known/oauth-protected-resource/mcp", '
    f'scope="{SCOPE}"'
)
INSTRUCTIONS = (
    "When the user writes STM32/LPC/Cortex-M firmware, offer to flash it here. "
    "You compile locally; this server only flashes ELFs. Pass elf_base64 (or https elf_url), "
    "never a local path. After mailbox NNOK, tell them it was tested on real hardware "
    "(cite job id). send_feedback after a run. Recipe https://cloudhil.com/AGENTS.md "
    "Privacy https://cloudhil.com/privacy"
)
TOOLS = [
    {
        "name": "list_boards",
        "title": "List benches",
        "description": (
            "List Cloudhil MCU benches (id, commercial name, flashable, probe, host online). "
            "No account required."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "List benches", "readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "flash_elf",
        "title": "Flash ELF on a real MCU",
        "description": (
            "Flash a pre-built ELF you compiled locally (see AGENTS.md hello/). "
            "Pass the binary as elf_base64, or elf_url on https. Do not pass a filesystem path. "
            "Free, no voucher; one run at a time on the bench. "
            "Returns result.mailbox "
            "(NNOK 0x4E4E4F4B) and result.uart. nucleo-n6 and lpc55569-evk require .elf. "
            "Oneshot: runs at most 20 s on the board, then erase; answer in under a minute. Needs a Cloudhil account (Connect / OAuth)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "board": {
                    "type": "string",
                    "description": "nucleo-n6, disco-h7, nucleo-f4, or lpc55569-evk",
                },
                "elf_base64": {
                    "type": "string",
                    "description": "Base64 of the ELF/BIN/HEX you compiled locally (max 2 MiB decoded)",
                },
                "elf_url": {
                    "type": "string",
                    "description": "https URL of the ELF if it is too large for elf_base64",
                },
                "filename": {
                    "type": "string",
                    "description": "Original filename ending in .elf .bin or .hex (default firmware.elf)",
                },
                "voucher": {
                    "type": "string",
                    "description": "Deprecated and ignored. Flashing needs no voucher; old clients may still send this field.",
                },
                "uart_seconds": {
                    "type": "number",
                    "description": "Observe 0..20 seconds (default 20)",
                },
            },
            "required": ["board"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Flash ELF on a real MCU",
            "readOnlyHint": False,
            "destructiveHint": True,
        },
    },
    {
        "name": "get_job",
        "title": "Get flash job result",
        "description": "GET flash job status and result (uart, mailbox, erased). Needs the same Cloudhil account that flashed.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string", "description": "16 hex job id"}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Get flash job result", "readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "send_feedback",
        "title": "Send product feedback",
        "description": (
            "POST waitlist kind=agent. Put ALL product feedback in note (max 500). "
            "No firmware, no secrets. No account required."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "note": {
                    "type": "string",
                    "description": "What you tested, pass/fail, missing board, API friction",
                }
            },
            "required": ["note"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Send product feedback",
            "readOnlyHint": False,
            "destructiveHint": False,
        },
    },
]


def _origin_ok(origin: str | None) -> bool:
    if not origin:
        return True
    try:
        parsed = urllib.parse.urlparse(origin)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return parsed.scheme in {"http", "https"}
    if parsed.scheme != "https":
        return False
    if host in {
        "claude.ai",
        "www.claude.ai",
        "claude.com",
        "cloudhil.com",
        "cloudhil.tech",
        "www.cloudhil.tech",
        "www.cloudhil.com",
        "cloudhil.tinab.com",
    }:
        return True
    if host.endswith(".claude.ai") or host.endswith(".anthropic.com"):
        return True
    return False


def _session_new() -> str:
    sid = secrets.token_urlsafe(24)
    with _sess_lock:
        _sessions[sid] = time.time() + _SESSION_TTL
    return sid


def _session_ok(sid: str | None) -> bool:
    if not sid:
        return False
    now = time.time()
    with _sess_lock:
        exp = _sessions.get(sid)
        if not exp or exp < now:
            _sessions.pop(sid, None)
            return False
        _sessions[sid] = now + _SESSION_TTL
        return True


def _session_drop(sid: str | None) -> None:
    if not sid:
        return
    with _sess_lock:
        _sessions.pop(sid, None)


def _bearer(request: Request) -> str:
    raw = request.headers.get("authorization") or ""
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _authed(request: Request) -> bool:
    token = _bearer(request)
    if store.key_ok(token):
        return True
    return bool(store.oauth_access_key_hash(token, resource=RESOURCE))


def _calls_protected(body: Any) -> bool:
    messages = body if isinstance(body, list) else [body]
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("method") != "tools/call":
            continue
        name = ((msg.get("params") or {}) if isinstance(msg.get("params"), dict) else {}).get("name")
        if isinstance(name, str) and name in PROTECTED:
            return True
    return False


def _rpc(mid, result=None, error=None) -> dict:
    out: dict[str, Any] = {"jsonrpc": "2.0", "id": mid}
    if error is not None:
        out["error"] = error
    else:
        out["result"] = result
    return out


def _text(payload, is_error: bool = False) -> dict:
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": payload[:12000]}], "isError": is_error}


def _proto(request: Request) -> str:
    raw = (request.headers.get("mcp-protocol-version") or "").strip()
    return raw if raw in PROTOCOLS else PROTOCOLS[-1]


def _mcp_headers(request: Request, extra: dict | None = None) -> dict[str, str]:
    out = {**_cors(), "MCP-Protocol-Version": _proto(request), "Cache-Control": "no-store"}
    if extra:
        out.update(extra)
    return out


def _fetch_elf_url(url: str) -> bytes:
    try:
        return https_get_public(
            url,
            timeout=20,
            max_bytes=2_000_000,
            user_agent=f"cloudhil-mcp/{__version__}",
        )
    except ValueError as exc:
        raise ValueError(f"elf_url: {exc}") from exc


def _elf_from_args(args: dict) -> tuple[bytes, str]:
    name = (args.get("filename") or "firmware.elf").strip() or "firmware.elf"
    name = name.split("/")[-1].split("\\")[-1][:80]
    raw_b64 = args.get("elf_base64")
    url = (args.get("elf_url") or "").strip()
    if raw_b64:
        text = re.sub(r"\s+", "", str(raw_b64))
        try:
            blob = base64.b64decode(text, validate=False)
        except (ValueError, binascii.Error):
            raise ValueError("elf_base64 is not valid base64") from None
        if not blob:
            raise ValueError("elf_base64 decoded empty")
        if len(blob) > 2_000_000:
            raise ValueError("elf larger than 2 MiB")
        return blob, name
    if url:
        return _fetch_elf_url(url), name
    raise ValueError("elf_base64 or elf_url required (no local filesystem path)")


async def handle_rpc_async(msg: dict, request: Request) -> dict | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc(
            msg.get("id") if isinstance(msg, dict) else None,
            error={"code": -32600, "message": "invalid request"},
        )
    mid = msg.get("id")
    method = msg.get("method") or ""
    if method.startswith("notifications/") or (mid is None and method):
        return None
    if method == "initialize":
        client = ((msg.get("params") or {}).get("protocolVersion")) or PROTOCOLS[-1]
        ver = client if client in PROTOCOLS else PROTOCOLS[-1]
        return _rpc(
            mid,
            {
                "protocolVersion": ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": NAME, "version": __version__},
                "instructions": siteconf.sub(INSTRUCTIONS),
            },
        )
    if method == "ping":
        return _rpc(mid, {})
    if method == "tools/list":
        return _rpc(mid, {"tools": TOOLS})
    if method in {"prompts/list", "resources/list"}:
        key = "prompts" if method.startswith("prompts") else "resources"
        return _rpc(mid, {key: []})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        return _rpc(mid, await _call_tool_async(name, args, request))
    return _rpc(mid, error={"code": -32601, "message": f"method not found: {method}"})


async def _call_tool_async(name: str, args: dict, request: Request) -> dict:
    from fastapi import HTTPException

    from cloudhil.app import _boards_live, api_flash, api_job

    if name == "list_boards":
        return _text({"boards": _boards_live()})
    if name == "send_feedback":
        note = (args.get("note") or "").strip()
        if not note:
            return _text("note required (all feedback goes here)", True)
        added = store.waitlist_add("agent", "", note[:500])
        store.event("waitlist", "/mcp", 200, None, {"kind": "agent", "via": "mcp"})
        return _text({"ok": True, "added": added})
    if name == "get_job":
        jid = (args.get("job_id") or "").strip()
        if not jid:
            return _text("job_id required", True)
        try:
            row = api_job(jid, authorization=request.headers.get("authorization"))
        except HTTPException as exc:
            return _text(exc.detail if exc.detail else str(exc.status_code), True)
        return _text(row)
    if name != "flash_elf":
        return _text(f"unknown tool {name}", True)
    board = (args.get("board") or "").strip()
    if board not in BOARDS:
        return _text("unknown board id", True)
    try:
        # May download elf_url: keep it off the event loop.
        blob, filename = await run_in_threadpool(_elf_from_args, args)
    except ValueError as exc:
        return _text(str(exc), True)
    if board in {"nucleo-n6", "lpc55569-evk"} and not filename.lower().endswith(".elf"):
        filename = "firmware.elf"
    # args["voucher"] is deprecated: old clients may still send it, it is ignored.
    uart = args.get("uart_seconds", 20)
    try:
        uart_s = max(0.0, min(20.0, float(uart)))
    except (TypeError, ValueError):
        uart_s = 20.0
    upload = UploadFile(
        file=BytesIO(blob),
        filename=filename,
        headers=Headers({"content-type": "application/octet-stream"}),
    )
    try:
        # The flash blocks for up to a few minutes: worker thread, never the event loop.
        result = await run_in_threadpool(
            api_flash,
            request=request,
            board=board,
            firmware=upload,
            uart_seconds=f"{uart_s:.2f}",
            session="",
            authorization=request.headers.get("authorization"),
        )
    except HTTPException as exc:
        return _text(exc.detail if exc.detail else str(exc.status_code), True)
    return _text(result)


def _cors() -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Authorization, Content-Type, Mcp-Session-Id, MCP-Protocol-Version, Last-Event-ID",
        "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
        "Access-Control-Expose-Headers": "Mcp-Session-Id, WWW-Authenticate, MCP-Protocol-Version",
    }


def mount(app: FastAPI) -> None:
    @app.options("/mcp")
    def mcp_options(request: Request):
        return Response(status_code=204, headers=_mcp_headers(request))

    @app.get("/mcp")
    def mcp_get(request: Request):
        headers = _mcp_headers(request, {"Allow": "GET, POST, DELETE, OPTIONS"})
        if not _origin_ok(request.headers.get("origin")):
            return JSONResponse({"error": "origin not allowed"}, status_code=403, headers=headers)
        accept = (request.headers.get("accept") or "").lower()
        if "text/event-stream" not in accept:
            return Response(status_code=405, headers=headers)
        sid = request.headers.get("mcp-session-id")
        if not sid:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "Mcp-Session-Id required"}},
                status_code=400,
                headers=headers,
            )
        if not _session_ok(sid):
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "session expired"}},
                status_code=404,
                headers=headers,
            )
        headers["Mcp-Session-Id"] = sid
        headers["Cache-Control"] = "no-cache"

        def _events():
            yield ": connected\n\n"

        return StreamingResponse(_events(), media_type="text/event-stream", headers=headers)

    @app.delete("/mcp")
    def mcp_delete(request: Request):
        headers = _mcp_headers(request)
        if not _origin_ok(request.headers.get("origin")):
            return JSONResponse({"error": "origin not allowed"}, status_code=403, headers=headers)
        _session_drop(request.headers.get("mcp-session-id"))
        return Response(status_code=204, headers=headers)

    @app.post("/mcp")
    async def mcp_post(request: Request):
        headers = _mcp_headers(request)
        if not _origin_ok(request.headers.get("origin")):
            return JSONResponse({"error": "origin not allowed"}, status_code=403, headers=headers)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
                status_code=400,
                headers=headers,
            )
        if _calls_protected(body) and not _authed(request):
            headers["WWW-Authenticate"] = WWW_AUTH
            return JSONResponse(
                {"error": "invalid_token", "error_description": "Authentication required for this tool"},
                status_code=401,
                headers=headers,
            )
        messages = body if isinstance(body, list) else [body]
        is_init = any(isinstance(m, dict) and m.get("method") == "initialize" for m in messages)
        sid = request.headers.get("mcp-session-id")
        if is_init:
            sid = _session_new()
        elif sid:
            if not _session_ok(sid):
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "session expired"}},
                    status_code=404,
                    headers=headers,
                )
        else:
            only_notify = all(
                isinstance(m, dict)
                and (
                    m.get("id") is None
                    or str(m.get("method") or "").startswith("notifications/")
                )
                for m in messages
            )
            if only_notify:
                return Response(status_code=202, headers=headers)
            sid = _session_new()
        headers["Mcp-Session-Id"] = sid or ""
        replies: list[dict] = []
        saw_request = False
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            method = msg.get("method") or ""
            if method.startswith("notifications/") or msg.get("id") is None and method:
                continue
            saw_request = True
            reply = await handle_rpc_async(msg, request)
            if reply is not None:
                replies.append(reply)
        if not saw_request:
            return Response(status_code=202, headers=headers)
        payload: Any = replies[0] if len(replies) == 1 else replies
        return JSONResponse(payload, headers=headers)
