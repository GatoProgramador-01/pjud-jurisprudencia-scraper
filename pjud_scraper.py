#!/usr/bin/env python3
"""
pjud_scraper.py — PJUD Jurisprudencia production scraper

Uses Playwright + stealth so every API call runs as an in-browser fetch(),
inheriting the real TLS fingerprint and cookies — F5 TSPD sees a genuine
Chrome session throughout.

Court ID (id_buscador) is auto-detected by intercepting the Angular app's
first auto-triggered buscar_sentencias POST on page load.

Usage:
    python pjud_scraper.py --dry-run
    python pjud_scraper.py --list-courts
    python pjud_scraper.py --court 528 --limit 200 --out sentences.jsonl
    python pjud_scraper.py --all-courts --out all_sentences.jsonl
    python pjud_scraper.py --headed --dry-run   # show browser window
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator

from playwright.async_api import Page, Request, async_playwright
from playwright_stealth import Stealth

_stealth = Stealth()

# ─── CONFIG ──────────────────────────────────────────────────────────────────
BASE_URL = "https://juris.pjud.cl"
SEARCH_ENDPOINT = "/busqueda/buscar_sentencias"

# Known court landing pages — Angular sets id_buscador from URL query param.
# The scraper auto-detects the actual id_buscador from the page's first POST.
COURT_URLS: dict[str, str] = {
    "Corte Suprema":                  f"{BASE_URL}/busqueda?Corte_Suprema=",
    "Cortes de Apelaciones":          f"{BASE_URL}/busqueda?Cortes_Apelaciones=",
    "Juzgados de Garantía":           f"{BASE_URL}/busqueda?Juzgados_Garantia=",
    "Tribunales Orales en lo Penal":  f"{BASE_URL}/busqueda?Tribunales_Orales=",
    "Juzgados Civiles":               f"{BASE_URL}/busqueda?Juzgados_Civil=",
    "Juzgados de Familia":            f"{BASE_URL}/busqueda?Juzgados_Familia=",
    "Juzgados de Letras del Trabajo": f"{BASE_URL}/busqueda?Juzgados_Trabajo=",
    "Tribunales Tributarios":         f"{BASE_URL}/busqueda?Tribunales_Tributarios=",
}
DEFAULT_COURT_URL = COURT_URLS["Corte Suprema"]

PAGE_SIZE = 50        # rows per API call — lower if getting blocked
MIN_DELAY_S = 2.5     # seconds between page requests
MAX_DELAY_S = 5.5
COURT_GAP_S = (5.0, 10.0)

REQUIRED_FIELDS = {"id", "gls_corte_s", "rol_era_sup_s", "sent__crr_documento_i"}

log = logging.getLogger("pjud")

# ─── IN-BROWSER JS ───────────────────────────────────────────────────────────

_JS_GET_TOKEN = """
() => {
    const inp = document.querySelector('input[name="_token"]');
    return inp ? inp.value : null;
}
"""

_JS_FETCH_SEARCH = """
async ([endpoint, token, idBuscador, filtrosJson, offset, pageSize]) => {
    const fd = new FormData();
    fd.append('_token', token);
    fd.append('id_buscador', String(idBuscador));
    fd.append('filtros', filtrosJson);
    fd.append('numero_filas_paginacion', String(pageSize));
    fd.append('offset_paginacion', String(offset));
    fd.append('orden', 'recientes');
    fd.append('personalizacion', 'false');

    const resp = await fetch(endpoint, {
        method: 'POST',
        body: fd,
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
    });

    const text = await resp.text();
    if (!resp.ok) {
        throw new Error('HTTP ' + resp.status + ': ' + text.slice(0, 300));
    }
    try {
        return JSON.parse(text);
    } catch (e) {
        throw new Error('Non-JSON response: ' + text.slice(0, 300));
    }
}
"""


def _default_filtros() -> dict[str, Any]:
    return {
        "rol": "",
        "era": "",
        "fec_desde": "",
        "fec_hasta": "",
        "tipo_norma": "",
        "num_norma": "",
        "num_art": "",
        "num_inciso": "",
        "todas": "",
        "algunas": "",
        "excluir": "",
        "literal": "",
        "proximidad": "",
        "distancia": "",
        "analisis_s": "11",
        "submaterias": "",
        "facetas_seleccionadas": [],
        "filtros_omnibox": [{"categoria": "TEXTO", "valores": [""]}],
        "ids_comunas_seleccionadas_mapa": [],
    }


# ─── SCRAPER CLASS ────────────────────────────────────────────────────────────

class PJUDScraper:
    """
    Browser-based PJUD scraper.

    All API calls go through page.evaluate() so they inherit the browser's
    TLS stack, cookies, and bot-detection fingerprint — F5 TSPD sees a
    genuine Chrome session throughout.

    The Angular app auto-triggers a buscar_sentencias POST on page load.
    We intercept that request to detect the court's id_buscador automatically.
    """

    def __init__(
        self,
        headless: bool = True,
        page_size: int = PAGE_SIZE,
        user_data_dir: str | None = None,
    ) -> None:
        self.headless = headless
        self.page_size = page_size
        self.user_data_dir = user_data_dir
        self._playwright = None
        self._browser = None
        self._page: Page | None = None
        self._token: str = ""
        self._detected_court_id: int | None = None

    async def __aenter__(self) -> "PJUDScraper":
        self._playwright = await async_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": self.headless,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1366,768",
            ],
        }
        if self.user_data_dir:
            # Persistent profile: carries cookies/fingerprint across sessions
            # which significantly reduces F5 TSPD friction.
            self._browser = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=self.user_data_dir,
                **launch_kwargs,
                viewport={"width": 1366, "height": 768},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                locale="es-CL",
                timezone_id="America/Santiago",
            )
            await _stealth.apply_stealth_async(self._browser)
            self._page = await self._browser.new_page()
            return self
        else:
            self._browser = await self._playwright.chromium.launch(**launch_kwargs)

        ctx = await self._browser.new_context(
            viewport={"width": 1366, "height": 768},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            locale="es-CL",
            timezone_id="America/Santiago",
        )
        await _stealth.apply_stealth_async(ctx)
        self._page = await ctx.new_page()
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright and not self.user_data_dir:
            # Persistent context owns its own playwright stop
            await self._playwright.stop()
        elif self._playwright:
            await self._playwright.stop()

    @property
    def page(self) -> Page:
        assert self._page is not None, "call __aenter__ first"
        return self._page

    # ── SESSION SETUP ────────────────────────────────────────────────────────

    async def bootstrap(
        self, court_url: str = DEFAULT_COURT_URL, warmup_ms: int = 4000
    ) -> None:
        """
        Load portal, let F5 TSPD challenge resolve, extract CSRF token.

        Strategy:
        - `domcontentloaded` is fast and lets challenge JS run during the wait.
        - A fixed warmup_ms then gives Angular time to boot.
        - `wait_for_selector` provides an extra guarantee the real page loaded.
        - Intercepts the auto-triggered buscar_sentencias POST to detect id_buscador.

        On retry (called from search_page retry), pass a larger warmup_ms
        to give F5 more time to relax the session.
        """
        self._detected_court_id = None

        # Capture id_buscador from Angular's auto-triggered first search
        def _on_request(req: Request) -> None:
            if SEARCH_ENDPOINT in req.url and req.method == "POST":
                try:
                    body = req.post_data or ""
                    m = re.search(r'name="id_buscador"\r\n\r\n(\d+)', body)
                    if m and self._detected_court_id is None:
                        self._detected_court_id = int(m.group(1))
                        log.info("Auto-detected id_buscador: %d", self._detected_court_id)
                except Exception:
                    pass

        self.page.on("request", _on_request)
        try:
            log.info("Loading %s (warmup=%dms)", court_url, warmup_ms)
            await self.page.goto(court_url, wait_until="domcontentloaded", timeout=45_000)
            # Let F5 JS challenge execute and redirect if needed
            await self.page.wait_for_timeout(warmup_ms)
            # Additional safety: wait for the real page's _token element
            try:
                await self.page.wait_for_selector(
                    'input[name="_token"]', state="attached", timeout=20_000
                )
            except Exception:
                # May be timing out on challenge page — give more time
                await self.page.wait_for_timeout(8000)
                await self.page.wait_for_selector(
                    'input[name="_token"]', state="attached", timeout=20_000
                )
        finally:
            self.page.remove_listener("request", _on_request)

        token = await self.page.evaluate(_JS_GET_TOKEN)
        if not token:
            snippet = (await self.page.content())[:500]
            raise RuntimeError(
                f"_token not found after bootstrap. TSPD challenge active?\n{snippet}"
            )
        self._token = token
        log.info("CSRF token: %s…", self._token[:24])

    # ── API CALLS ────────────────────────────────────────────────────────────

    async def _search_once(
        self,
        id_buscador: int,
        offset: int,
        filtros: dict[str, Any],
    ) -> dict[str, Any]:
        return await self.page.evaluate(
            _JS_FETCH_SEARCH,
            [
                SEARCH_ENDPOINT,
                self._token,
                id_buscador,
                json.dumps(filtros, ensure_ascii=False),
                offset,
                self.page_size,
            ],
        )

    async def search_page(
        self,
        id_buscador: int,
        offset: int = 0,
        filtros: dict[str, Any] | None = None,
        court_url: str = DEFAULT_COURT_URL,
    ) -> dict[str, Any]:
        """POST one search page with exponential-backoff retry."""
        if filtros is None:
            filtros = _default_filtros()

        for attempt in range(1, 5):
            try:
                return await self._search_once(id_buscador, offset, filtros)
            except Exception as exc:
                msg = str(exc)
                if attempt == 4:
                    raise
                # Attempts 1-2: wait without reloading — the TSPD session cookie
                # is already set; reloading triggers a harder challenge.
                # Attempt 3 only: re-bootstrap as a last resort.
                if attempt < 3:
                    # Wait in place — TSPD cookie stays valid; no reload needed
                    wait_s = 8.0 * attempt + random.uniform(0, 4)
                    log.warning(
                        "Attempt %d/4: %s — waiting %.0fs before retry",
                        attempt, msg[:80], wait_s,
                    )
                    await self.page.wait_for_timeout(int(wait_s * 1000))
                else:
                    # Attempt 3: re-bootstrap only as last resort
                    log.warning(
                        "Attempt %d/4: %s — re-bootstrapping (last resort)",
                        attempt, msg[:80],
                    )
                    await self.bootstrap(court_url, warmup_ms=8000)
                    await self.page.wait_for_timeout(int(random.uniform(5, 10) * 1000))

        raise RuntimeError("unreachable")

    # ── PAGINATION ───────────────────────────────────────────────────────────

    async def scrape_court(
        self,
        id_buscador: int,
        court_name: str,
        court_url: str = DEFAULT_COURT_URL,
        limit: int | None = None,
        dry_run: bool = False,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Yield sentence metadata docs for one court, paginating automatically."""
        offset = 0
        total_found: int | None = None
        fetched = 0

        while True:
            log.info(
                "[%s] offset=%d / %s",
                court_name,
                offset,
                str(total_found) if total_found is not None else "?",
            )

            data = await self.search_page(
                id_buscador=id_buscador, offset=offset, court_url=court_url
            )
            response = data.get("response", {})
            docs: list[dict[str, Any]] = response.get("docs", [])

            if total_found is None:
                total_found = int(response.get("numFound", 0))
                log.info("[%s] numFound: %d", court_name, total_found)

            if not docs:
                log.info("[%s] Empty page at offset=%d — done", court_name, offset)
                break

            ts = datetime.now(timezone.utc).isoformat()
            for doc in docs:
                doc["_court_name"] = court_name
                doc["_id_buscador"] = id_buscador
                doc["_scraped_at"] = ts
                yield doc
                fetched += 1
                if limit is not None and fetched >= limit:
                    return

            offset += self.page_size
            if total_found is not None and offset >= total_found:
                break

            if dry_run:
                log.info("[DRY RUN] First page only — stopping")
                break

            delay_ms = int(random.uniform(MIN_DELAY_S, MAX_DELAY_S) * 1000)
            await self.page.wait_for_timeout(delay_ms)

    # ── COURT DISCOVERY ─────────────────────────────────────────────────────

    async def discover_court_id(self, court_url: str, court_name: str) -> int | None:
        """Navigate to a court URL and capture its id_buscador via request interception."""
        await self.bootstrap(court_url)
        if self._detected_court_id is not None:
            return self._detected_court_id
        log.warning("[%s] id_buscador not auto-detected — Angular may not have auto-searched", court_name)
        return None


