"""Home page: the simplest path (ask your agent) is said at the top, in both languages."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-home-"))

from fastapi.testclient import TestClient  # noqa: E402

from cloudhil.app import app  # noqa: E402


class HomeAgentPromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def test_english(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("The simplest way: ask your coding agent to use cloudhil.tech.", r.text)
        self.assertIn("Test this firmware on a real board with https://cloudhil.com", r.text)
        self.assertNotIn("DAILY_LIMIT", r.text)

    def test_french(self):
        r = self.client.get("/fr")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Le plus simple : demandez à votre agent d’utiliser cloudhil.tech.", r.text)
        self.assertIn("Teste ce firmware sur une vraie carte avec https://cloudhil.com", r.text)


if __name__ == "__main__":
    unittest.main()
