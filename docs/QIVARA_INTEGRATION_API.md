# QIVARA_INTEGRATION_API.md — Factory ⇄ Drama ⇄ Website integration protocol

Version 1.2 (2026-12-11; 1.1 adds the Illustration Engine side of §9 and §10; 1.2 adds the Digital Collector's Edition: §10.1 Edition Manifest, §10.2 what is implemented). This document is shared by **Qivara Factory**, **Qivara Drama** and **Qivara Website (Novels)**. Each module implements its side. It extends the earlier `INTEGRATION_API.md` (Factory ⇄ Website chapter delivery) and does not replace it. Status markers: **[implemented in Factory]** means Factory has the code and tests, using a mock Drama. **[contract]** means the shape is agreed but the code is not built yet.

## 1. Responsibilities

| Area | Owner | Others |
|---|---|---|
| Drama catalog: titles (zh/en/ru/alt), posters, descriptions, release dates, episodes, players, drama popularity | **Drama** | Factory keeps only a *reference* (ids, titles, dates, a display snapshot) for matching and priority. It never keeps a second catalog. |
| Drama media library: stills, posters, promo images, their metadata and rights | **Drama** | Factory requests searches and reads assets. It shares its image analysis back so each image is analysed only once. |
| Finding the literary original, identifying novel and author, import, EN/RU translation, editing, QA, production queue | **Factory** | Drama shows the results. |
| Reading UI, publication, users, subscriptions, notifications, payments, reader analytics | **Website** | It reports publication and aggregates (no PII) to Factory. |
| Shared layer: permanent work ids, drama ⇄ novel link registry, status sync, events, cross-links | Factory is the system of record for **work_id** and **links**. Drama is the system of record for **drama_id** and **media_asset_id**. | |

## 2. Identifiers

- `work_id` (UUID, issued by Factory): one per original literary work (the "content cluster"). It is the canonical id for every module (News, Growth and Shop attach to it later). Synonym: `canonical_work_id`.
- `drama_id` (string, issued by Drama): one per drama, short drama, film or animation.
- `media_asset_id` (UUID, issued by Drama): one per image.
- `edition_id` (issued by Website): one per published language edition of a work.
- `event_id` (UUID v4, issued by the sender): one per event, reused when an event is delivered again.
- Factory-internal ids (`factory_drama_id`, `novel_id`, `chapter_id`) may appear in payloads for diagnostics. Other modules must not depend on them.

## 3. Transport and authorisation **[implemented in Factory]**

- HTTPS JSON (UTF-8) under `/internal/v1/` on every module. Requests and payloads carry no PII and no chapter text, except the existing chapter delivery to the Website described in `INTEGRATION_API.md`.
- Each direction has its own bearer token: `Authorization: Bearer <token>`.
- Every request (GET included) is signed:
  - `X-Qivara-Timestamp`: unix seconds.
  - `X-Qivara-Signature`: hex `HMAC-SHA256(secret, "{timestamp}\n{METHOD}\n{path_with_query}\n{sha256_hex(raw_body)}")`. For an empty body, hash the empty string.
  - Requests outside a ±300 s window are rejected. Signatures are compared in constant time.
- `X-Qivara-Source: drama | website` tells Factory which credentials to verify against. The default is `drama`.
- `Idempotency-Key: <event_id>` goes on every event POST.
- Factory settings (environment variables; values never logged or shown):

| Variable | Meaning |
|---|---|
| `QF_DRAMA_API_URL` | Base URL of Drama |
| `QF_DRAMA_API_TOKEN` | Token Factory presents to Drama |
| `QF_DRAMA_INBOUND_TOKEN` | Token Drama presents to Factory |
| `QF_DRAMA_HMAC_SECRET` | Shared HMAC secret, used in both directions |
| `QF_WEBSITE_INBOUND_TOKEN`, `QF_WEBSITE_HMAC_SECRET` | Website → Factory credentials |

  With these unset, the integration is off: Factory sends and pulls nothing.

## 4. Event envelope and delivery **[implemented in Factory]**

```json
{"schema_version": 1, "event_id": "uuid", "event_type": "drama.upserted", "source_system": "drama",
 "occurred_at": "2026-12-11T09:00:00Z", "correlation_id": "uuid", "payload": {}}
```

- `POST /internal/v1/events` accepts one envelope. Responses:

| Code | Meaning |
|---|---|
| 202 | Stored in the inbox, processed asynchronously |
| 200 | Duplicate `event_id` with the same payload |
| 400 | Invalid schema or unknown type |
| 401 | Authentication failed |
| 409 | Same `event_id` with a different payload |
| 429 / 5xx | Retry with backoff |

- `GET /internal/v1/events/{event_id}` returns `{status: accepted|processed|rejected, error_code, retryable, updated_at}`.
- The sender uses a transactional outbox: an event exists if and only if its change was committed. Retries keep the same `event_id` with a new signature. Retry on 429, 5xx and network errors. On 4xx, dead-letter and raise an alert.
- The receiver uses an inbox: store first, then process idempotently. A payload with invalid data is marked `rejected` and is not retried.
- Ordering is not guaranteed. Every payload is a full current state (upsert), never a delta, so the latest `occurred_at` wins.

## 5. Drama → Factory

### 5.1 `drama.upserted` **[implemented]**
Drama sends this whenever a drama is created or changed (titles, dates, status, claim, collections). For the initial batch, send one event per drama for all 60.
```json
{"drama_id": "d-123", "titles": {"zh": "逐玉", "en": "…", "ru": "…", "alt": ["…"]},
 "kind": "series|short|film|animation",
 "release_status": "announced|filming|post_production|upcoming|airing|completed|cancelled|unknown",
 "premiere_date": "2026-03-01", "end_date": null, "episodes": 40,
 "poster_url": "https://…", "url": "https://drama…/d-123",
 "description_en": "…", "description_ru": "…", "platforms": ["iQIYI"], "genres": ["historical"],
 "cast": [{"actor": "…", "character_zh": "…"}],
 "popularity": [{"metric": "douban_followers", "value": 12000, "observed_at": "…", "source_url": "…"}],
 "collections": ["chinese-drama-adaptations-2026"],
 "source_claim": {"novel_title_zh": "逐玉", "author_zh": "团子来袭", "platform": "jjwxc",
                  "url": "https://www.jjwxc.net/onebook.php?novelid=6618693",
                  "relationship": "adaptation|original_screenplay|unknown", "credits_verified": false}}
```
Required fields: `drama_id`, and at least one of `titles.zh`, `titles.en` or `titles.ru`. Everything else is optional; leave a field out rather than guess. `source_claim` holds what Drama knows about the original. Set `credits_verified: true` only after a person has checked official credits that name both the novel and the author.

Factory's response, done asynchronously:
1. Upsert the drama reference.
2. Start the source search (§7).
3. Match or create the work.
4. Link it, prioritise it and plan the premiere.
5. Send `work.link.updated` and, where something changed, `work.upserted` and `premiere.plan.updated`.

### 5.2 Other Drama → Factory events **[implemented]**
- `drama.archived` `{drama_id}`: hides the drama from cross-links.
- `drama.popularity.observed` `{drama_id, metrics:[{metric, value, observed_at, source_url, locale?}]}`: observed numbers only. Drama sends nothing that was estimated.
- `link.reviewed` `{drama_id, work_id, decision: confirmed|rejected|original_screenplay, reviewed_by, evidence_url?, credits_novel?, credits_author?, note?}`: a Drama editor's decision on a proposed link.
- `analytics.daily` `{rows:[{work_id|drama_id, day, locale?, metric, value, currency?}]}`, where `metric` is one of:
  - `drama_page_views`, `novel_page_views`
  - `drama_to_novel_clicks`, `novel_to_drama_clicks`
  - `translation_subscriptions`, `search_visits`, `reader_engagement`
  - `chapter_starts`, `chapter_completions`
  - `revenue_minor`, `refunds_minor` (minor units, with `currency`)

  Aggregates only, no PII. The latest report for a (work, day, locale, metric, currency) replaces the earlier one.

### 5.3 Drama pull API (Drama implements) **[contract]**
- `GET /internal/v1/dramas?updated_since=ISO&cursor=…&limit=100` returns `{items:[<drama.upserted payload>], next_cursor}`. Factory uses this for the initial load and for "Refresh All Adaptation Links".
- `GET /internal/v1/dramas/{drama_id}` returns one item.

## 6. Factory → Drama (Drama implements `POST /internal/v1/events`)

| Event | When | Payload (main fields) |
|---|---|---|
| `work.link.updated` **[implemented]** | Link or search state changed | `drama_id, work_id, match_status (unverified/probable/confirmed/disputed), relationship, search_status (pending/found/not_found_yet/needs_review/original_screenplay), next_search_at, novel{title_zh, author_zh, source_url, chapters, publication_status}, evidence[]` |
| `work.upserted` **[implemented]** | Work state changed | `work_id, slug, title_zh/en/ru, author_zh, original_status, has_confirmed_adaptation, availability{en, ru}, adaptations[{drama_id, kind, match_status, relationship}], priority, priority_queue` |
| `work.availability.changed` **[implemented]** | A language edition became ready, published or withdrawn | `work_id, drama_ids[], availability{en|ru: {state: none/in_progress/ready_unpublished/published_partial/published_complete, ready_chapters, published_chapters, url, published_at}, chapters_total, chapters_free}` |
| `work.source_search.updated` **[implemented]** | Original not found yet, or needs review | `drama_id, work_id, search_status, attempts, next_search_at` |
| `premiere.plan.updated` **[implemented]** | Premiere preparation status or dates changed | `drama_id, work_id, premiere_date, status, recommended_start` |

**Drama card update on publication.** On `work.availability.changed` with `published_partial` or `published_complete`, Drama shows a "Read the novel" button that links to `availability.<locale>.url`, updates its SEO metadata and internal links, and stops offering "notify me". Nobody edits the card by hand.

Factory pull API for Drama and the Website **[implemented]**:
- `GET /internal/v1/works?drama_id=…` returns `{items:[work]}`. Without `drama_id` it returns all works.
- `GET /internal/v1/works/{work_id}` returns one work.
- `GET /internal/v1/links?drama_id=…` returns the current link (same shape as `work.link.updated`).
- `GET /internal/v1/works/{work_id}/crosslinks?locale=en|ru` returns ready-made blocks:
  - `read_the_novel_behind_the_drama` or `discover_the_original_story`, with `cta: read|subscribe` and `subscribe_topic`;
  - `continue_the_story_in_the_novel`, `watch_the_drama_based_on_this_novel`, `currently_airing`, `upcoming_adaptations`, `popular_adapted_novels`.
- `GET /internal/v1/works/{work_id}/seo` returns page opportunities per locale, each with `status: eligible|not_ready`, `missing[]`, `canonical_url`, `hreflang` and `structured_data`. The query patterns are "[Drama] original novel / read novel / English translation / Russian translation / [Novel] drama adaptation / novel vs drama / ending explained". A page is `eligible` only if real content exists. Never publish a `not_ready` page.

## 7. Link registry and matching rules **[implemented]**

1. **Source search** runs these resolvers, cheapest first:
   1. Drama's `source_claim`.
   2. Works Factory already has, matched by title + author, or a unique Chinese-title match that then needs review.
   3. AI suggestion. This is an owner opt-in that is off by default, cached per input, and capped per drama. It never confirms a link and never supplies chapter counts.
   4. An editor's manual entry.
2. `match_status`:
   - `confirmed` needs title + author agreement plus official credits naming both, or a person who checked them (`link.reviewed` confirmed, `credits_verified`, or a Factory editor).
   - `probable` means title + author agree and a dated claim exists.
   - `disputed` means the same title has a different author, or there is contradicting evidence.
   - Title alone never links a work.
3. "Not found yet" (`not_found_yet`) is a search result, not proof that no original exists. Factory retries on a schedule (24 h, 72 h, 7 d, then every 14 d). Only evidence marks `original_screenplay`.
4. A provisional work created for a drama whose original is unknown is merged into the real work once it is identified. A work is never duplicated, and neither is a drama reference: the reference is matched by `drama_id` first, then by title.
5. Only `confirmed` links put a work into the **adaptation queue** (Factory setting `adaptation_queue_match_statuses`). Other works go to the lower-priority **general queue**. Cross-link blocks show only adaptations in that set.

## 8. Website → Factory **[implemented]**
- `edition.published` `{work_id, locale, edition_id?, published_chapters, url, published_at, title?}` and `edition.unpublished` `{work_id, locale, edition_id?}`. Header: `X-Qivara-Source: website`. Factory records the edition and sends `work.availability.changed`, which updates the Drama card.
- `analytics.daily`: same shape as §5.2.
- Subscriptions ("notify me when the translation is out") live in the Website. Factory sees only aggregated `translation_subscriptions`. The Website notifies its subscribers when it publishes.

## 9. Drama Media Library (Drama Stills First) **[Factory side implemented; Drama side is contract]**

Drama owns image discovery, storage and rights metadata. Factory never keeps its own copy of the library. It reads assets, requests targeted searches and shares its analysis so no image is analysed twice.

`MediaAsset` (Drama):
```json
{"media_asset_id": "uuid", "drama_id": "d-123", "canonical_work_id": "uuid|null",
 "kind": "poster|character_portrait|character_pair|romantic_scene|dialogue_scene|emotional_scene|action_scene|wedding_scene|family_scene|palace_scene|interior|landscape|location|costume|behind_the_scenes|promotional",
 "caption": "…", "characters": [{"character_zh": "…", "actor": "…"}], "width": 1920, "height": 1080,
 "sha256": "hex", "phash": "hex", "source": {"adapter": "douban|weibo|iqiyi|…|official_site|manual", "page_url": "…", "original_url": "…", "discovered_at": "…"},
 "rights": {"status": "discovered|cleared|restricted|denied", "holder": "…", "allowed_uses": ["web_reading","social"], "attribution": "…", "territories": ["WORLD"], "expires_at": null},
 "watermark": true, "lifecycle": "discovered|analyzed|matched|approved|published", "updated_at": "…"}
```
- Discovery is not permission. Factory places only assets with `rights.status = cleared` whose `allowed_uses` include the intended use. Watermarks and rights notices are never removed.
- Pull: `GET /internal/v1/media?drama_id=&work_id=&kind=&updated_since=&cursor=` returns `{items, next_cursor}`. `GET /internal/v1/media/{id}/download-url` returns `{url, expires_at, sha256}`, a signed short-lived URL.
- Factory → Drama: `POST /internal/v1/media/search-requests` with `{request_id, drama_id, work_id, purpose: scene|character|location|banner, queries:["逐玉 剧照","逐玉 官方剧照",…], characters:[…], scene_description?, target_count}`. The response is `202 {request_id}`. Drama runs its own source adapters (only available APIs and permitted access) and replies with events.
- Drama → Factory events:
  - `media.asset.upserted` (asset as above);
  - `media.asset.rights_changed` `{media_asset_id, rights}`;
  - `media.asset.removed` `{media_asset_id}`;
  - `media.search.completed` `{request_id, found, new_assets}`.
- Factory → Drama event: `media.asset.analyzed` `{media_asset_id, analysis_version, characters[], location, era, time_of_day, season, weather, clothing[], actions[], emotion, interaction, objects[], description, spoiler_risk{level, note}, embedding_ref}`. Drama stores it with the asset, and Factory reuses it rather than analysing the image again.


Factory side (implemented, tested against a mock Drama):
- After a drama ↔ work link becomes `confirmed`, Factory sends one collection search request (purpose `collection`, `target_count` = the per-drama goal, default 200) with these queries for every Chinese title: `剧照`, `官方剧照`, `高清剧照`, `角色剧照`, `双人剧照`, `名场面`, `剧情截图`, `场景图`, `剧照合集`, `官方宣传图`, plus `[title] [character] 剧照` and `[title] [actor] 剧照` from the cast. It then pulls `GET /internal/v1/media?drama_id=`. A place in a chapter that no image fits gets one targeted request (purpose `scene`, scene characters + description, `slot_id` correlation through `request_id`). `media.search.completed` makes Factory match that place again.
- Factory keeps only a reference per asset (`media_asset_id`, a snapshot of the metadata, its analysis). It reads the image once through `download-url` for analysis and never stores Drama's files.
- De-duplication in Factory: same `sha256`, or `phash` (64-bit DCT, hex) within 6 bits, or very similar analysis embeddings when the perceptual hashes are also close. Drama should send `sha256` and `phash` when it has them.
- Until Drama's library is live, editors can add images in Factory (upload, URL, or an official gallery page read through the safe fetcher). These are "interim" assets with `media_asset_id = fx-<uuid>`. Factory offers each one to Drama with the event `media.asset.contributed` `{media_asset_id, drama_id, canonical_work_id, kind, caption, characters, width, height, sha256, phash, source, rights, watermark, download_path}`. Drama fetches the file from `GET /internal/v1/media/{media_asset_id}/file` (signed like every internal call) and then sends `media.asset.upserted` with the same `media_asset_id` or its own id plus `replaces: "fx-…"`.
- Image sources that Drama (or Factory's interim adapters) may use: Drama library, official galleries, editors. MyDramaList, Douban, Weibo, Tencent Video, iQIYI, Youku and Mango TV need partner access or keys and are not called without them. Baidu has no public image search API, and the Bing Search APIs were retired on 2025-08-11, so neither is used.

## 10. Immersive Reading packages (Factory → Website) **[Factory side implemented in 1.2 where marked; rest is contract]**

All packages are language-neutral, keyed by `work_id`, `chapter_id`, `scene_id` and `segment_id` (stable source-block ids, never character offsets in a translation). Only text fields are localised (`*_en`, `*_ru`). Every fact, image, relationship and status change carries `spoiler_unlock_chapter`, and the Website shows nothing whose unlock chapter is beyond the reader's position. Delivery follows the event rules of §4, with full-state upserts.

| Event | Contents |
|---|---|
| `work.presentation.upserted` | Visual Bible (genre, era, style, palette, accents, architecture, costumes, locations, character visual traits, atmosphere, ornament style, cover style, generation rules); cover (vertical) and banner (horizontal) asset refs with mobile and desktop crops, no burned-in titles; short and long synopsis en/ru; tags; galleries; reading modes and themes supported |
| `chapter.presentation.upserted` | Number and titles; banner asset (16:9 or 21:9, optional); placements `[{after_segment_id, asset_ref, match_type: exact_scene|atmospheric, alt_en, alt_ru, spoiler_unlock_chapter}]` (0–2 normally, 3–4 in key chapters, never inside a sentence or dialogue); scene separators `[{after_segment_id, separator_id}]` only at real scene, time or place changes; characters and locations in the chapter; quotes; prev/next |
| `character.upserted` | `character_id, name_zh, pinyin, name_en, name_ru, aliases, titles[{value, from_chapter}]`, portrait refs, appearance, bio and role facets each with `spoiler_unlock_chapter`, `first_appearance_chapter`, `drama_character`/`actor` (shown only where permitted) |
| `relationship.graph.upserted` | Edges `{from, to, type: romantic|family|friendship|political|service|alliance|conflict|mentor, history[{chapter, state}]}` |
| `world.entity.upserted` | Cities, palaces, clans, sects, artifacts and similar, with description, images and related chapters and characters, all taken from the text only |
| `quote.card.upserted` | `{quote_id, chapter_id, segment_id, category, text_en, text_ru, layouts: horizontal|square|9:16|4:5, background_asset_ref}`. Also forwarded to Growth |
| `music.collection.upserted` | Licensed instrumental collections (metadata and links only). Off by default. Drama OSTs are used only with a licence |

Images are delivered as asset refs with variants (`original`, `webp`, `avif`, `mobile`, `desktop`, `thumb`, sizes, `blurhash`/LQIP) from shared object storage, never copied per language or per chapter. Visual updates never touch reading progress, bookmarks or comments, because these are keyed to `chapter_id` and `segment_id`, not to images.


Implemented now (Illustration Engine): `chapter.illustrations.updated` `{novel_id, chapter_id, sequence, reason, placements:[{scene_id, after_segment_id, media_asset_id, origin: drama|interim|generated, match_type, alt_en, alt_ru, spoiler_unlock_chapter, attribution, watermark}]}` is a full-state upsert of a chapter's approved images (an empty list removes them, e.g. after rights are withdrawn). Pull: `GET /internal/v1/chapters/{chapter_id}/illustrations`. Spoiler-safe character card for a reader's position: `GET /internal/v1/characters/{entity_id}?through=<last chapter read>&locale=en|ru` (404 if the reader has not met the character yet). This event becomes part of `chapter.presentation.upserted` in the Immersive Reading phase.

### 10.1 Edition Manifest (Digital Collector's Edition) **[implemented in Factory]**

One edition per work (`work_id` = `canonical_work_id`), shared by EN and RU. Event `edition.manifest.upserted` (full state) and pull `GET /internal/v1/editions/{work_id}`:

```
{edition_id, canonical_work_id, edition_version, visual_bible_id, design_system_id,
 design_system: {template, status, concept, palette: {primary, secondary, accent, themes, on_theme}, typography,
                 ornaments, separator, cover_style, chapter_style, quote_style, portrait_style, encyclopedia_style,
                 illustration_style, accents},
 book_identity: {title_zh, title_en, title_ru, author_zh, adaptations: [{drama_id, title_zh}]},
 supported_languages: ["en","ru"],            # languages with at least one approved chapter
 cover_assets, banner_assets: [{id, role, media_asset_id, media_ref_id, crops: {mobile, desktop}: [x,y,w,h],
                                variants: {thumb|mobile|desktop}_{webp|avif}: {width, height, bytes}, lqip,
                                alt_en, alt_ru, attribution}],
 chapter_packages: [{chapter_id, version, sha256}],
 character_collection, world_collection, relationship_graph, quote_collection, multimedia_collection,
 reading_theme_config: {modes: [immersive, classic, text_only], default_mode, themes: [light, dark, parchment,
                        cinematic], default_theme, font_scale, allow_hide_illustrations, allow_hide_decorations,
                        music: {enabled: false, collections: []}},
 rights_status: cleared|blocked, editorial_quality_score, visual_quality_score, edition_readiness_score,
 readiness_coverage, production_cost, state, publication_status}
```

- `edition_version` goes up only when the content changes. Reader data (progress, bookmarks, comments) is keyed to `chapter_id`/`segment_id` on the Website and is never part of an edition, so a new version never resets it.
- Themes: the four text/background pairs are the shared Qivara reading standard and are the same for every book. A book only tints titles, ornaments and frames; `palette.on_theme[theme]` gives each book colour as adjusted to reach 3:1 contrast on that theme. Switching mode or theme never needs regenerated content.
- States: `translation_in_progress`, `editorial_review`, `published`, `visual_enhancement_in_progress`, `illustrated_edition`, `collector_complete`. `collector_complete` needs the readiness threshold **and** `rights_status = cleared`.
- Optional visuals never block a chapter that is ready to read; chapter, translation and edition readiness are separate.

Other endpoints for the Website (HMAC as §3):
- `GET /internal/v1/chapters/{chapter_id}/presentation`: the chapter package `{version, chapter_id, novel_id, sequence, title_zh, source_revision, banner, placements, separators, characters, locations, quotes, prev_chapter_id, next_chapter_id}`, also sent as `chapter.presentation.upserted`.
- `GET /internal/v1/works/{work_id}/collections?through=N`: characters, world entries and relationship graph with everything that unlocks after chapter N removed at every depth (facts, aliases, relation states).
- `GET /internal/v1/works/{work_id}/quotes?through=N`: approved quote cards (4 layouts, EN/RU). `quote.card.upserted` is also meant for Growth.
- `GET /internal/v1/media-variants/{media_ref_id}/{name}`: optimised cover/banner files Factory stores (`thumb|mobile|desktop` × `webp|avif`).

### 10.2 Status in Factory 1.2
Implemented: `edition.manifest.upserted`, `chapter.presentation.upserted` (includes image placements, separators, quotes, characters, locations, navigation), `quote.card.upserted`, the pull endpoints above. `work.presentation.upserted`, `character.upserted`, `relationship.graph.upserted` and `world.entity.upserted` are carried inside the manifest for now (same shapes); separate events can be added if the Website prefers smaller messages. `music.collection.upserted` is not built: music stays off until licensed metadata exists.

## 11. Synchronisation rules
- Initial load: Drama sends `drama.upserted` for each catalog item, or Factory pulls `GET /internal/v1/dramas`. Either way, the same drama is never created twice.
- Steady state: events in both directions, plus a nightly Factory pull (`updated_since`) to catch missed events.
- Factory's "Refresh All Adaptation Links" action pulls the Drama catalog and re-sends `work.upserted` and `work.link.updated` for every work. Use it after an outage or the first time the integration is switched on.
- Every collection is open-ended: the 60 initial dramas (`collections: ["chinese-drama-adaptations-2026"]`) are the first batch. Each new drama goes through the same path automatically.

## 12. Errors
Errors are `{"detail": {"code": "...", "message": "..."}}`. Codes include `invalid_schema`, `unknown_event_type`, `invalid_event_id`, `invalid_payload`, `conflict`, `unknown_drama`, `unknown_work` and `auth_failed`.
