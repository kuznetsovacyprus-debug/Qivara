# Qivara Factory

Closed production system for Chinese web novels: source ingestion → Story Intelligence → independent ZH→RU and
ZH→EN translation → QA → publishing to the separate Qivara Website. This repository is the **factory only**; the
website is a separate application with its own database.

Current state: **Phases 1 and 2 implemented** (foundation, source ingestion). See
[IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) for what works, what does not yet, and what credentials are needed.

## Layout
```
backend/    FastAPI API, SQLAlchemy models, Alembic migrations, Celery workers, services, tests
  app/services/jobs      durable job engine (leases, retries, dead-letter, pause/cancel, checkpoints)
  app/services/ai        provider adapters (OpenAI-compatible, Anthropic, Gemini, mock), router, budgets
  app/services/sources   SSRF-safe fetcher, declarative adapters, ingest, analyzer, TXT/EPUB import
  app/services/drama     Qivara Drama: catalog import, video/metadata provider adapters, Provider Tester, reports
  fixtures/              synthetic 13-chapter Chinese novel + generated static test site (offline)
frontend/   Next.js admin dashboard (RU/EN)
deploy/     Caddyfile, Hostinger VPS provisioning, backup/restore scripts
docs/       architecture decisions, deployment runbook, adding sources
```

## Local development
Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22, PostgreSQL 16 with pgvector, Redis 7.
```bash
cd backend
uv sync
export QF_DATABASE_URL=postgresql+psycopg://qivara:qivara@localhost:5432/qivara
export QF_SECRET_KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))")
export QF_ENCRYPTION_KEY=$(uv run python -m app.cli gen-key)
export QF_COOKIE_SECURE=false
uv run alembic upgrade head
uv run python -m app.cli create-admin --email you@example.com
uv run python -m app.cli seed-dev          # mock AI provider (labelled) + offline fixture source
uv run python -m app.cli seed-candidates   # candidate sites from the parser spec, disabled until reviewed
uv run python -m app.cli seed-priority-novels   # owner's 16 drama-adapted novels as discovery candidates (idempotent)
uv run python -m app.cli drama-seed-providers  # Qivara Drama provider list (mock enabled, others BLOCKED until set up)
uv run python -m app.cli drama-import data/chinese_dramas_2026.txt --year 2026 --by you@example.com
uv run uvicorn app.main:app --reload --port 8000
uv run celery -A app.workers.celery_app worker -Q default,parsing,analysis,translation,qa,export,notifications,tts
uv run celery -A app.workers.celery_app beat

cd ../frontend && npm install && npm run dev   # http://localhost:3000 (proxies /api to :8000)
```
Then in the UI: Library → add `https://novel-fixture.test/book/1001/index.html` to import the fixture novel.

Qivara Drama (Provider Tester): see [docs/QIVARA_DRAMA.md](docs/QIVARA_DRAMA.md).

## Tests
```bash
cd backend && uv run ruff check app tests && uv run pytest      # needs Postgres (qivara_test DB) + Redis
cd frontend && npm run typecheck && npm run build
```
Fixture site is regenerated with `uv run python fixtures/build_fixture_site.py`.

## Production
Docker Compose on a single Ubuntu 24.04 VPS behind Caddy (automatic HTTPS). See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
Nothing is deployed automatically, and paid AI calls stay disabled until `QF_AI_LIVE_CALLS_ENABLED=true`.

API docs (OpenAPI): `/api/docs` and `/api/openapi.json`.
