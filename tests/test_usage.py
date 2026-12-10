"""Weekly count of real outside users: flash log, exclusions, read-only report."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-usage-"))

import pytest
from starlette.testclient import TestClient

from cloudhil import app as appmod
from cloudhil import store, usage

REPO = Path(__file__).resolve().parent.parent
VPS = "192.0.2.10"
OUTSIDE = "198.51.100.7"


@pytest.fixture(autouse=True)
def fresh():
    appmod._hits.clear()
    store.init()
    c = sqlite3.connect(str(store.DB))
    c.execute("DELETE FROM flash_log")
    c.execute("DELETE FROM jobs")
    c.execute("DELETE FROM events")
    c.commit()
    c.close()
    yield
    appmod._hits.clear()


def _line(job, ok=True, key="k" * 64, voucher="v1", ip=OUTSIDE, ts=None, board="nucleo-f4"):
    store.flash_log(job, board, ok, key, usage.fingerprint(voucher), store.ip_hash(ip), usage.ip_scope(ip), "api")
    if ts is not None:
        c = sqlite3.connect(str(store.DB))
        c.execute("UPDATE flash_log SET ts=? WHERE job=?", (ts, job))
        c.commit()
        c.close()


def _report(week=None, files=None):
    _, start, end = usage.week_bounds(week)
    data = store.usage_ledger(start, end)
    return usage.report(data["rows"], usage.load_exclusions(files))


def test_week_is_monday_to_sunday_paris():
    label, start, end = usage.week_bounds("2026-W47")
    assert label == "2026-W47"
    # Monday 16 Nov 2026 00:00 Paris (UTC+1) = Sunday 23:00 UTC.
    assert time.strftime("%Y-%m-%d %H:%M", time.gmtime(start)) == "2026-11-15 23:00"
    assert end - start == 7 * 86400
    # The week of the clock change is one hour longer: still Monday to Monday.
    _, s2, e2 = usage.week_bounds("2026-W43")
    assert e2 - s2 == 7 * 86400 + 3600


def test_address_classes():
    assert usage.ip_scope("127.0.0.1") == "loopback"
    assert usage.ip_scope("::1") == "loopback"
    assert usage.ip_scope("192.168.1.20") == "private"
    assert usage.ip_scope("100.64.0.3") == "tailnet"
    assert usage.ip_scope(VPS) == "public"
    assert usage.ip_scope("testclient") == "unknown"


def test_distinct_outside_users_and_exclusions():
    _line("a1", key="a" * 64)
    _line("a2", key="a" * 64)                       # same user, second flash
    _line("b1", key="b" * 64, ip="203.0.113.9")     # second user
    _line("c1", key="c" * 64, ok=False)             # failed: never counts
    _line("d1", key="d" * 64, ip=VPS)               # our VPS
    _line("e1", key="e" * 64, ip="127.0.0.1")       # localhost
    _line("f1", key="f" * 64, ip="100.64.0.3")      # bench mesh
    _line("g1", key="g" * 64, ip="10.1.2.3")        # private range
    rep = _report()
    assert rep["outside_users"] == 2
    assert rep["counted_flashes"] == 3
    assert rep["successful_flashes"] == 7 and rep["failed_flashes"] == 1
    reasons = sorted(e["reason"] for e in rep["excluded"])
    assert reasons == [
        "ip: VPS: our bots and internal tests",
        "network: loopback",
        "network: private",
        "network: tailnet",
    ]
    # Identities are truncated: never a full hash, never an address.
    text = json.dumps(rep)
    assert "a" * 16 not in text and OUTSIDE not in text and VPS not in text


def test_key_and_voucher_exclusions_from_an_editable_file(tmp_path):
    _line("a1", key="a" * 64, voucher="oldv_ours")
    _line("b1", key="b" * 64, voucher="oldv_theirs")
    _line("c1", key="c" * 64, voucher="oldv_other")
    extra = tmp_path / "local.toml"
    extra.write_text(
        '[[exclude]]\nkey = "aaaaaaaa"\nreason = "test key"\n'
        f'[[exclude]]\nvoucher = "{usage.fingerprint("oldv_theirs")[:10]}"\nreason = "own voucher"\n'
        '[[exclude]]\nip = "10.0.0.0/8"\nreason = "too big to hash"\n'
    )
    rep = _report(files=[usage.EXCLUSIONS, extra])
    assert rep["outside_users"] == 1
    assert sorted(e["reason"] for e in rep["excluded"]) == ["key: test key", "voucher: own voucher"]
    assert any("10.0.0.0/8" in s for s in usage.load_exclusions([extra])["skipped"])


def test_an_invited_key_counts_from_an_excluded_address(tmp_path):
    office = "203.0.113.40"
    _line("o1", key="a" * 64, ip=office)             # the owner, from the excluded place
    _line("c1", key="c" * 64, ip=office)             # an invited colleague, same place
    _line("c2", key="c" * 64, ip=office)
    _line("d1", key="d" * 64, ip="10.1.2.3")         # invited too, from a private network
    _line("x1", key="e" * 64, ip=office)             # a key both invited and excluded
    local = tmp_path / "local.toml"
    local.write_text(f'[[exclude]]\nip = "{office}"\nreason = "office"\n[[exclude]]\nkey = "eeeeeeee"\nreason = "own key"\n')
    invited = tmp_path / "includes.toml"
    invited.write_text(
        '[[include]]\nkey = "cccccccc"\nreason = "invited"\n'
        '[[include]]\nkey = "dddddddd"\nreason = "invited"\n'
        '[[include]]\nkey = "eeeeeeee"\nreason = "invited"\n'
        '[[include]]\nkey = "a"\nreason = "too short: would let everyone in"\n'
    )
    before = _report(files=[usage.EXCLUSIONS, local])
    assert before["outside_users"] == 0 and before["users_counted_by_include"] == 0
    rep = _report(files=[usage.EXCLUSIONS, local, invited])
    assert rep["outside_users"] == 2 and rep["counted_flashes"] == 3
    assert rep["users_counted_by_include"] == 2
    assert sorted(u["identity"] for u in rep["users"]) == ["key:cccccccc", "key:dddddddd"]
    assert sorted(e["reason"] for e in rep["excluded"]) == ["ip: office", "key: own key"]   # the owner, and the excluded key
    excl = usage.load_exclusions([usage.EXCLUSIONS, local, invited])
    assert len(excl["includes"]) == 3
    assert any("shorter than 8" in s for s in excl["skipped"])


def test_a_key_seen_at_an_excluded_place_is_ours_until_invited(tmp_path):
    office = "203.0.113.40"
    _line("m1", key="a" * 64, ip=office)             # at the excluded place
    _line("m2", key="a" * 64, ip="198.51.100.77")    # same key from a phone: still ours
    _line("z1", key="b" * 64, ip="198.51.100.78")    # a stranger, never seen at an excluded place
    local = tmp_path / "local.toml"
    local.write_text(f'[[exclude]]\nip = "{office}"\nreason = "office"\n')
    rep = _report(files=[usage.EXCLUSIONS, local])
    assert rep["outside_users"] == 1 and [u["identity"] for u in rep["users"]] == ["key:bbbbbbbb"]
    assert sorted(e["reason"] for e in rep["excluded"]) == ["ip: office", usage.SEEN_AT_EXCLUDED]
    invited = tmp_path / "includes.toml"
    invited.write_text('[[include]]\nkey = "aaaaaaaa"\nreason = "a colleague, said the owner"\n')
    rep = _report(files=[usage.EXCLUSIONS, local, invited])
    assert rep["outside_users"] == 2 and rep["counted_flashes"] == 3 and not rep["excluded"]


def test_a_flash_without_a_key_counts_when_the_owner_names_the_job(tmp_path):
    """No key any more: colleagues at one excluded address are told apart by the jobs the owner names."""
    office = "203.0.113.40"
    jobs = {n: f"{i:016x}" for i, n in enumerate(("own", "ana1", "ana2", "ben", "walkin"), start=0xA0)}
    for name in ("own", "ana1", "ana2", "ben"):
        _line(jobs[name], key=None, voucher="", ip=office)          # all without a key, from the excluded place
    _line(jobs["walkin"], key=None, voucher="", ip="198.51.100.90")  # a stranger without a key: counted by address
    local = tmp_path / "local.toml"
    local.write_text(f'[[exclude]]\nip = "{office}"\nreason = "office"\n')
    rep = _report(files=[usage.EXCLUSIONS, local])
    assert rep["outside_users"] == 1 and rep["users"][0]["identity"].startswith("ip:")
    assert sum(e["flashes"] for e in rep["excluded"]) == 4
    invited = tmp_path / "includes.toml"
    invited.write_text(
        f'[[include]]\njob = "{jobs["ana1"]}"\nwho = "Ana"\nreason = "colleague, said the owner"\n'
        f'[[include]]\njob = "{jobs["ana2"]}"\nwho = "ana"\nreason = "same colleague, second run"\n'
        f'[[include]]\njob = "{jobs["ben"]}"\nreason = "another colleague"\n'
        '[[include]]\njob = "not-a-job"\nreason = "typo"\n'
    )
    excl = usage.load_exclusions([usage.EXCLUSIONS, local, invited])
    assert any("not-a-job" in line for line in excl["skipped"])
    rep = _report(files=[usage.EXCLUSIONS, local, invited])
    idents = sorted(u["identity"] for u in rep["users"])
    # two runs under one label are one user; a job with no label is a user of its own
    assert idents[:2] == ["invited:" + jobs["ben"][:8], "invited:ana"] and idents[2].startswith("ip:")
    assert rep["outside_users"] == 3 and rep["counted_flashes"] == 4 and rep["users_counted_by_include"] == 2
    assert [(e["reason"], e["flashes"]) for e in rep["excluded"]] == [("ip: office", 1)]   # the owner's own run


def test_one_label_on_a_key_and_on_a_job_is_one_person_who_returns(tmp_path):
    """Seen on 2026-12-09: a colleague flashed with a key one day and without it the next, from
    the excluded office address. Named once, the two are one user, and another week is a return."""
    office = "203.0.113.40"
    _, w46, _ = usage.week_bounds("2026-W46")
    _, w47, end47 = usage.week_bounds("2026-W47")
    job = f"{0xB1:016x}"
    _line("with-the-key", key="c" * 64, voucher="", ip=office, ts=w46 + 3600)
    _line(job, key=None, voucher="", ip=office, ts=w47 + 3600)
    local = tmp_path / "local.toml"
    local.write_text(f'[[exclude]]\nip = "{office}"\nreason = "office"\n')
    invited = tmp_path / "includes.toml"
    conn = sqlite3.connect(str(store.DB))

    def count(key_block):
        invited.write_text(key_block + f'[[include]]\njob = "{job}"\nwho = "col-2"\nreason = "no key that day"\n')
        got = usage.totals(conn, w46, end47 - 1, usage.load_exclusions([usage.EXCLUSIONS, local, invited]))
        return got["users"], got["returning"]

    # no label on the key: the count sees two people and no return
    assert count('[[include]]\nkey = "cccccccc"\nreason = "colleague"\n') == (2, 0)
    # the same label, whatever its case: one person, active on two different weeks
    assert count('[[include]]\nkey = "cccccccc"\nwho = "Col-2"\nreason = "colleague"\n') == (1, 1)
    excl = usage.load_exclusions([usage.EXCLUSIONS, local, invited])
    rows = store.usage_ledger(w46, end47)["rows"]
    assert {usage.identity(r, excl) for r in rows} == {"invited:col-2"}
    conn.close()


def test_the_invited_list_is_a_local_file_that_is_never_committed():
    assert usage.INCLUSIONS_LOCAL.name == "usage-includes.local.toml"
    assert "config/usage-includes.local.toml" in (REPO / ".gitignore").read_text(encoding="utf-8")
    assert "[[include]]" not in "".join(
        line for line in (REPO / "config" / "usage-exclusions.toml").read_text(encoding="utf-8").splitlines(True)
        if not line.lstrip().startswith("#")
    )


def test_other_weeks_do_not_leak_in():
    _, start, _ = usage.week_bounds("2026-W46")
    _line("old", key="a" * 64, ts=start + 3600)
    _line("new", key="b" * 64)
    assert _report("2026-W46")["outside_users"] == 1
    assert _report("2026-W45")["outside_users"] == 0


def test_flashes_older_than_the_log_come_from_jobs():
    store.job_insert("0123456789abcdef", "disco-h7", "ok", "", "9" * 64, {"x": 1})
    store.job_insert("fedcba9876543210", "disco-h7", "error", "pi unreachable", "9" * 64)
    store.event("http", "/api/v1/jobs/flash", 200, VPS)
    _, start, end = usage.week_bounds()
    rows = store.usage_ledger(start, end)["rows"]
    assert [r["source"] for r in rows] == ["jobs"]          # the unreachable one is not a flash
    assert rows[0]["ip"] == store.ip_hash(VPS)
    assert _report()["outside_users"] == 0                 # matched to the VPS: excluded


def test_ledger_route_is_loopback_only():
    _, start, end = usage.week_bounds()
    q = f"/internal/flash-ledger?start={start}&end={end}"
    with TestClient(appmod.app, client=("127.0.0.1", 50000)) as local:
        assert local.get(q).status_code == 200
        # What nginx adds to every public request closes the route.
        assert local.get(q, headers={"X-Real-IP": OUTSIDE}).status_code == 404
        assert local.get(q, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 404
        assert local.post(q).status_code == 405
    with TestClient(appmod.app, client=(OUTSIDE, 50000)) as remote:
        assert remote.get(q).status_code == 404


def test_a_flash_writes_one_line_without_secret_or_address():
    token = "oldv_UsageTestDoNotLog77"

    def _blocked(cmd, *a, **k):  # no SSH, no scp: the copy to the bench fails
        return subprocess.CompletedProcess(cmd, 1, "", "blocked")

    with TestClient(appmod.app) as client, \
            patch("cloudhil.app._pi_reachable", return_value=True), \
            patch("cloudhil.app._ensure_pi_runner"), \
            patch("cloudhil.app._end_session", return_value={"ok": True}), \
            patch("cloudhil.app.subprocess.run", side_effect=_blocked):
        key = client.post("/api/v1/agents/register", data={"label": "usage"}).json()["api_key"]
        r = client.post(
            "/api/v1/jobs/flash",
            data={"board": "nucleo-f4", "voucher": token},
            files={"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")},
            headers={"Authorization": f"Bearer {key}", "X-Real-IP": OUTSIDE},
        )
    assert r.status_code == 502, r.text
    c = sqlite3.connect(str(store.DB))
    c.row_factory = sqlite3.Row
    rows = [dict(x) for x in c.execute("SELECT * FROM flash_log")]
    c.close()
    assert len(rows) == 1
    row = rows[0]
    assert row["ok"] == 0 and row["board"] == "nucleo-f4" and row["via"] == "api"
    assert row["ip_hash"] == store.ip_hash(OUTSIDE) and row["ip_scope"] == "public"
    assert row["voucher_fp"] == ""                         # nothing about a voucher is recorded
    assert row["key_hash"] == store.key_digest(key)
    assert token not in json.dumps(rows) and OUTSIDE not in json.dumps(rows) and key not in json.dumps(rows)
    assert _report()["outside_users"] == 0                 # a failed flash is not a user


def test_command_is_read_only_and_prints_the_count(tmp_path):
    _line("a1", key="a" * 64)
    _line("d1", key="d" * 64, ip=VPS)
    before = store.DB.read_bytes()
    out = subprocess.run(
        [sys.executable, str(REPO / "bin" / "cloudhil-real-users"), "--db", str(store.DB)],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert "OUTSIDE USERS WITH A SUCCESSFUL FLASH: 1" in out.stdout
    assert "VPS: our bots and internal tests" in out.stdout
    assert store.DB.read_bytes() == before
    js = subprocess.run(
        [sys.executable, str(REPO / "bin" / "cloudhil-real-users"), "--db", str(store.DB), "--json", "--week", "2020-W01"],
        capture_output=True, text=True, timeout=60,
    )
    assert json.loads(js.stdout)["outside_users"] == 0


def test_totals_route_gives_numbers_only_and_counts_returns():
    _, w46, _ = usage.week_bounds("2026-W46")
    _, w47, _ = usage.week_bounds("2026-W47")
    _line("r1", key="a" * 64, ts=w46 + 3600)             # comes back the week after
    _line("r2", key="a" * 64, ts=w47 + 3600)
    _line("o1", key="b" * 64, ts=w47 + 7200)             # one week only
    _line("x1", key="c" * 64, ip=VPS, ts=w47 + 7200)     # ours: excluded
    _line("f1", key="d" * 64, ok=False, ts=w47 + 7200)   # failed: not a user
    now = w47 + 5 * 86400
    with patch("cloudhil.app.time.time", return_value=now), \
            TestClient(appmod.app, client=("127.0.0.1", 50000)) as local:
        r = local.get(f"/internal/usage-totals?since={w46}")
        assert r.status_code == 200, r.text
        data = r.json()
        assert local.get("/internal/usage-totals", headers={"X-Real-IP": OUTSIDE}).status_code == 404
    assert [(w["week"], w["users"], w["new_users"]) for w in data["weeks"]] == [
        ("2026-W46", 1, 1),
        ("2026-W47", 2, 1),
    ]
    assert data["weeks"][0]["complete"] is True and data["weeks"][1]["complete"] is False
    assert data["weeks"][1]["excluded_actions"] == 1
    assert data["users"] == 2 and data["returning"] == 1
    text = json.dumps(data)
    for secret in ("a" * 8, store.ip_hash(OUTSIDE)[:8], OUTSIDE, VPS):
        assert secret not in text
    with TestClient(appmod.app, client=(OUTSIDE, 50000)) as remote:
        assert remote.get("/internal/usage-totals").status_code == 404


def test_origin_route_says_whether_a_flash_from_here_would_count():
    """The check from outside: an unknown network reads true, ours and this machine false."""
    appmod._origin_lists = None
    with TestClient(appmod.app, client=("127.0.0.1", 50000)) as c:
        def counted(ip):
            r = c.get("/api/v1/usage/origin", headers={"X-Real-IP": ip} if ip else {})
            assert r.status_code == 200, r.text
            assert set(r.json()) == {"counted"}                # one yes or no, nothing else
            return r.json()["counted"]

        assert counted(OUTSIDE) is True
        assert counted(VPS) is False                           # listed: ours
        assert counted("") is False                            # this machine, no proxy
        assert counted("10.1.2.3") is False                    # a private network
        # the same answer as the count itself for a flash without a key from these addresses
        _line("o1", key="", voucher="", ip=OUTSIDE)
        _line("x1", key="", voucher="", ip=VPS)
        rep = _report()
        assert rep["outside_users"] == 1 and rep["counted_flashes"] == 1
        assert sum(e["flashes"] for e in rep["excluded"]) == 1
        # the route is not part of the documented API
        assert "/api/v1/usage/origin" not in c.get("/openapi.json").json()["paths"]
    appmod._origin_lists = None


def test_a_closed_private_list_is_reported_not_fatal(tmp_path):
    closed = tmp_path / "closed.toml"
    closed.write_text('[[exclude]]\nip = "203.0.113.9"\nreason = "home"\n')
    with patch.object(Path, "read_text", side_effect=PermissionError(13, "denied")):
        excl = usage.load_exclusions([closed])
    assert excl["files"] == [] and excl["unreadable"] == [str(closed)]
    assert any("not readable" in s for s in excl["skipped"])


def _hit(path, status=200, ip=OUTSIDE, ts=None):
    store.event("http", path, status, ip)
    if ts is not None:
        c = sqlite3.connect(str(store.DB))
        c.execute("UPDATE events SET ts=? WHERE id=(SELECT MAX(id) FROM events)", (ts,))
        c.commit()
        c.close()


def test_contact_route_counts_outside_addresses_at_each_step():
    _, w46, _ = usage.week_bounds("2026-W46")
    _, w47, _ = usage.week_bounds("2026-W47")
    reader, signer, refused, scanner, by_mcp, away = (f"198.51.100.{n}" for n in (21, 22, 23, 24, 25, 26))
    t = w47 + 3600
    # reads the agent document, fetches the example, flashes it
    for path in ("/", "/AGENTS.md", "/api/v1/boards", "/hello/nucleo-f4.elf", "/api/v1/jobs/flash"):
        _hit(path, ip=reader, ts=t)
    _line("c1", key="", voucher="", ip=reader, ts=t)
    # registers a key and stops there
    _hit("/", ip=signer, ts=t)
    _hit("/api/v1/agents/register", ip=signer, ts=t)
    _hit("/api/v1/agents/register", 429, ip=signer, ts=t)
    # sends two flashes, both refused before the bench
    _hit("/api/v1/jobs/flash", 400, ip=refused, ts=t)
    _hit("/api/v1/jobs/flash", 503, ip=refused, ts=t)
    # probes a path that does not exist, and the flash route with a GET: neither a visit nor a flash
    _hit("/wp-login.php", 404, ip=scanner, ts=t)
    _hit("/api/v1/jobs/flash", 405, ip=scanner, ts=t)
    # flashes through the MCP endpoint: no request to the flash route
    _hit("/mcp", ip=by_mcp, ts=t)
    _line("c2", key="e" * 64, ip=by_mcp, ts=t)
    # the week before: one visit only
    _hit("/quickstart", ip=by_mcp, ts=w46 + 3600)
    # ours: this machine and the listed address, at every step
    for ours in ("127.0.0.1", VPS):
        for path in ("/", "/AGENTS.md", "/api/v1/boards", "/api/v1/agents/register", "/api/v1/jobs/flash", "/mcp"):
            _hit(path, ip=ours, ts=t)
        _line("o" + ours[-1], key="f" * 64, ip=ours, ts=t)
    # the same key from an address that is not listed: still ours, as in the weekly count
    _line("o-away", key="f" * 64, ip=away, ts=t)
    now = w47 + 5 * 86400
    with patch("cloudhil.app.time.time", return_value=now), \
            TestClient(appmod.app, client=("127.0.0.1", 50000)) as local:
        r = local.get(f"/internal/contact-totals?since={w46}")
        assert r.status_code == 200, r.text
        data = r.json()
        assert local.get("/internal/contact-totals", headers={"X-Real-IP": OUTSIDE}).status_code == 404
    first, second = data["weeks"]
    assert (first["week"], first["visited"], first["manual_pages"], first["flash_sent"]) == ("2026-W46", 1, 1, 0)
    assert second["week"] == "2026-W47" and second["complete"] is False
    got = {name: second[name] for name in usage.CONTACT_STEPS}
    assert got == {
        "visited": 3, "agent_docs": 1, "manual_pages": 0, "status_api": 0, "boards": 1, "mcp": 1,
        "hello_binary": 1, "registered": 1, "flash_sent": 3, "flash_ok": 2,
    }
    assert data["period"]["visited"] == 3 and data["period"]["manual_pages"] == 1
    assert data["stopped"] == {"intent_no_flash": 1, "flash_sent_no_ok": 1}
    assert data["flash_requests_by_status"] == {"200": 1, "400": 1, "503": 1}
    text = json.dumps(data)
    for secret in (reader, VPS, store.ip_hash(reader)[:8], store.ip_hash(signer)[:8]):
        assert secret not in text
    with TestClient(appmod.app, client=(OUTSIDE, 50000)) as remote:
        assert remote.get("/internal/contact-totals").status_code == 404
    assert "/internal/contact-totals" not in appmod.app.openapi()["paths"]
