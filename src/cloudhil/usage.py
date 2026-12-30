"""Weekly count of real outside users: read-only.

One line per flash lives in table flash_log (written by the server). Nothing
here writes to the database. Identities are fingerprints: no key, voucher or
client IP is stored in clear (the privacy page promises hashed IPs).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import re
import sqlite3
import tomllib
from pathlib import Path
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
REPO = Path(__file__).resolve().parent.parent.parent
EXCLUSIONS = REPO / "config" / "usage-exclusions.toml"
EXCLUSIONS_LOCAL = REPO / "config" / "usage-exclusions.local.toml"
# Keys counted even from a listed address (people invited by the owner who use the
# service from a place that is excluded as a whole). Never committed.
INCLUSIONS_LOCAL = REPO / "config" / "usage-includes.local.toml"
_MIN_INCLUDE = 8
_JOB_RE = re.compile(r"[0-9a-f]{16}")      # an include must name a key precisely: no empty or one-letter prefix
# CIDRs larger than this are matched by scope only (hashes cannot be enumerated).
_MAX_ENUM = 65536
# Longest period one totals call may cover.
MAX_WEEKS = 60
_TAILNET = ipaddress.ip_network("100.64.0.0/10")
_PRIVATE = [
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
]


def fingerprint(value: str | None) -> str:
    """Same truncated SHA-256 as store.ip_hash. '' for nothing."""
    if not value:
        return ""
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def ip_scope(ip: str | None) -> str:
    """Class of a client address, kept because the address itself is hashed."""
    try:
        addr = ipaddress.ip_address((ip or "").strip().strip("[]"))
    except ValueError:
        return "unknown"
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped:
        addr = mapped
    if addr.is_loopback:
        return "loopback"
    if addr.version == 4 and addr in _TAILNET:
        return "tailnet"
    if addr.is_link_local:
        return "link_local"
    if any(addr.version == n.version and addr in n for n in _PRIVATE):
        return "private"
    return "public"


# The kind of program behind a request, read from its User-Agent header. Only this one word is
# kept in the request log, never the header. The first pattern found wins: an assistant that
# fetches a page for its user writes "Mozilla/5.0 (compatible; Claude-User/1.0)", and a crawler
# also starts with Mozilla. A robot that passes itself off as a browser counts as a browser.
# "installed" is our own MCP program run on the caller's machine (mcp/cloudhil_mcp.py).
CALLER_KINDS = ("browser", "agent", "installed", "script", "robot", "action", "other")
_CALLER_PATTERNS = (
    ("action", re.compile(r"cloudhil-action", re.I)),
    ("installed", re.compile(r"^cloudhil-mcp/", re.I)),
    ("agent", re.compile(
        r"claude-user|claude-code|claude/|claudeai|chatgpt-user|openai-mcp|codex|perplexity-user|mistralai-user"
        r"|cursor|copilot|gemini-cli|opencode|aider|cline|windsurf|\bmcp\b|modelcontextprotocol", re.I)),
    ("robot", re.compile(
        r"bot\b|bot/|crawl|spider|slurp|headless|monitor|uptime|scan|preview|archiv|externalhit|glama|lighthouse"
        r"|censys|zgrab|nuclei|masscan|feed", re.I)),
    ("script", re.compile(
        r"^(curl|wget|python|httpx|aiohttp|requests|node|undici|axios|got|deno|bun|go-http-client|go-resty|okhttp"
        r"|java|apache-httpclient|ruby|php|perl|libwww|powershell|postman|insomnia|reqwest|rust)", re.I)),
    ("script", re.compile(r"powershell", re.I)),
    ("browser", re.compile(r"^mozilla/|^opera/", re.I)),
)


def caller_kind(user_agent: str | None) -> str:
    """One word of CALLER_KINDS for a User-Agent header."""
    ua = (user_agent or "").strip()[:400]
    for kind, pattern in _CALLER_PATTERNS:
        if pattern.search(ua):
            return kind
    return "other"


def week_bounds(week: str | None = None, now: dt.datetime | None = None) -> tuple[str, int, int]:
    """ISO week 'YYYY-Www' -> (label, start, end) epoch seconds.

    Monday 00:00 to the next Monday 00:00, Europe/Paris. Default: current week.
    """
    if week:
        year_s, _, num_s = week.upper().partition("-W")
        monday = dt.date.fromisocalendar(int(year_s), int(num_s), 1)
    else:
        today = (now or dt.datetime.now(PARIS)).astimezone(PARIS).date()
        monday = today - dt.timedelta(days=today.weekday())
    iso = monday.isocalendar()
    start = dt.datetime.combine(monday, dt.time(0, 0), PARIS)
    end = dt.datetime.combine(monday + dt.timedelta(days=7), dt.time(0, 0), PARIS)
    return f"{iso.year}-W{iso.week:02d}", int(start.timestamp()), int(end.timestamp())


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def recorded(conn: sqlite3.Connection) -> dict:
    """What exists, and since when (epoch seconds, None when empty)."""
    out: dict = {}
    for table in ("flash_log", "jobs", "events", "api_keys"):
        if not _has_table(conn, table):
            out[table] = {"rows": 0, "since": None}
            continue
        n, since = conn.execute(f"SELECT COUNT(*), MIN(ts) FROM {table}").fetchone()
        out[table] = {"rows": int(n), "since": since}
    return out


def flash_rows(conn: sqlite3.Connection, start: int, end: int) -> list[dict]:
    """Every flash that reached the bench in [start, end), newest schema first.

    Rows from flash_log are exact. Older flashes only exist in table jobs
    (no client address there): source is 'jobs', and the address hash is the
    one of the HTTP request logged within seconds of the job, when found.
    """
    conn.row_factory = sqlite3.Row
    rows: list[dict] = []
    seen: set[str] = set()
    prefixes: dict[str, str] = {}
    if _has_table(conn, "api_keys"):
        for r in conn.execute("SELECT key_hash, prefix FROM api_keys"):
            prefixes[r["key_hash"]] = r["prefix"]
    if _has_table(conn, "flash_log"):
        for r in conn.execute(
            "SELECT * FROM flash_log WHERE ts>=? AND ts<? ORDER BY ts", (start, end)
        ):
            seen.add(r["job"])
            rows.append(
                {
                    "ts": r["ts"],
                    "job": r["job"],
                    "board": r["board"],
                    "ok": bool(r["ok"]),
                    "key": (r["key_hash"] or "")[:16],
                    "key_prefix": prefixes.get(r["key_hash"] or "", ""),
                    "voucher": r["voucher_fp"] or "",
                    "ip": r["ip_hash"] or "",
                    "scope": r["ip_scope"] or "unknown",
                    "via": r["via"] or "",
                    "source": "flash_log",
                }
            )
    if _has_table(conn, "jobs"):
        for r in conn.execute(
            "SELECT id, ts, board, status, detail, key_hash FROM jobs "
            "WHERE ts>=? AND ts<? ORDER BY ts",
            (start, end),
        ):
            if r["id"] in seen:
                continue
            # These two never reached a board.
            if r["status"] != "ok" and (r["detail"] or "") in ("pi unreachable", "busy"):
                continue
            ev = None
            if _has_table(conn, "events"):
                ev = conn.execute(
                    "SELECT ip_hash, path FROM events WHERE kind='http' "
                    "AND path IN ('/api/v1/jobs/flash', '/mcp') AND ts>=? AND ts<=? "
                    "ORDER BY ts, id LIMIT 1",
                    (r["ts"], r["ts"] + 10),
                ).fetchone()
            rows.append(
                {
                    "ts": r["ts"],
                    "job": r["id"],
                    "board": r["board"],
                    "ok": r["status"] == "ok",
                    "key": (r["key_hash"] or "")[:16],
                    "key_prefix": prefixes.get(r["key_hash"] or "", ""),
                    "voucher": "",
                    "ip": ev["ip_hash"] if ev else "",
                    "scope": "legacy",
                    "via": ("mcp" if ev["path"] == "/mcp" else "api") if ev else "",
                    "source": "jobs",
                }
            )
    rows.sort(key=lambda x: x["ts"])
    return rows


def load_exclusions(paths: list[Path] | None = None) -> dict:
    """Merge the committed list and the optional local (gitignored) one."""
    scopes: set[str] = set()
    entries: list[dict] = []
    included: list[dict] = []
    files: list[str] = []
    unreadable: list[str] = []
    for path in paths or [EXCLUSIONS, EXCLUSIONS_LOCAL, INCLUSIONS_LOCAL]:
        try:
            if not path.is_file():
                continue
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            # The private list is closed to some accounts on purpose. Say so:
            # a count made without it may include our own addresses.
            unreadable.append(str(path))
            continue
        files.append(str(path))
        scopes.update(str(s) for s in data.get("scopes", []))
        for item in data.get("exclude", []):
            if isinstance(item, dict):
                entries.append(item)
        for item in data.get("include", []):
            if isinstance(item, dict):
                included.append(item)
    ip_hashes: dict[str, str] = {}
    keys: list[tuple[str, str]] = []
    vouchers: list[tuple[str, str]] = []
    skipped: list[str] = [f"not readable by this account, ignored: {u}" for u in unreadable]
    for item in entries:
        reason = str(item.get("reason") or "listed")
        if "ip" in item:
            try:
                net = ipaddress.ip_network(str(item["ip"]).strip(), strict=False)
            except ValueError:
                skipped.append(f"bad ip {item['ip']!r}")
                continue
            if net.num_addresses > _MAX_ENUM:
                skipped.append(f"{net} too large to match by hash: covered by scopes only")
                continue
            for addr in net:
                ip_hashes.setdefault(fingerprint(str(addr)), reason)
        if "ip_hash" in item:
            ip_hashes.setdefault(str(item["ip_hash"]).strip().lower(), reason)
        if "key" in item:
            keys.append((str(item["key"]).strip(), reason))
        if "voucher" in item:
            vouchers.append((str(item["voucher"]).strip().lower(), reason))
    includes: list[tuple[str, str]] = []
    include_jobs: dict[str, tuple[str, str]] = {}
    include_who: dict[str, str] = {}
    for item in included:
        reason = str(item.get("reason") or "listed")
        # `who` is any label the owner chose for the person, never a real name. One label on a
        # key and on jobs makes them one user: somebody invited who flashed with a key one day
        # and without it another day is one person, and a return is seen as a return.
        who = "".join(ch for ch in str(item.get("who") or "").strip().lower() if ch.isalnum() or ch in "-_")[:24]
        if "job" in item:
            # A flash sent without a key has no identity of its own. The owner names the
            # job and says who it was (`who`, any label): two jobs with one label are one user.
            job = str(item.get("job") or "").strip().lower()
            if not _JOB_RE.fullmatch(job):
                skipped.append(f"include ignored: job {job!r} is not a 16-hex job id")
                continue
            include_jobs[job] = (who or job[:8], reason)
            continue
        value = str(item.get("key") or "").strip()
        if len(value) < _MIN_INCLUDE:
            skipped.append(f"include ignored: key {value!r} is shorter than {_MIN_INCLUDE} characters")
            continue
        includes.append((value, reason))
        if who:
            include_who[value] = who
    return {
        "files": files,
        "unreadable": unreadable,
        "scopes": scopes,
        "ip_hashes": ip_hashes,
        "keys": keys,
        "vouchers": vouchers,
        "includes": includes,
        "include_jobs": include_jobs,
        "include_who": include_who,
        "skipped": skipped,
    }


def _key_matches(row: dict, value: str) -> bool:
    """`value` is the public prefix of an API key, or the start of its fingerprint."""
    return bool(value) and (row["key_prefix"].startswith(value) or row["key"].startswith(value.lower()))


def why_included(row: dict, excl: dict) -> str | None:
    """A listed key, or a listed job, is counted wherever it was flashed from: its address is not looked at."""
    for value, reason in excl.get("includes", []):
        if _key_matches(row, value):
            return reason
    listed = excl.get("include_jobs", {}).get(row.get("job") or "")
    if listed:
        return listed[1]
    return None


ACTION_WITHOUT_KEY = "GitHub Action without a key: one repository cannot be told from another"


def why_excluded(row: dict, excl: dict) -> str | None:
    """A flash is excluded when its key, its voucher or its address is listed.

    An excluded key or voucher always wins. A key listed under ``[[include]]`` is
    then counted even when its address or its network is excluded: that is how
    someone invited by the owner counts from a place excluded as a whole.
    """
    for value, reason in excl["keys"]:
        if _key_matches(row, value):
            return f"key: {reason}"
    for value, reason in excl["vouchers"]:
        if value and row["voucher"].startswith(value):
            return f"voucher: {reason}"
    if why_included(row, excl):
        return None
    if row.get("via") == "action" and not row["key"]:
        # The GitHub Action runs from a new address each time: every run would be a new user.
        return ACTION_WITHOUT_KEY
    if row["ip"] in excl["ip_hashes"]:
        return f"ip: {excl['ip_hashes'][row['ip']]}"
    if row["scope"] in excl["scopes"]:
        return f"network: {row['scope']}"
    return None


def would_count(address: str | None, excl: dict) -> bool:
    """Would a flash sent without a key from this address count as an outside user?

    Same rule as the weekly count: the address class and the listed addresses decide.
    """
    row = {
        "key": "",
        "key_prefix": "",
        "voucher": "",
        "job": "",
        "ip": fingerprint(address),
        "scope": ip_scope(address),
    }
    return why_excluded(row, excl) is None


# An agent that runs in a cloud sandbox may leave by a new address at each request: twenty flashes
# in half an hour would be fifteen users. A flash without a key that follows another one from the
# same network keeps the fingerprint of the first. Two strangers of one network flashing within
# that time count as one: the count errs on the low side. The networks stay in memory, never stored.
SAME_CALLER_S = 2 * 3600
_networks: dict[str, tuple[float, str]] = {}


def caller_fingerprint(address: str | None, now: float, excl: dict) -> str:
    """Fingerprint to write for a flash without a key. An excluded address keeps its own."""
    own = fingerprint(address)
    if ip_scope(address) != "public" or not would_count(address, excl):
        return own
    addr = ipaddress.ip_address(str(address).strip().strip("[]"))
    addr = getattr(addr, "ipv4_mapped", None) or addr
    net = str(ipaddress.ip_network(f"{addr}/{16 if addr.version == 4 else 48}", strict=False))
    for old in [n for n, (last, _) in _networks.items() if now - last > SAME_CALLER_S]:
        del _networks[old]
    first = _networks.get(net, (now, own))[1]
    _networks[net] = (now, first)
    return first


def keys_seen_at_excluded_places(rows: list[dict], excl: dict) -> set[str]:
    """Keys that flashed at least once from an excluded address or network.

    Such a key is ours until someone vouches for it: the owner on another network
    (a phone, a hotel) would otherwise be counted as an outside user. A key listed
    under ``[[include]]`` is never in this set.
    """
    seen: set[str] = set()
    for row in rows:
        if not row["key"] or why_included(row, excl):
            continue
        if row["ip"] in excl["ip_hashes"] or row["scope"] in excl["scopes"]:
            seen.add(row["key"])
    return seen


SEEN_AT_EXCLUDED = "key: also used from an excluded address"


def identity(row: dict, excl: dict | None = None) -> str:
    """API key (the person the owner named for it, when he did), else the person named for a
    listed job, else voucher, else address. Truncated for display."""
    if row["key"]:
        for value, who in (excl or {}).get("include_who", {}).items():
            if _key_matches(row, value):
                return "invited:" + who
        return "key:" + row["key"][:8]
    listed = (excl or {}).get("include_jobs", {}).get(row.get("job") or "")
    if listed:
        return "invited:" + listed[0]
    if row["voucher"]:
        return "voucher:" + row["voucher"][:8]
    if row["ip"]:
        return "ip:" + row["ip"][:8]
    return "unidentified"


def report(rows: list[dict], excl: dict, ours: set[str] | None = None) -> dict:
    """`ours`: keys seen at an excluded place over a longer period than `rows` (see totals)."""
    if ours is None:
        ours = keys_seen_at_excluded_places(rows, excl)
    users: dict[str, dict] = {}
    excluded: dict[tuple[str, str], int] = {}
    failed = 0
    ok_total = 0
    legacy = 0
    by_include: set[str] = set()
    for row in rows:
        if not row["ok"]:
            failed += 1
            continue
        ok_total += 1
        ident = identity(row, excl)
        reason = why_excluded(row, excl)
        if not reason and row["key"] and row["key"] in ours:
            reason = SEEN_AT_EXCLUDED
        if reason:
            excluded[(ident, reason)] = excluded.get((ident, reason), 0) + 1
            continue
        if row["source"] != "flash_log":
            legacy += 1
        if why_included(row, excl):
            by_include.add(ident)
        u = users.setdefault(ident, {"identity": ident, "flashes": 0, "boards": set()})
        u["flashes"] += 1
        u["boards"].add(row["board"])
    return {
        "outside_users": len(users),
        "counted_flashes": sum(u["flashes"] for u in users.values()),
        "successful_flashes": ok_total,
        "failed_flashes": failed,
        "users": [
            {"identity": u["identity"], "flashes": u["flashes"], "boards": sorted(u["boards"])}
            for u in sorted(users.values(), key=lambda x: (-x["flashes"], x["identity"]))
        ],
        "excluded": [
            {"identity": ident, "reason": reason, "flashes": n}
            for (ident, reason), n in sorted(excluded.items())
        ],
        "counted_without_address_check": legacy,
        "users_counted_by_include": len(by_include),
    }


def totals(conn: sqlite3.Connection, since: int, now: int, excl: dict) -> dict:
    """Weekly totals since `since`: numbers only, no identity leaves this function.

    A user is an outside identity with one successful flash in the week. It
    returns when it is counted in two different weeks of the period.
    """
    weeks: list[dict] = []
    seen: dict[str, int] = {}
    monday = dt.datetime.fromtimestamp(since, PARIS).date()
    monday -= dt.timedelta(days=monday.weekday())
    first_iso = monday.isocalendar()
    _, period_start, _ = week_bounds(f"{first_iso.year}-W{first_iso.week:02d}")
    # Over the whole period, not week by week: a key seen at an excluded place in one
    # week is still ours when it flashes from elsewhere in another.
    ours = keys_seen_at_excluded_places(flash_rows(conn, period_start, now + 1), excl)
    for _ in range(MAX_WEEKS):
        iso = monday.isocalendar()
        label, start, end = week_bounds(f"{iso.year}-W{iso.week:02d}")
        if start > now:
            break
        rep = report(flash_rows(conn, start, end), excl, ours)
        idents = {u["identity"] for u in rep["users"]}
        weeks.append(
            {
                "week": label,
                "complete": now >= end,
                "users": len(idents),
                "new_users": len(idents - seen.keys()),
                "actions": rep["counted_flashes"],
                "excluded_actions": rep["successful_flashes"] - rep["counted_flashes"],
            }
        )
        for ident in idents:
            seen[ident] = seen.get(ident, 0) + 1
        monday += dt.timedelta(days=7)
    return {
        "app": "cloudhil",
        "action": "successful flash on a real board",
        "identity": "API key (or the person named for a listed key), else the person named for a listed job, else voucher, else hashed address",
        "weeks": weeks,
        "users": len(seen),
        "returning": sum(1 for n in seen.values() if n >= 2),
        "exclusion_files": [Path(f).name for f in excl["files"]],
        "exclusion_files_unreadable": [Path(f).name for f in excl.get("unreadable", [])],
        "exclusion_entries": len(excl["ip_hashes"]) + len(excl["keys"]) + len(excl["vouchers"]),
        "include_entries": len(excl.get("includes", [])) + len(excl.get("include_jobs", {})),
    }


def bench_figures(conn: sqlite3.Connection, now: int, excl: dict) -> dict:
    """What the bench has done for others than us, for the home page (same rule as the weekly count).

    `runs`: firmware that ran on a board and came back with a result, since `since`.
    `ok_share`: of the firmware that reached a board in the last 30 days, the part that did
    (None under 50 flashes: a share of a handful says nothing).
    Flashes older than flash_log carry no address: ours cannot be told from the others there, so
    they are left out. No figure at all when a list of our own addresses cannot be read: the
    numbers would hold our tests without saying so.
    """
    if excl.get("unreadable"):
        return {"runs": None, "since": None, "ok_share": None}
    rows = [r for r in flash_rows(conn, 0, now + 1) if r["source"] == "flash_log"]
    ours = keys_seen_at_excluded_places(rows, excl)
    rows = [r for r in rows if not why_excluded(r, excl) and r["key"] not in ours]
    good = [r["ts"] for r in rows if r["ok"]]
    recent = [r["ok"] for r in rows if r["ts"] >= now - 30 * 86400]
    return {
        "runs": len(good),
        "since": min(good, default=None),
        "ok_share": sum(recent) / len(recent) if len(recent) >= 50 else None,
    }


# What an outside address did on the way to a flash. The request log (table events, kind
# 'http') keeps a path, a status, a hashed address and, since 22 December 2026, the kind of
# program (caller_kind): no method, no user agent, no address class. A crawler that fetches a
# document is therefore counted at that step; the steps that show an intention are boards,
# hello_binary, registered and the two flash steps, and `callers` splits the first ones by kind.
# Without the address class, an address on a private network that is not listed one by one
# cannot be told from an outside one in that log; the service listens on this machine only,
# so every other request came through nginx with the address nginx saw.
CONTACT_PATHS: dict[str, tuple[str, ...]] = {
    "agent_docs": (
        "/AGENTS.md", "/agents.md", "/SKILL.md", "/skill.md", "/install.md", "/INSTALL.md",
        "/llms.txt", "/llms-full.txt", "/.cursorrules", "/cursorrules", "/openapi.json",
        "/server.json", "/.well-known/mcp.json", "/.well-known/ai-plugin.json", "/mcp/cloudhil_mcp.py",
    ),
    "manual_pages": ("/quickstart", "/fr/quickstart", "/api", "/fr/api", "/docs", "/fr/docs"),
    "status_api": ("/api/v1/status",),        # called by the site's own pages in a browser, and by agents
    "boards": ("/api/v1/boards",),
    "mcp": ("/mcp",),                         # directories that check the server call it too
    "registered": ("/api/v1/agents/register",),
    "flash_sent": ("/api/v1/jobs/flash",),
}
_HELLO_PREFIX = "/hello/"                     # the example firmware, fetched to be flashed
CONTACT_STEPS = (
    "visited", "agent_docs", "manual_pages", "status_api", "boards", "mcp",
    "hello_binary", "registered", "flash_sent", "flash_ok",
)
# Any answer counts for these (a refused flash is still a flash that was sent); 200 for the rest.
_ANY_STATUS = {"mcp", "flash_sent"}
# Except these two: the route was not called as it is meant to be (a GET on the flash route).
_NOT_A_CALL = (404, 405)


def _our_addresses(excl: dict) -> set[str]:
    """Fingerprints that are ours in the request log: the listed addresses, this machine,
    and the two placeholders the server writes when a line has no client address."""
    ours = set(excl["ip_hashes"])
    ours.update(fingerprint(a) for a in ("127.0.0.1", "::1", "0", "local"))
    return ours


# The steps split by kind of program. A flash sent through the MCP endpoint is a line of the
# flash log, which has no kind: it is not in this split.
CALLER_STEPS = ("visited", "agent_docs", "manual_pages", "mcp", "hello_binary", "flash_sent")


def _kind_of(meta: str | None) -> str:
    """'' for a line written before the kind was kept."""
    if not meta:
        return ""
    try:
        kind = json.loads(meta).get("c")
    except (ValueError, AttributeError):
        return ""
    return kind if kind in CALLER_KINDS else ""


def _contact_week(
    conn: sqlite3.Connection,
    start: int,
    end: int,
    excl: dict,
    ours: set[str],
    our_keys: set[str],
    statuses: dict[str, int],
    callers: dict[str, dict[str, set[str]]],
) -> dict[str, set[str]]:
    steps: dict[str, set[str]] = {name: set() for name in CONTACT_STEPS}

    def reached(step: str, who: str, meta: str | None) -> None:
        kind = _kind_of(meta)
        if kind and step in CALLER_STEPS:
            callers.setdefault(kind, {}).setdefault(step, set()).add(who)
        if kind != "action":  # a new address at each run: it would swell every step
            steps[step].add(who)

    if _has_table(conn, "events"):
        for r in conn.execute(
            "SELECT DISTINCT ip_hash, meta FROM events WHERE kind='http' AND status=200 AND ts>=? AND ts<?",
            (start, end),
        ):
            if r["ip_hash"] and r["ip_hash"] not in ours:
                reached("visited", r["ip_hash"], r["meta"])
        by_path = {path: name for name, paths in CONTACT_PATHS.items() for path in paths}
        marks = ",".join("?" for _ in by_path)
        for r in conn.execute(
            "SELECT ip_hash, path, status, meta, COUNT(*) AS n FROM events WHERE kind='http' AND ts>=? AND ts<? "
            f"AND (path IN ({marks}) OR path LIKE ?) GROUP BY ip_hash, path, status, meta",
            (start, end, *by_path, _HELLO_PREFIX + "%"),
        ):
            who = r["ip_hash"]
            if not who or who in ours:
                continue
            name = by_path.get(r["path"]) or "hello_binary"
            if name in _ANY_STATUS and r["status"] in _NOT_A_CALL:
                continue
            if name == "flash_sent":
                code = str(r["status"])
                statuses[code] = statuses.get(code, 0) + r["n"]
            if name in _ANY_STATUS or r["status"] == 200:
                reached(name, who, r["meta"])
    # A flash sent through the MCP endpoint is a line of the flash log, not a request to the flash route.
    for row in flash_rows(conn, start, end):
        who = row["ip"]
        if not who or who in ours or row["scope"] in excl["scopes"]:
            continue
        # As in the weekly count: one of our keys or vouchers is ours wherever it flashes from.
        if why_excluded(row, excl) or (row["key"] and row["key"] in our_keys):
            continue
        steps["flash_sent"].add(who)
        if row["ok"]:
            steps["flash_ok"].add(who)
    return steps


def _counted(callers: dict[str, dict[str, set[str]]]) -> dict[str, dict[str, int]]:
    return {k: {s: len(callers[k][s]) for s in CALLER_STEPS if s in callers[k]} for k in CALLER_KINDS if k in callers}


def contact_totals(conn: sqlite3.Connection, since: int, now: int, excl: dict) -> dict:
    """Per week, how many outside addresses reached each step on the way to a flash.

    Numbers only: no fingerprint leaves this function. The unit is the hashed address, not
    the identity of the weekly count: somebody invited who flashes from a listed place is a
    user there and is absent here, and one person on two networks is two addresses.
    """
    conn.row_factory = sqlite3.Row
    ours = _our_addresses(excl)
    weeks: list[dict] = []
    whole: dict[str, set[str]] = {name: set() for name in CONTACT_STEPS}
    all_callers: dict[str, dict[str, set[str]]] = {}
    statuses: dict[str, int] = {}
    monday = dt.datetime.fromtimestamp(since, PARIS).date()
    monday -= dt.timedelta(days=monday.weekday())
    first_iso = monday.isocalendar()
    _, period_start, _ = week_bounds(f"{first_iso.year}-W{first_iso.week:02d}")
    our_keys = keys_seen_at_excluded_places(flash_rows(conn, period_start, now + 1), excl)
    for _ in range(MAX_WEEKS):
        iso = monday.isocalendar()
        label, start, end = week_bounds(f"{iso.year}-W{iso.week:02d}")
        if start > now:
            break
        callers: dict[str, dict[str, set[str]]] = {}
        steps = _contact_week(conn, start, min(end, now + 1), excl, ours, our_keys, statuses, callers)
        weeks.append(
            {
                "week": label,
                "complete": now >= end,
                **{k: len(v) for k, v in steps.items()},
                "callers": _counted(callers),
            }
        )
        for kind, by_step in callers.items():
            for name, found in by_step.items():
                all_callers.setdefault(kind, {}).setdefault(name, set()).update(found)
        for name, found in steps.items():
            whole[name] |= found
        monday += dt.timedelta(days=7)
    intent = whole["boards"] | whole["hello_binary"] | whole["registered"]
    return {
        "app": "cloudhil",
        "unit": "outside hashed address (listed addresses and this machine left out)",
        "steps": {
            "visited": "any page or route answered 200 (static files are not logged)",
            "agent_docs": "a document written for agents, answered 200",
            "manual_pages": "manual flash, API or docs page, answered 200",
            "status_api": "/api/v1/status answered 200 (the site's pages call it in a browser)",
            "boards": "/api/v1/boards answered 200",
            "mcp": "any request to /mcp (directories that check the server included)",
            "hello_binary": "an example firmware or its source fetched",
            "registered": "a key obtained from /api/v1/agents/register",
            "flash_sent": "a flash request, whatever the answer but 404 and 405, or a flash that reached the bench",
            "flash_ok": "a flash that succeeded on a board",
        },
        "weeks": weeks,
        "period": {name: len(found) for name, found in whole.items()},
        "callers": _counted(all_callers),
        "callers_unit": "outside hashed address, once per kind of program; kept since 22 December 2026",
        "stopped": {
            "intent_no_flash": len(intent - whole["flash_sent"]),
            "flash_sent_no_ok": len(whole["flash_sent"] - whole["flash_ok"]),
        },
        "flash_requests_by_status": dict(sorted(statuses.items())),
        "exclusion_files_unreadable": [Path(f).name for f in excl.get("unreadable", [])],
    }
