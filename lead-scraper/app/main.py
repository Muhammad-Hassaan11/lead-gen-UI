"""FastAPI entry point.

Run:
    uvicorn app.main:app --reload --port 8000

The frontend (Prospector.html) can be opened either:
  - directly via file:// (CORS is open), or
  - via http://localhost:8000/  (served from this app)
"""
from __future__ import annotations

import csv
import io
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.config import settings
from app.csv_export import leads_to_csv
from app.jobs import Job, JobKind, store
from app.pipeline import dispatch, stop_job
from app.scrapers.browser import manager as browser_manager
from app.sinks import user_sheets
from app.utils.log import configure_logging, logger
from app.utils.url import clean_urls

# Frontend lives in lead-scraper/frontend/
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"


# ---- lifecycle --------------------------------------------------------------

@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging(settings.log_level)
    logger.info("startup", host=settings.host, port=settings.port)
    yield
    await browser_manager.shutdown()
    logger.info("shutdown")


app = FastAPI(title="Prospector - Lead Scraper", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_private_network=True,  # lets the HTTPS Vercel UI reach localhost
)


# ---- schemas ---------------------------------------------------------------

class ScrapeRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=200)
    sync_to_sheets: bool = False


class SingleScrapeRequest(BaseModel):
    maps_url: str = Field(..., min_length=1)
    sync_to_sheets: bool = False


class BulkScrapeRequest(BaseModel):
    maps_urls: list[str] = Field(..., min_length=1, max_length=200)
    sync_to_sheets: bool = False


class SingleWebsiteRequest(BaseModel):
    website_url: str = Field(..., min_length=1)
    sync_to_sheets: bool = False


class BulkWebsiteRequest(BaseModel):
    website_urls: list[str] = Field(..., min_length=1, max_length=200)
    sync_to_sheets: bool = False


class JobAccepted(BaseModel):
    job_id: str
    total: int
    status: str


class SheetsConnectRequest(BaseModel):
    sheet: str = Field(..., min_length=1, description="Sheet URL or spreadsheet ID")
    worksheet: str | None = None
    auto_sync: bool | None = None


class SheetsCredentialsRequest(BaseModel):
    credentials_json: str = Field(..., min_length=2)


# ---- API routes ------------------------------------------------------------

@app.get("/healthz")
def healthz() -> dict[str, object]:
    return {"ok": True, "version": "1.0.0", "ai": settings.ai_enabled}


def _start_job(
    kind: JobKind, urls: list[str], bg: BackgroundTasks, sync_sheets: bool = False
) -> JobAccepted:
    urls = clean_urls(urls)
    if not urls:
        raise HTTPException(status_code=400, detail="No valid URLs provided.")
    job: Job = store.create(kind, urls, sync_sheets=sync_sheets)
    bg.add_task(dispatch, job)
    return JobAccepted(job_id=job.id, total=job.total, status=job.status)


@app.post("/api/scrape/maps", response_model=JobAccepted)
async def scrape_maps_route(req: ScrapeRequest, bg: BackgroundTasks) -> JobAccepted:
    return _start_job("maps", req.urls, bg, req.sync_to_sheets)


@app.post("/api/scrape/website", response_model=JobAccepted)
async def scrape_website_route(req: ScrapeRequest, bg: BackgroundTasks) -> JobAccepted:
    return _start_job("website", req.urls, bg, req.sync_to_sheets)


@app.post("/api/scrape/email", response_model=JobAccepted)
async def scrape_email_route(req: ScrapeRequest, bg: BackgroundTasks) -> JobAccepted:
    return _start_job("email", req.urls, bg, req.sync_to_sheets)


@app.post("/api/scrape/email-csv", response_model=JobAccepted)
async def scrape_email_csv_route(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    sync_to_sheets: bool = Form(False),
) -> JobAccepted:
    """CSV of website, Maps and/or Facebook URLs; the first filled column per row wins."""
    try:
        text = (await file.read()).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="CSV must be UTF-8 encoded.") from exc

    reader = csv.DictReader(io.StringIO(text))
    wanted = ("website_url", "website", "url", "maps_url", "facebook_url", "facebook")
    by_name = {(n or "").strip().lower().replace(" ", "_"): n for n in reader.fieldnames or []}
    fields = [by_name[w] for w in wanted if w in by_name]
    if not fields:
        raise HTTPException(
            status_code=400, detail="CSV must include a website_url, maps_url or facebook_url column."
        )

    urls = clean_urls([
        next((v for f in fields if (v := (row.get(f) or "").strip())), "") for row in reader
    ])
    if len(urls) > 200:
        raise HTTPException(status_code=400, detail="CSV is limited to 200 URLs.")
    return _start_job("email", urls, bg, sync_to_sheets)


@app.post("/api/scrape/facebook", response_model=JobAccepted)
async def scrape_facebook_route(req: ScrapeRequest, bg: BackgroundTasks) -> JobAccepted:
    return _start_job("facebook", req.urls, bg, req.sync_to_sheets)


@app.post("/api/scrape/all", response_model=JobAccepted)
async def scrape_all_route(req: ScrapeRequest, bg: BackgroundTasks) -> JobAccepted:
    return _start_job("all", req.urls, bg, req.sync_to_sheets)


@app.post("/api/scrape/single", response_model=JobAccepted)
async def scrape_single_route(req: SingleScrapeRequest, bg: BackgroundTasks) -> JobAccepted:
    return _start_job("all", [req.maps_url], bg, req.sync_to_sheets)


