# Agent System Improvement Analysis

**Date:** 2026-06-26  
**Source:** PJUD scraper session + master prompt audit

---

## Gaps Found in CLAUDE.md (from today's session)

### 1. `/compact` not documented

The prompt mentions `/rewind` but not `/compact`. These are the two most important token-management commands. `/compact` compresses conversation history while staying in context — the correct tool for long sessions. Currently missing.

**Fix:** Add to HOOKS section:
```
Session: /compact at task boundaries — compresses history, stays in context
         /rewind restores context after accidental /clear
```

### 2. Windows `bash &` doesn't work for background processes

The CLAUDE.md says "Background processes: PowerShell `Start-Process` — NEVER bash `&`". This rule was violated during this session (`cd ... && python ... &`) — the process silently died. The rule needs to be more prominent or triggered as a hook.

**Fix:** Add a `PreToolUse` hook on Bash that blocks `& echo` or `& $!` patterns.

### 3. Scraper agent: F5 TSPD-specific patterns missing

The `.claude/agents/scraper.md` has general retry/stealth patterns but doesn't encode the specific pattern learned today for F5 TSPD:

- **Don't re-bootstrap on first failure** — page reload triggers a harder challenge; waiting in place with existing TSPD cookie is more effective
- **`wait_for_selector` > fixed timeout** for JS-challenge portals (challenge takes variable time)
- **`page.evaluate(fetch())` > `curl_cffi`** when TLS fingerprint and cookies must be the same object
- **Persistent profile is the production solution** — `--profile DIR` carries trusted TSPD cookies across runs
- **Stop testing when blocked** — each failed attempt worsens the block; wait 30–60 min

**Fix:** Add an F5 TSPD section to `.claude/agents/scraper.md` or `.claude/rules/scraping/tspd.md`

### 4. `playwright-stealth` API version drift

The scraper agent likely documents `stealth_async(page)` (old API). Current version `>=1.0.6` uses `Stealth().apply_stealth_async(ctx)` (context-level, not page-level).

**Fix:** Update `.claude/agents/scraper.md` with the current API + version pin in requirements.

### 5. JSONL as the canonical scraping output format

No convention documented for scraping output format. JSONL is the right default (append-safe, resumable, crash-safe, streamable to MongoDB/Parquet). Should be explicit.

**Fix:** Add to scraper agent: "Output: JSONL by default. Each line = one document. Never JSON arrays for large datasets."

---

## Improvements to Choose (Ranked by Impact)

### Priority 1 — `/compact` in CLAUDE.md ⭐⭐⭐

One line, saves tokens on every long session. Missing entirely.

### Priority 2 — F5 TSPD patterns in scraper agent ⭐⭐⭐

This session produced new production knowledge about F5 bypass that generalizes to all Chilean gov portals (most use BIG-IP ASM). Should be encoded before next scraping job.

### Priority 3 — `playwright-stealth` version note ⭐⭐

The API breakage cost 20 minutes of debugging. A one-line version + import pattern fix prevents this on any new environment.

### Priority 4 — JSONL convention ⭐

Small but good hygiene. Makes deliverables consistent.

### Priority 5 — Windows background process hook ⭐

The rule exists but wasn't followed. A PreToolUse hook that blocks `& echo "PID"` patterns would make it enforceable.

---

## What Already Works Well in the Prompt

- Parallel agents by default → used throughout: research + implementation ran concurrently
- `/rewind` documented → useful knowledge
- `lain-specialist` ban → enforced correctly
- Model routing table → Haiku for read-only, Sonnet for implementation (correctly applied)
- Token efficiency rules → lazy-loaded domain rules kept per-turn cost low
