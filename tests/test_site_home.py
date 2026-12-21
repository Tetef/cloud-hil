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
        self.assertIn("<pre>Measure the processing time of a 1024-point FFT on an STM32F4 on cloudhil.tech</pre>", r.text)
        self.assertNotIn("DAILY_LIMIT", r.text)
        self._first_page(r.text)

    def test_french(self):
        r = self.client.get("/fr")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Le plus simple : demandez à votre agent d’utiliser cloudhil.tech.", r.text)
        self.assertIn("<pre>Mesure le temps de calcul d’une FFT 1024 points d’une STM32F4 sur cloudhil.tech</pre>", r.text)
        self._first_page(r.text)

    def test_footer_contact_is_an_address_that_exists(self):
        """tinab.com/contact went away with the phone app: the footer kept a dead link for six days."""
        for path in ("/", "/fr", "/quickstart", "/privacy"):
            html = self.client.get(path).text
            self.assertIn('<a href="mailto:contact@cloudhil.com">Contact</a>', html, path)
            self.assertNotIn("tinab.com/contact", html, path)

    def _first_page(self, html: str):
        """Five prompts to swipe through, each ending with the site; and what the first page no longer says."""
        import re

        prompts = re.findall(r"<pre>([^<]+)</pre>", html.split('class="track"')[1].split("</div>")[0])
        self.assertEqual(len(prompts), 5, prompts)
        for p in prompts:
            self.assertTrue(p.endswith(" cloudhil.tech"), p)
        self.assertEqual(html.count('class="dots"'), 1)
        # the length of a run is said in the usage instructions, not on the first page
        for gone in ("20 seconds at most", "at most 20 seconds", "au plus 20 secondes", "10 minutes", "The limit:", "La limite :"):
            self.assertNotIn(gone, html)
        # removed on 2026-12-08: the two buttons under the prompt, the sample ELF and comparison sections
        for gone in ("Download a sample ELF", "Télécharger un ELF d’exemple", 'id="hello"', 'href="#hello"', 'id="compare"'):
            self.assertNotIn(gone, html)
        top = html.split('<section id="why">')[0]  # the band lower down still leads to the quick start
        for gone in ("First flash in 5 min", "Premier flash en 5 min"):
            self.assertNotIn(gone, top)
        self.assertRegex(html, r"erased for privacy|effacée, par confidentialité")
        self.assertIn('/static/boards/nucleo-n6.svg', html)


if __name__ == "__main__":
    unittest.main()