@app.post("/api/scrape/bulk", response_model=JobAccepted)
async def scrape_bulk_route(req: BulkScrapeRequest, bg: BackgroundTasks) -> JobAccepted:
    return _start_job("all", req.maps_urls, bg, req.sync_to_sheets)


@app.post("/api/scrape/csv", response_model=JobAccepted)
async def scrape_csv_route(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    sync_to_sheets: bool = Form(False),
) -> JobAccepted:
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="CSV must be UTF-8 encoded.") from exc

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV header row is required.")

    field_lookup = {name.strip().lower(): name for name in reader.fieldnames}
    maps_field = field_lookup.get("maps_url") or field_lookup.get("maps url")
    if maps_field is None:
        raise HTTPException(status_code=400, detail="CSV must include a maps_url column.")

    urls = [row.get(maps_field, "").strip() for row in reader]
    return _start_job("all", urls, bg, sync_to_sheets)


# ---- Website-URL flow (no Google Maps) -------------------------------------

@app.post("/api/scrape/website-single", response_model=JobAccepted)
async def scrape_website_single_route(
    req: SingleWebsiteRequest, bg: BackgroundTasks
) -> JobAccepted:
    return _start_job("website_leads", [req.website_url], bg, req.sync_to_sheets)


@app.post("/api/scrape/website-bulk", response_model=JobAccepted)
async def scrape_website_bulk_route(
    req: BulkWebsiteRequest, bg: BackgroundTasks
) -> JobAccepted:
    return _start_job("website_leads", req.website_urls, bg, req.sync_to_sheets)


@app.post("/api/scrape/website-csv", response_model=JobAccepted)
async def scrape_website_csv_route(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    sync_to_sheets: bool = Form(False),
) -> JobAccepted:
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="CSV must be UTF-8 encoded.") from exc

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV header row is required.")

    field_lookup = {name.strip().lower(): name for name in reader.fieldnames}
    site_field = (
        field_lookup.get("website_url")
        or field_lookup.get("website url")
        or field_lookup.get("website")
        or field_lookup.get("url")
    )
    if site_field is None:
        raise HTTPException(
            status_code=400,
            detail="CSV must include a website_url column.",
        )

    urls = [row.get(site_field, "").strip() for row in reader]
    return _start_job("website_leads", urls, bg, sync_to_sheets)


@app.get("/api/jobs/{job_id}", response_model=Job)
async def get_job(job_id: str) -> Job:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return job


@app.post("/api/jobs/{job_id}/stop", response_model=Job)
async def stop_job_route(job_id: str) -> Job:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    await stop_job(job)
    return job


@app.get("/api/jobs/{job_id}/export.csv")
async def export_csv(job_id: str) -> Response:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    data = leads_to_csv(job.leads)
    filename = f"prospector-{job.kind}-{job_id}.csv"
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/jobs", response_model=list[Job])
async def list_jobs(limit: int = 50) -> list[Job]:
    return store.list_recent(limit=limit)


# ---- Google Sheets (user-connected) -----------------------------------------
# gspread is blocking, so these are sync `def` routes — FastAPI runs them in
# its threadpool and the event loop stays free.

@app.get("/api/sheets/status")
def sheets_status() -> dict:
    return user_sheets.status()


@app.post("/api/sheets/credentials")
def sheets_credentials(req: SheetsCredentialsRequest) -> dict:
    try:
        email = user_sheets.save_credentials(req.credentials_json)
    except user_sheets.SheetsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "service_account_email": email}


@app.post("/api/sheets/connect")
def sheets_connect(req: SheetsConnectRequest) -> dict:
    try:
        user_sheets.set_sheet(req.sheet, req.worksheet, req.auto_sync)
    except user_sheets.SheetsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return user_sheets.status()


@app.post("/api/sheets/test")
def sheets_test() -> dict:
    try:
        return user_sheets.test_connection()
    except user_sheets.SheetsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sheets/disconnect")
def sheets_disconnect() -> dict:
    user_sheets.disconnect()
    return {"ok": True}


@app.post("/api/jobs/{job_id}/push-to-sheets")
def push_job_to_sheets(job_id: str) -> dict:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    exportable = [l for l in job.leads if l.status in ("done", "partial")]
    if not exportable:
        raise HTTPException(status_code=400, detail="This job has no finished leads to push.")
    try:
        pushed = user_sheets.push_leads(exportable)
    except user_sheets.SheetsError as exc:
        job.sheet_error = str(exc)[:300]
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    job.sheet_pushed += pushed
    job.sheet_error = None
    return {"ok": True, "pushed": pushed, "skipped": len(exportable) - pushed}


# ---- Frontend serving -------------------------------------------------------

@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    html = FRONTEND_DIR / "Prospector.html"
    if not html.exists():
        raise HTTPException(status_code=404, detail="Prospector.html not found")
    return FileResponse(html)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    return Response(status_code=204)


@app.get("/config.js", include_in_schema=False)
async def config_js() -> Response:
    return Response(
        content='window.__PROSPECTOR_CONFIG__ = {"apiBase": ""};\n',
        media_type="application/javascript",
    )


@app.get("/{name}.jsx", include_in_schema=False)
async def serve_jsx(name: str) -> FileResponse:
    f = FRONTEND_DIR / f"{name}.jsx"
    if not f.exists():
        raise HTTPException(status_code=404)
    return FileResponse(f, media_type="application/javascript")


@app.get("/styles.css", include_in_schema=False)
async def serve_css() -> FileResponse:
    f = FRONTEND_DIR / "styles.css"
    if not f.exists():
        raise HTTPException(status_code=404)
    return FileResponse(f, media_type="text/css")
