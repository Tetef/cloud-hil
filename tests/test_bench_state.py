"""The home page states the real bench, without JavaScript, like /api/v1/status."""
from __future__ import annotations

import os
import re
import tempfile
import time

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-bench-"))

import pytest
from starlette.testclient import TestClient

from cloudhil import app as appmod
from cloudhil import store
from cloudhil.boards import BOARDS

ALL_USB = {b["usb_id"].lower() for b in BOARDS.values()}


@pytest.fixture()
def client(monkeypatch):
    appmod._hits.clear()
    store.init()
    # No real SSH to the bench from the tests.
    monkeypatch.setattr(appmod, "_refresh_pi_cache", lambda blocking: None)
    monkeypatch.setattr(appmod, "_pi_poller", lambda: None)
    saved = dict(appmod._pi_cache)
    with TestClient(appmod.app, base_url="https://cloudhil.com") as c:
        yield c
    appmod._pi_cache.update(saved)
    appmod._hits.clear()


def _set(pi: bool, usb: set[str], checked: bool = True) -> None:
    with appmod._pi_lock:
        appmod._pi_cache.update(
            {"pi": pi, "usb": set(usb), "ts": time.monotonic(), "wall": time.time() if checked else 0.0}
        )


def _pill(html: str) -> str:
    m = re.search(r'<p id="bench-pill"[^>]*>([^<]*)</p>', html, re.S)
    assert m, "bench pill missing"
    return m.group(1).strip()


def _cards(html: str) -> list[str]:
    return re.findall(r'<p class="board-state" data-state="([a-z_]+)">', html)


def test_online_bench_is_stated_without_javascript(client):
    _set(True, ALL_USB)
    status = client.get("/api/v1/status").json()
    assert status["bench_state"] == "online"
    assert status["boards_ready"] == status["boards_total"] == 4
    for path, text in (("/", "4 of 4 boards online"), ("/fr/", "4 cartes sur 4 en ligne")):
        html = client.get(path).text
        assert _pill(html) == text
        assert _cards(html) == ["ready"] * 4
        assert "maintenance" not in html.lower()
        assert status["probe_checked_at"] in html


def test_one_missing_probe_is_not_hidden(client):
    missing = BOARDS["nucleo-f4"]["usb_id"].lower()
    _set(True, ALL_USB - {missing})
    status = client.get("/api/v1/status").json()
    # Boards sharing that probe model go down together: follow the API, not a guess.
    ready = [b["id"] for b in status["boards"] if b["state"] == "ready"]
    assert status["bench_state"] == "degraded"
    assert status["boards_ready"] == len(ready) < 4
    html = client.get("/").text
    assert _pill(html) == f"{len(ready)} of 4 boards online"
    assert _cards(html) == [b["state"] for b in status["boards"]]
    assert "probe_missing" in _cards(html)
    assert 'class="status bad"' in html


def test_unreachable_bench_is_said_as_such(client):
    _set(False, set())
    assert client.get("/api/v1/status").json()["bench_state"] == "offline"
    assert _pill(client.get("/").text) == "Bench unreachable"
    html = client.get("/fr/").text
    assert _pill(html) == "Banc injoignable"
    assert _cards(html) == ["offline"] * 4


def test_never_probed_bench_is_unknown_not_optimistic(client):
    _set(False, set(), checked=False)
    status = client.get("/api/v1/status").json()
    assert status["bench_state"] == "unknown" and status["boards_ready"] == 0
    html = client.get("/").text
    assert _pill(html) == "Bench state unknown"
    assert _cards(html) == ["unknown"] * 4
    assert "online" not in _pill(html).lower()
