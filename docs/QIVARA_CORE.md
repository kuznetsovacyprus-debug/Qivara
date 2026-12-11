# Qivara Core: Factory ↔ Drama integration

Qivara Core is the shared layer of the Qivara ecosystem inside `qivara-factory`. Factory (novels) and Drama
(screen adaptations) keep their own tables and ids; Core holds the registries that tie them together and never
copies their entities.

## 1. What already existed and is reused

| Need (spec)                 | Existing component reused                                        |
|-----------------------------|------------------------------------------------------------------|
| Event system                | Transactional outbox `services/outbox.py` (+ consumer receipts)  |
| Background jobs             | Job engine `services/jobs` (idempotency keys, retries, dead-letter, Celery transport) |
| AI providers                | AI router `services/ai` (routes per task type, budgets, kill switch, Atlas Cloud / Qwen catalog) |
| Centralized logging         | `core/logging.py` (structlog, correlation id, secret redaction) + `audit_log` |
| Factory candidate queue     | `discovery_candidates` (Discovery)                               |
| Announced adaptations       | `drama_adaptations` (Factory Drama Intelligence)                 |
| Drama catalog               | `dramas` (Qivara Drama module)                                    |
| Rights                      | `rights` + `services/rights.py` (publication gate)                |

## 2. New tables (migration `0013`)

| Table                          | Registry / purpose                                                       |
|--------------------------------|--------------------------------------------------------------------------|
| `core_works`                   | Content Registry. `id` = **canonical_work_id**. Titles (original, zh-Hans, zh-Hant, pinyin, EN, RU), author, original URL, platform, description, genres, character names, metadata sources, conflicts, links to `novels.id` / `discovery_candidates.id`, separate statuses: discovery, match, translation rights, publication permission; Translation Priority Score |
| `core_work_localizations`      | RU / EN editions of a work (same canonical_work_id): status none / planned / in_progress / completed / published, public URL |
| `core_titles`                  | Title Registry for works, dramas, authors with normalized keys             |
| `core_authors`                 | Author Registry with pen names                                            |
| `core_external_ids`            | External ID Registry (tmdb, wikidata, douban, mdl, …); one owner per id   |
| `core_adaptation_links`        | Adaptation Registry: work ↔ drama (`dramas.id` = **drama_id**) or announced adaptation; type, status, confidence, signals, evidence, sources, check date, history |
| `core_drama_import_candidates` | Missing Dramas queue (incl. tracking of announced adaptations)            |
| `core_drama_demand_daily`      | Demand signals from the Drama site per day (no personal data)             |
| `core_metadata_cache`          | Cached answers of metadata adapters and AI extraction                     |
| `core_matching_usage`          | Cost counters (queries, AI calls, cost, errors, confirmations)            |
| `core_work_subscriptions`      | "Coming Soon" notification requests                                       |
| `dramas.popularity*`           | Observed external popularity of a drama                                   |

AI task type `adaptation_matching` was added to the AI router (route it to Qwen via Atlas Cloud in AI routing).

## 3. Identity and de-duplication

* Every import goes through `registry.upsert_work`: external ids first, then every known title in any script or
  language **with** the author. `長相思`, `长相思`, `Lost You Forever` and a Russian title resolve to one work.
* Same title + different author = a homonym = a different work. Different values of stable fields are stored as
  `conflicts`, never overwritten. Duplicate groups are listed for a manual merge (the old id keeps resolving).
* Normalization (`qcore/normalize.py`): NFKC, case, punctuation, ё/е, simplified/traditional (OpenCC), pinyin
  (pypinyin; weak signal only), season markers stripped for a secondary key.

## 4. Matching (`qcore/matching.py`)

Signals: Chinese/alternative titles, external ids, author, character names, description similarity, an explicit
statement of the literary source, Factory's announcement records. Confidence = noisy-OR of the signals.

* `confirmed` automatically only with **strong evidence** (an id-to-id statement, a structured source, or a text
  statement whose title and an independently known author agree) **and** confidence ≥ `matching_auto_confirm_threshold`.
* `pending` for anything ≥ `matching_candidate_threshold` (e.g. same Chinese title only).
* `conflict` when a source names another author for the same title.
* Decisions made by a person are sticky; a later run only adds evidence.

Drama → Factory: Chinese title → sources → novel + author → registry → link → missing novel becomes a Factory
Discovery candidate (`factory_auto_candidates`). Factory → Drama: catalog titles, Factory announcements, sources →
links → missing adaptations become import candidates; confident aired ones are imported unpublished for review
(`drama_auto_import`), announced ones are tracked. Several adaptations per work (drama, short drama, film,
animation) are supported.

### Metadata sources (`qcore/sources.py`)

| adapter            | access       | default |
|--------------------|--------------|---------|
| wikidata           | open API (CC0; P144 based on, P50 author, P4983 TMDB) | on |
| web_search         | requires key `QC_SEARCH_API_KEY` (Brave Search API format) + AI extraction | off |
| baidu_baike, douban, mydramalist, novelupdates, jjwxc, qidian, official_platform | manual only (terms or closed APIs) | evidence form |

