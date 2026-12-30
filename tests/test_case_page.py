from __future__ import annotations

import json
import os
import re
import tempfile

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-case-"))

import pytest
from starlette.testclient import TestClient

from cloudhil import store
from cloudhil.app import CASE_F429, GUIDE_NO_BOARD, _hits, app

JOB = "55a44d094f0af392"
JOB_2 = "a5ca8bee0e4858ce"
JOB_3 = "2b6109821ec0cc32"
JOB_4 = "dffbd89b2428c2f8"


@pytest.fixture(autouse=True)
def own_rate_budget():
    # The suite shares one in-process per-IP limiter (60 requests / 60 s).
    _hits.clear()
    yield
    _hits.clear()


def _ld(html: str) -> list[dict]:
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    out: list[dict] = []
    for b in blocks:
        out.extend(json.loads(b).get("@graph", []))
    return out


def test_case_page_both_languages():
    store.init()
    with TestClient(app, base_url="https://cloudhil.com") as client:
        for path, lang in ((CASE_F429, "en"), ("/fr" + CASE_F429, "fr")):
            r = client.get(path)
            assert r.status_code == 200, path
            assert JOB in r.text and "507" in r.text and "STM32F429" in r.text
            # second run (18 Nov 2026): the FIR duration, measured with the noipa fix
            assert JOB_2 in r.text and "0x001c3f25" in r.text and 'id="second-run"' in r.text
            assert "bench-noipa.c" in r.text
            # third run (19 Nov 2026): the same source on the STM32H735 (Cortex-M7)
            assert JOB_3 in r.text and "0x00646ee1" in r.text and 'id="h7"' in r.text
            assert "disco-h7" in r.text and "0x580244E8u" in r.text
            # fourth run (22 Nov 2026): arrays in DTCM, same FIR cycle count
            assert JOB_4 in r.text and 'id="dtcm"' in r.text and "h7-dtcm.ld" in r.text
            assert "6 577 927" in r.text or "6,577,927" in r.text
            assert "{{" not in r.text and "{%" not in r.text
            assert f'<link rel="canonical" href="https://cloudhil.com{path}">' in r.text
            types = {n["@type"]: n for n in _ld(r.text)}
            assert types["TechArticle"]["inLanguage"] == lang
            assert len(types["FAQPage"]["mainEntity"]) == 5


def test_case_is_discoverable():
    store.init()
    with TestClient(app, base_url="https://cloudhil.com") as client:
        assert client.get("/static/cases/stm32f429-crc32-fir/bench.c").status_code == 200
        assert "0x20000800" in client.get("/static/cases/stm32f429-crc32-fir/h7-dtcm.ld").text
        fixed = client.get("/static/cases/stm32f429-crc32-fir/bench-noipa.c")
        assert fixed.status_code == 200 and fixed.text.count("__attribute__((noipa))") == 2
        sitemap = client.get("/sitemap.xml").text
        assert f"https://cloudhil.com{CASE_F429}" in sitemap
        assert f"https://cloudhil.com/fr{CASE_F429}" in sitemap
        assert CASE_F429 in client.get("/llms.txt").text
        assert "Allow: /cases/" in client.get("/robots.txt").text
        assert CASE_F429 in client.get("/").text
        assert "/fr" + CASE_F429 in client.get("/fr").text


def test_guide_page_both_languages():
    store.init()
    with TestClient(app, base_url="https://cloudhil.com") as client:
        for path, lang in ((GUIDE_NO_BOARD, "en"), ("/fr" + GUIDE_NO_BOARD, "fr")):
            r = client.get(path)
            assert r.status_code == 200, path
            for name in ("Renode", "QEMU", "Wokwi", "LabWired", "Cloudhil", JOB):
                assert name in r.text, (path, name)
            assert f'<link rel="canonical" href="https://cloudhil.com{path}">' in r.text
            types = {n["@type"]: n for n in _ld(r.text)}
            assert types["TechArticle"]["inLanguage"] == lang
            assert len(types["FAQPage"]["mainEntity"]) == 5
        prefix = {"en": "", "fr": "/fr"}
        for lang, pre in prefix.items():
            assert pre + CASE_F429 in client.get(pre + GUIDE_NO_BOARD).text
            assert pre + GUIDE_NO_BOARD in client.get(pre + CASE_F429).text
            assert pre + GUIDE_NO_BOARD in client.get(pre + "/").text
        sitemap = client.get("/sitemap.xml").text
        assert f"https://cloudhil.com{GUIDE_NO_BOARD}" in sitemap
        assert f"https://cloudhil.com/fr{GUIDE_NO_BOARD}" in sitemap
        assert GUIDE_NO_BOARD in client.get("/llms.txt").text
        assert "Allow: /guides/" in client.get("/robots.txt").text


def test_guide_for_claude_code_both_languages():
    store.init()
    guide, source = "/guides/test-firmware-with-claude-code", "/static/cases/crc-zlib/crc.c"
    with TestClient(app, base_url="https://cloudhil.com") as client:
        for pre, lang in (("", "en"), ("/fr", "fr")):
            r = client.get(pre + guide)
            assert r.status_code == 200, pre
            for said in ("0a03ff76043391c8", "0x5d1c4ee3 cycles=15375", "0x5d1c4ee3 cycles=258061", source,
                         "1c3ad79b9c9a41ea", "0xf528115a cycles=14347", "0x5d1c4ee3 cycles=225292",
                         "Test it on a real board on cloudhil.tech."):
                assert said in r.text, (pre, said)
            types = {n["@type"]: n for n in _ld(r.text)}
            assert types["TechArticle"]["inLanguage"] == lang and len(types["FAQPage"]["mainEntity"]) == 5
            assert "@@" not in r.text and "voucher" not in r.text.lower()
            for page in ("/", GUIDE_NO_BOARD):
                assert pre + guide in client.get(pre + page).text, (pre, page)
            assert f"https://cloudhil.com{pre}{guide}" in client.get("/sitemap.xml").text
        assert guide in client.get("/llms.txt").text
        # the figures of the page are those of this source: same buffer, same expected value
        code = client.get(source).text
        assert "0x5d1c4ee3u" in code and "i*31+7" in code


def test_guide_on_the_fpu_both_languages():
    store.init()
    guide = "/guides/stm32-fpu-slow-floating-point"
    with TestClient(app, base_url="https://cloudhil.com") as client:
        for pre, lang, figure in (("", "en", "189,766"), ("/fr", "fr", "189 766")):
            r = client.get(pre + guide)
            assert r.status_code == 200, pre
            for said in (figure, "-mfloat-abi=hard -mfpu=auto", "-Wdouble-promotion", "0xE000ED88", "/static/cases/fpu/fpu.c"):
                assert said in r.text, (pre, said)
            assert "× 0" not in r.text and "voucher" not in r.text.lower()
            types = {n["@type"]: n for n in _ld(r.text)}
            assert types["TechArticle"]["inLanguage"] == lang and len(types["FAQPage"]["mainEntity"]) == 5
            assert pre + guide in client.get(pre + "/").text
            assert f"https://cloudhil.com{pre}{guide}" in client.get("/sitemap.xml").text
        assert guide in client.get("/llms.txt").text
        assert "0.5f" in client.get("/static/cases/fpu/fpu.c").text and "Reset_Handler" in client.get("/static/cases/fpu/hello.h").text
