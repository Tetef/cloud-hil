from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

ROOT = Path(os.environ.get("CLOUDHIL_DATA", "/var/lib/cloudhil"))
DB = ROOT / "cloudhil.db"
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    ROOT.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init() -> None:
    with _lock:
        c = _conn()
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
              id INTEGER PRIMARY KEY,
              ts INTEGER NOT NULL,
              kind TEXT NOT NULL,
              path TEXT,
              status INTEGER,
              ip_hash TEXT,
              meta TEXT
            );
            CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
            CREATE TABLE IF NOT EXISTS waitlist (
              id INTEGER PRIMARY KEY,
              ts INTEGER NOT NULL,
              kind TEXT NOT NULL,
              email_hash TEXT NOT NULL UNIQUE,
              note TEXT
            );
            CREATE TABLE IF NOT EXISTS api_keys (
              id INTEGER PRIMARY KEY,
              ts INTEGER NOT NULL,
              prefix TEXT NOT NULL UNIQUE,
              key_hash TEXT NOT NULL,
              label TEXT,
              revoked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY,
              ts INTEGER NOT NULL,
              board TEXT NOT NULL,
              status TEXT NOT NULL,
              detail TEXT,
              key_hash TEXT,
              result TEXT
            );
            CREATE TABLE IF NOT EXISTS flash_log (
              id INTEGER PRIMARY KEY,
              ts INTEGER NOT NULL,
              job TEXT NOT NULL,
              board TEXT NOT NULL,
              ok INTEGER NOT NULL,
              key_hash TEXT,
              voucher_fp TEXT,
              ip_hash TEXT,
              ip_scope TEXT,
              via TEXT
            );
            CREATE INDEX IF NOT EXISTS flash_log_ts ON flash_log(ts);
            CREATE TABLE IF NOT EXISTS sessions (
              id TEXT PRIMARY KEY,
              ts INTEGER NOT NULL,
              board TEXT NOT NULL,
              key_hash TEXT NOT NULL,
              status TEXT NOT NULL,
              idle_s INTEGER NOT NULL,
              expires INTEGER NOT NULL,
              oneshot INTEGER NOT NULL DEFAULT 0,
              erase TEXT
            );
            CREATE INDEX IF NOT EXISTS sessions_status ON sessions(status, expires);
            CREATE TABLE IF NOT EXISTS board_guard (
              board TEXT PRIMARY KEY,
              disabled INTEGER NOT NULL DEFAULT 0,
              reason TEXT,
              ts INTEGER
            );
            CREATE TABLE IF NOT EXISTS oauth_clients (
              client_id TEXT PRIMARY KEY,
              ts INTEGER NOT NULL,
              client_secret_hash TEXT,
              client_name TEXT,
              redirect_uris TEXT NOT NULL,
              token_endpoint_auth_method TEXT NOT NULL DEFAULT 'none',
              cimd INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS oauth_codes (
              code_hash TEXT PRIMARY KEY,
              ts INTEGER NOT NULL,
              expires INTEGER NOT NULL,
              client_id TEXT NOT NULL,
              redirect_uri TEXT NOT NULL,
              code_challenge TEXT NOT NULL,
              resource TEXT NOT NULL,
              key_hash TEXT NOT NULL,
              used INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS oauth_tokens (
              access_hash TEXT PRIMARY KEY,
              refresh_hash TEXT UNIQUE,
              ts INTEGER NOT NULL,
              expires INTEGER NOT NULL,
              refresh_expires INTEGER NOT NULL,
              client_id TEXT NOT NULL,
              key_hash TEXT NOT NULL,
              resource TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS oauth_codes_exp ON oauth_codes(expires);
            CREATE INDEX IF NOT EXISTS oauth_tokens_exp ON oauth_tokens(expires);
            """
        )
        for stmt in (
            "ALTER TABLE jobs ADD COLUMN key_hash TEXT",
            "ALTER TABLE jobs ADD COLUMN result TEXT",
            "ALTER TABLE jobs ADD COLUMN access_hash TEXT",
        ):
            try:
                c.execute(stmt)
            except sqlite3.OperationalError:
                pass
        c.commit()
        c.close()
        secret = ROOT / "admin.secret"
        if not secret.exists():
            secret.write_text(secrets.token_urlsafe(24) + "\n")
            secret.chmod(0o600)


def board_quarantine(board: str, reason: str) -> None:
    with _lock:
        c = _conn()
        c.execute(
            """
            INSERT INTO board_guard(board, disabled, reason, ts) VALUES(?,?,?,?)
            ON CONFLICT(board) DO UPDATE SET disabled=1, reason=excluded.reason, ts=excluded.ts
            """,
            (board, 1, (reason or "")[:300], int(time.time())),
        )
        c.commit()
        c.close()


def board_quarantine_clear(board: str) -> None:
    with _lock:
        c = _conn()
        c.execute(
            "UPDATE board_guard SET disabled=0, reason=NULL, ts=? WHERE board=?",
            (int(time.time()), board),
        )
        c.commit()
        c.close()


def board_quarantine_reason(board: str) -> str | None:
    with _lock:
        c = _conn()
        row = c.execute(
            "SELECT reason FROM board_guard WHERE board=? AND disabled=1",
            (board,),
        ).fetchone()
        c.close()
    return None if not row else (row["reason"] or "swd lost")


def admin_token() -> str:
    return (ROOT / "admin.secret").read_text().strip()


def ip_hash(ip: str | None) -> str:
    raw = (ip or "0").encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def event(kind: str, path: str | None = None, status: int | None = None, ip: str | None = None, meta: dict | None = None) -> None:
    with _lock:
        c = _conn()
        c.execute(
            "INSERT INTO events(ts,kind,path,status,ip_hash,meta) VALUES(?,?,?,?,?,?)",
            (int(time.time()), kind, path, status, ip_hash(ip), json.dumps(meta) if meta else None),
        )
        c.commit()
        c.close()


def stats() -> dict:
    with _lock:
        c = _conn()
        n_events = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        n_wait = c.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0]
        n_keys = c.execute("SELECT COUNT(*) FROM api_keys WHERE revoked=0").fetchone()[0]
        n_jobs = c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        by_kind = {
            r["kind"]: r["n"]
            for r in c.execute("SELECT kind, COUNT(*) AS n FROM events GROUP BY kind")
        }
        last = [
            dict(r)
            for r in c.execute(
                "SELECT ts, kind, path, status FROM events ORDER BY id DESC LIMIT 40"
            )
        ]
        c.close()
    return {
        "events": n_events,
        "waitlist": n_wait,
        "agent_keys": n_keys,
        "jobs": n_jobs,
        "by_kind": by_kind,
        "recent": last,
    }


def waitlist_add(kind: str, email: str, note: str | None) -> bool:
    email = (email or "").strip().lower()
    note = (note or "").strip()[:500]
    if email:
        h = hashlib.sha256(email.encode()).hexdigest()
    else:
        h = "anon:" + secrets.token_hex(16)
    with _lock:
        c = _conn()
        try:
            c.execute(
                "INSERT INTO waitlist(ts,kind,email_hash,note) VALUES(?,?,?,?)",
                (int(time.time()), kind, h, note),
            )
            c.commit()
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            c.close()


def waitlist_list(limit: int = 200) -> list[dict]:
    with _lock:
        c = _conn()
        rows = c.execute(
            "SELECT ts, kind, note, email_hash FROM waitlist ORDER BY id DESC LIMIT ?",
            (max(1, min(500, int(limit))),),
        ).fetchall()
        c.close()
    out = []
    for r in rows:
        d = dict(r)
        eh = d.pop("email_hash") or ""
        d["has_email"] = not eh.startswith("anon:")
        out.append(d)
    return out


def key_create(label: str | None) -> str:
    raw = "ch_" + secrets.token_urlsafe(24)
    prefix = raw[:10]
    digest = hashlib.sha256(raw.encode()).hexdigest()
    with _lock:
        c = _conn()
        c.execute(
            "INSERT INTO api_keys(ts,prefix,key_hash,label) VALUES(?,?,?,?)",
            (int(time.time()), prefix, digest, (label or "")[:80]),
        )
        c.commit()
        c.close()
    return raw


def key_digest(token: str | None) -> str | None:
    if not token or not token.startswith("ch_"):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def key_ok(token: str | None) -> bool:
    digest = key_digest(token)
    if not digest:
        return False
    with _lock:
        c = _conn()
        row = c.execute(
            "SELECT revoked FROM api_keys WHERE key_hash=?", (digest,)
        ).fetchone()
        c.close()
    return bool(row) and row["revoked"] == 0


def token_hash(token: str | None) -> str:
    """Fingerprint of a job's result token. The token itself is never stored."""
    return hashlib.sha256((token or "").encode()).hexdigest()


def job_insert(
    job_id: str,
    board: str,
    status: str,
    detail: str,
    key_hash: str | None = None,
    result: dict | None = None,
    access_hash: str | None = None,
) -> None:
    with _lock:
        c = _conn()
        c.execute(
            "INSERT INTO jobs(id,ts,board,status,detail,key_hash,result,access_hash) VALUES(?,?,?,?,?,?,?,?)",
            (
                job_id,
                int(time.time()),
                board,
                status,
                detail[:2000],
                key_hash,
                json.dumps(result) if result else None,
                access_hash,
            ),
        )
        c.commit()
        c.close()


def flash_log(
    job_id: str,
    board: str,
    ok: bool,
    key_hash: str | None,
    voucher_fp: str,
    ip_hash_: str,
    ip_scope: str,
    via: str,
) -> None:
    """One line per flash that reached the bench. Fingerprints only: no key,
    no voucher and no client address in clear. ts is UTC epoch seconds."""
    with _lock:
        c = _conn()
        c.execute(
            "INSERT INTO flash_log(ts,job,board,ok,key_hash,voucher_fp,ip_hash,ip_scope,via)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (int(time.time()), job_id, board, 1 if ok else 0, key_hash, voucher_fp, ip_hash_, ip_scope, via),
        )
        c.commit()
        c.close()


def bench_events(limit: int = 40) -> list[dict]:
    """The last recorded changes of the bench (host up/down, a debug probe gone or back), newest first."""
    with _lock:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT ts, meta FROM events WHERE kind='bench' ORDER BY ts DESC, rowid DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        finally:
            c.close()
    out = []
    for r in rows:
        try:
            meta = json.loads(r["meta"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        out.append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(r["ts"]))), **meta})
    return out


def usage_ledger(start: int, end: int) -> dict:
    """Read-only view for bin/cloudhil-real-users."""
    from cloudhil import usage

    with _lock:
        c = _conn()
        try:
            return {"rows": usage.flash_rows(c, start, end), "recorded": usage.recorded(c)}
        finally:
            c.close()


def usage_totals(since: int, now: int) -> dict:
    """Weekly numbers of outside users. Exclusions are applied here, in the service."""
    from cloudhil import usage

    excl = usage.load_exclusions()
    with _lock:
        c = _conn()
        try:
            return usage.totals(c, since, now, excl)
        finally:
            c.close()


def bench_figures(now: int) -> dict:
    """What the bench has done, for the home page (see usage.bench_figures)."""
    from cloudhil import usage

    excl = usage.load_exclusions()
    c = _conn()
    try:
        return usage.bench_figures(c, now, excl)
    finally:
        c.close()


def contact_totals(since: int, now: int) -> dict:
    """Weekly numbers of outside addresses at each step before a flash. Totals only."""
    from cloudhil import usage

    excl = usage.load_exclusions()
    # A long read of the request log: on its own connection and outside the lock, so that
    # the requests served meanwhile are not held up (WAL: a reader does not block the writer).
    c = _conn()
    try:
        return usage.contact_totals(c, since, now, excl)
    finally:
        c.close()


def job_get(job_id: str, key_hash: str | None = None, access_hash: str | None = None) -> dict | None:
    """One job. With no proof at all: internal use, any job.

    `access_hash`: the fingerprint of the result token given when the job was flashed;
    it must be the job's own. `key_hash`: the key that flashed the job. A job flashed
    without a key is read with its token only: its id alone is public (the status page
    shows the last one), and somebody else's key is no proof.
    """
    with _lock:
        c = _conn()
        row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        c.close()
    if not row:
        return None
    d = dict(row)
    stored = d.pop("access_hash", None)
    if access_hash is not None:
        if not stored or not hmac.compare_digest(stored, access_hash):
            return None
    elif key_hash:
        if d.get("key_hash"):
            if d["key_hash"] != key_hash:
                return None
        elif stored:
            return None
    raw = d.get("result")
    if raw:
        try:
            d["result"] = json.loads(raw)
        except json.JSONDecodeError:
            pass
    d.pop("key_hash", None)
    return d


def _session_row(row) -> dict:
    d = dict(row)
    raw = d.get("erase")
    if raw:
        try:
            d["erase"] = json.loads(raw)
        except json.JSONDecodeError:
            pass
    return d


def session_create(sid: str, board: str, key_hash: str, idle_s: int, oneshot: bool) -> dict:
    now = int(time.time())
    with _lock:
        c = _conn()
        c.execute(
            "INSERT INTO sessions(id,ts,board,key_hash,status,idle_s,expires,oneshot) VALUES(?,?,?,?,?,?,?,?)",
            (sid, now, board, key_hash, "open", idle_s, now + idle_s, 1 if oneshot else 0),
        )
        c.commit()
        row = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        c.close()
    return _session_row(row)


def session_get(sid: str, key_hash: str | None = None) -> dict | None:
    with _lock:
        c = _conn()
        row = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        c.close()
    if not row:
        return None
    d = dict(row)
    if key_hash and d.get("key_hash") != key_hash:
        return None
    return _session_row(d)


def session_open_on_board(board: str) -> dict | None:
    with _lock:
        c = _conn()
        row = c.execute(
            "SELECT * FROM sessions WHERE board=? AND status='open' ORDER BY ts DESC LIMIT 1",
            (board,),
        ).fetchone()
        c.close()
    return _session_row(row) if row else None


def session_hold(sid: str, seconds: int) -> None:
    """Keep an open session alive for at least `seconds` more (never shortens it)."""
    with _lock:
        c = _conn()
        c.execute(
            "UPDATE sessions SET expires=MAX(expires, ?) WHERE id=? AND status='open'",
            (int(time.time()) + int(seconds), sid),
        )
        c.commit()
        c.close()


def session_touch(sid: str) -> None:
    with _lock:
        c = _conn()
        row = c.execute("SELECT idle_s, status FROM sessions WHERE id=?", (sid,)).fetchone()
        if row and row["status"] == "open":
            c.execute(
                "UPDATE sessions SET expires=? WHERE id=?",
                (int(time.time()) + int(row["idle_s"]), sid),
            )
            c.commit()
        c.close()


def session_end(sid: str, erase: dict | None) -> None:
    with _lock:
        c = _conn()
        c.execute(
            "UPDATE sessions SET status='ended', erase=?, expires=? WHERE id=?",
            (json.dumps(erase) if erase else None, int(time.time()), sid),
        )
        c.commit()
        c.close()


def sessions_expired(now: int | None = None) -> list[dict]:
    ts = int(now or time.time())
    with _lock:
        c = _conn()
        rows = c.execute(
            "SELECT * FROM sessions WHERE status='open' AND expires<=?",
            (ts,),
        ).fetchall()
        c.close()
    return [_session_row(r) for r in rows]


def sessions_invalidate_open() -> int:
    """Mark leftover open sessions expired so restart/lazy-end will wipe the MCU."""
    with _lock:
        c = _conn()
        cur = c.execute("UPDATE sessions SET expires=0 WHERE status='open'")
        n = cur.rowcount
        c.commit()
        c.close()
    return n


def sessions_open() -> list[dict]:
    with _lock:
        c = _conn()
        rows = c.execute("SELECT * FROM sessions WHERE status='open'").fetchall()
        c.close()
    return [_session_row(r) for r in rows]


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def oauth_client_insert(
    client_id: str,
    redirect_uris: list[str],
    *,
    client_secret: str | None = None,
    client_name: str = "",
    token_endpoint_auth_method: str = "none",
    cimd: bool = False,
) -> None:
    secret_hash = _sha(client_secret) if client_secret else None
    with _lock:
        c = _conn()
        c.execute(
            """
            INSERT INTO oauth_clients(
              client_id, ts, client_secret_hash, client_name, redirect_uris,
              token_endpoint_auth_method, cimd
            ) VALUES(?,?,?,?,?,?,?)
            """,
            (
                client_id,
                int(time.time()),
                secret_hash,
                (client_name or "")[:120],
                json.dumps(redirect_uris),
                token_endpoint_auth_method or "none",
                1 if cimd else 0,
            ),
        )
        c.commit()
        c.close()


def oauth_client_get(client_id: str) -> dict | None:
    with _lock:
        c = _conn()
        row = c.execute(
            "SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)
        ).fetchone()
        c.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["redirect_uris"] = json.loads(d.get("redirect_uris") or "[]")
    except json.JSONDecodeError:
        d["redirect_uris"] = []
    return d


def oauth_client_secret_ok(client_id: str, secret: str) -> bool:
    row = oauth_client_get(client_id)
    if not row or not row.get("client_secret_hash"):
        return False
    return hmac_compare(row["client_secret_hash"], _sha(secret))


def hmac_compare(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return secrets.compare_digest(left, right)


def oauth_code_insert(
    code: str,
    *,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    resource: str,
    key_hash: str,
    ttl: int = 600,
) -> None:
    now = int(time.time())
    with _lock:
        c = _conn()
        c.execute("DELETE FROM oauth_codes WHERE expires<? OR used=1", (now - 3600,))
        c.execute(
            """
            INSERT INTO oauth_codes(
              code_hash, ts, expires, client_id, redirect_uri, code_challenge, resource, key_hash
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (
                _sha(code),
                now,
                now + ttl,
                client_id,
                redirect_uri,
                code_challenge,
                resource,
                key_hash,
            ),
        )
        c.commit()
        c.close()


def oauth_code_take(code: str) -> dict | None:
    now = int(time.time())
    h = _sha(code)
    with _lock:
        c = _conn()
        row = c.execute("SELECT * FROM oauth_codes WHERE code_hash=?", (h,)).fetchone()
        if not row or row["used"] or int(row["expires"]) < now:
            c.close()
            return None
        c.execute("UPDATE oauth_codes SET used=1 WHERE code_hash=?", (h,))
        c.commit()
        c.close()
    return dict(row)


def oauth_token_insert(
    access: str,
    refresh: str,
    *,
    client_id: str,
    key_hash: str,
    resource: str,
    access_ttl: int = 3600,
    refresh_ttl: int = 30 * 86400,
) -> None:
    now = int(time.time())
    with _lock:
        c = _conn()
        c.execute("DELETE FROM oauth_tokens WHERE refresh_expires<?", (now,))
        c.execute(
            """
            INSERT INTO oauth_tokens(
              access_hash, refresh_hash, ts, expires, refresh_expires, client_id, key_hash, resource
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (
                _sha(access),
                _sha(refresh),
                now,
                now + access_ttl,
                now + refresh_ttl,
                client_id,
                key_hash,
                resource,
            ),
        )
        c.commit()
        c.close()


_MCP_RESOURCES = {
    "https://cloudhil.tech/mcp",
    "https://cloudhil.com/mcp",
    "https://cloudhil.tinab.com/mcp",
}


def _same_mcp_resource(stored: str, presented: str) -> bool:
    a = (stored or "").rstrip("/")
    b = (presented or "").rstrip("/")
    if a == b:
        return True
    return a in _MCP_RESOURCES and b in _MCP_RESOURCES


def oauth_access_key_hash(access: str | None, resource: str | None = None) -> str | None:
    if not access:
        return None
    now = int(time.time())
    with _lock:
        c = _conn()
        row = c.execute(
            "SELECT key_hash, expires, resource FROM oauth_tokens WHERE access_hash=?",
            (_sha(access),),
        ).fetchone()
        c.close()
    if not row or int(row["expires"]) < now:
        return None
    if resource and not _same_mcp_resource(row["resource"] or "", resource):
        return None
    return row["key_hash"]


def oauth_revoke(token: str | None) -> bool:
    if not token:
        return False
    h = _sha(token)
    with _lock:
        c = _conn()
        cur = c.execute(
            "DELETE FROM oauth_tokens WHERE access_hash=? OR refresh_hash=?",
            (h, h),
        )
        n = cur.rowcount
        c.commit()
        c.close()
    return n > 0


def oauth_refresh_take(refresh: str, client_id: str | None = None) -> dict | None:
    now = int(time.time())
    h = _sha(refresh)
    with _lock:
        c = _conn()
        row = c.execute(
            "SELECT * FROM oauth_tokens WHERE refresh_hash=?", (h,)
        ).fetchone()
        if not row or int(row["refresh_expires"]) < now:
            c.close()
            return None
        if client_id and row["client_id"] != client_id:
            c.close()
            return None
        c.execute("DELETE FROM oauth_tokens WHERE refresh_hash=?", (h,))
        c.commit()
        c.close()
    return dict(row)
