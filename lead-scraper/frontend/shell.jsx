/* ============================================================
   Shell: Sidebar, Header, SearchPanel, ProgressStrip, HistoryView
   ============================================================ */
const { useState, useRef } = React;

const SHEETS_GUIDE_URL = "https://console.cloud.google.com/iam-admin/serviceaccounts";

function operatorInitials() {
  const value = window.__PROSPECTOR_CONFIG__?.operatorInitials || "OP";
  return value.toString().replace(/[^a-zA-Z0-9]/g, "").slice(0, 4).toUpperCase() || "OP";
}

function formatDateTime(value) {
  if (!value) return "Not run yet";
  // Backend timestamps are epoch seconds; Date wants milliseconds.
  const ms = typeof value === "number" ? value * 1000 : value;
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) return "Not run yet";
  return date.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function Sidebar({ view, setView, sheetsStatus, onOpenSheets }) {
  const initialsText = operatorInitials();
  const sheetsOn = !!sheetsStatus?.configured;
  const nav = [
    { key: "search", icon: "target", label: "Find Leads" },
    { key: "history", icon: "history", label: "Job History" },
    { key: "lists", icon: "bookmark", label: "Saved Lists" },
  ];
  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">
          <Icon name="target" size={19} sw={2} />
        </div>
        <div>
          <div className="brand-name">Prospector</div>
          <div className="brand-sub">Lead engine</div>
        </div>
      </div>

      <div className="nav-label">Workspace</div>
      {nav.map(n => (
        <button key={n.key} className={"nav-item" + (view === n.key ? " active" : "")}
          onClick={() => setView(n.key)}>
          <Icon name={n.icon} size={18} />
          <span>{n.label}</span>
        </button>
      ))}

      <div className="nav-label">Destinations</div>
      <button className="nav-item" onClick={onOpenSheets} title={sheetsOn ? "Connected - click to manage" : "Not connected - click to set up"}>
        <Icon name="external" size={18} />
        <span>Google Sheets</span>
        <span className="nav-count" style={sheetsOn
          ? { background: "var(--success-soft)", color: "var(--success)" }
          : {}}>{sheetsOn ? "on" : "off"}</span>
      </button>
      <button className="nav-item" onClick={onOpenSheets}>
        <Icon name="settings" size={18} />
        <span>Settings</span>
      </button>

      <div className="sidebar-foot">
        <button className="nav-item">
          <div className="avatar" style={{ width: 26, height: 26, fontSize: 11 }}>{initialsText}</div>
          <span style={{ fontWeight: 600 }}>Operator</span>
        </button>
      </div>
    </aside>
  );
}

function Header({ view, theme, toggleTheme }) {
  const initialsText = operatorInitials();
  const titles = {
    search: ["Find Leads", "Discover and enrich business contacts"],
    history: ["Job History", "Past scraping runs"],
    lists: ["Saved Lists", "Coming in v1.1"],
  };
  const [t, sub] = titles[view] || titles.search;
  return (
    <header className="header">
      <div>
        <h1>{t}</h1>
      </div>
      <span className="crumb">/ {sub}</span>
      <div className="header-right">
        <button className="icon-btn" onClick={toggleTheme} title="Toggle theme">
          <Icon name={theme === "dark" ? "sun" : "moon"} size={18} />
        </button>
        <button className="icon-btn" title="Refresh" onClick={() => window.location.reload()}><Icon name="refresh" size={17} /></button>
        <div className="avatar">{initialsText}</div>
      </div>
    </header>
  );
}

