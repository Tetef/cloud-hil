"""Sentences that had drifted from what the service does, found by reading every English page on 2026-12-09."""
import os
import re
import tempfile
from pathlib import Path

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-wording-"))

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from cloudhil import app as appmod, siteconf, store  # noqa: E402
from cloudhil.app import _hits, app  # noqa: E402
from cloudhil.boards import BOARDS  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def client():
    store.init()
    _hits.clear()
    with TestClient(app, base_url="https://cloudhil.com") as c:
        yield c
    _hits.clear()


def test_no_key_and_no_voucher_in_the_guide_and_the_case(client):
    for path in ("/guides/test-stm32-firmware-without-a-board", "/fr/guides/test-stm32-firmware-without-a-board"):
        page = client.get(path).text
        assert "agent key" not in page and "clé d'agent" not in page, path
    for path in ("/cases/stm32f429-crc32-fir", "/fr/cases/stm32f429-crc32-fir"):
        prose = client.get(path).text.replace("checks_and_voucher_s", "")       # a field name of the real answer
        assert "voucher" not in prose.lower() and " bon " not in prose, path


def test_the_only_flash_limit_is_hourly(client):
    for path in ("/quickstart", "/fr/quickstart"):
        page = client.get(path).text
        assert "daily limit" not in page and "limite du jour" not in page, path
    assert "hourly limit" in client.get("/quickstart").text
    for name in ("install.md", "AGENTS.md", "SKILL.md"):
        assert "daily limit" not in (REPO / name).read_text(encoding="utf-8"), name


def test_the_job_example_shows_a_status_the_service_gives():
    assert appmod._JOB_EXAMPLE["status"] in ("ok", "error")


def test_the_board_is_named_as_its_maker_names_it():
    assert BOARDS["lpc55569-evk"]["name"] == "NXP LPCXpresso55S69"            # the id keeps its spelling: callers use it
    for name in ("install.md", "AGENTS.md", "SKILL.md", "README.md"):
        assert "LPCXpresso55569" not in (REPO / name).read_text(encoding="utf-8"), name


def test_the_site_name_is_also_replaced_inside_an_encoded_address():
    saved = (siteconf.canonical(), list(siteconf._aliases))
    siteconf.set_site("https://cloudhil.tech", ["https://cloudhil.com"])
    try:
        link = "https://claude.ai/customize/connectors?connectorUrl=https%3A%2F%2Fcloudhil.com%2Fmcp and https://cloudhil.com/mcp"
        out = siteconf.sub(link)
        assert "cloudhil.com" not in out
        assert "connectorUrl=https%3A%2F%2Fcloudhil.tech%2Fmcp" in out and "https://cloudhil.tech/mcp" in out
    finally:
        siteconf.set_site(*saved)
    # install.md does carry the name in that form (the public copy of the repository has it already replaced)
    assert re.search(r"connectorUrl=https%3A%2F%2Fcloudhil\.(com|tech)%2Fmcp", (REPO / "install.md").read_text(encoding="utf-8"))
