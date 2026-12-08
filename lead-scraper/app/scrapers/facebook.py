"""Facebook page finder. Given a business website, return the first FB profile URL."""
from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, Field

from app.scrapers.browser import goto_with_retries, human_scroll, new_page
from app.scrapers.email import EMAIL_RE, PHONE_TEXT_RE, clean_email, clean_phone
from app.utils.log import logger
from app.utils.url import ensure_scheme, is_facebook_url

FB_HREF_RE = re.compile(r"facebook\.com", re.I)
FB_FULL_RE = re.compile(r'https?://(?:www\.)?facebook\.com/[^\s\'"<>]+', re.I)

JUNK_PATHS = ("sharer", "dialog", "plugins", "tr?id", "/tr/", "share.php")
LOAD_TIMEOUT_MS = 30_000


def _clean(url: str) -> str | None:
    if not url:
        return None
    url = url.split("#", 1)[0].strip()
    parsed = urlsplit(url)
    path = parsed.path.strip("/").lower()
    if path in {"profile.php", "plugins"}:
        return None
    url = url.split("?", 1)[0].rstrip("/")
    if any(j in url for j in JUNK_PATHS):
        return None
    if url.endswith("facebook.com") or url.endswith("facebook.com/"):
        return None
    return url


async def find_facebook(url: str) -> str | None:
    """Open a website and return the first Facebook profile URL found. Never raises."""
    url = ensure_scheme(url)
    log = logger.bind(url=url, scraper="facebook")
    try:
        ctx, page = await new_page(block_resources=True)
    except Exception as e:
        log.error("fb_browser_launch_failed", error=str(e))
        return None

    try:
        if not await goto_with_retries(page, url, timeout_ms=LOAD_TIMEOUT_MS):
            log.warning("fb_goto_failed")
            return None

        await asyncio.sleep(1.5)
        await human_scroll(page, steps=3)

        try:
            hrefs = await page.eval_on_selector_all(
                "a[href]", "els => els.map(e => e.getAttribute('href'))"
            )
        except Exception:
            hrefs = []

        for h in hrefs or []:
            if not h or not FB_HREF_RE.search(h):
                continue
            cleaned = _clean(h)
            if cleaned:
                log.info("fb_found", fb=cleaned)
                return cleaned

        try:
            html = await page.content()
        except Exception:
            html = ""
        for m in FB_FULL_RE.findall(html or ""):
            cleaned = _clean(m)
            if cleaned:
                log.info("fb_found", fb=cleaned)
                return cleaned

        log.info("fb_missing")
        return None
    finally:
        try:
            await ctx.close()
        except Exception:
            pass


# ---- public Facebook page -> contact details ---------------------------------

ABOUT_TAB = "about_contact_and_basic_info"
# Everything after these lines is posts, comments or the login form. Reading on
# would pick up the emails of people who commented.
ABOUT_END_RE = re.compile(r"^(?:Privacy|See more on Facebook|See more from .*)\s*$", re.M)
SOCIAL_HOSTS = ("instagram.com", "twitter.com", "x.com", "tiktok.com", "youtube.com", "linkedin.com")


class FacebookPage(BaseModel):
    name: str | None = None
    emails: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)
    website: str | None = None


def about_url(url: str) -> str:
    """Contact-info tab for a page URL. Numeric /p/ and /pages/ URLs have no tab path."""
    parsed = urlsplit(ensure_scheme(url))
    parts = [p for p in parsed.path.split("/") if p]
    base = "https://www.facebook.com"
    if not parts:
        return base
    if parts[0] == "profile.php":
        page_id = parse_qs(parsed.query).get("id", [""])[0]
        return f"{base}/profile.php?id={page_id}&sk={ABOUT_TAB}"
    if parts[0] in ("p", "pages", "people"):
        return f"{base}/{'/'.join(parts)}"
    return f"{base}/{parts[0]}/{ABOUT_TAB}"


def parse_about(text: str) -> tuple[list[str], list[str]]:
    """(emails, phones) from the visible text of a page's intro / contact section."""
    text = ABOUT_END_RE.split(text, maxsplit=1)[0]
    emails = [clean_email(m) for m in EMAIL_RE.findall(text)]
    phones = [clean_phone(m) for line in text.splitlines() for m in PHONE_TEXT_RE.findall(line)]
    return (
        list(dict.fromkeys(e for e in emails if e)),
        list(dict.fromkeys(p for p in phones if p)),
    )


async def _outbound_website(page) -> str | None:
    """First non-social site the page links to (Facebook wraps these in l.php?u=)."""
    hrefs = await page.eval_on_selector_all(
        "a[href*='l.facebook.com/l.php']", "els => els.map(e => e.href)"
    )
    for href in hrefs or []:
        target = parse_qs(urlsplit(href).query).get("u", [""])[0]
        host = (urlsplit(target).hostname or "").removeprefix("www.")
        if host and host not in SOCIAL_HOSTS and not is_facebook_url(target):
            return target.split("?fbclid=")[0].split("&fbclid=")[0]
    return None


async def scrape_facebook_page(url: str) -> FacebookPage:
    """Contact details a Facebook page shows to logged-out visitors. Never raises.

    Never signs in: a page behind the login wall just comes back empty.
    """
    log = logger.bind(url=url, scraper="facebook_page")
    result = FacebookPage()
    ctx = None
    try:
        ctx, page = await new_page(block_resources=True)
        if not await goto_with_retries(page, about_url(url), timeout_ms=LOAD_TIMEOUT_MS, retries=1):
            return result
        for _ in range(4):  # contact section renders client-side
            await asyncio.sleep(1.5)
            result.emails, result.phones = parse_about(await page.inner_text("body"))
            if result.emails:
                break
        og = page.locator("meta[property='og:title']")
        if await og.count():
            result.name = (await og.first.get_attribute("content") or "").split(" | ")[0].strip() or None
        result.website = await _outbound_website(page)
    except Exception as e:
        log.warning("fb_page_failed", error=str(e)[:160])
    finally:
        if ctx is not None:
            try:
                await ctx.close()
            except Exception:
                pass
    log.info("fb_page_done", emails=len(result.emails))
    return result
