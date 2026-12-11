# Qivara — контракт интеграции v2
Одинаковая копия в обоих репозиториях. JSON UTF-8, HTTPS, /internal/v1, OpenAPI 3.1 и JSON Schema в коде. Factory владеет оригиналом, памятью, QA, переводом и первичными правами; Website владеет публикацией, доступом, платежами и читательской аналитикой. Независимые БД, без прямого SQL между приложениями.

## Auth и доставка
Отдельные service credentials по направлениям, scope content:write/rights:write/analytics:read; TLS, ротация ключей, rate limit. Bearer service token и HMAC-SHA256 подпись raw body с timestamp и event ID, окно 5 минут, constant-time compare. Повторная доставка использует тот же event_id и новую подпись. Idempotency-Key = event_id. Хранить обработанные ID и payload hash; тот же ID с другим payload → 409. Transactional outbox на отправителе, inbox на получателе, durable ack только после commit. Retry 429/5xx/network с backoff, 4xx schema/auth → dead-letter и алерт. Correlation ID во всех логах.

## Endpoint сайта
POST /internal/v1/events — envelope ниже. 202 accepted после сохранения в inbox, 200 duplicate, 400 invalid, 401/403 auth, 409 conflict, 429 rate limit. GET /internal/v1/events/{event_id} → accepted/processed/rejected + error_code, retryable, updated_at. GET /internal/v1/content/{work_id}/status → editions, latest imported revisions, publication status, gaps. GET /internal/v1/analytics?from=YYYY-MM-DD&to=YYYY-MM-DD&cursor=... → агрегаты по work_id/locale/day: unique_readers, chapter_starts, chapter_completions, purchases, gross_minor, refunds_minor, currency; суммы по валютам отдельно, без PII. Пагинация cursor.

## Envelope
```json
{"schema_version":1,"event_id":"uuid","event_type":"chapter.approved","occurred_at":"2026-01-01T00:00:00Z","correlation_id":"uuid","payload":{"work_id":"uuid","edition_id":"uuid","chapter_id":"uuid","locale":"ru","sequence":1,"revision":1,"source_revision":1,"title":"Глава 1","paragraphs":[{"id":"p1","text":"Текст главы"}],"content_sha256":"hex","qa":{"status":"approved","policy_version":"1"},"glossary_version":1,"rights_id":"uuid","rights_version":1}}
```
UUID в примере условные; реальные валидировать. Hash = SHA256 canonical JSON (RFC 8785) поля paragraphs. Текст plain UTF-8, не исполняемый HTML. sequence положительное целое, revision монотонно растёт в пределах chapter_id+locale. chapter_id общий для исходной главы; edition_id уникален для work+locale. Все времена UTC ISO8601. locale ru/en; расширяемый enum через новую версию контракта.

## Типы событий и обязательные поля payload
- rights.upsert: rights_id, work_id, version, status (approved/revoked/expired/pending), locales, territories (ISO country codes или WORLD), formats (web/epub/audio), commercial_allowed, valid_from, valid_until (null если бессрочно), evidence_ref (не публичный документ). Новая версия обязательна при отзыве. Сайт блокирует недействительные права независимо от порядка прихода событий.
- work.upsert: work_id, revision, source_title, author, source_reference, completion_status, rights_id.
- edition.upsert: work_id, edition_id, locale, revision, title, synopsis, genres, tags, seo_title, seo_description, cover_asset_id, rights_id.
- chapter.approved: поля примера. Требуются существующие work/edition/rights; отсутствующие зависимости → retryable dependency_pending. Не публикует автоматически.
- chapter.withdrawn: work_id, edition_id, chapter_id, locale, revision, reason. Tombstone предотвращает восстановление старым событием.
- asset.upsert: asset_id, work_id, locale (nullable), revision, kind (cover/epub/audio), media_type, size_bytes, sha256, download_url (короткоживущий HTTPS), rights_id, chapter_id (nullable). Сайт копирует в своё хранилище, проверяет размер/hash/type и allowlist host, не доверяет URL произвольного домена. При истечении URL запрашивает новый у фабрики.

## Endpoint фабрики
GET /internal/v1/assets/{asset_id}/download-url → signed URL, expires_at, sha256. POST /internal/v1/feedback — event envelope с event_type=reader.issue, payload: work_id, chapter_id, locale, revision, issue_type, sanitized_excerpt, report_id; без PII. GET /health/ready на обоих сервисах без секретов. Ручной экспорт: ZIP manifest.json + JSON events + assets с checksum; импорт через тот же валидатор, без обхода QA/прав.

