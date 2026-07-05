"""Shared Playwright lifecycle + hardened context factory.

One Browser per process. Every context gets:
  - a rotated, internally-consistent user agent + viewport + timezone
  - stealth patches (playwright-stealth when installed, built-in JS otherwise)
  - optional resource blocking (images/media/fonts) for fast text crawls

Navigation goes through goto_with_retries() — exponential backoff with jitter,
falling back from "domcontentloaded" to "commit" so slow sites still yield HTML.
"""
from __future__ import annotations

import asyncio
import random
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from app.config import settings
from app.utils.log import logger

try:  # optional dependency — the built-in stealth script covers the basics
    from playwright_stealth import Stealth as _Stealth
except ImportError:
    _Stealth = None

# UA / viewport / platform kept consistent per profile so fingerprints line up.
PROFILES: list[dict[str, Any]] = [
    {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "platform": "Win32", "viewport": {"width": 1920, "height": 1080},
    },
    {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "platform": "Win32", "viewport": {"width": 1366, "height": 768},
    },
    {
        "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "platform": "MacIntel", "viewport": {"width": 1440, "height": 900},
    },
    {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
        "platform": "Win32", "viewport": {"width": 1536, "height": 864},
    },
    {
        "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "platform": "MacIntel", "viewport": {"width": 1680, "height": 1050},
    },
]

TIMEZONES = ["America/New_York", "America/Chicago", "America/Los_Angeles", "America/Denver"]

BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}

# Fallback stealth: hide the automation tells that block most scrapers.
_STEALTH_INIT_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = window.chrome || { runtime: {}, loadTimes: () => ({}), csi: () => ({}) };
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
Object.defineProperty(navigator, 'plugins', {
  get: () => [
    { name: 'PDF Viewer', filename: 'internal-pdf-viewer' },
    { name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer' },
    { name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer' },
  ],
});
const origQuery = window.navigator.permissions && window.navigator.permissions.query;
if (origQuery) {
  window.navigator.permissions.query = (params) =>
    params && params.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : origQuery(params);
}
try {
  const getParameter = WebGLRenderingContext.prototype.getParameter;
  WebGLRenderingContext.prototype.getParameter = function (p) {
    if (p === 37445) return 'Intel Inc.';
    if (p === 37446) return 'Intel Iris OpenGL Engine';
    return getParameter.call(this, p);
  };
} catch (e) {}
"""

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-infobars",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-timer-throttling",
]


class _BrowserManager:
    """Lazy singleton for the Playwright browser."""

    def __init__(self) -> None:
        self._playwright: Any | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> Browser:
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        async with self._lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=settings.headless,
                args=LAUNCH_ARGS,
            )
            return self._browser

    async def new_context(self, block_resources: bool = False) -> BrowserContext:
        browser = await self.get()
        profile = random.choice(PROFILES)
        context = await browser.new_context(
            user_agent=profile["ua"],
            viewport=profile["viewport"],
            locale="en-US",
            timezone_id=random.choice(TIMEZONES),
            color_scheme="light",
            device_scale_factor=1,
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
        )
        await _apply_stealth(context, profile)
        if block_resources:
            await context.route("**/*", _maybe_block_route)
        return context

    async def shutdown(self) -> None:
        try:
            if self._browser is not None:
                await self._browser.close()
        finally:
            if self._playwright is not None:
                await self._playwright.stop()
            self._browser = None
            self._playwright = None


async def _apply_stealth(context: BrowserContext, profile: dict[str, Any]) -> None:
    if _Stealth is not None:
        try:
            await _Stealth(
                navigator_user_agent_override=profile["ua"],
                navigator_platform_override=profile["platform"],
            ).apply_stealth_async(context)
            return
        except Exception as e:
            logger.warning("stealth_lib_failed", error=str(e))
    await context.add_init_script(_STEALTH_INIT_JS)
    await context.add_init_script(
        f"Object.defineProperty(navigator, 'platform', {{ get: () => '{profile['platform']}' }});"
    )


async def _maybe_block_route(route: Any) -> None:
    try:
        if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
            await route.abort()
        else:
            await route.continue_()
    except Exception:
        pass


manager = _BrowserManager()


async def new_page(block_resources: bool = False) -> tuple[BrowserContext, Page]:
    """Return a fresh context + page. Caller is responsible for closing the context.

    Pass block_resources=True for text-extraction crawls (emails, socials) —
    pages load several times faster with images/media/fonts aborted. Leave it
    off for Google Maps, which needs its full UI to render.
    """
    ctx = await manager.new_context(block_resources=block_resources)
    page = await ctx.new_page()
    return ctx, page


async def goto_with_retries(
    page: Page,
    url: str,
    timeout_ms: int = 30_000,
    retries: int = 2,
) -> bool:
    """Navigate with exponential backoff. Returns True once the page loaded.

    First attempts wait for domcontentloaded; the final attempt only waits for
    "commit" so scrapers can still read whatever HTML arrived.
    """
    delay = 1.5
    for attempt in range(retries + 1):
        wait_until = "commit" if attempt == retries else "domcontentloaded"
        try:
            await page.goto(url, wait_until=wait_until, timeout=timeout_ms)
            return True
        except Exception as e:
            logger.warning(
                "goto_retry", url=url, attempt=attempt + 1, wait=wait_until, error=str(e)[:160]
            )
            if attempt == retries:
                return False
            await asyncio.sleep(delay + random.uniform(0, delay / 2))
            delay *= 2
    return False


async def human_pause(min_s: float = 0.4, max_s: float = 1.4) -> None:
    """Short jittered pause between actions so traffic doesn't look scripted."""
    await asyncio.sleep(random.uniform(min_s, max_s))


async def human_scroll(page: Page, steps: int = 4) -> None:
    """Scroll down in randomized increments like a person skimming the page."""
    for _ in range(steps):
        try:
            await page.mouse.wheel(0, random.randint(300, 900))
        except Exception:
            return
        await human_pause(0.25, 0.7)