# ─── SANITY CHECKS ────────────────────────────────────────────────────────────

def run_sanity_checks(docs: list[dict[str, Any]], court_name: str) -> None:
    """Raise AssertionError on any sanity failure. Call before writing output."""
    assert docs, f"[{court_name}] SANITY FAIL: zero docs"

    missing: list[str] = []
    for i, doc in enumerate(docs[:20]):
        for field in REQUIRED_FIELDS:
            if field not in doc:
                missing.append(f"doc[{i}] missing '{field}'")
    assert not missing, f"[{court_name}] SANITY FAIL schema:\n  " + "\n  ".join(missing)

    ids = [doc.get("id") for doc in docs]
    dupes = {x for x in ids if ids.count(x) > 1}
    assert not dupes, f"[{court_name}] SANITY FAIL uniqueness: {list(dupes)[:5]}"

    years = [doc["era_sup_i"] for doc in docs if "era_sup_i" in doc]
    bad = [y for y in years if not (1990 <= int(y) <= 2030)]
    assert not bad, f"[{court_name}] SANITY FAIL dates: {bad[:5]}"

    log.info("[%s] Sanity OK — %d docs", court_name, len(docs))


# ─── CLI / RUNNER ─────────────────────────────────────────────────────────────

async def run(args: argparse.Namespace) -> None:
    async with PJUDScraper(
        headless=not args.headed,
        page_size=args.page_size,
        user_data_dir=getattr(args, "profile", None),
    ) as scraper:

        if args.list_courts:
            # Load each known court URL and detect its id_buscador
            print(f"\n{'ID':>8}  Court")
            print("-" * 60)
            for name, url in COURT_URLS.items():
                try:
                    court_id = await scraper.discover_court_id(url, name)
                    id_str = str(court_id) if court_id else "?"
                    print(f"{id_str:>8}  {name}")
                except Exception as exc:
                    print(f"{'ERR':>8}  {name} ({exc!s:.60})")
                await asyncio.sleep(random.uniform(*COURT_GAP_S))
            return

        if args.all_courts:
            # Discover all court IDs then scrape each
            courts: list[dict[str, Any]] = []
            for name, url in COURT_URLS.items():
                try:
                    court_id = await scraper.discover_court_id(url, name)
                    if court_id:
                        courts.append({"id_buscador": court_id, "name": name, "url": url})
                except Exception as exc:
                    log.error("Failed to discover %s: %s", name, exc)
                await asyncio.sleep(random.uniform(*COURT_GAP_S))
        else:
            # Default: bootstrap, then give F5 extra time before first API call
            await scraper.bootstrap()
            # F5 TSPD needs ~5-10s of "idle" browser time to trust the session
            await asyncio.sleep(random.uniform(5.0, 10.0))
            courts = [{"id_buscador": args.court, "name": f"court_{args.court}", "url": DEFAULT_COURT_URL}]

        out_path = Path(args.out)
        total_written = 0

        for i, court in enumerate(courts):
            id_b = int(court["id_buscador"])
            name = str(court["name"])
            url = str(court.get("url", DEFAULT_COURT_URL))
            batch: list[dict[str, Any]] = []

            try:
                async for doc in scraper.scrape_court(
                    id_buscador=id_b,
                    court_name=name,
                    court_url=url,
                    limit=args.limit,
                    dry_run=args.dry_run,
                ):
                    batch.append(doc)
            except Exception as exc:
                log.error("[%s] Scraping failed: %s", name, exc)
                if not batch:
                    continue

            try:
                run_sanity_checks(batch, name)
            except AssertionError as exc:
                log.error("Sanity check failed for %s: %s", name, exc)
                continue

            if args.dry_run:
                log.info("[DRY RUN] %d docs from '%s' — not writing", len(batch), name)
                if batch:
                    print("\n--- Sample doc ---")
                    print(json.dumps(batch[0], ensure_ascii=False, indent=2))
            else:
                with out_path.open("a", encoding="utf-8") as f:
                    for doc in batch:
                        f.write(json.dumps(doc, ensure_ascii=False) + "\n")
                total_written += len(batch)
                log.info("[%s] Wrote %d docs (total: %d)", name, len(batch), total_written)

            if i < len(courts) - 1:
                gap = random.uniform(*COURT_GAP_S)
                await asyncio.sleep(gap)

        if not args.dry_run:
            log.info("Complete — %d total docs → %s", total_written, out_path)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    parser = argparse.ArgumentParser(
        description="PJUD Jurisprudencia scraper — Chilean court sentences",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--court", type=int, default=528, metavar="ID",
        help="id_buscador for a single court (528 = Corte Suprema)",
    )
    parser.add_argument(
        "--all-courts", action="store_true",
        help="Discover and scrape all courts in COURT_URLS",
    )
    parser.add_argument(
        "--limit", type=int, default=None, metavar="N",
        help="Max docs per court (omit for all)",
    )
    parser.add_argument(
        "--out", default="sentences.jsonl",
        help="Output JSONL file (appended, not overwritten)",
    )
    parser.add_argument(
        "--page-size", type=int, default=PAGE_SIZE, metavar="N",
        help="Rows per API request (lower if getting blocked)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Fetch first page only, print sample doc, write nothing",
    )
    parser.add_argument(
        "--list-courts", action="store_true",
        help="Discover id_buscador for each known court URL and print table",
    )
    parser.add_argument(
        "--headed", action="store_true",
        help="Show browser window (useful for debugging TSPD challenges)",
    )
    parser.add_argument(
        "--profile", metavar="DIR", default=None,
        help="Chromium user data directory for persistent session (reduces F5 TSPD friction)",
    )
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
