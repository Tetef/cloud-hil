"""The API page is written from the schema the service serves: it cannot drift from the routes."""
import os
import re
import tempfile

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-api-"))

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from cloudhil import store  # noqa: E402
from cloudhil.app import _hits, app  # noqa: E402


@pytest.fixture
def client():
    store.init()
    _hits.clear()
    with TestClient(app, base_url="https://cloudhil.com") as c:
        yield c
    _hits.clear()


def _api_ops(client):
    paths = client.get("/openapi.json").json()["paths"]
    return [(m.upper(), p, op) for p, item in paths.items() if p.startswith("/api/v1/") for m, op in item.items()]


def test_every_route_of_the_schema_is_on_the_page(client):
    page = client.get("/api")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    html = page.text
    ops = _api_ops(client)
    assert len(ops) >= 12
    for method, path, op in ops:
        assert f"<code>{method} {path}</code>" in html, (method, path)
        # each route says what it does in its own words, not the name of its function
        assert op.get("description"), path
        assert op["summary"] in html.replace("&#39;", "'"), path
    ids = re.findall(r'<h3 class="op" id="([^"]+)"', html)
    assert len(ids) == len(set(ids)) == len(ops)
    for anchor in re.findall(r'<a href="#([^"]+)"', html):
        assert anchor in ids, anchor
    # the flash route first, with its fields and an example answer
    assert ids[0] == "post-api-v1-jobs-flash"
    for field in ("board", "firmware", "source", "optimize", "fpu", "uart_seconds", "session", "caches", "authorization"):
        assert f"<td><code>{field}</code></td>" in html, field
    assert "Example answer 200" in html and "&#34;verdict&#34;: &#34;pass&#34;" in html
    assert "No account and no key" in html and "/openapi.json" in html


def test_what_the_page_does_not_say(client):
    for path in ("/api", "/fr/api"):
        html = client.get(path).text
        # outside the example answers, which are what the service really sends (a timing key keeps an old name)
        said = re.sub(r"<pre>.*?</pre>", "", html, flags=re.S)
        for gone in ("voucher", "Voucher", "Swagger", "Successful Response", "Validation Error", "<code>csrf</code>", "/admin"):
            assert gone not in said, (path, gone)
        assert "style=" not in html and "<script>" not in html     # the content policy allows neither


def test_french_page_and_links(client):
    fr = client.get("/fr/api")
    assert fr.status_code == 200 and "Ni compte ni clé" in fr.text and "Les routes" in fr.text
    assert 'hreflang="fr" href="https://cloudhil.com/fr/api"' in fr.text
    home, home_fr = client.get("/").text, client.get("/fr/").text
    assert '<li><a href="/api">API</a></li>' in home and '<li><a href="/fr/api">API</a></li>' in home_fr
    for page in (home, home_fr, client.get("/quickstart").text, client.get("/fr/quickstart").text):
        assert 'href="/docs"' not in page
    assert "https://cloudhil.com/api</loc>" in client.get("/sitemap.xml").text
    assert "https://cloudhil.com/fr/api</loc>" in client.get("/sitemap.xml").text


def test_menu_after_the_change_of_2026_12_09(client):
    """No "First flash" button; "Quick start" is "Manual flash"; the terminal block is for agents only."""
    for path, label in (("/", "Manual flash"), ("/fr/", "Flash manuel")):
        html = client.get(path).text
        nav = html.split('<header class="nav">')[1].split("</header>")[0]
        assert label in nav and "btn" not in nav
        for gone in ("First flash", "Premier flash", "Quick start", "Démarrage rapide"):
            assert gone not in html, (path, gone)
        hero = html.split('<section class="hero">')[1].split("</section>")[0]
        agents_only = hero.split('<div data-aud="agents" hidden>')[-1]
        assert hero.count("claude mcp add") == 1 and "claude mcp add" in agents_only
        humans = hero.split('<div data-aud="humans">')[1].split('<div data-aud="agents" hidden>')[0]
        assert 'class="track"' in humans and "claude mcp add" not in humans


def test_the_legal_notice_link_of_the_footer_leads_to_a_page_that_exists(client):
    """The earlier address (tinab.com/mentions-legales/) answered 404 since the site moved to .tech."""
    for path, target in (("/", "https://tinab.tech/legal/mentions"), ("/fr/", "https://tinab.tech/fr/legal/mentions"),
                         ("/api", "https://tinab.tech/legal/mentions"), ("/quickstart", "https://tinab.tech/legal/mentions")):
        page = client.get(path).text
        assert "mentions-legales" not in page, path
        assert f'<a href="{target}">' in page, path


BROWSER = {"accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


def test_a_dead_address_shows_a_page_to_a_person(client):
    en = client.get("/boards", headers=BROWSER)
    assert en.status_code == 404 and en.headers["content-type"].startswith("text/html")
    assert "Nothing at this address" in en.text and 'href="/quickstart"' in en.text and 'href="/api"' in en.text
    fr = client.get("/fr/cartes.html", headers=BROWSER)
    assert fr.status_code == 404 and "Rien à cette adresse" in fr.text and 'href="/fr/quickstart"' in fr.text
    for gone in ("Pay With Prompt", "voucher", "Quick start", "First flash"):
        assert gone not in en.text, gone


def test_programs_keep_the_json_answer_on_a_dead_address(client):
    assert client.get("/boards").json() == {"detail": "Not Found"}              # no HTML asked: as before
    for path in ("/api/v1/no-such-route", "/.well-known/nothing", "/logo.png", "/notes.md", "/fr/notes.md"):
        r = client.get(path, headers=BROWSER)                                      # API and file addresses: as before
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, path
    assert not client.get("/mcp/nothing", headers=BROWSER).headers.get("content-type", "").startswith("text/html")
    assert client.post("/boards", headers=BROWSER).json() == {"detail": "Not Found"}
