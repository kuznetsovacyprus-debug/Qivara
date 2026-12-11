# Adding a source website (no code changes)

1. **Sources → create**: name, bare domain (e.g. `example.com`), extra domains for CDNs, rate limit, monitoring
   interval. Tick *collection allowed* only with written evidence (licence, partner agreement, site terms).
2. **Analyze structure**: paste a novel page URL (optionally a chapter URL). The heuristic analyzer proposes
   selectors; tick *AI-assisted* to also ask the `parser_config` AI route (needs a configured route).
3. Edit the JSON if needed and **Save as new version**. Schema (`app/services/sources/config_schema.py`):
   - `novel`: `title` (required), `author`, `description`, `genres`, `tags`, `cover` (`attr: src`),
     `status` with a `map` of regex → `ongoing|completed|hiatus|unknown`, `external_id_regex`.
   - `chapter_list`: `item` (chapter links), optional `url_template` (`{novel_url}`, `{external_id}`, `{origin}`),
     `title`, `volume`, `locked` (VIP marker), `next_page` (+`max_pages`), `reverse`.
   - `chapter`: `content` (required), `title`, `paragraph_mode` (`p|br|auto`), `remove` (CSS),
     `remove_text_patterns` (regex), `next_page` + `same_chapter_regex` for multi-page chapters,
     `incomplete_markers`.
   - top level: `encoding` (e.g. `gb18030`), `blocked_markers` (login/paywall text that must stop the task).
   - Every selector: exactly one of `css`/`xpath`, optional `attr`, `regex` (first group), `all`, `join`.
4. **Test** the version: shows metadata, chapter count, locked chapters, and raw vs cleaned text of 3 chapters.
5. **Activate**, then set the source status to **active**.
6. **Library → add novel by URL**. Import runs as jobs; ongoing novels are monitored on the source schedule.

If a site changes its layout, the adapter is marked *broken*, a critical alert is sent and collection stops.
Create a new version, test, activate, and set the source back to active.

Fallback: **Library → Import TXT/EPUB** for files you are licensed to use (headings `第N章` for TXT).

## Source Intelligence policy (milestone A)

- Candidate sites from the spec are seeded with `python -m app.cli seed-candidates`, disabled and unreviewed.
  To use one: record the terms review (`terms_reviewed_at`, `terms_url`), set `is_candidate=false`, then grant
  `metadata_allowed` and/or `collection_allowed` (with evidence), add an adapter, test and activate it.
- `allowed_paths` limits requests to path prefixes (checked on every request and redirect).
- `work_rights_required` (default true): chapter text is fetched only when the work has an approved rights
  record with `text_ingestion_allowed`. Translation readiness additionally needs the RU/EN licence.
- 401/403/451 or a CAPTCHA pauses the source (`blocked_access`) and cancels queued work. After obtaining
  permission or switching to an authorized feed, reactivate with `{"status": "active", "clear_block": true}`.
- **Import queue** (`/imports`, API `/api/v1/imports`): choose a mode, run a dry run to see the chapter count
  and cost estimate, then start; pause/resume/cancel per run.
- File imports (TXT/EPUB/JSON) require an evidence reference. JSON format:
  `{"title_zh", "author_zh", "aliases_zh": [], "chapters": [{"title", "paragraphs": [..]} | {"title", "text"}]}`.
- Every new or changed chapter revision emits `chapter.ingested` / `chapter.revised` (no text) and lands in
  the Story Intelligence intake (`/api/v1/intake`).

## Milestone B additions

- **Approve source** (Sources → source → *Approve source*): one owner attestation. For jjwxc.net it also adds
  the reviewed Jinjiang adapter as a draft: open it, **Test** with a novel URL, **Activate**, set the source to
  **active**, then add novels (Library) and start imports (Import queue).
- Rights are granted by default (Settings → `rights_granted_by_default`). To block one work, record a rights
  version with status `revoked` or `pending` for it.
- Paging: `chapter_list.next_page` (TOC pages), `chapter.next_page` + `same_chapter_regex` (chapter split over
  pages), and `chapter_list.mode: "next_link"` with `chapter_list.first_chapter` and `chapter.next_chapter`
  for sites without a TOC.
- Other adapter options: `link_attr_fallback` (locked chapters without href), `number` (chapter number from
  the TOC row), `novel.use_jsonld`, `novel.declared_chapter_count`, `chapter.error_markers`,
  `chapter.min_cjk_ratio`, `conditional_requests`, `force_https`, `fixture_tests`.
- **Bulk CSV** (Import queue): header `url,mode,priority,chapter_limit`; each row gets its own result.
- Circuit breaker: `circuit_breaker_threshold`, `circuit_breaker_cooldown_seconds` in Settings.

## Milestone C: drift, self-healing, rollback

- A sync that hits a dead selector, or a failed health check, pauses the adapter and starts a healing attempt
  (Sources → source → *Parser self-healing*). Access denial, CAPTCHA, robots and transient errors never do.
- Candidates: selector repair → heuristic → AI (AI only with `adapter_heal_ai_enabled` and live AI calls on).
  AI output is data validated against the adapter schema; it can only change `novel`, `chapter_list` and
  `chapter` rules.
- A passing candidate waits for review: open it, check the regression checks, **Activate**, then set the source
  to **active**. With `adapter_auto_activate` on (and fixture tests present) it is activated automatically
  and confirmed or rolled back by a follow-up health check.
- **Roll back** returns to the version that was active before. If that version is the broken one, the source
  stays stopped until a working version is activated.
- Settings: `adapter_self_healing_enabled`, `adapter_auto_activate`, `adapter_heal_ai_enabled`,
  `adapter_health_check_hours`, `adapter_post_activation_check_minutes`, `diagnostic_sample_retention_days`,
  `completed_novel_check_days`.

## Milestone D: discovery and dramas

- Add `discovery.lists` to an approved source's adapter to collect rankings/new releases (metadata only).
  Example list fields: `name`, `kind`, `url`, `item`, `title`, `link`, `author`, `status` (with `map`),
  `chapter_count`, `genres`, `metrics` (e.g. `{"favorites": {"css": "span.fav"}}`), `publisher_id_regex`,
  `next_page`. Run it now with *Discover* (API `POST /api/v1/sources/{id}/discover`) or wait for the daily run.
- Discovery → candidate → *Why ranked* shows each score component, its evidence and the coverage. Record
  RU/EN translations you find (or "none found") there; they feed the translation-gap component.
- Dramas → add or update a drama; attach evidence. Only official credits naming both the novel and the author
  make a link *confirmed*.
- Settings: `discovery_interval_hours`, `discovery_score_weights`, `catalog_genres`, `drama_alert_days`.
- `python -m app.cli seed-priority-novels` loads the owner's 16-novel list (idempotent).
