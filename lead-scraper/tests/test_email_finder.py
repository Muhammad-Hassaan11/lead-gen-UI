"""Email Finder: website and/or Google Maps URLs -> public emails.

Pipeline tests fake the network boundary; crawler tests drive real headless
Chromium against a throwaway local HTTP server.
"""
from __future__ import annotations

import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app import pipeline
from app.config import settings
from app.main import app
from app.scrapers import email as email_scraper
from app.scrapers.browser import manager
from app.scrapers.email import clean_email
from app.scrapers.facebook import FacebookPage, about_url, parse_about
from app.scrapers.maps import MapsResult
from app.utils.url import is_facebook_url, is_maps_url

MAPS = "https://www.google.com/maps/place/Acme"
SITE = "https://acme.co"


@pytest.fixture
def scrapers(monkeypatch):
    """Fake network boundary. Mutate the dict to change what is 'online'."""
    world = {
        "maps": MapsResult(business_name="Acme", address="1 Rd", phone="+1 111", website=SITE),
        "contacts": (["hi@acme.co"], ["+1 222"]),
        "crawled": [],
        "mapped": [],
    }

    async def fake_maps(url):
        world["mapped"].append(url)
        if isinstance(world["maps"], Exception):
            raise world["maps"]
        return world["maps"]

    async def fake_contacts(url):
        world["crawled"].append(url)
        return world["contacts"]

    world["fb_link"] = None
    world["fb_page"] = FacebookPage()
    world["fb_visited"] = []

    async def fake_find_fb(url):
        return world["fb_link"]

    async def fake_fb_page(url):
        world["fb_visited"].append(url)
        return world["fb_page"]

    monkeypatch.setattr(pipeline, "find_facebook", fake_find_fb)
    monkeypatch.setattr(pipeline, "scrape_facebook_page", fake_fb_page)
    monkeypatch.setattr(pipeline, "scrape_maps", fake_maps)
    monkeypatch.setattr(pipeline, "scrape_contacts", fake_contacts)
    monkeypatch.setattr(settings, "maps_min_delay_sec", 0)
    monkeypatch.setattr(settings, "maps_max_delay_sec", 0)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    return world


def run(urls):
    client = TestClient(app)
    r = client.post("/api/scrape/email", json={"urls": urls})
    assert r.status_code == 200, r.text
    return client.get(f"/api/jobs/{r.json()['job_id']}").json()


def test_maps_url_is_resolved_to_website_then_crawled(scrapers):
    job = run([MAPS])
    lead = job["leads"][0]
    assert scrapers["crawled"] == [SITE]
    assert lead["emails"] == ["hi@acme.co"]
    assert lead["business_name"] == "Acme"
    assert lead["website"] == SITE
    assert lead["phone"] == "+1 111"  # Maps phone wins over the site's
    assert lead["status"] == "done"


def test_website_url_never_touches_maps(scrapers):
    lead = run(["acme.co"])["leads"][0]
    assert scrapers["mapped"] == []
    assert lead["emails"] == ["hi@acme.co"]
    assert lead["website"] == SITE


def test_mixed_batch(scrapers):
    job = run([MAPS, "https://other.co"])
    assert sorted(scrapers["crawled"]) == [SITE, "https://other.co"]
    assert job["done"] == 2 and job["status"] == "done"


def test_schemeless_maps_url_is_given_a_scheme(scrapers):
    run(["maps.app.goo.gl/abc"])
    assert scrapers["mapped"] == ["https://maps.app.goo.gl/abc"]


def test_maps_listing_without_website_is_partial(scrapers):
    scrapers["maps"] = MapsResult(business_name="Acme")
    lead = run([MAPS])["leads"][0]
    assert scrapers["crawled"] == []
    assert lead["status"] == "partial"
    assert "no website" in lead["error"]


def test_phone_without_email_is_partial(scrapers):
    scrapers["contacts"] = ([], ["+1 222"])
    lead = run([SITE])["leads"][0]
    assert lead["status"] == "partial"
    assert "no public email" in lead["error"]


def test_maps_failure_does_not_sink_the_batch(scrapers):
    scrapers["maps"] = RuntimeError("blocked")
    job = run([MAPS, SITE])
    assert [l["status"] for l in job["leads"]] == ["failed", "done"]
    assert job["status"] == "done"


