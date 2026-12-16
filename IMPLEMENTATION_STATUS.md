# Implementation status

Last updated: 2026-12-10. Phases follow the owner's brief (13 phases). Specs: `FACTORY_SPEC.md`,
`INTEGRATION_API.md`, `STORY_INTELLIGENCE.md` (in the project folder).

| Phase | State |
|---|---|
| 1. Project foundation | **Done** — accepted (see below) |
| 2. Novel discovery and source parser | **Done** — accepted, with listed limitations |
| 3. Story Intelligence | **Core done** — memory, reading-order analysis, reader projection, glossary + identity lock (see below); quality calibration on real chapters pending live AI approval |
| 4. Translation pipeline RU/EN | **Core done** — gates, identity lock, block-aligned draft + edit, checks and repair, manual editing, invalidation (see below); live quality to be measured in the AI Benchmark Lab |
| 5–13 | Not started |
| Qivara Drama, stage 1 (Provider Tester) | **Done with mock + documented adapters** — see `docs/QIVARA_DRAMA.md`; no live provider check yet (no keys) |

Source Intelligence Engine (owner's `SOURCE_PARSER_SPEC.md` v1.0, milestones A→E, built as an extension of Phase 2):

| Milestone | State |
|---|---|
| A. Registry, policy/rights gates, schema, authorized file import, fixtures, queue and logs | **Done** — accepted (see below) |
| B. Declarative static adapter, TOC/chapter pagination, next-chapter walking, validation, idempotency, admin import | **Done** — accepted (see below) |
| C. AI adapter builder, regression tests, drift detection, self-healing, rollback | **Done** — accepted (see below) |
| D. Discovery, drama intelligence, translation observations, scoring, CSV | **Done** — accepted (see below) |
| E. Integration events, Telegram reports, security and end-to-end tests | **Done** — accepted (see below) |

Verification run for phases 1–2 (2026-12-10):
- `alembic upgrade head` / `downgrade base` / `upgrade head` round-trip and `alembic check` (models = migrations): pass.
- `pytest`: **66 passed** (auth/RBAC/MFA/API keys, job engine, AI router/budgets/adapters, notifications,
  rights, fetcher/SSRF, adapters, ingestion, revisions, anomalies, file import, monitoring, API flows).
- `ruff`: clean. Frontend `tsc --noEmit` and `next build`: pass.
- Docker smoke test (sandbox): images built, `docker compose up` (postgres+pgvector, redis, migrate, api,
  2 worker pools, beat): health ready, fixture novel imported by real Celery workers (11 chapters fetched,
  1 VIP chapter correctly left locked), diagnostic job retried once with backoff and succeeded.
  This found and fixed a real bug (missing `celery[redis]` extra).
- Admin UI exercised in headless Chrome against the live API (login, dashboard, library, novel, chapter, source).
- Backup → `pg_restore --list` → restore into a scratch DB → row counts check: pass.
- Not verified here: the web/caddy containers (Docker Hub rate limit in the sandbox; the same Next.js build
  passes outside Docker), real HTTPS issuance, any real AI provider or Telegram delivery (no credentials).

## Phase 1 — Project foundation

Works:
- FastAPI app with OpenAPI (`/api/docs`), structured JSON logs with correlation ids and secret redaction,
  security headers, global API rate limit, consistent error mapping, `/health/live` and `/health/ready`.
- PostgreSQL 16 + pgvector (extension created in migration 0001), SQLAlchemy 2, Alembic migrations 0001–0002.
- Auth: argon2 passwords, httpOnly session cookie + CSRF double-submit, login rate limit and lockout,
  session revocation (token version), TOTP MFA (optionally mandatory for admins), password change.
- RBAC admin/editor/operator/viewer; API keys (shown once, SHA-256 stored, role + scopes, expiry, revocation).
- Audit log for every mutating action; secure configuration (env only, `.env.example` without secrets,
  provider keys either env-var references or Fernet-encrypted in DB, always masked in the API/UI).
- Job engine: idempotency keys, leases + heartbeats, exponential backoff with jitter, dead-letter with alert,
  pause/resume/cancel/restart (honoured by running handlers), stale-lease recovery, checkpoints, per-queue
  worker pools, job event log; budget exhaustion pauses jobs instead of failing them.
- AI provider abstraction: OpenAI-compatible (OpenAI/DeepSeek/Qwen-compatible), Anthropic (official SDK),
  Gemini, and a clearly labelled mock provider. Models, prices (per 1M tokens, any currency), context/output
  limits, default params, per-task routes with ordered fallbacks, prompt version — all configurable in the UI.
  Budgets (global / novel / locale / task type × day / month / total) with reservation before each call,
  threshold alerts, usage ledger with estimated vs actual cost, cost reports and CSV export.
  Paid calls are refused unless `QF_AI_LIVE_CALLS_ENABLED=true`.
- Telegram: deduplicated alerts (jobs, parser, sources, API credentials, budgets, rights) and a daily
  production report at a configurable hour/time zone; test-notification button.
- Admin dashboard (Next.js, Russian default with English toggle): dashboard, library, novel detail, chapter
  viewer with revisions/diffs, sources with analyzer/adapter editor/test/activate/health, parser reports,
  jobs with controls and event log, AI providers/models/routes/test, costs & budgets, settings (MFA, runtime
  settings, notifications, users, API keys, audit log).
- Deployment: Docker Compose with resource limits and log rotation, Caddy with automatic HTTPS and HSTS,
  Ubuntu 24.04 provisioning script (Docker, UFW, fail2ban, unattended upgrades, key-only SSH, swap),
  backup with verification/retention/optional S3 copy, restore script with safe scratch-DB mode, CI workflow.

Known limitations:
- Operating modes (manual / semi-automatic / automatic) are stored as a setting; they take effect once the
  translation pipeline exists (Phase 4/9).
- Provider performance comparison is available as cost/latency/failure aggregates per provider/model; richer
  quality comparison needs QA data (Phase 5).
- No Prometheus metrics endpoint yet; monitoring is health checks + Telegram + logs.
- Cookie session lifetime is a fixed window (default 8 h), no refresh tokens.

## Phase 2 — Novel discovery and source parser

Works:
- Source registry (domain allowlist, extra domains, collection permission with evidence, robots.txt flag,
  raw-snapshot flag, rate limit, monitoring interval + jitter, status active/paused/broken/disabled).
- Versioned declarative adapters (CSS/XPath, regex, pagination, volumes, VIP markers, multi-page chapters,
  ad/boilerplate removal, encoding override, blocking markers) validated server-side; new websites are added
  from the UI without code changes.
- Automatic structure analysis (title, chapter-list, pagination, content block, metadata candidates) that
  produces a draft config; AI-assisted config via the `parser_config` route (HTML reduced to a script-free
  skeleton framed as untrusted; JSON output validated; `fixture_root` stripped). Test run with raw vs cleaned
  previews is required before activation.
- Extraction of Chinese title, author, description, genres, tags, cover URL, publication status, external id,
  chapter list (paginated), volume titles, chapter content (multi-page joined), GBK/GB18030/Big5/UTF-8.
- Detection: duplicate links, duplicate content, numbering gaps/duplicates/out-of-order, chapters removed at
  source, locked/VIP or login-walled chapters (never bypassed), empty/too-short/continuation-missing chapters,
  length outliers vs median, modified chapters (new immutable revision with paragraph diff), metadata changes
  (metadata history).
- Original text storage: immutable `source_revisions` (paragraphs, checksum, source URLs, adapter version,
  optional gzipped raw HTML served only as text/plain).
- Monitoring: scheduler queues `novel.sync` for ongoing novels with jitter and exponential backoff on failure;
  one job per due slot (idempotent); "re-check all chapters" detects silent edits; new chapters alert.
- Source health: per-fetch health rows, consecutive-failure alerts, scheduled/manual structure health check
  comparing against the stored structure signature; structure changes mark adapter+source broken, create a
  critical parser report and stop collection.
- Rights: versioned licence records (status, holder, evidence, locales, territories, formats, commercial,
  translation permission, validity dates), approval requires evidence, `check`/`assert_publication_allowed`
  gate, automatic expiry with alerts (and 30-day warning). UI form and history on the novel page.
- Fallback channel: TXT (第N章 headings, UTF-8/GB18030) and EPUB import with revisioning on re-import.
- Bundled test data: an original 13-chapter synthetic Chinese novel (with planted ground truth for later
  Story Intelligence tests) rendered as a static site (v1, v2 with an edited chapter + new chapter, broken
  layout, GBK variant) served by an offline fixture transport.

Known limitations:
- No real source website is configured: none were provided, and selectors are not invented. Send the
  authorised URLs and I will build and test adapters for them.
- Playwright rendering for JavaScript-only sites is not implemented (declared in the stack; add when a
  permitted source needs it).
- "Discovery" of candidate novels from catalogs/rankings is not built; novels are added by URL (as requested
  for Phase 2). Demand estimation belongs to later phases.
- DNS is validated but not pinned for the connection (small DNS-rebinding window); robots.txt is cached per
  fetcher instance, not globally.
- Cover images are recorded by URL only; downloading to S3/R2 storage comes with the media phase.
- Publication blocking is implemented as the rights gate; it will be enforced by the export/publishing code in
  Phases 4/10 (there is nothing that publishes yet).

## Source Intelligence — milestone A (2026-12-10)

Delivered (all verified by tests; data is the synthetic fixture novel, no real site was contacted):
- **Migration 0003** (up/down/up and `alembic check` clean). Sources gain policy fields (`is_candidate`,
  `roles`, `allowed_paths`, `metadata_allowed`, `work_rights_required`, terms URL/review date, contact,
  concurrency, `health_status`, cooldown `blocked_until`, `blocked_reason`). Rights gain
  `text_ingestion_allowed` and `media_allowed`. Chapters gain `order_key` and `validation_state`; revisions gain
  `raw_sha256`, semantic `blocks`, changed/removed block IDs and `evidence`. New tables `import_runs`,
  `outbox_events`, `consumer_receipts`, `story_intake`.
- **Candidate registry**: `python -m app.cli seed-candidates` adds jjwxc.net, qidian.com, fanqienovel.com,
  qimao.com, hongxiu.com, zongheng.com, 17k.com, gongzicp.com, vsedoramy.ru (path `/chinese-drama/` only) and
  novelupdates.com, all `disabled`, `is_candidate=true`, every permission off. ReadTheDrama and MyDramaNovel
  are not seeded because the spec gives no domain for them. A candidate is refused by every gate until an
  admin records a terms review; review alone grants nothing.
- **Gates before every request**: metadata/TOC gate (metadata or collection permission) and text gate
  (collection permission + approved work rights with `text_ingestion_allowed` when the source requires work
  rights). Both refuse candidates, non-active sources, blocked sources, cooldowns and paths outside
  `allowed_paths` (also enforced inside the fetcher on every redirect). Unknown rights block text ingestion
  and always block RU/EN translation readiness.
- **Access restrictions**: HTTP 401/403/451 or a CAPTCHA page pause the whole source
  (`health_status=blocked_access`), cancel its queued fetches and import runs, write a parser report, send
  one critical alert and emit `source.blocked`. Nothing is retried or worked around; an admin must clear the
  block explicitly. Per-chapter paywall markers still only lock that chapter. HTTP 429 sets a cooldown from
  `Retry-After`; fetches during the cooldown are refused locally and retried later.
- **Import runs** (`/api/v1/imports`, admin page *Import queue*): modes metadata only / test 10 chapters /
  all authorized chapters / monitoring, dry run (metadata + TOC only, then estimate), priority, chapter limit,
  idempotency key (body or `Idempotency-Key` header), pause/resume/cancel (separate routes), one active run
  per novel. The estimate shows chapters listed/to fetch, characters and the downstream AI cost at the
  configured route prices (no AI call is made).
- **Stable block IDs**: one block per paragraph, `uuid5(chapter_id, "revision:index")` when introduced;
  unchanged and in-place edited paragraphs keep their ID, inserts get new IDs, deletions are recorded.
- **Transactional outbox**: `chapter.ingested` / `chapter.revised` written in the same transaction as the
  revision, with IDs, checksums, block IDs, validation, provenance and rights state, never text (enforced).
  Delivery by Celery beat every 10 s, consumer receipts make redelivery harmless, retries with backoff,
  dead-letter after 6 attempts with a critical alert, admin redrive.
- **Story Intelligence handoff**: consumer writes `story_intake` rows: `ready` (validated, authorized),
  `needs_review` (anomalies), `blocked_rights`, `superseded` (a newer revision exists, with the affected block
  IDs). `translation_ready` per RU/EN follows the current rights version and is re-evaluated when rights
  change. Phase 3 will consume `ready` rows.
- **Authorized file import**: TXT, EPUB and now JSON; `evidence_ref` is required and stored as provenance;
  re-imports are idempotent and create revisions/events only for changed chapters.

Tests (2026-12-10): `pytest` **82 passed** (66 earlier + 16 new in `tests/test_source_intelligence.py`), ruff
clean, frontend `tsc` and `next build` pass. The new tests cover:
- test_10 import of chapters 1–10 run twice: 10 revisions, 10 events, 10 handoff rows after both runs,
  second run all `unchanged`; chapter 11 untouched, VIP chapter 12 never fetched;
- revision of chapter 3: block IDs kept, exactly the edited block reported, old handoff superseded;
- 403 and CAPTCHA fixtures: source paused, chapters 5–10 never requested, 6 queued jobs cancelled, one alert,
  `source.blocked` event, new runs refused; 429 cooldown from `Retry-After`;
- rights gate: unknown/insufficient rights block text runs while metadata-only runs work; revocation moves
  handoff rows to `blocked_rights`; RU-only licence makes only RU ready;
- dry run estimate, pause/resume/cancel, priority propagation, idempotency keys, JSON import with evidence,
  outbox redelivery and dead-letter, payloads free of chapter text, path allowlist, candidate review via API.

Live check with real Celery worker + beat and the API (local processes, dev database): import blocked with
`blocked_rights` while the fixture source still required work rights; after marking the synthetic fixture as
not needing third-party rights, two test_10 runs completed (10/10 succeeded each), 10 revisions, 10
`chapter.ingested` events delivered, 10 handoff rows `ready`, RU/EN not ready (no licence recorded).

Limitations of milestone A:
- No real Chinese source has been tested: the candidates are disabled and no permission evidence exists yet.
- Concurrency per host is still enforced by the rate limiter, not by a distributed lock (milestone B).
- Chapters imported before migration 0003 have no block IDs or handoff rows; they get them on their next
  changed revision.
- Bulk CSV import of URLs, adapter rollback and the remaining admin sections come in milestones B–E.

## Source Intelligence — milestone B (2026-12-10)

Owner decisions taken into account (Tatyana, 2026-12-10): rights are treated as granted by default
(setting `rights_granted_by_default`, on); an explicit rights record for a work (pending/revoked/expired or a
missing locale) still blocks. The parser must page through chapters. Priority novels: 逐玉, 折腰 (Jinjiang),
重生之女将星, 花开锦绣, 我师兄实在太稳健了 (Qidian), source pages verified by web search.

Delivered:
- **Paging through chapters**, three ways, each with loop detection and page limits:
  paginated table of contents; chapters split over several pages; and the new `next_link` mode for sites
  without a usable TOC: start at the first-chapter link and follow "下一章" links. Monitoring continues from
  the last known chapter, passes locked (VIP) pages using only their navigation link, and finds new chapters.
  Discovery is limited per sync (`next_link_discovery_limit`; a test_10 run discovers only 10).
- **Structured metadata**: schema.org JSON-LD fills what the selectors miss (title, author, description,
  genres, keywords, cover, alternate names); a declared chapter total is compared with the TOC.
- **Conditional requests** (ETag / Last-Modified, per URL and adapter version, migration 0004): an unchanged
  TOC or chapter is not downloaded again (`not_modified`).
- **Reliability**: circuit breaker per source (5 consecutive timeouts/network/5xx errors pause requests for
  15 min, doubling on each re-opening, half-open trial, alert); distributed per-host concurrency lock in Redis
  (default 1 request at a time per source); failures classified (timeout, network, server_error, rate_limited,
  permission, schema_drift, not_found, policy); http links of the source are requested over https.
- **Completeness checks** (flag, never repair): error/“page not found” pages, unexpected language, repeated
  text, pagination limit reached, pagination loops, TOC count mismatch, plus the Phase 2 checks.
- **Adapter regression fixtures**: an adapter can carry `fixture_tests` (expected title, paragraph count,
  pages, first/last paragraph, forbidden text); they run on every adapter test. The fixture adapter has three
  (one single-page and two two-page chapters).
- **Jinjiang preset** (`jjwxc.net`): built from the public pages of 逐玉 and checked live from the dev
  environment on 2026-12-10: 179 chapters listed, 157 VIP chapters recognised as locked, 2 free chapters
  extracted completely (3,664 and 3,274 characters, exactly the counts Jinjiang shows), author's notes and
  page furniture excluded. Free chapters only; VIP chapters are never bypassed.
- **Qidian**: no preset. Its robots.txt disallows AI crawlers (ClaudeBot, GPTBot, ChatGPT-User) and
  www.qidian.com answers automated requests with an anti-bot script. I did not fetch Qidian pages; the three
  Qidian priority novels need a licensed feed (e.g. from the publisher) or files.
- **Admin**: *Approve source* (one owner attestation: review recorded, metadata and text allowed, evidence =
  account + date, preset adapter added as a draft to test), bulk CSV import with a result per row, manual
  approve/reject of a chapter's text for the current revision, health/cooldown shown on sources.

Tests (2026-12-10): `pytest` **96 passed** (82 earlier + 14 new in `tests/test_source_intelligence_b.py`),
ruff clean, migration 0004 up/down/up and `alembic check` clean, frontend `tsc` and `next build` pass.

Limitations of milestone B:
- The live Jinjiang check ran from the development environment, not from the server; the server still runs
  the previous version until it is updated (needs the owner's go-ahead).
- Playwright rendering for JavaScript-only pages is still not implemented (no target site needs it so far).
- next_link discovery reads each new chapter page once to find the following link, and the chapter fetch
  reads it again (conditional requests do not help on the first read).
- Qidian, Fanqie and the other candidates have no adapters yet.

## Source Intelligence — milestone C (2026-12-10)

Delivered:
- **Migration 0005**: `adapter_tests` (every test run: manual, periodic health, healing candidate,
  post-activation, with metrics, regression checks and classification), `adapter_heals` (one self-healing
  attempt: reason, sanitized samples, candidates, outcome), and on `source_adapters` the rollback chain
  (`previous_adapter_id`, `activated_at`).
- **Drift detection**: fixture tests plus extraction metrics (chapter count, paragraphs and characters per
  chapter) compared with the last good structure signature. Failures are classified first: access
  restriction (401/403/451, CAPTCHA, robots, blocked marker) pauses the source as before and is **never**
  treated as drift; timeouts/network/5xx/429 are transient; only the rest is selector drift. A periodic drift
  check runs per active source (`adapter_health_check_hours`, default 24).
- **Self-healing** on drift (from a sync or a health check): the adapter and source are paused, an
  `adapter.failed` event is emitted, and an `adapter.heal` job captures sanitized DOM skeletons (no scripts,
  truncated, kept `diagnostic_sample_retention_days` = 30 days) and tries, in order:
  1. deterministic repair: keep every rule that still matches, replace only dead selectors (shortened forms of
     the old selector, then the analyzer's candidates);
  2. heuristic rebuild;
  3. AI revision through the router (sees the old rules, the failure and the skeleton framed as untrusted
     data; it may change selectors only, policy fields, fixture tests and `fixture_root` are kept from the old
     version). With live AI calls off this step is recorded as skipped.
  Each candidate is tested by the same engine and regression-compared (chapter count, locked count, paragraphs
  and characters per chapter, all fixture tests).
- **Activation**: a passing candidate becomes a new version in `validated` state and waits for review, with an
  alert. It is activated automatically only if the owner turns on `adapter_auto_activate` (off by default)
  **and** the adapter has fixture tests that all pass. After an automatic activation a health check runs
  (`adapter_post_activation_check_minutes`, default 5): pass confirms it, fail rolls it back with a critical
  alert. **Rollback** is also available by hand (`POST /api/sources/{id}/adapters/rollback`, admin).
- **Monitoring**: distributed Redis lock on the monitor and drift ticks (no overlapping runs); completed novels
  are re-checked weekly (`completed_novel_check_days`, 0 = off).
- **Admin**: source page shows healing attempts (status, candidates, which selectors were repaired, every
  regression check), buttons *Repair parser* and *Roll back*; activating a reviewed candidate confirms the
  attempt. API: `POST /api/sources/{id}/heal`, `GET /api/sources/{id}/heals/{hid}` (with samples),
  `GET /api/sources/{id}/adapter-tests`.

Tests (2026-12-10): `pytest` **109 passed** (96 earlier + 13 new in `tests/test_source_intelligence_c.py`:
classification, selector repair, drift → review, auto-activation confirmed, failed post-activation check →
rollback, no auto-activation without fixture tests, access denial is not drift, AI candidate with policy
fields protected and page scripts kept out of the prompt, AI step switched off, manual rollback, monitor lock,
weekly completed-novel checks, drift tick and sample expiry). Ruff clean, `alembic check` clean, frontend
`tsc` and `next build` pass. Live run with a real Celery worker and beat on the fixture site: the site's
markup was changed, the sync failed and paused the adapter, the heal job repaired two selectors
(`chapter_list.item`, `chapter.content`), auto-activated v2 (setting switched on for the check), and the
post-activation check confirmed it.

Limitations of milestone C:
- The AI step was tested with the labelled mock provider only; real AI calls stay off until the owner approves
  live calls and budgets.
- Auto-activation is off by default; turn it on in Settings only once real adapters have fixture tests.
- The Jinjiang preset has no fixture tests yet (they need two or three free chapters recorded as expected
  output), so its repairs will always wait for review.

## Source Intelligence — milestone D (2026-12-10)

Delivered:
- **Migration 0006**: `discovery_candidates`, `drama_adaptations`, `translation_observations`,
  `discovery_scores` (score history with weights and breakdown).
- **Discovery Engine** (metadata only): an approved source's adapter can declare `discovery.lists` (rankings,
  new releases, completed, genre pages) with per-item selectors for title, link, author, status, chapter
  count, genres, popularity metrics and the platform's work id, plus listing pagination. Collection goes
  through the metadata gate and the SafeFetcher (allowlist, robots.txt, rate limits, no bypass) and never
  requests a chapter page. Scheduled per source (`discovery_interval_hours`, default 24, with a lock).
- **Dedup and evidence**: same work = platform work id, else normalized Chinese title + author; bracketed
  title parts become aliases; an earlier record without an author is upgraded. Different authors stay separate
  works (homonyms). Conflicting stable facts are kept in `conflicts`, every observation is kept with URL and
  date. Missing values stay unknown (NULL), never 0.
- **Drama Intelligence**: dramas with RU/EN/ZH titles, premiere date and status, official/publisher URLs,
  source novel title and author, relationship (confirmed adaptation / loose inspiration / original
  screenplay) and evidence. Match status: *unverified* (title only, or an unclaimed list entry), *probable*
  (novel title AND author agree and an adaptation is claimed), *confirmed* (official credits that name both),
  *disputed* (contradicting evidence, or the same title with another author). Never matched on title alone.
  Premiere reminders 90/30/7 days before a confirmed adaptation (`drama_alert_days`), re-armed when the date
  moves; change history kept; spoiler-free `drama.updated` events (titles, dates, status only).
- **Translation observations** (RU/EN): URL, site, chapters seen, last update, completeness, confidence, or
  "searched, none found". Metadata only; competitors' text is never fetched.
- **Score 0–100** with configurable weights (`discovery_score_weights`: demand 30, adaptation 25,
  translation gap 20, catalog fit 15, feasibility 10; catalog genres in `catalog_genres`). Only available
  evidence is normalized; the *coverage* figure shows how much of the weight is backed by data, and each
  component lists its evidence (why ranked) with source URLs and dates. Rights are a separate gate shown next
  to the score, never part of it.
- **Review**: approve / hold / reject with a note. Approval only adds the work to the library (metadata, no
  monitoring); it never starts an import, buys rights or starts paid translation.
- **CSV**: export of the ranked list (unknown values left empty) and import with a result per row.
- **Your 16 novels** from `Qivara_drama_novels.md` are packaged as `backend/data/priority_novels_2026-12-10.csv`
  and loaded with `python -m app.cli seed-priority-novels`: 16 candidates and 16 drama records; the 7 marked
  "previously confirmed" are *probable*, the other 9 *unverified* (none is *confirmed* until official credits
  are recorded). Verified source pages are attached for 逐玉, 折腰 (Jinjiang) and the three Qidian works.
- **Admin**: *Discovery* page (ranked list, filters, why-ranked panel, conflicts, dramas, translation
  observations, approve/hold/reject, CSV export/import, rescore) and *Dramas* page (list, upcoming 120 days,
  add/update with evidence). API: `/api/v1/discovery` (+ `/{id}`, `/approve|hold|reject`, `/translations`,
  `/export.csv`, `/import`, `/rescore`), `/api/v1/dramas`, `/api/v1/sources/{id}/discover`.

Tests (2026-12-10): `pytest` **120 passed** (109 earlier + 11 new in `tests/test_source_intelligence_d.py`:
title/alias/number parsing, listing collection with pagination and dedup that reads listing pages only, the
metadata gate, scheduler slots, scoring with unknowns/coverage/weights/history and rights kept apart,
translation gap, drama match rules incl. homonyms and disputes, premiere reminders, review without imports,
CSV export with empty unknowns, your list seeded idempotently). Ruff clean, `alembic check` clean, frontend
`tsc` and `next build` pass. The fixture site gained a synthetic two-page ranking (`/rank/monthly.html`).

Limitations of milestone D:
- No real ranking or drama source is configured: Qidian forbids AI crawlers, and drama sites (VseDoramy,
  ReadTheDrama, MyDramaNovel) need a terms review before any collection. Drama and translation records are
  entered by hand or CSV until then.
- Demand uses only the popularity metrics a source shows; with one source the percentile is within that
  source's own list.
- Production cost estimates stay empty until the AI routes and prices are approved.

## Source Intelligence — milestone E (2026-12-10)

Delivered:
- **All eight spec events** now flow through the transactional outbox: `novel.discovered`, `novel.imported`
  (new: once, when a novel's import reaches *ready*, with provenance and RU/EN rights state),
  `chapter.ingested`, `chapter.revised`, `source.blocked`, `adapter.failed`, `drama.updated`,
  `rights.expiring` (new: 30-day warning and expiry). Envelope: event_id, schema_version, occurred_at; no text
  anywhere in a payload (checked recursively in tests).
- **Spoiler boundaries**: when a fetched chapter moves in the reading order, a `chapter.revised` event with
  `reordered` and `spoiler_review_required` is emitted; the Story Intelligence intake row moves to the new
  position and is flagged for review (migration 0007, `story_intake.spoiler_review_required`).
- **Immediate alerts**: budget breach now sends one critical alert per budget and period (it is written even
  though the refused call is rolled back); blocked sources, critical failures and rights expiry already did.
  Secrets (bot tokens, API keys, bearer tokens) are scrubbed and HTML is escaped before Telegram.
- **Daily summary** (Telegram): chapters imported / changed / skipped unchanged / locked, novels finished,
  failed jobs by type, backlog, new discovery candidates with top scores and the review queue, adaptation
  alerts, parser self-healing outcomes, blocked sources, AI spend, and links to the admin pages. No text.
- **Security and end-to-end**: acceptance items of spec §12 map to tests: 10 chapters twice without
  duplicates and RU/EN handoff (A), missing/paginated/changed chapters and revision invalidation (A, B),
  access denial stops work (A, C), SSRF incl. redirect to an allowed host resolving to a private address
  (Phase 2, E), prompt injection kept out of AI prompts (C), rate limits and Retry-After (A, B), rights expiry
  (Phase 2, E), rollback (C), job recovery (Phase 1), spoiler boundary changes (E).

Tests (2026-12-10): `pytest` **127 passed** (120 earlier + 7 new in `tests/test_source_intelligence_e.py`).
Ruff clean, `alembic check` clean. Server updated to milestone E (migration 0007) on 2026-12-10 with owner
approval; Telegram chat id set and a real test message delivered.

Limitations of milestone E:
- Website and Growth Studio consumers are not built yet (they are separate systems); the events are ready
  for them in the outbox with retries and dead-lettering.

## Phase 3 — Story Intelligence (2026-12-10)

Per `STORY_INTELLIGENCE.md` and FACTORY_SPEC §5/§11. Migration 0008 (9 tables).

Delivered:
- **Story memory model**: entities with stable UUIDs per novel (characters, places, factions, items,
  techniques, …), aliases (incl. `secret_identity`), RU/EN localizations with versions, mentions with
  code-point spans, facts with `fact_id` + revision, reveal position (chapter, block) separate from event time
  and narrative mode (present / flashback / rumor), evidence pointers (chapter, block, source revision),
  confidence and review status; knowledge revision and glossary version per novel; memory snapshots and
  analysis runs record exactly what each task saw.
- **Analysis in reading order** (`story.analyze_chapter` job, queue `analysis`, scheduler tick): consumes
  the Source Intelligence intake queue one chapter at a time; waits if an earlier chapter is under review or
  blocked by rights. The prompt carries only knowledge revealed before the chapter and the chapter blocks as
  untrusted data. Model output is validated: block ids, exact surfaces, refs and a predicate whitelist;
  anything invalid is stored as rejected and raised for review, never invented. Low confidence → candidate
  entity + review; same name as a known entity → `possible_homonym` review (never auto-merged); two different
  states in one chapter → contradiction review. Facts are auto-approved only when the owner switches on
  `knowledge_auto_approve` (off by default), never for hidden facts.
- **Reader projection** `knowledge_at(novel, chapter, block, locale, published_through)`: approved facts only,
  revealed at or before the position, with evidence not after it; latest present-mode state (flashbacks never
  override the present); secret identities stay hidden until their reveal, including in counts; the cutoff
  never passes the last published chapter.
- **Source corrections**: a new source revision marks mentions stale, marks facts whose evidence sits in
  changed/removed blocks stale and emits `knowledge.withdrawn` for approved ones; re-analysis re-extracts.
- **Glossary and Character Identity Lock**: editor proposes and locks RU/EN names (variants, RU declension);
  a model cannot change a locked name; a relock creates a new version and bumps the glossary version.
  Identity lock per chapter and locale lists each mention with its entity and locked name, and blocks
  translation while mentions are unresolved/ambiguous or names are not locked. Namesakes keep separate ids.
- **Events**: `knowledge.upsert` and `knowledge.withdrawn` in the outbox, ids and positions only, no text.
- **API** `/api/v1/novels/{id}/knowledge` (overview, entities, facts, review, `at` reader view, analyze),
  fact/alias/entity decisions, entity merge, name propose/lock, mention resolve, review close,
  `/api/v1/chapters/{id}/identity-lock`. All decisions are audited.
- **Admin**: novel page → «Память сюжета»: entities with RU/EN names and locking, facts with evidence links
  and approve/reject, review queue, and "what the reader knows" at any chapter.

Tests (2026-12-10): `pytest` **139 passed** (12 new in `tests/test_story_intelligence.py`, on the synthetic
fixture novel with planted ground truth: reading order and homonyms, no later knowledge in prompts, snapshots
at every position, secret never leaks before its reveal, unapproved knowledge not public, events carry ids
only, source correction stale + withdrawn, identity lock and glossary versions, invalid model output
rejected, waiting for an earlier chapter under review, published cutoff, API). Ruff clean, `alembic check`
clean, frontend `tsc` and `next build` pass.

Limitations of Phase 3:
- Analysis is exercised with the labelled mock provider only. Extraction quality on real chapters (and the
  prompt) must be calibrated once the owner approves live AI calls and a budget.
- No embedding / semantic search yet (pgvector is installed; used later for long-range recall).
- Not yet deployed: the server runs milestone E (0007); 0008 needs the next approved update.

## Phase 4 — Translation pipeline RU/EN (2026-12-10)

Per FACTORY_SPEC §5 (Character Identity Lock), §6, §7 and §11.1. Migration 0009 (`chapter_translations`,
`translation_revisions`, `paragraph_alignments`).

Delivered:
- **Independent pipelines per locale**: status per chapter and language (source_pending → parsed → analyzed →
  translating → editing → qa; paused / review_required / failed). RU and EN never wait for each other.
- **Gates before any paid call**: source text present, rights for the locale, Story Intelligence analysis of
  the current source revision, and a ready Identity Lock. Missing names are proposed by the model (route
  `translation_ru|en`, prompt `tr-1-names`) and locked automatically only for unambiguous entities
  (`glossary_auto_lock`, confidence ≥ `glossary_auto_lock_confidence`, no open homonym/conflict review);
  otherwise the chapter waits for an editor. Ambiguous mentions always wait for a person.
- **Spoiler-safe context**: approved knowledge revealed before the chapter (entities, states, facts about the
  people in the chapter) + locked names per block. A memory snapshot is stored with each revision.
- **Block-aligned output**: every source `block_id` exactly once, ids never changed (invented ids dropped,
  missing ones repaired). Checks per block: missing/empty, Chinese remnants, cut blocks (length ratio), locked
  names (RU inflection accepted via declension forms or stems). Failing blocks are repaired individually up to
  `translation_repair_rounds`, then the chapter goes to review; nothing invalid moves on.
- **Literary editing pass** (routes `edit_ru|en`) with original + draft + locked glossary; same checks; if the
  edit fails, the checked draft stays current and the chapter goes to review.
- **No double payment**: results are stored as revisions before the job ends; a restart reuses a valid revision
  with the same key (source revision, locale, stage, prompt version, glossary version).
- **Source corrections** make translations of older revisions stale and send the chapter back to analysis.
- **Operating modes**: manual (nothing automatic), semi-automatic / automatic (scheduler queues the next
  chapters per novel and locale, `translation_chapters_per_tick`). Budgets stop work (`paused: budget`).
- **API** `/api/v1/novels/{id}/translations`, `/novels/{id}/translate` (range), `/chapters/{id}/translate`,
  `/chapters/{id}/translations/{locale}` (source blocks, current blocks, revisions), manual edit.
- **Admin**: novel → «Переводы» (status per chapter and language, start/restart) and the parallel editor
  (CN | RU | EN side by side, edit per block, findings highlighted, revision history with model and cost).

Tests (2026-12-10): `pytest` **150 passed** (11 new in `tests/test_translation.py`: RU/EN independently to QA
with locked names, no later knowledge in prompts, block-level repair, persistent failure → review, restart
without paying twice, source change → stale, rights per locale, names waiting for an editor, manual edit
checks, operating modes, API). Mock translator only (`tests/translation_mock.py`).

Limitations of Phase 4:
- Translation quality is not measured yet: needs live models (AI Benchmark Lab) and Phase 5 QA.
- No chapter/arc summaries in the context yet (Story Intelligence products, later phase).
- Global name change with preview/rollback across translated chapters: relock creates a new glossary version
  and new translations use it; rewriting already translated chapters is not built yet.

## AI Model Router and AI Benchmark Lab (2026-12-10, owner request)

Extends the Phase 1 router (task routes with primary + fallbacks, budgets, ledger). Migration 0010.

Delivered:
- **Catalog as data** (`backend/data/ai_catalog_2026-12-10.json`, `python -m app.cli seed-ai-catalog`):
  DeepSeek, Qwen (Alibaba Model Studio intl), OpenAI, Anthropic, Gemini with 13 models, prices from the
  providers' pricing pages on 2026-12-10 (source link and date per model), editable in the admin.
  Price rules: DeepSeek peak hours (×2, 01–04 and 06–10 UTC Mon–Fri), input-size tiers (Qwen Plus,
  Claude Haiku, Gemini Pro). Keys are read from server environment variables only; never stored, shown
  or logged by these features.
- **Free availability check** (`python -m app.cli ai-check`, admin button): each provider's model list
  endpoint, no generation, nothing billed; marks every catalog model available / not available.
- **Profiles Economy / Balanced / Premium**: full route sets (primary + 2 fallbacks for every task type,
  separate RU and EN translation/edit routes), applied in one step and audited. DeepSeek is the primary
  provider in all three; Premium uses Claude Sonnet 5.5 as literary editor and QA.
- **Ledger**: cached input tokens, fallback position, purpose (production / benchmark), prompt version;
  costs per call, per chapter and per novel (`/api/ai/costs/novels`, `/costs/novels/{id}/chapters`),
  model usage history (`/api/ai/model-history`), CSV export with the new columns.
- **Prompt versioning**: every distinct system prompt per task and version is recorded on use with its
  hash and full text (`/api/ai/prompt-versions`).
- **Fallback**: automatic on provider errors (unchanged); budgets stop work for every model (unchanged).
- **AI Benchmark Lab** (`/ai/benchmarks`): runs over chapters (max 5) or pasted authorized text, 1–8
  models, RU and/or EN, draft only or full processing (draft + edit), optional judge model. A run gets a
  cost estimate (peak prices, upper bound) and waits for admin approval before any call. Results: the
  9 criteria — 1–6 judge scores (anonymised outputs) + manual scores, automatic name consistency, missing
  blocks and Chinese remnants; 7 cost per 1000 Chinese characters; 8 cost per chapter; 9 seconds per
  chapter. Side-by-side view of the outputs against the original.
- Story analysis (paid task) is now **off by default** (`story_analysis_enabled`), so applying a profile
  never starts paid work by itself.

- **Atlas Cloud as primary provider** (owner decision 2026-12-10, migration 0011): OpenAI-compatible gateway
  `https://api.atlascloud.ai/v1`, key in env `ATLASCLOUD_API_KEY`. The availability check reads Atlas's public
  model list (no key, no cost), resolves exact model ids by display name, copies Atlas's live prices
  (input / output / cache) and verifies the key against the authenticated model list. Profiles now run on
  Atlas: Balanced = the owner's initial config (Qwen 3.5 Flash: analysis, extraction, memory, glossary,
  SEO; Qwen 3.7 Plus: RU/EN translation and editing; DeepSeek V4.1 Flash: independent QA; Qwen 3.6 Plus:
  complex plot/relationship analysis; Qwen 3.8 Max: reserve). New task types `glossary`, `plot_analysis`,
  `seo`. Direct DeepSeek/OpenAI/Anthropic/Gemini/Qwen providers stay in the catalog as alternatives.
- **Reasoning switch** per route (default / off / on) and per benchmark run; applied only where the model's
  catalog entry defines the request parameter (Qwen: `enable_thinking`); models without a known switch run
  unchanged. Whether Atlas passes the parameter through is verified by the first approved test.

Tests (2026-12-10): `pytest` **157 passed** (7 in `tests/test_ai_lab.py`: price rules, catalog and
profiles, availability check without keys in output and without billing, fallback and ledger detail,
benchmark approval and comparison, API).

Limitations:
- Prices are copied from provider pages and must be re-checked when providers change them.
- Judge scores come from a model and are an aid; manual scores and spot checks remain necessary.

## Adaptation-First and Qivara Drama integration (2026-12-11, owner request)
Factory does not keep a drama catalog: Qivara Drama owns dramas, posters, dates, episodes, popularity. Factory keeps only a reference (`drama_adaptations.external_ref` = Drama's drama_id + snapshot cache) and owns source search, import, translation, publication and the production queue.
- Migration 0012. Models in `app/models/adaptation.py`: ContentCluster (= work_id, permanent id shared with Drama/Website/Growth/News/Shop), ClusterMember, SignalObservation, ClusterAnalyticsDaily, PremierePlan, Collection(+Item), BatchOperation, InboundEvent (idempotent inbox).
- `app/services/adaptation/`: clusters, integration (HMAC-signed inbound/outbound, DramaClient, outbox consumer), source_search (resolvers: Drama claim, own library, AI suggestion opt-in, manual; retry schedule 24h/72h/7d/14d; "not found yet" is never "original screenplay"), priority (0–100, weights 25/20/20/15/10/10 editable, only known components, coverage shown, lower queue for unconfirmed), premiere (cost/duration/recommended start, recomputed on date change), pipeline (11-step processing of each new drama, collection "Chinese Drama Adaptations 2026" with boost), handlers (Drama events), batch (7 bulk operations with spend caps, pause/resume/cancel), views (Drama–Novel Pipeline table, 9 discovery sections, SEO EN/RU with hreflang/canonical only for eligible pages, crosslinks, analytics).
- API: admin `/api/v1/adaptation/*`; internal `/internal/v1/*` for Drama and Website (events inbox, works, links, crosslinks, seo).
- Admin: /adaptation (pipeline table, bulk buttons, weights), /adaptation/discovery, /adaptation/works/[id].
- Contract: `docs/QIVARA_INTEGRATION_API.md` (also includes Drama media library and Immersive Reading package contracts).
- Without Drama connection configured: outbound events are a no-op, everything is tested against a mock Drama (`tests/test_adaptation.py`).
- Settings needed: QF_DRAMA_API_URL, QF_DRAMA_API_TOKEN, QF_DRAMA_INBOUND_TOKEN, QF_DRAMA_HMAC_SECRET, QF_WEBSITE_INBOUND_TOKEN, QF_WEBSITE_HMAC_SECRET; admin settings website_base_url, drama_base_url. AI source search off by default (source_search_ai_enabled, cap $0.01/drama). Translation queue takes confirmed links only (adaptation_queue_match_statuses).
- Deploy: run `seed-ai-catalog` then re-apply the profile so the `source_identification` route exists.
- 170 tests.

## Illustration Engine — Drama Stills First (2026-12-11, owner request)
Images come first from the adaptation's stills in Qivara Drama's media library, then AI art, else no image. Text and translation never wait for illustrations.
- Migration 0013: media_refs (Drama asset references, interim and generated assets; rights, quality, analysis, pgvector embedding), visual_search_requests, illustration_profiles (mode, frequency, budget, Visual Style Bible, generation model), character_visuals (visual side of Story Intelligence characters: drama character, actor, permission, portraits, consistency prompt), illustration_slots (places in chapters on stable block ids).
- AI router: multimodal messages (images), `embed` and `image` operations (OpenAI-compatible /embeddings and /images/generations; Anthropic image input). Image models need a per-image price in the catalog (`price_rules.per_image`), otherwise no paid call. New task types: image_analysis, illustration_planning, image_generation, embedding, visual_bible.
- `app/services/illustration/`: sources (adapter registry with availability and settings), media (Drama events, pull, interim upload/URL/official gallery, dedupe SHA-256 + pHash + embedding, technical quality, rights gate), analysis (once per image, shared with Drama), planner (original text, frequency, key events, never inside dialogue), matching (Illustration Match Score, exact vs atmospheric, spoiler / not-met-yet / contradiction exclusions, targeted search), generation (only after stills, modes, budget, Style Bible, no actor likeness), placement (review, rights gate, chapter placements event, publish), bible (Style Bible, character registry, spoiler-safe card), costs (per novel and collection, budget gate), pipeline (link confirmed → discovery, profile, characters, estimate; scheduler tick).
- Admin: /illustration (13 Illustration Studio sections) and /illustration/chapters/[id].
- Defaults: Drama Stills First for confirmed adaptations, key events only, 2 images per chapter (4 in key chapters), novel budget 0 = no paid illustration work, editor approval required (illustration_auto_approve off).
- 177 tests.

## Immersive Reading Standard + Digital Collector's Edition (2026-12-11, owner request)
One stage (no parallel systems): it reuses Story Intelligence, translation, Adaptation-First and the Illustration Engine.
- Migration 0014: design_templates (13 built-in publishing templates, admin-editable), book_design_systems (per novel: concept, palette, typography, ornaments, separator, cover/chapter/quote/portrait/encyclopedia/illustration style, accents; readability report; draft → approved), editions (one per work: manifest, version, state, readiness, quality scores, rights status, production cost, reading config, pilot flag), edition_assets (cover / banner / chapter banner with mobile and desktop crops, EN/RU alt), chapter_presentations (one EN/RU package per chapter), quote_cards; media_refs gained variants + LQIP.
- `app/services/edition/`: templates, design (AI task book_design adapts a template; themes stay the shared Qivara pairs; each book colour adjusted per theme to 3:1; body ≥16px, line height 1.5–2, measure 45–80), assets (no posters or text-heavy images; WebP/AVIF thumb/mobile/desktop + LQIP; rights gate), collections (characters, world, relationship graph, all spoiler-pruned by chapter), quotes (AI task quote_selection; texts only from approved translations), presentation (chapter package), readiness (weights 25/15/10/15/15/10/5/5 editable; score over known components with coverage; rights hard gate), manifest (Edition Manifest, version only on change, states, pilot of 3 confirmed pairs, bulk off until the owner opens it).
- API /api/v1/edition (Studio) and internal endpoints for the Website (§10.1 of QIVARA_INTEGRATION_API.md v1.2). Scheduler builds pilot editions (all editions once edition_bulk_enabled).
- Admin: /edition (Edition Studio, linked from Illustration Studio): editions table, pilot, readiness and rights, design system with per-theme colours, cover/banner choice, chapters, quotes, collections with reader position, reading modes, previews (card, novel page, chapter, character card, world entry; mobile and desktop; 4 themes), weights and templates.
- Not built: separate character/world/relationship events (carried in the manifest), music (off; licensed metadata only), AI models for book_design / quote_selection (routes need the owner's model choice; until then the template default is used, labelled "not adapted yet").
- 181 tests.

## Credentials and decisions needed from the owner
- **Authorised Chinese sources** (URLs + proof of permission) for real adapters, and the novel(s) for the
  first end-to-end milestone. For the candidate sites: the terms review result and, per work, the licence
  (text ingestion, RU/EN translation, territory, dates). Domains for ReadTheDrama and MyDramaNovel.
- **AI provider keys** (any of DeepSeek, Qwen/DashScope, OpenAI, Anthropic, Gemini) and approval to set
  `QF_AI_LIVE_CALLS_ENABLED=true`, plus budget limits.
- **Telegram** bot token and chat id.
- **VPS access** (Hostinger, Ubuntu 24.04) and approval before any production deployment or DNS change for
  `studio.qivara.fun`.
- Optional: S3-compatible storage (e.g. Cloudflare R2) for off-site backups and media.

### Operator CLI for server-side runs (2026-12-10)
- `app.cli prepare-source <domain> --novel-url URL --by WHO`: owner attestation, preset adapter test on that novel, activation (same code as the admin buttons, `app/services/sources/owner_ops.py`).
- `app.cli import-test URL --limit 3 --by WHO`: add novel + import its first N free chapters, waits and prints chapter status.
- `app.cli benchmark-create --novel-url URL --chapters 1,2,3 --models a,b --judge j --reasoning off|on --name N --by WHO [--approve-by WHO --max-cost USD]`: creates a run, prints the estimate; approves only under the cost cap. `app.cli benchmark-show <id>` prints status and summary.
- robots.txt is always fetchable even when a source has a path allowlist (fix for jjwxc, allowlist /onebook.php).
- Reasoning on: router adds 16 000 output tokens of headroom (thinking counts as output); an empty answer is recorded as paid but failed and the next fallback model is tried; benchmark marks it failed. Benchmark estimate for reasoning on now includes that reserve.
- KnowledgeState is created insert-or-ignore (two runs on one novel no longer collide). import-test turns monitoring off for the test novel.
- DeepSeek models: catalog reasoning switch {"thinking": {"type": "disabled"|"enabled"}} (DeepSeek API docs; Atlas pass-through not yet verified) and thinks_by_default, so they always get the 16k headroom. Re-seed fills reasoning_params where empty.
- Benchmark mirrors production: up to 2 repair rounds for missing/empty/untranslated blocks with the same model; a partial edit keeps draft blocks; empty output counts every block missing; stop reasons, draft_missing and repair_calls in metrics; judge limit 6000+1000×models and a judge failure is recorded as judge_error.
- A paid call with empty output is reported with its cost (ProviderError details spent_cost) and counted in the benchmark result and run total.
- Prompts carry short block ids (b1, b2, ...) instead of the long stored ids; answers are mapped back (also "2" or "B2"). Real-run finding: Qwen echoed long ids wrongly and those blocks were silently dropped.
- 163 tests.

## Qivara Drama — stage 1, Provider Tester (2026-12-11)

Spec: `QIVARA_DRAMA_SPEC.md`. Details and provider research: `docs/QIVARA_DRAMA.md`.
- Migration 0012 (up/down/up and `alembic check` clean): dramas, episodes, providers, video sources, novel links,
  import jobs, check runs/results, reports, user watch states.
- Import TXT/CSV/JSON/manual/TMDB ID, idempotent, exact identity only; the owner's 60-title list imports as 60
  dramas (year 2026 stored as unverified), re-import changes nothing.
- Adapters: MOCK (fixtures), YouTube Data API v3 and TMDB (official docs, tested with httpx.MockTransport only),
  Kodik/MoStream/DramaBos/Movies Nexus/DramaAPI report BLOCKED with the reason and never send a request.
- Check runs on the job queue: 429/timeout → retry with backoff, persistent failures end the run as `partial`,
  daily unit budget, results idempotent per run × drama × provider, keys scrubbed from errors and evidence.
- Reports: matrix, long/short separately, full-series coverage, RU/EN audio and subtitles separately, embed, geo,
  error rate, latency, units/cost, gaps, test-based priority suggestion; CSV/JSON export.
- Tests: `tests/test_drama.py` 29 passed. Full suite: 190 passed, 1 failed (pre-existing failure
  `test_ai_lab.py::test_benchmark_repairs_missing_blocks_and_counts_empty_output`, also fails on the fix3 baseline).
- CLI run with the real job engine on the dev DB: 60 dramas × 8 providers; mock found 3/ambiguous 1/errors 3,
  all real providers BLOCKED (no keys / no verified contract).
- Not verified: any live provider call (no keys provided), public player (stage 3), scheduler (stage 4).

## QIVARA MASTER V3 merge (2026-12-11, stage 00 plan M1–M3)

One branch for Factory, Drama and Qivara Core (`merge/v3`). Plan and audit: project folder
`QIVARA_MASTER_V3/00_AUDIT_OUTPUT/`.
- History: laptop `main` (baseline 1e535ec) → Core patch (Drama team, unchanged) → Grok branch (Dailymotion RU
  ordinals) → Factory line from the project folder (Adaptation-First, Illustration Engine, Collector's Edition,
  AI router and benchmark fixes).
- One migration chain: 0012 drama_provider_tester, 0013 qivara_core_registries (Drama team ids kept),
  0014 adaptation_first, 0015 illustration_engine, 0016 collector_edition (Factory, were 0012–0014),
  0017 registry_unification. Production is on 0011, so no applied revision changed its id.
- 0017: Core owns the work registry. `content_clusters.id` is now a foreign key to `core_works.id`, i.e. the
  canonical_work_id. New clusters take their id from the registry (`registry.ensure_work_for_candidate/novel`);
  a provisional cluster (drama whose original is unknown) gets a provisional work and keeps its id when the
  original is identified (the registry's own work is merged into it). Existing clusters are backfilled; a cluster
  whose novel/candidate already had a work gets a work row with its own id marked `merged_into` that work.
  Illustration, Edition, premiere plans and collections key on the cluster id, so they use canonical_work_id
  without changes.
- Not done yet (next, stage 01/02): one admin section for adaptations (`/adaptation` Factory and `/adaptations`
  Core both kept), one priority formula (V3 weights 25/20/20/15/10/10; Core's Translation Priority Score still
  separate), one event catalogue, Factory→Drama HMAC client off (in one backend Drama is read directly; the
  client only sends when QF_DRAMA_API_URL is set, which production does not set), cluster_members →
  core_adaptation_links/core_work_localizations sync.
- Checks: ruff clean; pytest 245 passed, 1 skipped (needs the owner's title list file); alembic upgrade head,
  downgrade 0011, upgrade head, `alembic check` clean; 0017 backfill tested on sample rows incl. the duplicate case
  and re-run; frontend `tsc --noEmit` and `next build` clean.

## Qivara Drama: information portal, not a video aggregator (2026-12-11, ADR-0002)

Owner decision: no full-episode players, no Provider Tester, no video aggregation/monitoring/proxying, no
third-party dubs/subtitles. Existing code kept and switched off; nothing deleted.
- Setting `drama_video_providers_enabled` (default false): `/api/v1/drama/providers*`, `/check-runs*`,
  `/results/*/manual`, `/dramas/*/manual-links` answer 410; job `drama.check_run` is skipped; CLI `drama-check` and
  `drama-seed-providers` refuse; admin menu hides Providers and Tester. `/dramas/{id}/watch` returns only confirmed
  official platforms (no on-site playback, no search links).
- Full pre-switch code: branch `archive/drama-video-providers`. Tables and data unchanged.
- Tests: `tests/test_drama_archived_video.py`; the archived-code tests turn the flag on for themselves.
- Next (stage 02/04): Official Trailer (YouTube, official channels, nocookie, click-to-load), Where to Watch with
  region/languages/access/last-checked, people/characters/studios/events, Personal Drama Tracker (Website-owned),
  demand by work and locale (EN/RU) in Core.

## Translation Lab & Multi-Model AI Engine (2026-12-11, owner request)

Plan: phases A–H, gap analysis in the project folder (`QIVARA_MASTER_V3/TRANSLATION_LAB/GAP_ANALYSIS_AND_PLAN.md`),
approved by the owner 2026-12-11 21:06 UTC. Owner rule: all new models are connected through the Atlas Cloud key.

- Owner decisions applied to the catalog profile "balanced": translation and editing on DeepSeek V4.1 Flash
  (reasoning off; reserves Qwen 3.7 Plus, Qwen 3.8 Max); QA on Qwen 3.7 Plus (reasoning off; reserve Qwen 3.8 Max),
  so the translator never checks its own work.
- **Phase A — Provider Registry: done.** Migration 0018 adds to `ai_providers`: auth_type (bearer / x-api-key /
  x-goog-api-key / none, used by the OpenAI-compatible adapter), connection_status, connection_error,
  last_connection_check, remote_model_count, rate_limits, data_policy (provider terms as checked by a person).
  `app/services/ai/registry.py`: free connection check, the provider's model list with prices marked against the
  registry, import of chosen models (ids, prices, context and output limits only from the provider's list; imported
  models start disabled; a model without a published price cannot be enabled, and the router refuses any paid
  model without a price). OpenRouter-style per-token prices are converted to per-1M. Budgets gain scope
  `provider` (scope_value = provider name). Presets: Atlas Cloud, OpenRouter (optional), custom OpenAI-compatible.
  API: `GET /api/ai/provider-presets`, `POST /api/ai/providers/{id}/check`, `GET /api/ai/providers/{id}/remote-models`,
  `POST /api/ai/providers/{id}/import-models`. CLI: `ai-remote-models [--provider] [--match glm,minimax]`,
  `ai-import-models --ids ...`. Admin /ai: provider status and check button, provider model list with import,
  model enable switch; /costs: provider budgets. Tests: tests/test_provider_registry.py.
- **Phase B — tariffs, cost accounting, budgets, protection: done** (owner accepted phase A 2026-12-11 21:31 UTC
  and set the phase B requirements). Migration 0019:
  - `ai_model_prices`: price history; a row on every tariff change (catalog, provider list, import, manual edit);
    backfilled with current prices. Every ledger row stores `price_id` and a `price_snapshot` (list and effective
    prices) of the tariff in force at the call.
  - `ai_models`: model_family (only from the provider's id/name), reasoning_price_per_mtok, supported_features,
    supported_languages, benchmark_status.
  - `usage_ledger`: reasoning_tokens, attempt / first_attempt_id (each retry is its own row), error_type,
    cost_basis (provider_usage = confirmed; estimate = no usage reported or unknown outcome), idempotency_key,
    resolved_by. Statuses: reserved | settled | failed | unknown | released.
  - `ai_circuits` (circuit breaker per provider and per model), `ai_events` (error and stop journal),
    `ai_response_cache` (answer of a settled paid request, 72 h).
  - AI Router: Pause (no request at all) and Global AI Kill Switch (no paid request) are checked in the router
    before every attempt, for production, benchmark and test calls alike; held jobs return to the queue without
    using an attempt and continue on Resume (the jobs table is the queue, so a restart loses nothing). Retries only
    where a retry cannot pay twice (429, 5xx, connection never made): `ai_max_retries` (2) with exponential
    backoff and jitter, Retry-After honoured, then the next fallback. A timeout or dropped connection after
    sending is recorded as `unknown` and never repeated (not on a fallback either); its estimate stays counted and
    the identical request is refused until a person settles it (AI Operations). Insufficient balance or rejected
    key opens the provider's circuit at once; 5 consecutive failures open a model's circuit for 5 min, then one
    trial call. Duplicate protection: an identical paid request in flight is refused, under the same advisory lock
    as the budget reservation (atomic for parallel workers); an identical settled request gets the stored answer.
    Benchmark runs and forced retranslation skip the cache. The Anthropic SDK no longer retries on its own.
  - Budgets: scopes global, provider, model, novel, chapter, locale, task_type, purpose (benchmark = Translation
    Lab budget); day / month / total; 80% alert, hard stop at 100%; unknown-outcome calls count at their estimate.
  - Atlas Cloud price list: reads `price.actual` (discounted price in force), `contextLength`,
    `maxCompletionTokens`, `displayName` (bug in phase A found on the server: prices were not read).
  - Catalog seed now refreshes the definition of the active profile too, so re-applying it gives the owner's
    current choice. API: `/api/ai/control`, `/api/ai/events`, `/api/ai/circuits`, `/api/ai/unknown-calls`,
    `/api/ai/models/{id}/prices`, `/api/ai/costs/breakdown` (EN/RU, outcome, provider, model, task, purpose;
    confirmed vs estimated), `/api/ai/costs/accepted-chapters` (cost per accepted chapter per language, everything
    included). Admin: /ai/operations. Tests: tests/test_ai_phase_b.py (concurrency vs budget, queue survives
    pause/resume, timeout not repeated, backoff, circuits, cache, scopes, Qwen and DeepSeek from the catalog on
    mock answers); 270 passed, 1 skipped. Not deployed; no paid calls.
- Next: phase C, Qivara Translation Lab.

## HY-MT and model families: Model Registry and Translation Lab extension (2026-12-16, owner request)

Two owner requests of 2026-12-16, folded into one plan, one stage at a time, each with acceptance:
(1) Tencent Hy-MT machine-translation models, OpenRouter, custom and self-hosted endpoints, specialized MT adapter;
(2) dynamic registry for 15 families (Qwen, DeepSeek, Kimi/Moonshot, GLM/Zhipu, MiniMax, Doubao/Seed, Hunyuan,
ERNIE, StepFun, Mistral, GPT, Claude, Gemini, plus MiMo and Hy-MT), chain comparison, blind review, several AI
judges, genre ratings and per-language/genre production profiles. Owner change of 2026-12-11 rule: OpenRouter
(key `OPENROUTER_API_KEY`) is now allowed alongside Atlas Cloud.

| Stage | Content | State |
|---|---|---|
| 1. Registry | model types, dynamic families, presets (OpenRouter, custom, self-hosted, direct vendor APIs), Hy-MT specs and official templates | **Accepted 2026-12-16 09:37 UTC** (see ACCEPTANCE.md) |
| 2. Model Capability Registry + Translation Adapter (LITERARY domain profile), started 2026-12-16 with owner approval | capabilities per model version and endpoint (confirmed / declared / unverified), official templates per version, terminology, context, style, formatted/delimiters, token-aware chunking with block ids, work memory + Character Identity Lock, assembly, completeness, context overflow / truncated answer | **Accepted 2026-12-16** (preliminary 10:05 UTC, final with the merge of PR #4; see ACCEPTANCE.md) |
| 3. Translation Lab | new Lab on the Translation Engine (migration 0022): datasets, four configurations, blind review, independent AI judges + automatic checks + human review, economics (forecast vs actual), rankings, owner approvals as records; admin /translation-lab | Done, awaiting owner acceptance (not deployed) |
| 4. Self-hosted endpoints | own GPU endpoint in the admin, GPU-hour / processing / idle accounting, cost per chapter (endpoints with auth `none`, GPU-hour pricing instead of per-token) | Not started |
| 5. Live import and estimate | import from Atlas Cloud and OpenRouter, current prices, budget estimate for paid tests, owner approval | Needs the owner: hosts and key |

**Stage 1 — done (not deployed).** Migration 0020:
- `ai_models.model_type` (`general_llm` | `machine_translation` | `embedding` | `image_generation`, default
  general_llm), `spec_key`, `prompt_template_set`. Existing models keep general_llm.
- `ai_model_families`: key, title, vendor, patterns, mt_patterns, position, docs_url, direct_api, enabled, source,
  note. Seeded from `backend/data/ai_model_families.json` on first read (or `python -m app.cli seed-model-families`),
  then edited in the admin; re-seeding never overwrites admin edits. Detection uses the provider's own id/name only;
  no family match = family empty, set by a person. `mt_patterns` mark dedicated MT models (Hy-MT, Qwen-MT,
  Doubao Seed-Translation).
- `backend/data/mt_model_specs.json`: official facts read from Tencent's repositories (Hy-MT @13c207d,
  Hy-MT2 @b3e25e3, Hy-MT3 @b163a1f): models HY-MT1.5 1.8B/7B, Hy-MT2 and Hy-MT3 1.8B/7B/30B-A3B; max context
  8192 (Hy-MT2/3; not stated for 1.5), max_tokens 4096, recommended sampling (1.8B/7B: temperature 0.7, top_p 0.6,
  top_k 20, repetition_penalty 1.05; 30B-A3B: 0.7 / 1.0 / -1 / 1.0), no system prompt, and the verbatim official
  prompt templates per version (ZH and EN instructions: default, terminology, style, personalization,
  delimiters, background context; HY-MT1.5: default, terminology, contextual, formatted `<sn>` tags).
- Import (`registry.import_models`, catalog seed, manual model creation) sets family and type; a matching spec sets
  `spec_key`, `prompt_template_set` and fills context / max output only where the provider publishes none.
  Provider lists show family and an MT badge.
- MT guard: a MACHINE_TRANSLATION model is never called with our long LLM prompts. Task routes refuse it (API 400,
  hidden in the admin route form); the router skips it unless the request comes from the MT adapter
  (`AIRequest.adapter = "mt"`, stage 2) and records an `mt_guard` event. No ledger row, nothing billed.
- Presets: OpenRouter (`https://openrouter.ai/api/v1`, `OPENROUTER_API_KEY`, public list with prices),
  custom OpenAI-compatible, self-hosted GPU endpoint (registration only; nothing rented or deployed), and direct
  vendor APIs generated from the family registry (base URL and key variable per vendor; to be confirmed by the
  free connection check before use; MiMo has no base URL yet).
- API: `GET/POST /api/ai/families`, `PATCH /api/ai/families/{id}`, `POST /api/ai/families/reclassify`,
  `GET /api/ai/mt-specs`; models carry model_type, spec_key, prompt_template_set; `/api/ai/meta` lists model types.
  CLI: `seed-model-families`, `ai-add-provider --preset openrouter`; `ai-remote-models` shows max output and MT.
  Admin /ai: family table (add, enable/disable, reclassify), model type column and selector, MT badge.
- Live lists read 2026-12-16 (free, no inference; hosts allowed by the owner): OpenRouter confirms
  `tencent/hy-mt2-1.8b` $0.044 / $0.177, `tencent/hy-mt2-7b` and `tencent/hy-mt2-30b-a3b` $0.074 / $0.295 per 1M
  tokens, context 8192, max output 4096; OpenRouter accepts only max_tokens, stop, temperature (+ response_format /
  structured_outputs on 7B and 30B) for them, not top_p / top_k / repetition_penalty. Atlas Cloud has no Hy-MT model
  (only Tencent general models hy3 / hy4). Hy-MT1.5 and Hy-MT3 are on neither gateway: self-hosted only.
- Owner's additional requirements (Model Capability Registry, Domain Profiles, adapter, Lab comparisons, GPU) are
  recorded in `docs/TRANSLATION_ROADMAP.md`.
- GitHub: stage 1 merged into `merge/v3` through PR #1 (merge commit 3648fd3, 2026-12-16). GitHub Actions had
  never run in this repository until 2026-12-16 09:28 UTC; PR #2 adds a manual trigger (`workflow_dispatch`), checks
  unchanged. CI on 36abfcd (= 3648fd3 + that trigger): push, pull_request and manual runs all green; backend ruff
  clean and pytest 274 passed, 1 skipped; frontend typecheck and build pass. The skipped test
  (test_qcore.py::test_project_title_list_imports_without_duplicates) needs a project file that is not in the repo
  (owner's 60-drama title list); unrelated to stage 1. Final owner acceptance 2026-12-16 09:37 UTC.
- Tests: tests/test_model_families_mt.py (families as data and admin-extensible, spec facts and templates,
  OpenRouter import of the three Hy-MT2 ids as MT with prices converted per 1M, MT guard with no ledger row,
  API, presets, route refusal). Full suite: 274 passed, 1 skipped; ruff clean; alembic 0020 up / down / up and
  `alembic check` clean; frontend `tsc` and `next build` pass. No paid calls; kill switch, budgets, price history,
  ledger, audit log and retry tracking untouched.

**Stage 2 — accepted 2026-12-16 (not deployed).** Migration 0021. Code in
`backend/app/services/translation/engine/`; all tests on mock endpoints, no paid inference, no GPU, no deploy.
- Model Capability Registry (`ai_model_capabilities`): one row per model (= model version on one endpoint) and
  capability key: languages, context window, max output, terminology, glossary, context, formatting preservation,
  system prompt, structured output, batch, streaming, reasoning, embedding, deployment type, license, commercial use,
  data retention, supported sampling params. Status confirmed / declared / unverified, plus source, check date,
  note, who set it. Seeded on import: the provider's own list -> confirmed (context, max output, supported params);
  Hy-MT spec -> declared; nothing known -> unverified. A weaker source never overwrites a stronger one; admin edits
  via API are audited. Limits are per model row: Hy-MT2 8192/4096 are NOT copied to HY-MT1.5 (stays unverified).
- Universal adapter interface (`adapters.py`, version ta-1) with two implementations:
  MachineTranslationAdapter (official Hy-MT templates per version 1.5 / 2 / 3, modes default / terminology / context,
  Chinese instructions for ZH source, no system prompt, only endpoint-supported sampling params sent, dropped ones
  recorded) and GeneralLLMAdapter (existing block-id JSON contract from the chapter pipeline). The router lets an
  MT model through only for `adapter = "mt"`.
- Segmentation and chunking (`segments.py`): paragraphs, dialogues, headings, separators and blank lines keep their
  ids; chunk budget from the smallest context window / max output among the job's models, the template overhead,
  glossary + context size and expected output length per language (RU x2.0, EN x1.6 of source tokens) with a 15 %
  margin; long segments split by sentence, then clause, ids `p7#1`, `p7#1.2`; assembly restores order and structure.
- Direct independent ZH->RU and ZH->EN jobs (`translation_jobs`, `translation_chunks`): each chunk is committed
  (checkpoint); context overflow or truncated answer -> chunk split and retried; structure mismatch -> segment by
  segment; failing segments retried alone; then fallback to the next model (e.g. Hy-MT -> general LLM); unrecoverable
  segments marked, job ends `review_required`, never silently dropped.
- Quality detectors (`quality.py`, reusing pipeline checks): missing segment, untranslated Chinese, repetition,
  duplicate of previous segment, commentary, abnormal length, lost dialogue marker, structure mismatch, truncation.
- Integration without duplication: every call goes through `router.complete_with_model` -> usage ledger, budgets,
  price history, retries, circuits, kill switch / pause, audit log. A held job keeps finished chunks and resumes
  without paying for them again.
- Raw MT output stays in `translation_jobs.output` (with attempts per chunk); `save-draft` copies it into the
  chapter as a separate `draft` revision only if the source revision is unchanged; it never replaces the edited
  literary version or changes chapter status.
- Reproducibility: frozen job config (models, endpoints, adapter + template version, params sent, domain profile,
  glossary and context with SHA-256, source revision + SHA-256) with config hash; per attempt: request hash,
  ledger id, tokens, cost, stop reason, latency.
- Domain profiles (`domain.py`): only LITERARY implemented; the other seven names exist and refuse with
  "on the roadmap". Chapter jobs take identity-lock terms, gender notes and the analysis context of Story
  Intelligence (chapter must be analyzed).
- Translation Lab data: each job stores per-model per-chunk results, costs, tokens, latency and findings, ready for
  stage 3 comparisons.
- API: `GET /api/ai/capability-keys`, `GET/PUT /api/ai/models/{id}/capabilities[/{key}]`,
  `POST .../capabilities/seed`, `GET /api/translation-engine/domains`, `POST/GET /api/translation-engine/jobs`,
  `GET .../jobs/{id}`, `POST .../jobs/{id}/run` (Celery job `translation.engine_job`), `POST .../jobs/{id}/save-draft`.
- Tests: tests/test_translation_engine.py (18). Full suite 292 passed, 1 skipped (same file-dependent test);
  ruff clean; alembic 0021 up / down / up and `alembic check` clean. Frontend unchanged.
- Final stage 2 checks (owner, 2026-12-16 10:05 UTC), all on mock endpoints, tests `test_1..test_11` in
  tests/test_translation_engine.py:
  1. worker dies after the provider answer, before the checkpoint: the answer is in the call journal
     (`translation_calls`, own transaction) and is replayed on resume; one ledger row per chunk, not two (checked with
     the response cache off).
  2. double delivery / two workers: a job lease (`lease_owner`, `lease_until`, atomic claim); the second worker gets
     `busy` and pays nothing; an expired lease is taken over; a checkpoint is written only while the lease is ours and
     a chunk finished by someone else is not overwritten; "run" twice creates one queue job.
  3. ledger + checkpoint idempotency: re-running a finished job is a no-op; every paid ledger row carries the
     router's idempotency key. NOT exactly-once billing: if a worker dies inside the provider call, the router keeps
     the row `reserved`/`unknown` and the duplicate guard refuses a resend until a person settles it; a provider
     without idempotency keys may still bill an interrupted request.
  4. bounded work: split depth <= 4, requests per chunk <= 8 + 4 per segment (every request counted); beyond that
     segments go to review (`call_limit`, `context_overflow`, `truncated`).
  5. unverified context window / output limit -> conservative 4096 / 1024, recorded as `limits_basis`.
  6. RU and EN: separate jobs, terminology, context, chunks, journal and results; a held RU job does not touch EN;
     no Russian text in EN requests.
  7. Identity Lock: every split part and every fallback model gets the approved names present in it; after assembly
     names are checked again on whole segments (`stage: assembled`); the lock is snapshotted on the job.
  8. budgets: the router reserves before every request, retries, splits and fallbacks included; a refusal holds the
     job, no fallback goes out; optional job cost cap `max_cost` checked before each request.
  9. spoiler boundary: chapter context comes from `knowledge_at(chapter sequence)`; test checks that later facts and
     later entities are absent.
  10. a job with missing segments cannot be saved at all; a job with blocking findings is saved only as an
     `invalid` draft; a `completed` job with blocking findings is refused as inconsistent.
  11. `jobs.verify()` (also in job detail API): config, source, terminology, context and Identity Lock hashes,
     glossary version, knowledge revision, models with template set and limits basis.
  Full suite 303 passed, 1 skipped; ruff clean; alembic up / down / up + check clean.
- Where the engine is connected (owner asked that this is not lost): admin pages for capabilities and engine jobs
  are part of stage 3 (Translation Lab UI); connecting the engine to the automatic chapter pipeline is a separate
  stage 6 "Production integration", only after the real benchmark (stage 5) and the owner's approval of the chosen
  profiles. Recorded in docs/TRANSLATION_ROADMAP.md.

**Stage 3 — Translation Lab: done, awaiting owner acceptance (not deployed).** Migration 0022, code in
`backend/app/services/lab/`, API `/api/lab/*`, admin `/translation-lab` (experiments, new experiment, datasets,
rankings, owner approvals), `/translation-lab/{id}` (forecast, approval, run, side-by-side comparison, review) and
`/translation-lab/engine` (capability registry editor and engine jobs: the stage 2 admin pages). All tests on mock
endpoints; no paid request, no GPU, no deploy.
- Datasets (`lab_datasets`), versioned and frozen: reference set v1 (`backend/data/lab/reference_v1.json`, 11
  original passages written for the Lab: xianxia, xuanhuan, wuxia, historical romance, modern romance, urban
  fantasy, system novel, dialogue, complex description, idioms, ensemble scene with many characters and terms; terms
  and locked names in RU and EN); own text (paste or .txt upload, up to 30,000 characters); a catalog chapter
  (current source revision, locked names RU/EN, spoiler-safe background; read-only).
- Experiments (`lab_experiments`, `lab_runs`): one target language each (CN→RU and CN→EN never mixed), up to 8
  configurations of the four kinds GENERAL_LLM / MACHINE_TRANSLATION / MT + LLM Editor / GENERAL_LLM + LLM Editor,
  any models, providers, endpoints, parameters, chunk size, with or without glossary, context and Identity Lock;
  1–5 repeats (repeats bypass the response cache) for stability; frozen configuration hash.
- Stages kept apart per run: original (dataset), raw translation (a Translation Engine job, purpose benchmark),
  literary edit, automatic checks, AI judges, human review and corrected copy, final.
- Evaluation: versioned rubric (`lab_rubrics`, rubric-v1 = owner's weights 25/20/15/10/10/10/5/5, critical types,
  judge prompt); independent judges (a translator or editor of the experiment cannot judge); automatic checks
  (missing, untranslated, repetition, added content, terminology, Identity Lock); human scores, critical errors and
  edited copy (edit volume). A result without human review is "preliminary"; a single judge is labelled as such.
  Critical errors, lost text and Identity Lock violations are counted apart and rank a configuration below all
  configurations without them, whatever its average.
- Blind: configurations get shuffled letters; API and UI hide models, providers and judges until an admin reveals
  (audited); blind experiments stay out of rankings until revealed.
- Economics per run and configuration: primary translation, retries (splits, segment retries, fallbacks), editing,
  QA/judges, total, per 1,000 Chinese characters, per chapter, novel forecast, tokens, time, errors, edit volume;
  forecast (before the run, with a 25 % retry reserve) stored apart from actual costs.
- Runs only after approval; paid models need a maximum budget and the confirmed forecast sum; the experiment budget is
  checked before every engine, edit and judge request (held, resumed without paying twice); global budgets, ledger
  and kill switch apply through the AI Router. The Lab may test models disabled for production routes
  (`allow_disabled`, purpose benchmark only; they still need a price).
- Rankings by language, genre and configuration kind; owner approvals (`lab_approvals`) record a configuration for
  a future Economy / Balanced / Premium profile and require human-reviewed results; they change no route or profile.
  No automatic winner, nothing reaches production.
- `python -m app.cli lab-demo`: offline demo (labelled mock provider, two [MOCK] experiments).
- Real benchmark plan for the owner: `docs/TRANSLATION_LAB_BENCHMARK_PLAN.md` v2 (2026-12-16): phased P0–P5 with
  stop points (judge calibration, screening of 11 translators, finalists on 6 real chapters, stability, report);
  1,388 requests, forecast $8.87, with reserve $11.09, phase caps $12.50 of the $20 cap. Not run; spending not approved.
- Final read-only audit (owner request 2026-12-16 12:31 UTC): `docs/TRANSLATION_LAB_AUDIT_2026-12-16.md`, findings
  A1–A11 (A4 high: parallel runs of one experiment). Hand-over for another agent: `HANDOVER.md`.
- Audit remediation (owner's decision 2026-12-16 16:47 UTC, mock only), migration 0023: A4 experiment lease +
  heartbeat, unit claim, one engine job per unit, journal of editor / judge calls (`lab_calls`), unknown outcomes held
  and never re-sent; A2 approved hash + paid status re-checked before every run and call; A3 paid engine jobs need an
  admin approval (config hash + maximum budget); A5-budget upper-bound reservation and budget hierarchy (campaign,
  phase shared by its experiments, experiment, unit; cost scopes on the ledger; unallocated reserve never spendable);
  A11 prompt registry upsert; A5 prompt texts + SHA-256, MT spec hash, `verify()`, new experiment versions (and a fixed
  criteria order in the judge prompt); A7-review versioned reviews, several reviewers, explicit final score,
  revocable / superseded approvals; A8-inj injection dataset `backend/data/lab/injection_v1.json` + tests; A1 lab-demo
  refused in production, demo models disabled, no mock provider on production routes. Tests:
  `tests/test_lab_remediation.py` (24). Full suite 340 passed, 1 skipped. A6, A7, A8 UI, A9, A10 go to the free P0
  (separate PR after acceptance): `docs/TRANSLATION_LAB_P0_PLAN.md`. Benchmark plan v3 (phases P0–P5, $9.01 forecast,
  $11.26 with reserve, caps $12.50 of $20; spending not approved).
- The paused draft branch `wip/phase-c-translation-lab` (built on the old benchmark tables, untested) is superseded
  and not merged.
- Tests: tests/test_translation_lab.py (13). Full suite 316 passed, 1 skipped; ruff clean; alembic 0022 up / down /
  up and `alembic check` clean; frontend typecheck and build pass.
- Known limits: mock answers only (quality numbers in the demo mean nothing); judge prompt and rubric are v1 and
  need calibration on real results; side-by-side shows one sample at a time; edits by the editor are saved through the
  API (UI has scores, critical errors and notes); novel forecast uses chapter size and chapter count options
  (default 3,000 characters x 1,000 chapters).
- Known limits: terminology + context in one Hy-MT prompt is not an official template, so off by default; delimiter
  /formatted modes not used yet (structure kept by paragraph splitting); OpenRouter accepts only temperature for
  Hy-MT; self-hosted endpoints with no API key and GPU-hour costs come in stage 4; output ratios are estimates to be
  calibrated in the Lab; the engine is not yet wired into the automatic chapter pipeline (manual/API jobs only);
  no admin page yet (API only).
