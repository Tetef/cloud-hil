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
    assert client.post("/api/v1/jobs/flash", **FLASH).json() == {"detail": "unknown board"}


def test_the_sentence_warns_that_the_space_is_public():
    assert "public" in appmod.QUESTIONS and "result_token" in appmod.QUESTIONS


def test_the_documents_and_the_footer_name_the_space(client):
    for name in ("AGENTS.md", "SKILL.md", "README.md", "install.md"):
        assert URL in (REPO / name).read_text(encoding="utf-8"), name
    assert URL in client.get("/llms.txt").text
    for path in ("/", "/fr/"):
        assert f'href="{URL}"' in client.get(path).text, path
