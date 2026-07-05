"""User-connectable Google Sheets sink.

Unlike the legacy env-configured sink (sheets.py), this one is configured at
runtime from the UI: the operator uploads a service-account JSON once, pastes
their sheet URL, and every scraped lead can be appended to their own sheet.

Everything here is synchronous (gspread is blocking) — call from async code
via asyncio.to_thread().

Storage layout (all under lead-scraper/data/):
    service_account.json   uploaded credentials
    user_sheets.json       {"sheet_id": ..., "worksheet": ..., "auto_sync": ...}
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import gspread

from app.utils.log import logger

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
CREDS_PATH = DATA_DIR / "service_account.json"
CONFIG_PATH = DATA_DIR / "user_sheets.json"

HEADER_ROW = [
    "Timestamp",
    "Business Name",
    "Address",
    "Phone",
    "Website",
    "Emails",
    "Facebook",
    "Category",
    "Rating",
    "Reviews",
    "Source URL",
    "Status",
    "Error",
]

_RETRY_DELAYS_SEC = [1, 4, 16]
_SHEET_URL_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_\-]{20,})")
_SHEET_ID_RE = re.compile(r"^[a-zA-Z0-9_\-]{20,}$")

_lock = threading.Lock()
_client: gspread.Client | None = None


class SheetsError(RuntimeError):
    """User-facing Google Sheets failure with an actionable message."""


# ---- config ------------------------------------------------------------------

def _load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_config(cfg: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def parse_sheet_ref(ref: str) -> str:
    """Accept a full Sheets URL or a bare spreadsheet ID. Return the ID."""
    ref = (ref or "").strip()
    m = _SHEET_URL_RE.search(ref)
    if m:
        return m.group(1)
    if _SHEET_ID_RE.match(ref):
        return ref
    raise SheetsError(
        "That does not look like a Google Sheets URL or spreadsheet ID. "
        "Paste the full link, e.g. https://docs.google.com/spreadsheets/d/..."
    )


def service_account_email() -> str | None:
    try:
        info = json.loads(CREDS_PATH.read_text(encoding="utf-8"))
        return info.get("client_email")
    except (OSError, ValueError):
        return None


def save_credentials(raw_json: str) -> str:
    """Validate + store a service-account JSON. Returns the client email."""
    try:
        info = json.loads(raw_json)
    except ValueError as exc:
        raise SheetsError("The uploaded file is not valid JSON.") from exc
    if info.get("type") != "service_account" or not info.get("client_email"):
        raise SheetsError(
            "This JSON is not a Google service-account key. In Google Cloud "
            "Console create a service account, then Keys → Add key → JSON."
        )
    global _client
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CREDS_PATH.write_text(raw_json, encoding="utf-8")
        _client = None
    return str(info["client_email"])


def set_sheet(ref: str, worksheet: str | None = None, auto_sync: bool | None = None) -> dict:
    """Point the sink at the operator's spreadsheet."""
    cfg = _load_config()
    if ref:
        cfg["sheet_id"] = parse_sheet_ref(ref)
    if worksheet is not None:
        cfg["worksheet"] = worksheet.strip() or "Leads"
    if auto_sync is not None:
        cfg["auto_sync"] = bool(auto_sync)
    cfg.setdefault("worksheet", "Leads")
    cfg.setdefault("auto_sync", True)
    _save_config(cfg)
    return cfg


def disconnect() -> None:
    global _client
    with _lock:
        _client = None
        for path in (CONFIG_PATH, CREDS_PATH):
            try:
                path.unlink()
            except OSError:
                pass


def is_configured() -> bool:
    return CREDS_PATH.exists() and bool(_load_config().get("sheet_id"))


def auto_sync_enabled() -> bool:
    return is_configured() and bool(_load_config().get("auto_sync", True))


def status() -> dict:
    cfg = _load_config()
    sheet_id = cfg.get("sheet_id")
    return {
        "has_credentials": CREDS_PATH.exists(),
        "service_account_email": service_account_email(),
        "sheet_id": sheet_id,
        "sheet_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}" if sheet_id else None,
        "worksheet": cfg.get("worksheet", "Leads"),
        "auto_sync": bool(cfg.get("auto_sync", True)),
        "configured": is_configured(),
    }


