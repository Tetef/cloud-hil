"""Canonical public address of the service (config/site.toml, CLOUDHIL_CANONICAL overrides)."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from urllib.parse import quote, urlsplit

DEFAULT = "https://cloudhil.com"
# Hard-coded name found in served files and templates; replaced by the canonical one on output.
LEGACY = "https://cloudhil.com"
CONFIG = Path(__file__).resolve().parent.parent.parent / "config" / "site.toml"

_canonical = DEFAULT
_aliases: list[str] = [DEFAULT]


def _norm(url: str) -> str:
    return url.strip().rstrip("/")


def load() -> None:
    global _canonical, _aliases
    canonical, aliases = DEFAULT, [DEFAULT]
    try:
        data = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
        canonical = _norm(str(data.get("canonical") or canonical))
        aliases = [_norm(str(a)) for a in data.get("aliases", aliases)]
    except (OSError, tomllib.TOMLDecodeError):
        pass
    env = os.environ.get("CLOUDHIL_CANONICAL", "").strip()
    if env:
        canonical = _norm(env)
    set_site(canonical, aliases)


def set_site(canonical: str, aliases: list[str]) -> None:
    global _canonical, _aliases
    _canonical = _norm(canonical)
    _aliases = [_norm(a) for a in aliases]


def canonical() -> str:
    return _canonical


def sub(text: str) -> str:
    """Replace the hard-coded name by the canonical one (no-op with the default setting)."""
    if _canonical == LEGACY:
        return text
    # Also the name written inside another address (the "add connector" link carries it URL-encoded).
    return text.replace(LEGACY, _canonical).replace(quote(LEGACY, safe=""), quote(_canonical, safe=""))


def _host(url: str) -> str:
    return (urlsplit(url).netloc or url).lower()


def redirect_target(host_header: str, path: str, query: str) -> str | None:
    """Canonical URL to redirect to, or None (same host, unknown host, or not an alias)."""
    host = (host_header or "").strip().lower()
    if not host or host == _host(_canonical):
        return None
    if host not in {_host(a) for a in _aliases}:
        return None
    return _canonical + path + ("?" + query if query else "")


load()
