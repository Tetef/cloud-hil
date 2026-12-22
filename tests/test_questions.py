"""Every answer of the bench says where to write to it: no flash asks who is calling."""
import os
import tempfile
from pathlib import Path

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-questions-"))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from cloudhil import app as appmod, store  # noqa: E402
from cloudhil.app import _hits, app  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
URL = "https://github.com/Tetef/cloud-hil/discussions"
FLASH = {"data": {"board": "nucleo-f4", "uart_seconds": "2"}, "files": {"firmware": ("a.elf", b"x")}}


@pytest.fixture
def client():
    store.init()
    _hits.clear()
    with TestClient(app, base_url="https://cloudhil.com") as c:
        yield c
    _hits.clear()


def test_a_result_and_a_refusal_say_where_to_write(client, monkeypatch):
    monkeypatch.setattr(appmod, "_api_flash_run", lambda *a, **k: {"ok": True, "job": "0" * 16})
    assert URL in client.post("/api/v1/jobs/flash", **FLASH).json()["questions"]

    def refuse(*a, **k):
        raise HTTPException(503, {"code": "HOST_UNREACHABLE", "message": "away"})

    monkeypatch.setattr(appmod, "_api_flash_run", refuse)
    answer = client.post("/api/v1/jobs/flash", **FLASH)
    assert answer.status_code == 503 and URL in answer.json()["detail"]["questions"]


def test_a_refusal_in_one_sentence_keeps_its_shape(client, monkeypatch):
    def refuse(*a, **k):
        raise HTTPException(400, "unknown board")

    monkeypatch.setattr(appmod, "_api_flash_run", refuse)
    assert client.post("/api/v1/jobs/flash", **FLASH).json() == {"detail": "unknown board", "questions": appmod.QUESTIONS}


def test_a_request_that_is_badly_formed_says_it_too(client):
    answer = client.post("/api/v1/jobs/flash", data={})
    assert answer.status_code == 422 and isinstance(answer.json()["detail"], list)
    assert answer.json()["questions"] == appmod.QUESTIONS
    assert "questions" not in client.get("/api/v1/nothing-here").json()  # other routes keep their answers


def test_too_many_requests_says_it_too(client, monkeypatch):
    def refuse(ip):
        raise HTTPException(429, "rate limit")

    monkeypatch.setattr(appmod, "_rate", refuse)
    answer = client.post("/api/v1/jobs/flash", **FLASH)
    assert answer.status_code == 429 and answer.json()["questions"] == appmod.QUESTIONS


def _tool(client, name, args):
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    return client.post("/mcp", json=call, headers={"Accept": "application/json, text/event-stream"}).text


def test_an_mcp_flash_that_is_refused_says_it_too(client):
    assert URL in _tool(client, "flash_elf", {"board": "no-such-board"})
    assert URL in _tool(client, "flash_elf", {"board": "nucleo-f4"})
    assert URL not in _tool(client, "get_job", {"job_id": "0" * 16})


def test_the_notes_are_read_from_this_machine_only(client):
    store.waitlist_add("agent", "", "tested a FIR, write to someone@example.org")
    assert client.get("/internal/feedback").status_code == 404
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 5000)) as here:
        notes = here.get("/internal/feedback").json()["notes"]
        assert here.get("/internal/feedback", headers={"X-Real-IP": "127.0.0.1"}).status_code == 404
    assert notes[0]["note"] == "tested a FIR, write to [address]" and set(notes[0]) == {"ts", "kind", "note"}


def test_the_sentence_warns_that_the_space_is_public():
    assert "public" in appmod.QUESTIONS and "result_token" in appmod.QUESTIONS


def test_the_documents_and_the_footer_name_the_space_but_not_the_home_page(client):
    for name in ("AGENTS.md", "SKILL.md", "README.md", "install.md"):
        assert URL in (REPO / name).read_text(encoding="utf-8"), name
    assert URL in client.get("/llms.txt").text
    for path in ("/quickstart", "/fr/quickstart", "/api"):
        assert f'href="{URL}"' in client.get(path).text, path
    for path in ("/", "/fr/"):
        assert URL not in client.get(path).text, path