def upload(body):
    return TestClient(app).post(
        "/api/scrape/email-csv", files={"file": ("x.csv", body.encode(), "text/csv")}
    )


def test_csv_accepts_either_column_falling_back_per_row(scrapers):
    # Row 1 has a website (no need for Maps), row 2 only Maps, row 3 neither.
    r = upload(f"maps_url,website_url\n{MAPS}1,{SITE}\n{MAPS}2,\n,\n")
    assert r.status_code == 200, r.text
    job = TestClient(app).get(f"/api/jobs/{r.json()['job_id']}").json()
    assert [l["source_url"] for l in job["leads"]] == [SITE, MAPS + "2"]


def test_csv_without_url_column_is_rejected(scrapers):
    assert upload("name\nfoo\n").status_code == 400


def test_csv_over_200_urls_is_rejected(scrapers):
    assert upload("url\n" + "".join(f"https://s{i}.co\n" for i in range(201))).status_code == 400


@pytest.mark.parametrize("url,expected", [
    ("https://maps.google.com/?cid=123", True),
    ("https://www.google.com/search?q=x", False),
    ("https://notgoogle.com/maps", False),
])
def test_is_maps_url(url, expected):
    assert is_maps_url(url) is expected


@pytest.mark.parametrize("raw,expected", [
    ("me@latest.com", "me@latest.com"),   # contains, but is not, test.com
    ("x@test.com", None),
    ("x@sub.sentry.io", None),
    ("%20me@acme.co", "me@acme.co"),
    ("%3Cinfo@acme.co", "info@acme.co"),
    ("us@5.30pm", None),
])
def test_clean_email(raw, expected):
    assert clean_email(raw) == expected


# ---- real-browser crawl -----------------------------------------------------

def cfencode(s, key=0x2A):
    return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in s)