# ---- gspread plumbing ----------------------------------------------------------

def _get_client() -> gspread.Client:
    global _client
    with _lock:
        if _client is None:
            if not CREDS_PATH.exists():
                raise SheetsError(
                    "No Google credentials yet. Upload a service-account JSON "
                    "key in the Google Sheets settings."
                )
            _client = gspread.service_account(filename=str(CREDS_PATH))
        return _client


def _friendly_api_error(exc: Exception) -> SheetsError:
    text = str(exc)
    email = service_account_email() or "your service-account email"
    if "403" in text or "PERMISSION_DENIED" in text:
        return SheetsError(
            f"Google denied access. Open your sheet and share it with {email} "
            "as an Editor, then try again."
        )
    if "404" in text or "NOT_FOUND" in text:
        return SheetsError(
            "Spreadsheet not found. Double-check the sheet URL — it must be a "
            "Google Sheets link from your own Drive."
        )
    if "API has not been used" in text or "SERVICE_DISABLED" in text:
        return SheetsError(
            "The Google Sheets API is disabled for this project. Enable "
            "'Google Sheets API' (and 'Google Drive API') in Google Cloud Console."
        )
    return SheetsError(f"Google Sheets error: {text[:300]}")


def _open_worksheet() -> gspread.Worksheet:
    cfg = _load_config()
    sheet_id = cfg.get("sheet_id")
    if not sheet_id:
        raise SheetsError("No spreadsheet connected yet. Paste your sheet URL first.")
    title = cfg.get("worksheet", "Leads")
    try:
        spreadsheet = _get_client().open_by_key(sheet_id)
        try:
            ws = spreadsheet.worksheet(title)
        except gspread.exceptions.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=len(HEADER_ROW))
        if not ws.row_values(1):
            ws.append_row(HEADER_ROW, value_input_option="RAW")
        return ws
    except SheetsError:
        raise
    except Exception as exc:
        raise _friendly_api_error(exc) from exc


def test_connection() -> dict:
    """Open the sheet, ensure the header exists, and report what we found."""
    ws = _open_worksheet()
    return {
        "ok": True,
        "spreadsheet_title": ws.spreadsheet.title,
        "worksheet": ws.title,
        "rows": ws.row_count,
    }


# ---- pushing leads -------------------------------------------------------------

def _rows_from_leads(leads: list) -> list[list[str]]:
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for lead in leads:
        rows.append([
            now,
            lead.business_name or "",
            lead.address or "",
            lead.phone or "",
            lead.website or "",
            ", ".join(lead.emails or []),
            lead.facebook or "",
            getattr(lead, "category", None) or "",
            "" if getattr(lead, "rating", None) is None else str(lead.rating),
            "" if getattr(lead, "review_count", None) is None else str(lead.review_count),
            lead.source_url,
            lead.status,
            lead.error or "",
        ])
    return rows


def push_leads(leads: list, dedupe: bool = True) -> int:
    """Append leads to the connected sheet. Returns how many rows were written.

    Dedupes on the Source URL column so re-running a job doesn't duplicate rows.
    """
    if not leads:
        return 0
    ws = _open_worksheet()

    to_push = list(leads)
    if dedupe:
        try:
            existing = set(ws.col_values(HEADER_ROW.index("Source URL") + 1)[1:])
        except Exception:
            existing = set()
        to_push = [l for l in to_push if l.source_url not in existing]
    if not to_push:
        return 0

    rows = _rows_from_leads(to_push)
    for attempt in range(len(_RETRY_DELAYS_SEC) + 1):
        try:
            ws.append_rows(rows, value_input_option="RAW")
            logger.info("sheets_pushed", rows=len(rows))
            return len(rows)
        except gspread.exceptions.APIError as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            if code == 429 and attempt < len(_RETRY_DELAYS_SEC):
                time.sleep(_RETRY_DELAYS_SEC[attempt])
                continue
            raise _friendly_api_error(exc) from exc
        except Exception as exc:
            raise _friendly_api_error(exc) from exc
    return 0
