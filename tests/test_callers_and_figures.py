"""The kind of program behind a request, and the figures of the home page."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-callers-"))

import pytest
from starlette.testclient import TestClient

from cloudhil import app as appmod
from cloudhil import store, usage

OUTSIDE = "198.51.100.77"


@pytest.fixture(autouse=True)
def clean():
    store.init()
    c = sqlite3.connect(str(store.DB))
    for table in ("flash_log", "jobs", "events"):
        c.execute(f"DELETE FROM {table}")
    c.commit()
    c.close()
    appmod._hits.clear()
    appmod._figures_kept = (0.0, None)
    yield
    appmod._hits.clear()
    appmod._figures_kept = (0.0, None)


@pytest.mark.parametrize(
    "ua,kind",
    [
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/143.0 Safari/537.36", "browser"),
        ("Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-User/1.0)", "agent"),
        ("Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot", "agent"),
        ("claude-code/2.1", "agent"),
        ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", "robot"),
        ("Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0)", "robot"),
        ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 HeadlessChrome/143.0", "robot"),
        ("curl/8.5.0", "script"),
        ("python-requests/2.32", "script"),
        ("Mozilla/5.0 (Windows NT; Windows NT 10.0) WindowsPowerShell/5.1", "script"),
        ("cloudhil-action/1 (python)", "action"),
        ("", "other"),
        (None, "other"),
    ],
)
def test_kind_of_program(ua, kind):
    assert usage.caller_kind(ua) == kind


def test_the_log_keeps_one_word_and_never_the_header():
    with TestClient(appmod.app) as client:
        for ua in ("curl/8.5.0 secret-mark", "Mozilla/5.0 (compatible; Googlebot/2.1; secret-mark)"):
            assert client.get("/AGENTS.md", headers={"x-real-ip": OUTSIDE, "user-agent": ua}).status_code == 200
    c = sqlite3.connect(str(store.DB))
    metas = [m for (m,) in c.execute("SELECT meta FROM events WHERE path='/AGENTS.md' ORDER BY id")]
    dump = "\n".join(c.iterdump())
    c.close()
    assert metas == ['{"c": "script"}', '{"c": "robot"}']
    assert "secret-mark" not in dump and OUTSIDE not in dump


def test_steps_are_split_by_kind_and_old_lines_still_count():
    store.event("http", "/AGENTS.md", 200, "198.51.100.1", {"c": "robot"})
    store.event("http", "/AGENTS.md", 200, "198.51.100.2", {"c": "agent"})
    store.event("http", "/AGENTS.md", 200, "198.51.100.3")                      # before the kind was kept
    store.event("http", "/api/v1/jobs/flash", 200, "198.51.100.4", {"c": "action"})
    now = int(time.time())
    got = store.contact_totals(now - 60, now)
    assert got["period"]["agent_docs"] == 3 and got["period"]["visited"] == 3
    assert got["period"]["flash_sent"] == 0                                    # a runner has a new address each time
    assert got["callers"]["robot"] == {"visited": 1, "agent_docs": 1}
    assert got["callers"]["agent"] == {"visited": 1, "agent_docs": 1}
    assert got["callers"]["action"] == {"visited": 1, "flash_sent": 1}
    assert got["weeks"][-1]["callers"] == got["callers"]


def test_an_action_without_a_key_never_makes_users():
    def line(job, ip, key, via):
        store.flash_log(job, "nucleo-f4", True, key, "", store.ip_hash(ip), usage.ip_scope(ip), via)

    line("a" * 16, "198.51.100.1", None, "action")
    line("b" * 16, "198.51.100.2", None, "action")
    line("c" * 16, "198.51.100.3", "k" * 64, "action")                          # a key names one user
    line("d" * 16, "198.51.100.4", None, "api")
    now = int(time.time())
    got = store.usage_totals(now - 60, now)
    assert got["users"] == 2
    assert got["weeks"][-1]["excluded_actions"] == 2


def _runs(n_ok, n_failed=0):
    c = sqlite3.connect(str(store.DB))
    now = int(time.time())
    c.executemany(
        "INSERT INTO flash_log(ts,job,board,ok) VALUES(?,?,?,?)",
        [(now - 86400, f"{i:016x}", "nucleo-f4", 1 if i < n_ok else 0) for i in range(n_ok + n_failed)],
    )
    # The same job is in both tables: it is one run. An older one is only in `jobs`.
    c.execute("INSERT INTO jobs(id,ts,board,status) VALUES(?,?,?,?)", (f"{0:016x}", now - 86400, "nucleo-f4", "ok"))
    c.execute("INSERT INTO jobs(id,ts,board,status) VALUES(?,?,?,?)", ("e" * 16, 1788810139, "nucleo-f4", "ok"))
    c.commit()
    c.close()


def test_home_shows_what_the_bench_did_and_says_our_tests_are_in():
    _runs(120, 3)
    with TestClient(appmod.app) as client:
        en, fr = client.get("/").text, client.get("/fr/").text
    assert "<b>121</b><span>firmware runs on a real board since September 2026, our own tests included" in en
    assert "<b>97%</b>" in en
    assert "depuis septembre 2026, nos propres essais compris" in fr and "<b>97&nbsp;%</b>" in fr


def test_home_shows_no_share_that_says_little_or_nothing_good():
    _runs(100, 30)
    with TestClient(appmod.app) as client:
        assert "came back with a result" not in client.get("/").text
    c = sqlite3.connect(str(store.DB))
    c.execute("DELETE FROM flash_log")
    c.commit()
    c.close()
    appmod._figures_kept = (0.0, None)
    with TestClient(appmod.app) as client:
        assert 'id="figures"' not in client.get("/").text


def test_privacy_page_says_it():
    with TestClient(appmod.app) as client:
        assert "read from its User-Agent header. The header itself is not kept." in client.get("/privacy").text
        assert "L’en-tête lui-même n’est pas gardé." in client.get("/fr/privacy").text
