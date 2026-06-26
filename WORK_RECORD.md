# Work Record — PJUD Jurisprudencia Scraper

**Date:** 2026-06-26  
**Repo:** https://github.com/GatoProgramador-01/pjud-jurisprudencia-scraper  
**Target:** https://juris.pjud.cl — Chilean Poder Judicial, 1.5M+ court sentences

---

## What Was Built

### Phase 1 — API Discovery (recon.js)

Node.js Playwright script that intercepts all XHR/fetch calls from the Angular SPA.

**Key discoveries:**
- Endpoint: `POST /busqueda/buscar_sentencias` (multipart/form-data)
- Auth: `_token` CSRF extracted from page HTML, fresh per session
- Response: Solr-style JSON with `numFound`, `docs[]`
- Full sentence text (`texto_sentencia`) returned inline — no second request
- Bot detection: F5 BIG-IP ASM (TSPD) active; reCAPTCHA v2 present
- First call returned 292,333 results; subsequent calls blocked by F5

### Phase 2 — Production Scraper (pjud_scraper.py)

Python async scraper using Playwright + playwright-stealth.

**Architecture decision:** run all API calls via `page.evaluate()` (in-browser `fetch()`), not via an external HTTP client. This inherits the browser's TLS fingerprint, TSPD cookies, and JS execution environment — F5 sees a genuine Chrome session for every request.

**Features implemented:**
- `PJUDScraper` async context manager with clean `__aenter__`/`__aexit__`
- `bootstrap()`: `domcontentloaded` + `wait_for_selector('_token')` — waits for F5 JS challenge to resolve AND Angular to render
- Auto-detection of `id_buscador` by intercepting Angular's auto-triggered POST during page load
- `search_page()` with 4-attempt retry: first 2 failures wait in place (TSPD cookie stays valid), attempt 3 re-bootstraps (page reload)
- `scrape_court()` async generator with offset pagination
- `discover_court_id()`: navigates to any court URL and intercepts the first POST
- `--profile DIR`: persistent Chromium user data directory (cookies survive restarts)
- Sanity checks: count, schema, uniqueness, date range — runs before every write
- Polite delays: 2.5–5.5s between pages, 5–10s between courts
- Output: JSONL (append-safe, streamable)

### Phase 3 — Anti-Bot Analysis

| Signal | F5 TSPD Check | Mitigation |
|--------|---------------|-----------|
| TLS fingerprint (JA3) | Compares to headless baseline | Playwright Chrome TLS stack |
| `navigator.webdriver` | `=== true` → bot | Stealth patch: set to `undefined` |
| JS challenge page | 503 + challenge script | Browser executes; `wait_for_selector` waits for redirect |
| Request rate | Flags rapid API calls | 2.5–5.5s per page delay |
| Headless detection | GPU/window signals | `--headed` flag; persistent `--profile` |
| Session persistence | Tracks TSPD_101 cookie | `--profile` for cross-run continuity |

**Key finding:** reloading the page during retry triggers a harder F5 challenge than simply waiting. The right strategy for transient blocks is to wait 8–16 seconds with the existing page/session rather than immediately re-bootstrapping.

---

## What Was Proven to Work

- First dry-run (headed, no profile): 50 docs fetched from Corte Suprema, full text included, all sanity checks passed
- `numFound: 292,333` documents available for Corte Suprema alone
- Auto-detection of `id_buscador: 528` from page request interception
- Schema confirmed: 40+ fields per document including full text, URL, citation

---

## What Remains (Production Hardening)

1. **Persistent profile warm-up:** run once with `--headed --profile ./profile` to build a trusted TSPD session, then run headless from that profile
2. **Proxy rotation:** residential proxies reduce IP-level rate limiting
3. **Court ID discovery:** run `--list-courts` to fill in the TBD court IDs
4. **Full pipeline:** JSONL → MongoDB/Parquet → magnar.ai ingestion API
5. **Scheduling:** overnight runs with systemd/Task Scheduler + log rotation

---

## Key Technical Decisions

| Decision | Alternative | Why chosen |
|----------|------------|------------|
| `page.evaluate(fetch())` for all API calls | `curl_cffi` / `httpx` | F5 checks TLS fingerprint + cookies together; only the browser satisfies both |
| `wait_for_selector('_token')` not fixed timeout | `waitForTimeout(4000)` | Survives F5 JS challenge redirect of unknown duration |
| Wait-in-place for first 2 retry attempts | Always re-bootstrap | Page reload triggers harder F5 challenge; TSPD cookie stays valid if page isn't reloaded |
| JSONL output | JSON array | Append-safe: crash-safe, resumable, streamable; no re-parse of full file on resume |
| `--profile` for persistent sessions | Fresh browser each run | TSPD_101 cookie accumulates trust over time; avoids challenge on every cold start |
