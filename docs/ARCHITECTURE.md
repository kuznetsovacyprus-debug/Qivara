# Architecture and decisions (ADR log)

## Components
- **API** (FastAPI, sync SQLAlchemy 2 + psycopg 3). Cookie sessions (httpOnly JWT + CSRF double-submit) for the
  admin UI; hashed bearer API keys with role + scopes for machines. RBAC: admin > editor > operator > viewer.
  TOTP MFA, enforceable for admins (`QF_REQUIRE_ADMIN_MFA`). Audit log of every mutating action.
- **Job engine** (`app/services/jobs/engine.py`). The `jobs` table is the source of truth; Celery/Redis only
  delivers job ids. Unique `idempotency_key`, atomic claim with lease + heartbeat, bounded exponential backoff,
  dead-letter with critical alert, `pause/resume/cancel/restart`, checkpoints so paid stages are not repeated.
  Beat re-dispatches due jobs (so a broker outage loses nothing) and recovers expired leases (crashed workers).
- **Worker pools**: `parsing`, `analysis/translation/qa` (AI), `default/export/notifications/tts`, plus beat,
  each a separate container with CPU/RAM limits.
- **AI layer**: provider adapters (`openai_compatible` covers OpenAI, DeepSeek, Qwen-compatible endpoints;
  `anthropic` uses the official SDK; `gemini` REST; `mock` offline). Models, prices, token limits and per-task
  routes with ordered fallbacks are DB configuration — nothing hardcoded. Every call: estimate → reserve against
  day/month/total budgets (global, novel, locale, task type; serialized by an advisory lock) → call → settle the
  ledger with real usage. A global kill switch (`QF_AI_LIVE_CALLS_ENABLED`, default false) refuses paid calls.
- **Notifications**: alerts are rows in `notifications` (deduplicated, secrets scrubbed) delivered to Telegram by
  a periodic task; daily production report at a configurable local hour/time zone.
- **Source ingestion**: see below.

## ADR-1: declarative source adapters, never generated code
New sites are added from the UI as versioned JSON rule sets (CSS/XPath selectors, regex post-processing,
pagination, multi-page chapters, removal rules). Validation rejects unknown keys, invalid selectors, nested
quantifier regexes and path traversal. AI-assisted configuration sends a script-free HTML *skeleton* framed as
untrusted content and receives JSON that goes through the same validator; it must pass a test run (novel page,
full chapter list, 3 chapters with raw-vs-clean preview) before an admin can activate it.

## ADR-2: fetch policy
`SafeFetcher` only fetches hosts registered for the source, resolves DNS and refuses private/loopback/link-local
addresses, re-validates every redirect, honours robots.txt, applies a per-source Redis rate limit and a size cap.
HTTP 401/402/403/451, CAPTCHA and login/paywall markers raise `FetchBlocked` — the task stops; nothing is
bypassed. A source also needs `collection_allowed` with recorded evidence. Known gap: DNS is resolved for
validation but not pinned for the connection (theoretical DNS-rebinding window).

## ADR-3: original text is immutable and versioned
Each fetch computes a SHA-256 of the cleaned paragraphs. Same checksum → no new row. Different → new
`source_revisions` row (`source_modified`) with a paragraph diff and a parser report; earlier revisions remain.
Raw HTML is stored gzipped only when the source permits snapshots, and is served back as `text/plain` with a
sandbox CSP so it never renders in the admin browser.

## ADR-4: anomalies are reported, not silently fixed
Duplicate links, duplicate content, numbering gaps/duplicates/out-of-order, removed chapters, locked chapters,
empty/too-short/continuation-missing chapters and length outliers versus the novel's median produce chapter
`anomalies` and `parser_reports`. A selector that stops matching marks the adapter and source `broken`, alerts,
and halts further work until a new adapter version is tested and activated.

## ADR-5: rights are versioned and checked at publication time
`rights` rows are immutable versions sharing a stable `rights_id`. `rights.check()` evaluates status, validity
dates, locale, format, territory, commercial use and translation permission; `assert_publication_allowed()` is the
gate later phases (export/publishing) must call. A periodic task creates an `expired` version and alerts.
Open access to a text is never treated as a licence.

## Fixed decisions taken without the owner (can be revisited)
- Sync SQLAlchemy instead of async (simpler with Celery; endpoints run in FastAPI's thread pool).
- Caddy instead of nginx for automatic TLS.
- Report time zone default `Europe/Moscow`, report hour 9 — both configurable.
- `min_chapter_chars` default 50 plus a relative outlier rule (25% of median) for incomplete chapters.
