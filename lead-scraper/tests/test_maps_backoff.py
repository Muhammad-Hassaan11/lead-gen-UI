"""Maps refusing connections must slow the job down, not fill it with blanks."""
from __future__ import annotations

import asyncio

import pytest

from app import pipeline
from app.ai import gemini
from app.config import settings
from app.jobs import Job, Lead
from app.scrapers import maps
from app.scrapers.maps import MapsResult

DOWN = MapsResult(loaded=False, note="page did not load")
UP = MapsResult(business_name="Acme")


@pytest.fixture
def world(monkeypatch):
    w = {"results": [], "calls": [], "sleeps": []}

    async def fake_maps(url):
        w["calls"].append(url)
        return w["results"].pop(0) if w["results"] else DOWN

    async def fake_sleep(s):
        w["sleeps"].append(s)

    async def fake_once(url):
        return await fake_maps(url)

    monkeypatch.setattr(pipeline, "scrape_maps", fake_maps)
    monkeypatch.setattr(maps, "_scrape_once", fake_once)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(settings, "maps_min_delay_sec", 0)
    monkeypatch.setattr(settings, "maps_max_delay_sec", 0)
    monkeypatch.setattr(settings, "gemini_api_key", "")
    return w


def job_of(n, kind="all"):
    urls = [f"https://www.google.com/maps/place/{i}" for i in range(n)]
    return Job(kind=kind, total=n, leads=[Lead(source_url=u) for u in urls])


def test_failed_link_waits_7_to_10_seconds_then_retries(world):
    world["results"] = [DOWN, UP]
    result = asyncio.run(maps.scrape_maps("https://www.google.com/maps/place/x"))
    assert result.business_name == "Acme"
    assert len(world["sleeps"]) == 1 and 7 <= world["sleeps"][0] <= 10


@pytest.mark.parametrize("kind", ["all", "maps", "email"])
def test_unloaded_page_is_failed_not_partial(world, kind):
    world["results"] = [DOWN, UP]
    job = job_of(2, kind)
    asyncio.run(pipeline.dispatch(job))
    assert [l.status for l in job.leads] == ["failed", "partial" if kind != "maps" else "done"]
    assert job.failed == 1 and job.status == "done"


@pytest.mark.parametrize("kind", ["all", "maps", "email"])
def test_repeated_failures_cool_down_then_stop_hitting_google(world, kind):
    job = job_of(20, kind)
    asyncio.run(pipeline.dispatch(job))
    assert len(world["calls"]) == pipeline.MAPS_STOP_AFTER
    assert pipeline.MAPS_COOLDOWN_SEC in world["sleeps"]
    assert job.failed == 20 and job.status == "done"
    assert "retry" in job.leads[-1].error.lower()


def test_success_resets_the_failure_streak(world):
    world["results"] = [DOWN, DOWN, UP] * 5
    job = job_of(15)
    asyncio.run(pipeline.dispatch(job))
    assert len(world["calls"]) == 15
    assert pipeline.MAPS_COOLDOWN_SEC not in world["sleeps"]


# ---- AI validation ------------------------------------------------------------

def test_ai_prompt_covers_every_field_and_accepts_free_mail():
    prompt = gemini._build_prompt(
        "Acme", "https://acme.co", ["acme@gmail.com"],
        phone="+1 555", address="1 Rd", facebook="https://facebook.com/acme", category="Movers",
    )
    for value in ("+1 555", "1 Rd", "facebook.com/acme", "Movers", "gmail"):
        assert value in prompt


@pytest.mark.parametrize("raw,quality,issues", [
    ({"quality": "review", "issues": ["phone is US, address is UK"]}, "review", ["phone is US, address is UK"]),
    ({"quality": "nonsense", "issues": "oops"}, None, []),
])
def test_ai_lead_verdict_is_normalised(raw, quality, issues):
    out = gemini._normalize(raw, [])
    assert (out["quality"], out["issues"]) == (quality, issues)


def test_ai_verdict_lands_on_lead(world, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "fake")
    seen = {}

    async def fake_verify(**kw):
        seen.update(kw)
        return {"emails": [], "name_matches": True, "name_reason": "", "quality": "review", "issues": ["bad phone"]}

    monkeypatch.setattr(pipeline, "ai_verify_lead", fake_verify)
    lead = Lead(source_url="x", business_name="Acme", phone="+1 555")
    asyncio.run(pipeline._ai_check(lead))
    assert seen["phone"] == "+1 555"
    assert lead.ai_quality == "review" and lead.ai_issues == ["bad phone"]


@pytest.mark.parametrize("kind", ["email", "website_leads"])
def test_job_is_not_done_while_ai_is_still_checking(monkeypatch, kind):
    job = Job(kind=kind, total=2, leads=[Lead(source_url="https://slow.co"), Lead(source_url="https://fast.co")])
    seen = []

    async def contacts(url):
        return ["a@b.co"], []

    async def nothing(url):
        return None

    async def slow_ai(lead):
        if "slow" in lead.source_url:
            await asyncio.sleep(0.1)  # rate-limited; fast.co finishes meanwhile
            seen.append(job.status)

    monkeypatch.setattr(pipeline, "scrape_contacts", contacts)
    monkeypatch.setattr(pipeline, "find_facebook", nothing)
    monkeypatch.setattr(pipeline, "_fetch_business_name", nothing)
    monkeypatch.setattr(pipeline, "_ai_check", slow_ai)
    asyncio.run(pipeline.dispatch(job))
    assert seen == ["running"]
    assert job.status == "done" and job.done == 2