AI extraction (`qcore/ai_extract.py`) only reads text we have, must quote it, and every item is verified
against the text (quote, novel title, author must occur verbatim); everything else is dropped. Results are cached.
Chinese query templates (`原著小说`, `改编自`, `原著作者`, `根据小说改编`, `影视化`, `电视剧`, `短剧`) are a setting.

## 5. Events (`qcore/events.py`)

New outbox event types: `novel.translation.started`, `novel.translation.completed`, `novel.published`,
`novel.metadata.updated`, `drama.discovered`, `drama.imported`, `drama.metadata.updated`,
`drama.popularity.updated`, `drama.release.announced`, `adaptation.candidate.found`, `adaptation.confirmed`,
`adaptation.rejected` (`novel.discovered`, `novel.imported` existed). Consumer `qivara_core.integration` turns
events into jobs (`core.match_drama`, `core.match_work`, `core.sync_factory_object`, `core.match_announcement`,
`core.import_drama`, `core.refresh_work`, `core.priority`, `core.bulk_match`).

* Idempotency: one receipt per (consumer, event); job idempotency keys.
* Retries: outbox backoff + dead letter; job backoff + dead letter; rate-limited sources (HTTP 429) retry later.
* Loops: every Core event carries `hops`; at `MAX_HOPS = 4` nothing is triggered.
* Isolation: Drama and Factory work runs in separate jobs; a failing source is recorded, matching continues.
* Secrets: `outbox.emit` refuses payload keys containing password/secret/token/api_key/credential/cookie.

Emitted by: drama import/manual entry/PATCH (`drama.imported`, `drama.metadata.updated`), Discovery and
ingest (existing), Core registry (`novel.metadata.updated`), localization sync (`translation.*`), publication,
matching (`adaptation.*`, `drama.discovered`, `drama.release.announced`), popularity updates.

## 6. Translation Priority Score (`qcore/lifecycle.py`)

Components (0..1, unknown components are excluded and reported as coverage): drama popularity, card views,
searches, favorites, clicks to the novel (30 days), interest growth (7 vs previous 7 days), premiere proximity,
announced adaptation, missing EN/RU translation. Weights: setting `translation_priority_weights`;
saturation points: `translation_priority_half_values`. The score also flows into Factory's own Discovery score
as popularity metric `drama_priority`. Queue: **Drama-Driven Novel Discovery** (`/adaptations/discovery`).

## 7. Rights and costs

Discovery, matching, translation rights and publication permission are separate statuses. A confirmed link never
grants rights. Sending a novel to Factory creates only a Discovery candidate. Publication of a localization calls
Factory's `assert_publication_allowed`. Core never starts paid translation or publication.
Costs: registry and cache first; external queries counted against `matching_daily_search_limit` /
`matching_monthly_search_limit`; AI only for text sources, limited by `matching_ai_daily_cost_limit` /
`matching_ai_monthly_cost_limit`, the AI router's budgets and the global kill switch. Stats:
`GET /api/v1/core/adaptations/stats`.

## 8. API

Admin (`/api/v1/core`, cookie or API key): `works` (list/create/get/patch, merge, conflicts/resolve,
send-to-factory, rematch, localizations/{locale}/publish, subscriptions), `novels/{novel_id}/adaptations`
(Factory card block), `dramas/{id}/source` (Drama card block), `dramas/{id}/rematch|send-to-factory|
source-evidence|popularity`, `adaptations?tab=` (confirmed, pending, missing_novels, missing_dramas, upcoming,
opportunities, conflicts, duplicates, failed_jobs), `adaptations/links` (manual), `links/{id}/review`,
`import-candidates/{id}/import|reject`, `bulk-match`, `jobs/{id}/retry`, `priority/recompute`, `settings`, `stats`.

Public (`/api/v1/public`, no auth, rate-limited): `dramas/{id}/original-novel?lang=` ("Based on the Original
Novel"), `novels/{canonical_work_id or novel_id}/adaptations?lang=` ("Watch the Adaptation"),
`novels/{key}/subscribe`, `dramas/{id}/signal` (view/search/favorite/novel_click). Only confirmed links are
shown; a read link exists only for a published localization, a watch link only for a published drama.
React components for the site: `frontend/components/public/CrossLinks.tsx`.

## 9. Admin UI

`/adaptations` (Adaptation Management with the 10 sub-sections incl. Matching Settings and cost stats),
`/adaptations/discovery` (Drama-Driven Novel Discovery), a "Литературный первоисточник" block on `/qdrama/[id]`
and an "Экранизации" block on `/novels/[id]`.

## 10. Operations

```
python -m app.cli core-match --inline --no-sources   # registry backfill + matching without external queries
python -m app.cli core-match                          # queue a full pass (workers, Wikidata, optional search+AI)
python -m app.cli core-tick                           # translation statuses + priorities (beat runs it every 10 min)
```

Related documents of other modules: `docs/QIVARA_MEDIA_API.md` (Drama Media Library),
`docs/QIVARA_ILLUSTRATION_API.md` (Illustration Engine), when present.
