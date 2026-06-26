# PJUD Jurisprudencia Scraper

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python)](https://www.python.org/)
[![Playwright](https://img.shields.io/badge/Playwright-async-2EAD33?style=flat-square&logo=playwright)](https://playwright.dev/)
[![Node.js](https://img.shields.io/badge/Node.js-recon-339933?style=flat-square&logo=nodedotjs)](https://nodejs.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)

Production web scraper for Chile's [Poder Judicial jurisprudencia portal](https://juris.pjud.cl) — the official repository of **1.5M+ court sentences** from the Chilean judicial system.

---

## The Problem

The PJUD portal has no public API. Accessing its 1.5M+ court sentences programmatically requires:

1. **Reverse-engineering** an Angular SPA backed by a Solr search API
2. **Bypassing F5 BIG-IP ASM (TSPD)** — F5's enterprise bot detection that rejects headless browsers, analyzes TLS fingerprints, and issues JavaScript challenges
3. **Managing CSRF tokens** — every POST requires a `_token` extracted fresh from the page
4. **Handling multipart/form-data** — the search API uses `FormData`, not JSON

Standard HTTP scrapers (`requests`, `httpx`) fail entirely. The solution: run all API calls through the browser's own `fetch()` via `page.evaluate()`, so F5 sees a genuine Chrome session throughout.

---

## Architecture

```
pjud_scraper.py          # Production Python scraper
recon.js                 # Node.js Playwright recon script (API discovery)
recon-results.json       # Captured network traffic from recon run
requirements.txt         # Python deps (playwright, playwright-stealth)
package.json             # Node.js deps (playwright)
```

### How the bypass works

```
Browser (Playwright + stealth patches)
    │
    ├── page.goto(juris.pjud.cl)      ← real TLS handshake, Chrome fingerprint
    │       │
    │       └── F5 TSPD challenge JS resolves → TSPD_101 cookie set
    │
    ├── page.wait_for_selector(_token) ← Angular has rendered the form
    │
    └── page.evaluate(fetch('/busqueda/buscar_sentencias', FormData))
            │
            └── Inherits: cookies + TLS stack + browser fingerprint
                F5 sees a real Chrome session making a normal AJAX call ✓
```

All API calls run **inside** the browser's JavaScript context. The Python layer never makes an HTTP request — it only orchestrates the browser and reads results.

---

## API Discovery

The `recon.js` script intercepts all XHR/fetch traffic from the Angular app.

**Discovered endpoint:**

```
POST https://juris.pjud.cl/busqueda/buscar_sentencias
Content-Type: multipart/form-data

_token:                 <CSRF, changes per session>
id_buscador:            528    (court ID: 528 = Corte Suprema)
filtros:                {"rol":"","era":"","fec_desde":"","fec_hasta":"",
                         "todas":"","algunas":"","excluir":"",
                         "analisis_s":"11","submaterias":"",
                         "facetas_seleccionadas":[],
                         "filtros_omnibox":[{"categoria":"TEXTO","valores":[""]}],
                         "ids_comunas_seleccionadas_mapa":[]}
numero_filas_paginacion: 50
offset_paginacion:       0
orden:                   recientes
personalizacion:         false
```

**Response (Solr format):**

```json
{
  "response": {
    "numFound": 292333,
    "start": 0,
    "docs": [{
      "id": "8203200",
      "gls_corte_s": "H. Trib. P. Industrial",
      "rol_era_sup_s": "52905-2021",
      "era_sup_i": 2021,
      "caratulado_s": "CENTRO LOGÍSTICO NOVICIADO...",
      "fec_sentencia_sup_dt": "2026-06-25T00:00:00Z",
      "texto_sentencia": "Santiago, veinticinco de junio...",
      "url_acceso_sentencia": "https://juris.pjud.cl/busqueda/pagina_detalle_sentencia/?k=...",
      ...
    }]
  }
}
```

The **full sentence text** (`texto_sentencia`) is returned inline — no second request needed.

---

## Installation

```bash
# Python scraper
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt  # Windows
.venv/bin/pip install -r requirements.txt       # Linux/Mac
python -m playwright install chromium

# Node.js recon (optional)
npm install
npx playwright install chromium
```

---

## Usage

```bash
# Dry run — fetches first page, prints sample doc, writes nothing
python pjud_scraper.py --dry-run --headed

# Scrape 200 docs from Corte Suprema (id_buscador=528)
python pjud_scraper.py --court 528 --limit 200 --out sentences.jsonl --headed

# Discover all court IDs from the portal navigation
python pjud_scraper.py --list-courts --headed

# Scrape all known courts
python pjud_scraper.py --all-courts --out all_sentences.jsonl --headed

# Persistent Chrome profile (strongly reduces F5 friction — recommended for production)
python pjud_scraper.py --profile ./chrome-profile --court 528 --limit 1000
```

### Flags

| Flag | Default | Description |
|------|---------|-------------|
| `--court N` | 528 | Court `id_buscador` (528 = Corte Suprema) |
| `--all-courts` | — | Scrape all courts in `COURT_URLS` |
| `--limit N` | all | Max docs per court |
| `--out FILE` | `sentences.jsonl` | Output JSONL (appended) |
| `--page-size N` | 50 | Rows per API request |
| `--dry-run` | — | First page only, no write |
| `--list-courts` | — | Print court ID table and exit |
| `--headed` | — | Show browser window (bypasses headless detection) |
| `--profile DIR` | — | Persistent Chrome profile directory |

---

## Output Schema

Each line in the output JSONL is one sentence document:

```json
{
  "id": "8203200",
  "gls_corte_s": "H. Trib. P. Industrial",
  "gls_sala_sup_s": "SEGUNDA, PENAL",
  "rol_era_sup_s": "52905-2021",
  "era_sup_i": 2021,
  "fec_sentencia_sup_dt": "2026-06-25T00:00:00Z",
  "caratulado_s": "CENTRO LOGÍSTICO...",
  "gls_tip_recurso_sup_s": "(CIVIL) CASACIÓN FONDO T. PROPIEDAD INDUSTRIAL",
  "resultado_recurso_sup_s": "SENTENCIA DE REEMPLAZO (M)",
  "texto_sentencia": "Santiago, veinticinco de junio...",
  "url_acceso_sentencia": "https://juris.pjud.cl/busqueda/pagina_detalle_sentencia/?k=...",
  "cita_bibliografica": "CENTRO LOG... 25-06-2026 ..., Rol N° 52905-2021.",
  "_court_name": "court_528",
  "_id_buscador": 528,
  "_scraped_at": "2026-06-26T16:57:00.000000+00:00"
}
```

---

## Anti-Bot Strategy

| Signal | F5 TSPD Check | Our Mitigation |
|--------|--------------|----------------|
| TLS fingerprint (JA3) | Compares against known headless fingerprint | Playwright uses real Chrome TLS stack |
| `navigator.webdriver` | `=== true` → bot | Stealth patches set it to `undefined` |
| JS challenge page | Serves 503 + challenge script | Browser executes it; `wait_for_selector` waits for redirect |
| Request rate | Flags rapid API calls | 2.5–5.5s delay per page, 5–10s between courts |
| Session continuity | Tracks TSPD_101 cookie | `--profile` persists cookies across runs |
| Headless detection | Checks GPU/window signals | `--headed` for testing; profile warms session |

**Retry logic:** every failed API call re-bootstraps the page (fresh page load, new TSPD cookie, updated CSRF). Backoff scales with attempt: 4s → 8s → 16s warmup.

---

## Sanity Checks

Before every write, the scraper validates:

```python
assert len(docs) >= 1                         # count
assert all(f in doc for f in REQUIRED_FIELDS) # schema (spot-check first 20)
assert len(set(ids)) == len(ids)              # uniqueness
assert all(1990 <= doc["era_sup_i"] <= 2030)  # date range
```

---

## Known Courts

| id_buscador | Court |
|-------------|-------|
| 528 | Corte Suprema |
| TBD | Cortes de Apelaciones |
| TBD | Juzgados de Garantía |
| TBD | Tribunales Orales en lo Penal |
| TBD | Juzgados Civiles |

Run `python pjud_scraper.py --list-courts --headed` to auto-discover all IDs.

---

## Tech Stack

| Layer | Tool |
|-------|------|
| Browser automation | `playwright` (async Python) |
| Bot evasion | `playwright-stealth` (patches navigator, WebGL, etc.) |
| API discovery | `playwright` (Node.js) + network request interception |
| Output | JSONL (append-safe, streamable, easy to convert to Parquet/MongoDB) |
| Retry | Manual exponential backoff with re-bootstrap |
| Sanity | Pre-write assertions (count, schema, uniqueness, date) |

---

## License

MIT
