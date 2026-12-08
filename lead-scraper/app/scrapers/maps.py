"""Google Maps place scraper.

Extracts name, address, phone, website, rating, review count and category
from a single Maps place URL.

Hardening:
  - maps.app.goo.gl short links resolved before opening the browser
  - navigation retried with backoff (goto_with_retries)
  - waits for the heading to render instead of a blind fixed sleep
  - whole scrape retried once on a fresh stealth context if nothing matched

SELECTORS LAST VERIFIED: 2026-07-04
"""
from __future__ import annotations

import asyncio
import random
import re
from typing import Any

from pydantic import BaseModel

from app.scrapers.browser import goto_with_retries, human_pause, new_page
from app.utils.log import logger
from app.utils.url import resolve_short_link

LAST_VERIFIED = "2026-07-04"

SEL_NAME = 'h1.DUwDvf, h1[class*="fontHeadlineLarge"], h1'
SEL_WEBSITE = (
    'a[data-item-id="authority"], '
    'a[aria-label*="website" i], '
    'a[data-tooltip="Open website"]'
)
SEL_PHONE = (
    'button[data-item-id^="phone:tel:"] div.fontBodyMedium, '
    'button[aria-label*="phone" i] div.fontBodyMedium'
)
SEL_ADDRESS = (
    'button[data-item-id="address"] div.fontBodyMedium, '
    'button[aria-label*="address" i] div.fontBodyMedium'
)
SEL_RATING = 'div.F7nice span[aria-hidden="true"], span.ceNzKf'
SEL_REVIEWS = 'div.F7nice span[aria-label*="review" i], button[aria-label*="review" i]'
SEL_CATEGORY = 'button[jsaction*="category"], button.DkEaL'

LOAD_TIMEOUT_MS = 35_000
HEADING_TIMEOUT_MS = 15_000
RETRY_WAIT_SEC = (7.0, 10.0)

RATING_RE = re.compile(r"(\d(?:[.,]\d))")
REVIEWS_RE = re.compile(r"([\d,.\s]+)")


class MapsScrapeError(RuntimeError):
    """Raised by older call sites when Maps scraping cannot complete."""


class MapsResult(BaseModel):
    business_name: str | None = None
    name: str | None = None
    address: str | None = None
    phone: str | None = None
    website: str | None = None
    rating: float | None = None
    review_count: int | None = None
    category: str | None = None
    loaded: bool = True  # False when Maps refused or never answered
    note: str | None = None  # explanation when fields are missing

    def has_any(self) -> bool:
        return any([self.business_name, self.address, self.phone, self.website])


async def _text(page: Any, selector: str) -> str | None:
    try:
        el = await page.query_selector(selector)
        if el:
            txt = (await el.inner_text()).strip()
            return txt or None
    except Exception:
        pass
    return None


async def _attr(page: Any, selector: str, attr: str) -> str | None:
    try:
        el = await page.query_selector(selector)
        if el:
            val = await el.get_attribute(attr)
            if val:
                val = val.strip()
                return val or None
    except Exception:
        pass
    return None


async def _phone_from_aria(page: Any) -> str | None:
    try:
        el = await page.query_selector('button[data-item-id^="phone:tel:"]')
        if not el:
            return None
        aria = (await el.get_attribute("aria-label")) or ""
        m = re.search(r"[+\d][\d\s().\-+]{5,}", aria)
        if m:
            return m.group(0).strip()
    except Exception:
        pass
    return None


async def _rating(page: Any) -> float | None:
    for source in (
        await _text(page, SEL_RATING),
        await _attr(page, 'span[role="img"][aria-label*="star" i]', "aria-label"),
    ):
        if not source:
            continue
        m = RATING_RE.search(source)
        if m:
            try:
                value = float(m.group(1).replace(",", "."))
            except ValueError:
                continue
            if 0 <= value <= 5:
                return value
    return None


