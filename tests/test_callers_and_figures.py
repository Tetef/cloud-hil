"""The kind of program behind a request, and the figures of the home page."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
from pathlib import Path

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
        ("cloudhil-mcp/0.7.2", "installed"),
        ("some-client (mcp)", "agent"),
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
    store.event("http", "/api/v1/jobs/flash", 200, "198.51.100.5", {"c": "installed"})
    now = int(time.time())
    got = store.contact_totals(now - 60, now)
    assert got["period"]["agent_docs"] == 3 and got["period"]["visited"] == 4
    assert got["period"]["flash_sent"] == 1                                    # a runner has a new address each time
    assert got["callers"]["robot"] == {"visited": 1, "agent_docs": 1}
    assert got["callers"]["agent"] == {"visited": 1, "agent_docs": 1}
    assert got["callers"]["action"] == {"visited": 1, "flash_sent": 1}
    assert got["callers"]["installed"] == {"visited": 1, "flash_sent": 1}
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


OURS = "198.51.100.200"


@pytest.fixture
def lists(monkeypatch):
    """The lists of the test, whatever this account may read of the real ones."""
    excl = usage.load_exclusions([Path("no-such-list.toml")])
    excl["scopes"].add("loopback")
    excl["ip_hashes"][store.ip_hash(OURS)] = "ours"
    monkeypatch.setattr(usage, "load_exclusions", lambda paths=None: excl)
    return excl


def _runs(n_ok, n_failed=0):
    c = sqlite3.connect(str(store.DB))
    now = int(time.time())
    c.executemany(
        "INSERT INTO flash_log(ts,job,board,ok,ip_hash,ip_scope) VALUES(?,?,?,?,?,?)",
        [(now - 86400, f"{i:016x}", "nucleo-f4", 1 if i < n_ok else 0, store.ip_hash(OUTSIDE), "public")
         for i in range(n_ok + n_failed)]
        # Ours, earlier: from the machine itself, and from an address that is listed.
        + [(now - 40 * 86400, f"{i:016x}", "nucleo-f4", 1, store.ip_hash("127.0.0.1"), "loopback") for i in range(1000, 1040)]
        + [(now - 40 * 86400, f"{i:016x}", "nucleo-f4", 1, store.ip_hash(OURS), "public") for i in range(2000, 2040)]
        # Ours, yesterday, all failed: the share does not move.
        + [(now - 86400, f"{i:016x}", "nucleo-f4", 0, store.ip_hash(OURS), "public") for i in range(3000, 3060)],
    )
    # The same job is in both tables: it is one run. An older one is only in `jobs`.
    c.execute("INSERT INTO jobs(id,ts,board,status) VALUES(?,?,?,?)", (f"{0:016x}", now - 86400, "nucleo-f4", "ok"))
    c.execute("INSERT INTO jobs(id,ts,board,status) VALUES(?,?,?,?)", ("e" * 16, 1788810139, "nucleo-f4", "ok"))
    c.commit()
    c.close()


def test_home_counts_the_runs_of_others_only(lists):
    _runs(120, 3)
    with TestClient(appmod.app) as client:
        en, fr = client.get("/").text, client.get("/fr/").text
    # Neither our 80 flashes, nor the one without any address, nor their earlier date.
    month = time.strftime("%B %Y", time.gmtime(time.time() - 86400))
    assert f"<b>120</b><span>firmware runs on a real board since {month}, our own tests not counted" in en
    assert "<b>97%</b>" in en
    assert "sans compter nos propres essais" in fr and "<b>97&nbsp;%</b>" in fr


def test_home_shows_no_figure_when_our_list_cannot_be_read(lists):
    _runs(120)
    lists["unreadable"].append("usage-exclusions.local.toml")
    with TestClient(appmod.app) as client:
        assert 'id="figures"' not in client.get("/").text


def test_home_shows_no_share_that_says_little_or_nothing_good(lists):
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


def test_the_access_log_never_shows_a_result_token(caplog):
    import logging

    log = logging.getLogger("uvicorn.access")
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        log.info('%s - "%s %s HTTP/%s" %d', "198.51.100.1:0", "GET", "/api/v1/jobs/ab12?token=cr_secret-mark&x=1", "1.1", 200)
    assert "secret-mark" not in caplog.text
    assert "/api/v1/jobs/ab12?token=...&x=1" in caplog.text


def test_a_caller_whose_address_changes_is_one_user():
    usage._networks.clear()
    ours = usage.fingerprint("203.0.113.9")
    excl = {"keys": [], "vouchers": [], "includes": [], "include_jobs": {}, "ip_hashes": {ours: "us"}, "scopes": set()}
    first = usage.caller_fingerprint("203.0.113.1", 1000, excl)
    assert first == usage.fingerprint("203.0.113.1")
    assert usage.caller_fingerprint("203.0.200.7", 1500, excl) == first          # same network, minutes later
    assert usage.caller_fingerprint("203.0.113.9", 1600, excl) == ours           # an excluded address stays excluded
    assert usage.caller_fingerprint("198.51.100.1", 1700, excl) != first         # another network
    assert usage.caller_fingerprint("10.0.0.5", 1700, excl) == usage.fingerprint("10.0.0.5")
    later = 1500 + usage.SAME_CALLER_S + 1
    assert usage.caller_fingerprint("203.0.7.7", later, excl) == usage.fingerprint("203.0.7.7")
    usage._networks.clear()
