import os

os.environ.setdefault("QF_ENV", "test")
os.environ.setdefault("QF_DATABASE_URL", "postgresql+psycopg://qivara:qivara@localhost:5432/qivara_test")
os.environ.setdefault("QF_REDIS_URL", "redis://localhost:6379/15")
os.environ.setdefault("QF_SECRET_KEY", "test-secret-key-0123456789-abcdefghijklmnop")
os.environ.setdefault("QF_ENCRYPTION_KEY", "kL0b8yD3YbV8i3p5Gm8m0m6Lz0r4hU0QJfP0cX9tA7E=")
os.environ.setdefault("QF_COOKIE_SECURE", "false")
os.environ.setdefault("QF_LOG_JSON", "false")
os.environ.setdefault("QF_LOG_LEVEL", "WARNING")
os.environ.setdefault("QF_MEDIA_STORAGE_DIR", "/tmp/qivara-test-media")

import pytest  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402

from alembic import command  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import get_engine, session_scope  # noqa: E402
from app.models import Base  # noqa: E402

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="session", autouse=True)
def _migrate():
    get_settings.cache_clear()
    cfg = Config(os.path.join(BACKEND, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND, "alembic"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def _clean():
    from app.core.ratelimit import get_redis
    from app.services.ai.providers import clear_mock_responders

    eng = get_engine()
    with eng.begin() as c:
        names = ", ".join(t.name for t in Base.metadata.sorted_tables)
        c.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    get_redis().flushdb()
    clear_mock_responders()
    _offline_metadata_sources()
    from app.services.ai import router as ai_router

    real_sleep, ai_router._sleep = ai_router._sleep, lambda s: None  # backoff without waiting in tests
    yield
    ai_router._sleep = real_sleep


def _offline_metadata_sources():
    """Qivara Core metadata adapters never reach the network in tests: empty answers unless a test injects data."""
    import httpx

    from app.services.qcore import sources

    empty = httpx.MockTransport(lambda r: httpx.Response(200, json={"results": {"bindings": []}, "web": {"results": []}}))
    for name in ("wikidata", "web_search"):
        sources.set_transport(name, empty)


@pytest.fixture
def db():
    from app.core.db import SessionLocal

    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


@pytest.fixture
def seeded():
    from app.cli import seed_dev

    seed_dev()
    with session_scope() as s:
        from app.models import Source
        from app.services import settings_store

        settings_store.set_value(s, "story_analysis_enabled", True, by="test")  # owner switch, off by default

        src = s.query(Source).one()
        return {"source_id": src.id}


def run_jobs(max_rounds: int = 50) -> list[str]:
    """Execute all due jobs in-process (stand-in for Celery workers in tests)."""
    from app.services.jobs import engine

    statuses = []
    for _ in range(max_rounds):
        with session_scope() as s:
            ids = engine.due_job_ids(s)
        if not ids:
            break
        for jid in ids:
            st = engine.execute(jid, worker_id="test-worker")
            if st:
                statuses.append(st)
    return statuses


@pytest.fixture
def client(seeded):
    from fastapi.testclient import TestClient

    from app.cli import create_admin
    from app.main import create_app

    create_admin("admin@example.com", "correct-horse-battery")
    from app.services.jobs import engine

    c = TestClient(create_app())
    engine.set_dispatcher(None)  # tests run jobs in-process via run_jobs()
    r = c.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct-horse-battery"})
    assert r.status_code == 200, r.text
    c.headers["x-csrf-token"] = c.cookies.get("qf_csrf")
    return c


@pytest.fixture
def strict_rights():
    """Owner default is rights_granted_by_default=True; tests of the strict mode switch it off."""
    from app.services import settings_store

    with session_scope() as db:
        settings_store.set_value(db, "rights_granted_by_default", False, by="test")
    yield
