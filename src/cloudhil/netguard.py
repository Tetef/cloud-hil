"""Block private/loopback/CGNAT targets for outbound HTTPS fetches (MCP elf_url, CIMD)."""
from __future__ import annotations

import ipaddress
import socket
import urllib.error
import urllib.request
from urllib.parse import urlparse

_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_LINK = ipaddress.ip_network("169.254.0.0/16")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse 3xx so a public host cannot bounce the fetch onto a link-local IP."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def ip_blocked(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr in _CGNAT or addr in _LINK:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def host_blocked(host: str) -> bool:
    host = (host or "").strip().strip("[]").split("%", 1)[0]
    if not host:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return ip_blocked(host)
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return True
    if not infos:
        return True
    for info in infos:
        if ip_blocked(info[4][0]):
            return True
    return False


def public_https_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    return not host_blocked(parsed.hostname)


def https_get_public(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    user_agent: str,
    extra_headers: dict[str, str] | None = None,
) -> bytes:
    """GET a public https URL. No redirects. Rejects private/link-local/CGNAT hosts."""
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    if not public_https_url(url):
        raise ValueError("url must be a public https URL")
    headers = {"User-Agent": user_agent}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            final = resp.geturl()
            if final and final.rstrip("/") != url.rstrip("/") and not public_https_url(final):
                raise ValueError("redirect blocked")
            length = resp.headers.get("Content-Length")
            if length:
                try:
                    n = int(length)
                except ValueError:
                    n = 0
                if n > max_bytes:
                    raise ValueError("body larger than allowed")
            blob = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in {301, 302, 303, 307, 308}:
            raise ValueError("redirects are not allowed") from exc
        raise ValueError(f"https fetch failed: {exc}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValueError(f"https fetch failed: {exc}") from exc
    if not blob or len(blob) > max_bytes:
        raise ValueError(f"body 1 B .. {max_bytes} B")
    return blob
