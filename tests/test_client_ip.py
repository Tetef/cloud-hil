"""Rate-limit IP: trust nginx X-Real-IP / last XFF hop, not the client prefix."""

from __future__ import annotations

import unittest

from starlette.requests import Request

from collections import defaultdict, deque

from fastapi import HTTPException

from cloudhil.app import _client_ip, _rate_bucket


def _req(headers: list[tuple[bytes, bytes]], client: str = "127.0.0.1") -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": headers,
            "client": (client, 12345),
            "server": ("127.0.0.1", 443),
        }
    )


class ClientIpTests(unittest.TestCase):
    def test_x_real_ip_wins_over_spoofed_xff(self):
        ip = _client_ip(
            _req(
                [
                    (b"x-forwarded-for", b"1.2.3.4, 203.0.113.9"),
                    (b"x-real-ip", b"203.0.113.9"),
                ]
            )
        )
        self.assertEqual(ip, "203.0.113.9")

    def test_spoofed_first_xff_is_ignored_without_real_ip(self):
        ip = _client_ip(_req([(b"x-forwarded-for", b"1.2.3.4, 198.51.100.20")]))
        self.assertEqual(ip, "198.51.100.20")

    def test_direct_uvicorn_uses_socket(self):
        ip = _client_ip(_req([], client="10.0.0.8"))
        self.assertEqual(ip, "10.0.0.8")

    def test_register_bucket_is_independent_and_trips_at_8(self):
        bucket: dict[str, deque] = defaultdict(deque)
        ip = "203.0.113.50"
        for _ in range(8):
            _rate_bucket(bucket, ip, 8, 60.0)
        with self.assertRaises(HTTPException) as caught:
            _rate_bucket(bucket, ip, 8, 60.0)
        self.assertEqual(caught.exception.status_code, 429)
        other: dict[str, deque] = defaultdict(deque)
        _rate_bucket(other, ip, 60, 60.0)

    def test_garbage_real_ip_falls_back(self):
        ip = _client_ip(
            _req(
                [
                    (b"x-real-ip", b"not-an-ip"),
                    (b"x-forwarded-for", b"203.0.113.7"),
                ]
            )
        )
        self.assertEqual(ip, "203.0.113.7")


if __name__ == "__main__":
    unittest.main()
