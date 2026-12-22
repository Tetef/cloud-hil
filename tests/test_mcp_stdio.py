"""The downloadable MCP server speaks the stdio transport: one JSON message per line."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "mcp" / "cloudhil_mcp.py"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def _run(stdin: bytes) -> bytes:
    done = subprocess.run([sys.executable, str(SERVER)], input=stdin, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout


class StdioTransport(unittest.TestCase):
    def test_one_json_message_per_line(self):
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        out = _run(b"\n".join(json.dumps(m).encode() for m in (INIT, note, LIST)) + b"\n")
        lines = out.decode("utf-8").splitlines()
        self.assertEqual([json.loads(line)["id"] for line in lines], [1, 2])
        self.assertIn("flash_elf", [t["name"] for t in json.loads(lines[1])["result"]["tools"]])

    def test_a_blank_or_broken_line_does_not_stop_it(self):
        out = _run(b"\nnot json\n[]\n" + json.dumps(LIST).encode() + b"\n")
        got = [json.loads(line) for line in out.decode("utf-8").splitlines()]
        self.assertEqual([m.get("error", {}).get("code") for m in got], [-32700, -32700, None])
        self.assertEqual(got[-1]["id"], 2)

    def test_a_client_that_sends_headers_gets_headers(self):
        raw = json.dumps(LIST).encode()
        out = _run(b"Content-Length: %d\r\n\r\n" % len(raw) + raw)
        head, body = out.split(b"\r\n\r\n", 1)
        self.assertEqual(head, b"Content-Length: %d" % len(body))
        self.assertEqual(json.loads(body)["id"], 2)


if __name__ == "__main__":
    unittest.main()