## Конфликты и сверка
Старые ревизии игнорируются с записью в audit; одинаковая ревизия с иным hash → conflict. Не откатывать номер ревизии: rollback создаёт новую. При обновлении главы сохранять entitlement и reading progress, инвалидировать кеш/старые аудио и EPUB. Отзыв прав имеет приоритет; сайт периодически проверяет сроки локально. Reconciliation job сравнивает версии и пропуски; фабрика повторно отправляет отсутствующие события. Публичный сайт не зависит от доступности фабрики. Контрактные тесты на обеих сторонах: дубли, out-of-order, потеря ack, неверная подпись, истечение URL, отзыв прав, hash mismatch, повторный экспорт, outage. Совместимые добавления полей допускаются; breaking changes — /v2 с переходным периодом.


## Расширение v2 — Story Intelligence
Новый endpoint /internal/v2/events с schema_version=2; прежний v1 допускается только для базового импорта без новых функций. Все новые клиенты используют v2. Общие auth, idempotency, права, outbox/inbox и revision rules сохраняются. chapter.approved v2 заменяет paragraphs на blocks: [{block_id, paragraphs:[{paragraph_id,text,annotations:[{entity_id,start_cp,end_cp,surface}]}]}]. Hash RFC8785 всего blocks. block_id общий для языков, paragraph_id локален; offsets в Unicode code points, end exclusive, surface обязана совпасть. Дополнительные поля knowledge_revision, source_revision, block_order_version. При split/merge исходного блока событие block.mapping.upsert с old_ids,new_ids,confidence,revision; неуверенная привязка требует fallback, не выдумывать точность.

Новые события (каждое содержит work_id, revision, rights_id; локализуемые записи содержат locale):
- knowledge.upsert: knowledge_revision, records [{fact_id, entity_id, kind, value, locale, reveal_sequence, reveal_block_id, valid_from_sequence, valid_to_sequence, evidence:[{chapter_id,block_id,source_revision}], confidence, review_status}]. Только approved публичная проекция; внутренние CN цитаты не передавать без прав. Связи используют стабильные entity IDs; скрытая идентичность отдельный факт.
- knowledge.withdrawn: fact_ids, revision, reason; tombstones, инвалидация всех зависимых кешей и индексов.
- recap.upsert: recap_id, locale, from_sequence, to_sequence, last_block_id, text, evidence_fact_ids, knowledge_revision.
- dna.upsert: locale, taxonomy_version, safe_tags, scores, coverage, confidence, safe_description, warnings; только проверенная каталоговая проекция.
- audio.alignment.upsert: chapter_id, locale, translation_revision, asset_id, voice_id, duration_ms, segments [{block_id,start_ms,end_ms}], text_sha256; проверка монотонности и длительности.
- asset.upsert v2: дополнительно kind portrait/location/artifact/scene/trailer, reveal_sequence, reveal_block_id, ai_generated, provenance, dependency_fact_ids, translation_revision при необходимости.
- arc.upsert: arc_id, locale, title, first_sequence, last_sequence nullable, reveal_sequence, status; будущие названия скрывать.
- reader.issue v2: дополнительно block_id, entity_id optional, knowledge_revision; PII запрещены.
- demand.aggregate: агрегаты заявок/голосов по work_id или candidate_id, locale, period, count; без идентификаторов читателей. GET /internal/v2/analytics расширяет v1 метриками glossary_open, recap_open, language_switch, audio_minutes, search_success, companion_usage и cost; валюты отдельно.

Пакет knowledge может прийти до главы; хранить staging и активировать атомарно только после валидации зависимостей. Не задерживать базовое чтение при отсутствии необязательных аннотаций; скрыть зависимую функцию и сообщить об ошибке. Публичные запросы сайта фильтруются по правам, опубликованности, progress cutoff и reveal; никогда не проксировать внутренний endpoint в браузер. Отзыв прав и tombstone приоритетны. Контрактные тесты v2: несовпадающий span, неизвестный entity, out-of-order knowledge, stale audio, скрытая связь, split/merge, отзыв факта, cross-language entitlement, изоляция кеша. OpenAPI и JSON Schema реализовать в обоих репозиториях, общий набор fixtures и CI contract tests. STORY_INTELLIGENCE.md определяет семантику фильтрации.
