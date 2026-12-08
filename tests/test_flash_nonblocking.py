"""A flash must never freeze the site: health answers while a board is being programmed.

The flash host is fake (scp sleeps, then fails): no board is touched, no voucher is involved.
A real uvicorn server is used on purpose, so the real event loop is the one under test.
"""

from __future__ import annotations

import base64
import os
import socket
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-nonblock-"))

import httpx  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402

from cloudhil import app as appmod  # noqa: E402
from cloudhil import store  # noqa: E402

SLOW = 3.0
VOUCHER = "oldv_UnitTestDoNotLog99ab"
_REAL_RUN = subprocess.run


def _slow_host(cmd, *args, **kwargs):
    flat = " ".join(map(str, cmd)) if isinstance(cmd, (list, tuple)) else str(cmd)
    if flat.startswith("scp "):
        time.sleep(SLOW)  # the long part of a flash
        return subprocess.CompletedProcess(cmd, 1, b"", b"fake host")
    if flat.startswith("ssh ") or "openocd" in flat:
        return subprocess.CompletedProcess(cmd, 1, b"", b"fake host")
    return _REAL_RUN(cmd, *args, **kwargs)


def _end_noop(sid, reason="test", locked=False):
    row = store.session_get(sid)
    if row and row.get("status") == "open":
        store.session_end(sid, {"ok": True, "reason": reason})
    return {"ok": True, "reason": reason}


@pytest.fixture()
def live():
    appmod._hits.clear()
    guards = [
        patch("cloudhil.app.subprocess.run", side_effect=_slow_host),
        patch("cloudhil.app._pi_reachable", return_value=True),
        patch("cloudhil.app._ensure_pi_runner", return_value=None),
        patch("cloudhil.app._ensure_hello_elfs", return_value=None),
        patch("cloudhil.app._refresh_pi_cache", return_value=None),
        patch("cloudhil.app._end_session", side_effect=_end_noop),
        patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")),
    ]
    for g in guards:
        g.start()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(appmod.app, log_level="error", ws="none", lifespan="on"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    base = f"http://127.0.0.1:{port}"
    key = httpx.post(f"{base}/api/v1/agents/register", data={"label": "nonblock"}).json()["api_key"]
    try:
        yield base, {"Authorization": f"Bearer {key}"}
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        for g in guards:
            g.stop()
        appmod._hits.clear()


def _health_during(base: str, flash) -> tuple[list[float], dict]:
    """Starts the flash, then times health while it runs."""
    out: dict = {}
    worker = threading.Thread(target=lambda: out.update(resp=flash()), daemon=True)
    started = time.time()
    worker.start()
    deadline = time.time() + 2
    while not appmod.FLASH_MARKER.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert appmod.FLASH_MARKER.exists(), "the flash never started"
    took = []
    for _ in range(3):
        t0 = time.time()
        r = httpx.get(f"{base}/api/v1/health", timeout=10)
        took.append(time.time() - t0)
        assert r.status_code == 200 and r.json()["ok"] is True
        time.sleep(0.2)
    assert worker.is_alive(), "health was only measured after the flash"
    worker.join(timeout=30)
    out["total"] = time.time() - started
    return took, out


def test_health_answers_during_rest_flash(live):
    base, headers = live

    def flash():
        return httpx.post(
            f"{base}/api/v1/jobs/flash",
            data={"board": "nucleo-f4", "voucher": VOUCHER},
            files={"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")},
            headers=headers,
            timeout=30,
        )

    took, out = _health_during(base, flash)
    assert max(took) < 1.0, f"health took {took} during a flash"
    assert out["total"] >= SLOW
    # Same contract as before: a failed copy is a 502, and the witness file is gone.
    assert out["resp"].status_code == 502, out["resp"].text
    assert not appmod.FLASH_MARKER.exists()


def test_health_answers_during_mcp_flash(live):
    base, headers = live

    def flash():
        return httpx.post(
            f"{base}/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "flash_elf",
                    "arguments": {
                        "board": "nucleo-f4",
                        "filename": "fw.bin",
                        "elf_base64": base64.b64encode(b"\x00\x01\x02\x03").decode(),
                        "voucher": VOUCHER,
                    },
                },
            },
            headers={**headers, "Accept": "application/json, text/event-stream"},
            timeout=30,
        )

    took, out = _health_during(base, flash)
    assert max(took) < 1.0, f"health took {took} during an MCP flash"
    assert out["resp"].status_code == 200, out["resp"].text
    assert out["resp"].json()["result"]["isError"] is True
    assert not appmod.FLASH_MARKER.exists()
