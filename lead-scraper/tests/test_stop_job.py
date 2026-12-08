"""Stopping a job keeps what was found and leaves the rest retryable."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app import pipeline
from app.jobs import Lead, store
from app.main import app
from app.config import settings
from app.scrapers.maps import MapsResult


async def call(method, path):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.request(method, path)


@pytest.fixture
def slow(monkeypatch):
    """First URL finishes at once; every other one hangs."""
    cleaned = []

    async def work(url):
        if "fast" in url:
            return
        try:
            await asyncio.sleep(60)
        finally:
            cleaned.append(url)

    async def contacts(url):
        await work(url)
        return ["a@b.co"], []

    async def maps(url):
        await work(url)
        return MapsResult(business_name="Acme")

    monkeypatch.setattr(pipeline, "scrape_contacts", contacts)
    monkeypatch.setattr(pipeline, "scrape_maps", maps)
    monkeypatch.setattr(settings, "maps_min_delay_sec", 0)
    monkeypatch.setattr(settings, "maps_max_delay_sec", 0)
    return cleaned


@pytest.mark.parametrize("kind", ["email", "maps", "all"])
def test_stop_keeps_finished_leads_and_fails_the_rest(slow, kind):
    async def go():
        job = store.create(kind, ["https://fast.co", "https://slow1.co", "https://slow2.co"])
        running = asyncio.create_task(pipeline.dispatch(job))
        await asyncio.sleep(0.1)
        r = await asyncio.wait_for(call("POST", f"/api/jobs/{job.id}/stop"), 5)
        await asyncio.wait_for(running, 5)
        return job, r

    job, r = asyncio.run(go())
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    assert job.status == "stopped" and job.finished_at
    assert job.leads[0].status in ("done", "partial")
    assert [l.status for l in job.leads[1:]] == ["failed", "failed"]
    assert "stopped" in job.leads[1].error
    assert (job.done, job.failed) == (1, 2)
    assert slow, "in-flight scrape must be cancelled so its browser page closes"


def test_lead_waiting_on_ai_keeps_its_result(slow, monkeypatch):
    async def hang(lead):
        await asyncio.sleep(60)

    monkeypatch.setattr(pipeline, "_ai_check", hang)

    async def go():
        job = store.create("email", ["https://fast.co"])
        running = asyncio.create_task(pipeline.dispatch(job))
        await asyncio.sleep(0.1)
        await call("POST", f"/api/jobs/{job.id}/stop")
        await running
        return job

    job = asyncio.run(go())
    assert job.leads[0].status == "done" and job.leads[0].emails == ["a@b.co"]
    assert job.status == "stopped"


def test_stop_before_start_never_scrapes(slow):
    async def go():
        job = store.create("email", ["https://slow.co"])
        await call("POST", f"/api/jobs/{job.id}/stop")
        await asyncio.wait_for(pipeline.dispatch(job), 2)
        return job

    assert asyncio.run(go()).status == "stopped"
    assert slow == []


def test_stopping_a_finished_job_changes_nothing():
    job = store.create("email", ["https://x.co"])
    job.status = "done"
    job.leads[0] = Lead(source_url="https://x.co", status="done")
    assert asyncio.run(call("POST", f"/api/jobs/{job.id}/stop")).json()["status"] == "done"


def test_stop_unknown_job_is_404():
    assert asyncio.run(call("POST", "/api/jobs/nope/stop")).status_code == 404


def test_slow_page_cleanup_does_not_turn_stopped_into_done(monkeypatch):
    async def contacts(url):
        try:
            await asyncio.sleep(60)
        finally:
            if "b.co" in url:
                await asyncio.sleep(0.1)  # browser context still closing

    monkeypatch.setattr(pipeline, "scrape_contacts", contacts)

    async def go():
        job = store.create("email", ["https://a.co", "https://b.co"])
        running = asyncio.create_task(pipeline.dispatch(job))
        await asyncio.sleep(0.1)
        await call("POST", f"/api/jobs/{job.id}/stop")
        await running
        await asyncio.sleep(0.3)
        return job

    assert asyncio.run(go()).status == "stopped"