/* ---------- Search Panel ---------- */
function SearchPanel({ aiOn, onRun, running, sheetsStatus, onOpenSheets }) {
  const [mode, setMode] = useState("maps");      // "maps" | "website" | "email"
  const [tab, setTab] = useState("single");
  const [single, setSingle] = useState("");
  const [bulkList, setBulkList] = useState("");
  const [file, setFile] = useState(null);
  const [opts, setOpts] = useState({ ceo: true, social: true, sheet: true });
  const fileRef = useRef(null);
  const sheetsReady = !!sheetsStatus?.configured;

  const tabs = [
    { key: "single", icon: "globe", label: "Single URL" },
    { key: "bulk", icon: "list", label: "Bulk URLs" },
    { key: "csv", icon: "file", label: "CSV Import" },
  ];
  const bulkUrls = bulkList.split(/\r?\n/).map(s => s.trim()).filter(Boolean);

  const isWebsite = mode === "website";
  const isEmail = mode === "email";
  const noun = isEmail ? "Website, Maps or Facebook URL" : isWebsite ? "Website URL" : "Maps URL";
  const nounPlural = isEmail ? "Website, Maps or Facebook URLs" : isWebsite ? "Website URLs" : "Maps URLs";
  const placeholder = isEmail
    ? "Website, Google Maps or Facebook page URL"
    : isWebsite
    ? "https://example.com"
    : "https://www.google.com/maps/place/...";
  const bulkPlaceholder = isEmail
    ? "Paste one URL per line\nhttps://example.com\nhttps://maps.app.goo.gl/...\nhttps://www.facebook.com/acme"
    : isWebsite
    ? "Paste one business website per line\nhttps://example.com\nhttps://acme.co"
    : "Paste one Google Maps URL per line\nhttps://www.google.com/maps/place/...\nhttps://maps.app.goo.gl/...";
  const acceptedChips = isEmail
    ? ["example.com", "google.com/maps", "maps.app.goo.gl", "facebook.com/page"]
    : isWebsite
    ? ["https://", "example.com", "company.io"]
    : ["google.com/maps", "maps.app.goo.gl", "goo.gl/maps"];
  const csvHint = isEmail
    ? "Header row required with a website_url, maps_url or facebook_url column - up to 200 URLs"
    : isWebsite
    ? "Header row required with a website_url column - up to 200 URLs"
    : "Header row required with a maps_url column - up to 200 URLs";
  const subtitle = isEmail
    ? "Find public emails from websites, Maps and Facebook"
    : isWebsite
    ? "Pull contacts directly from a business website"
    : "Pull contacts from Maps URLs";

  const toggleOpt = (k) => setOpts(o => ({ ...o, [k]: !o[k] }));

  function handleFile(e) {
    const f = e.target.files[0];
    if (f) setFile(f);
  }

  function run() {
    if (tab === "single") {
      onRun({
        tab, mode,
        summary: single.trim(),
        count: 1,
        url: single.trim(),
        mapsUrl: single.trim(),
        opts,
      });
    } else if (tab === "bulk") {
      onRun({
        tab, mode,
        summary: `${bulkUrls.length} ${nounPlural}`,
        count: bulkUrls.length,
        urls: bulkUrls,
        mapsUrls: bulkUrls,
        opts,
      });
    } else {
      onRun({
        tab, mode,
        summary: file ? file.name : "leads.csv",
        count: 0, file, opts,
      });
    }
  }

  const canRun = (tab === "single" && single.trim()) || (tab === "bulk" && bulkUrls.length > 0) || (tab === "csv" && file);

  const sourceTabs = [
    { key: "maps", icon: "globe", label: "Google Maps" },
    { key: "website", icon: "external", label: "Website URL" },
    { key: "email", icon: "mail", label: "Email Finder" },
  ];

  return (
    <div className="panel">
      <div className="panel-head">
        <div className="panel-title">New Search<span className="dim">{subtitle}</span></div>
        <div style={{ marginLeft: "auto", display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <div className="tabs" role="tablist" aria-label="Source">
            {sourceTabs.map(s => (
              <button key={s.key}
                className={"tab" + (mode === s.key ? " active" : "")}
                onClick={() => { setMode(s.key); setSingle(""); setBulkList(""); setFile(null); }}>
                <Icon name={s.icon} size={15} /> {s.label}
              </button>
            ))}
          </div>
          <div className="tabs">
            {tabs.map(t => (
              <button key={t.key} className={"tab" + (tab === t.key ? " active" : "")} onClick={() => setTab(t.key)}>
                <Icon name={t.icon} size={15} /> {t.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="panel-body">
        {tab === "single" && (
          <div>
            <div className="field-label"><Icon name="globe" size={13} /> {noun}</div>
            <div className="input-wrap">
              <span className="lead-ic"><Icon name="globe" size={16} /></span>
              <input className="text-input has-ic" placeholder={placeholder}
                value={single} onChange={e => setSingle(e.target.value)} />
            </div>
            <div className="chip-row">
              <span style={{ fontSize: 12, color: "var(--text-faint)", alignSelf: "center", marginRight: 2 }}>Accepted:</span>
              {acceptedChips.map(s => (
                <span key={s} className="chip">{s}</span>
              ))}
            </div>
          </div>
        )}

        {tab === "bulk" && (
          <div>
            <div className="field-label"><Icon name="list" size={13} /> {nounPlural}</div>
            <div className="input-wrap">
              <textarea className="text-input" placeholder={bulkPlaceholder}
                value={bulkList} onChange={e => setBulkList(e.target.value)} />
            </div>
            <div className="chip-row">
              <span style={{ fontSize: 12, color: "var(--text-faint)", alignSelf: "center", marginRight: 2 }}>{bulkUrls.length} URL{bulkUrls.length === 1 ? "" : "s"} ready</span>
            </div>
          </div>
        )}

        {tab === "csv" && (
          <div>
            {!file ? (
              <div className="dropzone" onClick={() => fileRef.current?.click()}>
                <div className="dz-ic"><Icon name="upload" size={22} /></div>
                <b>Drop a CSV or click to upload</b>
                <p>{csvHint}</p>
                <input ref={fileRef} type="file" accept=".csv" hidden onChange={handleFile} />
              </div>
            ) : (
              <div>
                <div className="field-label">Uploaded file</div>
                <div className="file-pill">
                  <Icon name="file" size={16} style={{ color: "var(--accent)" }} />
                  <span>{file.name}</span>
                  <span style={{ color: "var(--text-faint)" }}>- {(file.size / 1024).toFixed(0)} KB</span>
                  <button className="x" onClick={() => setFile(null)}><Icon name="x" size={14} /></button>
                </div>
              </div>
            )}
          </div>
        )}

        <div className="opts">
          {!isEmail && [
            { k: "ceo", label: "Find decision-maker", ic: "user" },
            { k: "social", label: "Capture social profiles", ic: "users" },
          ].map(o => (
            <button key={o.k} className="opt" onClick={() => toggleOpt(o.k)}>
              <span className={"switch" + (opts[o.k] ? " on" : "")}><i></i></span>
              {o.label}
            </button>
          ))}
          <button className="opt" onClick={() => sheetsReady ? toggleOpt("sheet") : onOpenSheets?.()}
            title={sheetsReady ? "Append every finished lead to your sheet" : "Connect your Google Sheet first"}>
            <span className={"switch" + (sheetsReady && opts.sheet ? " on" : "")}><i></i></span>
            Sync to Google Sheets
            {!sheetsReady && <span className="opt-hint">connect first</span>}
          </button>
          {aiOn !== null && (
            <span className="opt" style={{ cursor: "default" }} title={aiOn ? "AI checks every lead" : "Add GROQ_API_KEY to lead-scraper/.env and restart"}>
              <Icon name="sparkle" size={14} /> AI validation {aiOn ? "on" : "off"}
              {!aiOn && <span className="opt-hint">needs Groq key</span>}
            </span>
          )}
        </div>
      </div>

      <div className="panel-foot">
        <div className="foot-hint">
          <Icon name="bolt" size={14} style={{ color: "var(--warning)" }} />
          {tab === "single" ? `1 ${noun}` : tab === "bulk" ? `${bulkUrls.length || 0} ${nounPlural}` : `CSV ${isEmail ? "email" : isWebsite ? "website" : "Maps"} import`}
        </div>
        <button className="btn btn-primary" onClick={run} disabled={running || !canRun}>
          {running ? "Running..." : <><Icon name="play" size={15} fill /> {isEmail ? "Find Emails" : "Run Search"}</>}
        </button>
      </div>
    </div>
  );
}

/* ---------- Progress Strip ---------- */
function ProgressStrip({ job, onStop }) {
  const [stopping, setStopping] = useState(false);
  if (!job) return null;
  const { activeStep, summary, foundSoFar, total, failed } = job;
  const countLabel = failed ? `${foundSoFar} / ${total} done - ${failed} failed` : `${foundSoFar} / ${total} done`;
  return (
    <div className="progress">
      <div className="progress-top">
        <div className="spinner"></div>
        <b>Scraping</b>
        <span className="step-now">{PIPELINE_STEPS[activeStep]?.verb} - "{summary}"</span>
        <span className="progress-count">{countLabel}</span>
        {job.id && (
          <button className="btn btn-ghost btn-sm" style={{ marginLeft: 12 }} disabled={stopping}
            onClick={async () => { setStopping(true); await onStop(); setStopping(false); }}>
            <Icon name="x" size={14} /> {stopping ? "Stopping..." : "Stop"}
          </button>
        )}
      </div>
      <div className="steps">
        {PIPELINE_STEPS.map((s, i) => (
          <div key={s.key} className={"step" + (i < activeStep ? " done" : i === activeStep ? " active" : "")}>
            <div className="step-dot-row">
              <div className="step-dot">
                {i < activeStep ? <Icon name="check" size={13} sw={2.4} /> : <span style={{ fontSize: 10, fontWeight: 700 }}>{i + 1}</span>}
              </div>
              <div className="step-line"></div>
            </div>
            <div className="step-name">{s.name}</div>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ---------- History View ---------- */
function HistoryView({ jobs = [], onOpen }) {
  if (!jobs.length) {
    return (
      <div className="empty" style={{ background: "var(--surface)", border: "1px solid var(--border)", borderRadius: "var(--r-xl)" }}>
        <div className="em-ic"><Icon name="history" size={26} /></div>
        <b>No jobs yet</b>
        <p>Recent scrape jobs will appear here after the first run.</p>
      </div>
    );
  }

  return (
    <div className="hist-list">
      {jobs.map(job => (
        <div className="hist-card" key={job.id} onClick={() => onOpen(job)} style={{ cursor: "pointer" }}>
          <div className="hist-ic">
            <Icon name={(job.mode || job.kind) === "csv" ? "file" : (job.mode || job.kind) === "single" ? "globe" : "list"} size={18} />
          </div>
          <div className="hist-main">
            <b>{historyTitle(job)}</b>
            <p>{job.mode} - {formatDateTime(job.created_at)} - <span className="mono">job-{job.id}</span></p>
          </div>
          <span className={"pill " + statusPillClass(job.status)}>
            <span className="dot"></span>{job.status}
          </span>
          <div className="hist-stat">
            <div className="hs-num">{job.done}<span style={{ color: "var(--text-faint)", fontWeight: 500 }}>/{job.total}</span></div>
            <div className="hs-lbl">{job.failed ? `${job.failed} failed` : "completed"}</div>
          </div>
          <button className="icon-btn"><Icon name="chevRight" size={18} /></button>
        </div>
      ))}
    </div>
  );
}

function historyTitle(job) {
  const mode = job.mode || job.kind;
  if (mode === "single") return job.leads?.[0]?.maps_url || job.leads?.[0]?.source_url || `Job ${job.id}`;
  if (mode === "csv") return `CSV import (${job.total} URLs)`;
  if (mode === "email") {
    return job.total === 1 ? (job.leads?.[0]?.source_url || `Job ${job.id}`) : `Email Finder (${job.total} URLs)`;
  }
  if (mode === "website_leads") {
    if (job.total === 1) return job.leads?.[0]?.source_url || `Job ${job.id}`;
    return `Bulk Website URLs (${job.total})`;
  }
  return `Bulk Maps URLs (${job.total})`;
}

function statusPillClass(status) {
  if (status === "done") return "pill-success";
  if (status === "failed") return "pill-danger";
  if (status === "running") return "pill-warning";
  return "pill-muted";
}

/* ---------- Google Sheets connect modal ---------- */
function SheetsModal({ status, onClose, onChanged, toast }) {
  const [sheetRef, setSheetRef] = useState(status?.sheet_url || "");
  const [worksheet, setWorksheet] = useState(status?.worksheet || "Leads");
  const [busy, setBusy] = useState(false);
  const [test, setTest] = useState(null); // { ok, msg }
  const keyFileRef = useRef(null);
  const email = status?.service_account_email;

  async function uploadKey(e) {
    const f = e.target.files?.[0];
    if (!f) return;
    setBusy(true);
    try {
      const text = await f.text();
      const res = await requestJSON("/api/sheets/credentials", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ credentials_json: text }),
      });
      toast(`Key accepted - ${res.service_account_email}`);
      setTest(null);
      await onChanged();
    } catch (err) {
      toast(err.message || "Could not read the key file");
    } finally {
      setBusy(false);
      if (keyFileRef.current) keyFileRef.current.value = "";
    }
  }

  async function saveAndTest() {
    setBusy(true);
    setTest(null);
    try {
      if (sheetRef.trim()) {
        await requestJSON("/api/sheets/connect", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sheet: sheetRef.trim(), worksheet: worksheet.trim() || "Leads" }),
        });
      }
      const res = await requestJSON("/api/sheets/test", { method: "POST" });
      setTest({ ok: true, msg: `Connected to "${res.spreadsheet_title}" - worksheet "${res.worksheet}"` });
      toast("Google Sheets connected");
      await onChanged();
    } catch (err) {
      setTest({ ok: false, msg: err.message || "Connection failed" });
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    try {
      await requestJSON("/api/sheets/disconnect", { method: "POST" });
      setTest(null);
      setSheetRef("");
      toast("Google Sheets disconnected");
      await onChanged();
    } catch (err) {
      toast(err.message || "Disconnect failed");
    } finally {
      setBusy(false);
    }
  }

  function copyEmail() {
    if (!email) return;
    navigator.clipboard?.writeText(email).catch(() => {});
    toast("Service account email copied");
  }

  return (
    <>
      <div className="drawer-scrim" onClick={onClose}></div>
      <div className="modal">
        <div className="modal-head">
          <div className="d-field-ic" style={{ background: "var(--accent-soft)", color: "var(--accent)" }}>
            <Icon name="external" size={17} />
          </div>
          <div style={{ flex: 1 }}>
            <h3>Google Sheets</h3>
            <p>Send every scraped lead straight into your own spreadsheet.</p>
          </div>
          <button className="icon-btn" onClick={onClose}><Icon name="x" size={18} /></button>
        </div>

        <div className="modal-body">
          <div className="sm-step">
            <div className="sm-step-num">1</div>
            <div className="sm-step-body">
              <b>Add a service-account key</b>
              <p>
                In <a href={SHEETS_GUIDE_URL} target="_blank" rel="noreferrer">Google Cloud Console</a> create
                a service account, enable the <i>Google Sheets API</i>, then download a JSON key
                (Keys &rarr; Add key &rarr; JSON) and upload it here. It never leaves this machine.
              </p>
              {email ? (
                <div className="file-pill" style={{ marginTop: 8 }}>
                  <Icon name="check" size={15} style={{ color: "var(--success)" }} />
                  <span className="mono" style={{ fontSize: 12 }}>{email}</span>
                  <button className="x" title="Replace key" onClick={() => keyFileRef.current?.click()}><Icon name="refresh" size={14} /></button>
                </div>
              ) : (
                <button className="btn btn-ghost btn-sm" style={{ marginTop: 8 }} disabled={busy}
                  onClick={() => keyFileRef.current?.click()}>
                  <Icon name="upload" size={14} /> Upload key JSON
                </button>
              )}
              <input ref={keyFileRef} type="file" accept=".json,application/json" hidden onChange={uploadKey} />
            </div>
          </div>

          <div className="sm-step">
            <div className="sm-step-num">2</div>
            <div className="sm-step-body">
              <b>Share your sheet with the service account</b>
              <p>Open your Google Sheet, hit <i>Share</i>, and add this email as an <b>Editor</b>:</p>
              <div className="copy-row">
                <span className="mono">{email || "upload a key first"}</span>
                <button className="icon-btn" style={{ width: 28, height: 28 }} disabled={!email} onClick={copyEmail}>
                  <Icon name="copy" size={14} />
                </button>
              </div>
            </div>
          </div>

          <div className="sm-step">
            <div className="sm-step-num">3</div>
            <div className="sm-step-body">
              <b>Paste your sheet link</b>
              <div className="input-wrap" style={{ marginTop: 8 }}>
                <input className="text-input" placeholder="https://docs.google.com/spreadsheets/d/..."
                  value={sheetRef} onChange={e => setSheetRef(e.target.value)} />
              </div>
              <div className="input-wrap" style={{ marginTop: 8, maxWidth: 220 }}>
                <input className="text-input" placeholder="Worksheet name (Leads)"
                  value={worksheet} onChange={e => setWorksheet(e.target.value)} />
              </div>
            </div>
          </div>

          {test && (
            <div className={"sm-result " + (test.ok ? "ok" : "bad")}>
              <Icon name={test.ok ? "check" : "x"} size={15} sw={2.6} />
              <span>{test.msg}</span>
            </div>
          )}
        </div>

        <div className="modal-foot">
          {status?.configured && (
            <button className="btn btn-soft" disabled={busy} onClick={disconnect}>Disconnect</button>
          )}
          {status?.sheet_url && (
            <a className="btn btn-ghost" href={status.sheet_url} target="_blank" rel="noreferrer">
              <Icon name="external" size={14} /> Open sheet
            </a>
          )}
          <div style={{ flex: 1 }}></div>
          <button className="btn btn-primary" disabled={busy || (!email) || (!sheetRef.trim() && !status?.sheet_id)}
            onClick={saveAndTest}>
            {busy ? "Working..." : <><Icon name="bolt" size={14} fill /> Save &amp; test connection</>}
          </button>
        </div>
      </div>
    </>
  );
}

Object.assign(window, {
  Sidebar, Header, SearchPanel, ProgressStrip, HistoryView, SheetsModal,
  operatorInitials, formatDateTime, statusPillClass,
});