def crawl(pages, monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            html = pages.get(self.path)
            self.send_response(200 if html else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(f"<html><body>{html or 'nope'}</body></html>".encode())

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    async def go():
        try:
            return await email_scraper.scrape_contacts(f"http://127.0.0.1:{server.server_port}/")
        finally:
            await manager.shutdown()

    try:
        return asyncio.run(go())
    finally:
        server.shutdown()
        server.server_close()


def test_crawl_follows_contact_page_even_when_homepage_has_phone(monkeypatch):
    emails, phones = crawl({
        "/": '<a href="tel:+12125550123">call</a><a href="/about">a</a><a href="/contact">c</a>',
        "/about": "nothing",
        "/contact": '<a href="mailto:hi@acme.co?subject=x">mail</a>',
    }, monkeypatch)
    assert emails == ["hi@acme.co"]
    assert phones


def test_crawl_tries_common_contact_path_when_not_linked(monkeypatch):
    emails, _ = crawl({"/": "hello", "/contact": "hi@acme.co"}, monkeypatch)
    assert emails == ["hi@acme.co"]


def test_crawl_stays_on_the_business_site(monkeypatch):
    visited = []
    real = email_scraper.goto_with_retries

    async def spy(page, url, **kw):
        visited.append(url)
        return await real(page, url, **kw)

    monkeypatch.setattr(email_scraper, "goto_with_retries", spy)
    crawl({"/": '<a href="http://localhost:9/contact">x</a>'}, monkeypatch)
    assert not any("localhost" in u for u in visited)


def test_crawl_decodes_obfuscated_emails(monkeypatch):
    emails, _ = crawl({"/": (
        f'<span class="__cf_email__" data-cfemail="{cfencode("cf@acme.co")}">[x]</span>'
        "<p>sales [at] acme [dot] co</p><p>meet us at acme.org today</p>"
    )}, monkeypatch)
    assert emails == ["cf@acme.co", "sales@acme.co"]


def test_crawl_ignores_prose_and_numeric_ids(monkeypatch):
    emails, phones = crawl({"/": (
        "<p>meet us (at) 5.30pm</p><script>var id = 2147483647;</script>"
        '<script type="application/ld+json">{"telephone": "+1 212-555-0123"}</script>'
    )}, monkeypatch)
    assert emails == []
    assert phones == ["+1 212-555-0123"]


def test_crawl_follows_query_string_contact_link(monkeypatch):
    emails, _ = crawl({
        "/": '<a href="/index.php?page=contact">c</a>',
        "/index.php?page=contact": "hi@acme.co",
    }, monkeypatch)
    assert emails == ["hi@acme.co"]


def test_deobfuscation_is_linear_on_long_runs():
    start = time.perf_counter()
    email_scraper.deobfuscate_emails("x" * 50_000)
    assert time.perf_counter() - start < 1


def test_waiting_maps_lookups_do_not_block_websites(scrapers, monkeypatch):
    order = []

    async def slow_maps(url):
        await asyncio.sleep(0.05)
        order.append("maps")
        return scrapers["maps"]

    async def contacts(url):
        order.append(url)
        return ["a@b.co"], []

    monkeypatch.setattr(pipeline, "scrape_maps", slow_maps)
    monkeypatch.setattr(pipeline, "scrape_contacts", contacts)
    run([f"{MAPS}{i}" for i in range(8)] + ["https://other.co"])
    assert order[0] == "https://other.co"


# ---- Facebook ---------------------------------------------------------------

FB = "https://www.facebook.com/acme"
ABOUT = """Log in
Acme
Contact info
+1 212-555-0123
Mobile
hi@acme.co
Email address
Privacy
 
Some Commenter: write me stranger@gmail.com
"""


def test_site_without_email_falls_back_to_its_facebook_page(scrapers):
    scrapers["contacts"] = ([], [])
    scrapers["fb_link"] = FB
    scrapers["fb_page"] = FacebookPage(name="Acme", emails=["fb@acme.co"], phones=["+1 333"])
    lead = run([SITE])["leads"][0]
    assert lead["emails"] == ["fb@acme.co"]
    assert lead["facebook"] == FB
    assert (lead["phone"], lead["business_name"]) == ("+1 333", "Acme")
    assert lead["status"] == "done"


def test_facebook_is_not_visited_when_site_has_email(scrapers):
    scrapers["fb_link"] = FB
    run([SITE])
    assert scrapers["fb_visited"] == []


def test_facebook_url_can_be_pasted_directly(scrapers):
    scrapers["fb_page"] = FacebookPage(name="Acme", emails=["fb@acme.co"], website=SITE)
    lead = run([FB])["leads"][0]
    assert lead["emails"] == ["fb@acme.co"]
    assert lead["website"] == SITE
    assert scrapers["crawled"] == []


def test_facebook_url_without_email_crawls_the_linked_website(scrapers):
    scrapers["fb_page"] = FacebookPage(name="Acme", website=SITE)
    assert run([FB])["leads"][0]["emails"] == ["hi@acme.co"]
    assert scrapers["fb_visited"] == [FB]


def test_maps_listing_whose_website_is_facebook(scrapers):
    scrapers["maps"] = MapsResult(business_name="Acme", website=FB)
    scrapers["fb_page"] = FacebookPage(name="FB name", emails=["fb@acme.co"])
    lead = run([MAPS])["leads"][0]
    assert scrapers["crawled"] == []
    assert lead["emails"] == ["fb@acme.co"]
    assert lead["business_name"] == "Acme"


def test_csv_accepts_facebook_column(scrapers):
    assert upload("facebook_url" + chr(10) + FB).status_code == 200


def test_parse_about_ignores_commenters():
    emails, phones = parse_about(ABOUT)
    assert emails == ["hi@acme.co"]
    assert phones == ["+1 212-555-0123"]


@pytest.mark.parametrize("url,expected", [
    ("https://m.facebook.com/acme/?ref=x", "https://www.facebook.com/acme/about_contact_and_basic_info"),
    ("https://fb.com/acme/posts/123", "https://www.facebook.com/acme/about_contact_and_basic_info"),
    ("https://www.facebook.com/profile.php?id=12&x=1",
     "https://www.facebook.com/profile.php?id=12&sk=about_contact_and_basic_info"),
    ("https://www.facebook.com/p/Acme-12/", "https://www.facebook.com/p/Acme-12"),
])
def test_about_url(url, expected):
    assert about_url(url) == expected


@pytest.mark.parametrize("url,expected", [
    (FB, True), ("https://fb.com/x", True), ("https://notfacebook.com/x", False),
])
def test_is_facebook_url(url, expected):
    assert is_facebook_url(url) is expected