async def _review_count(page: Any) -> int | None:
    for source in (
        await _attr(page, SEL_REVIEWS, "aria-label"),
        await _text(page, SEL_REVIEWS),
    ):
        if not source:
            continue
        m = REVIEWS_RE.search(source.replace("(", " ").replace(")", " "))
        if m:
            digits = re.sub(r"\D", "", m.group(1))
            if digits:
                return int(digits)
    return None


async def _dismiss_consent(page: Any) -> None:
    """Click through Google's EU/US consent dialog if it appears."""
    for sel in [
        'button[aria-label*="Accept all" i]',
        'button[aria-label*="Reject all" i]',
        'button:has-text("Accept all")',
        'button:has-text("I agree")',
        'form[action*="consent"] button',
    ]:
        try:
            el = await page.query_selector(sel)
            if el:
                await el.click(timeout=2000)
                await asyncio.sleep(2.0)
                return
        except Exception:
            continue


async def _resolve_url(url: str) -> str:
    try:
        return await resolve_short_link(url)
    except Exception as e:
        logger.warning("maps_short_link_failed", url=url, error=str(e)[:160])
        return url


async def _scrape_once(url: str) -> MapsResult:
    log = logger.bind(url=url, scraper="maps")
    try:
        ctx, page = await new_page()
    except Exception as e:
        log.error("maps_browser_launch_failed", error=str(e))
        return MapsResult(note=f"browser launch failed: {e}"[:240])

    try:
        if not await goto_with_retries(page, url, timeout_ms=LOAD_TIMEOUT_MS, retries=1):
            return MapsResult(loaded=False, note="page did not load after retries")

        await _dismiss_consent(page)

        # Wait for the place heading to actually render — much faster than a
        # fixed sleep when Maps is quick, more reliable when it's slow.
        heading_ok = True
        try:
            await page.wait_for_selector(SEL_NAME, timeout=HEADING_TIMEOUT_MS)
        except Exception:
            heading_ok = False
        await human_pause(0.8, 1.8)

        if not heading_ok:
            # Details panel sometimes needs a nudge on slow loads.
            try:
                await page.mouse.wheel(0, 400)
            except Exception:
                pass
            await asyncio.sleep(2.0)

        name = await _text(page, SEL_NAME)
        address = await _text(page, SEL_ADDRESS)
        phone = await _text(page, SEL_PHONE)
        if not phone:
            phone = await _phone_from_aria(page)
        website = await _attr(page, SEL_WEBSITE, "href")
        if website and "google.com/url" in website:
            website = None

        result = MapsResult(
            business_name=name,
            address=address,
            phone=phone,
            website=website,
            rating=await _rating(page),
            review_count=await _review_count(page),
            category=await _text(page, SEL_CATEGORY),
        )
        if not result.has_any():
            result.note = "no fields matched — selectors may be stale or page blocked"
        log.info("maps_done", got=result.model_dump(exclude_none=True))
        return result
    finally:
        try:
            await ctx.close()
        except Exception:
            pass


async def scrape_maps(url: str) -> MapsResult:
    """Open a Maps place URL and return the structured fields.

    Never raises — on failure returns an empty MapsResult with `note` set.
    Retries once on a fresh context (new fingerprint) if nothing was extracted.
    """
    url = await _resolve_url(url)
    result = await _scrape_once(url)
    if not result.has_any():
        logger.info("maps_retry_fresh_context", url=url)
        await asyncio.sleep(random.uniform(*RETRY_WAIT_SEC))
        retry = await _scrape_once(url)
        if retry.has_any():
            return retry
        retry.note = retry.note or result.note
        return retry
    return result


async def scrape_maps_many(urls: list[str], delay_sec: float = 5.0) -> list[MapsResult]:
    import random

    out: list[MapsResult] = []
    for i, url in enumerate(urls):
        out.append(await scrape_maps(url))
        if i < len(urls) - 1:
            await asyncio.sleep(delay_sec + random.uniform(0, delay_sec))
    return out
