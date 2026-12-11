"""CLI path used on the server: owner attestation + adapter test/activation, test import, benchmark create."""
from sqlalchemy import select

from app import cli
from app.core.db import session_scope
from app.models import BenchmarkRun, Source, UsageLedger
from tests.conftest import run_jobs
from tests.fixture_config import FIXTURE_DOMAIN, FIXTURE_NOVEL_URL
from tests.test_ai_lab import _mock_models


def test_cli_prepare_import_and_benchmark(seeded, capsys):
    assert cli.prepare_source(FIXTURE_DOMAIN, FIXTURE_NOVEL_URL, "owner (decision card)")
    with session_scope() as db:
        s = db.scalar(select(Source).where(Source.domain == FIXTURE_DOMAIN))
        assert s.status == "active" and "Owner attestation by owner (decision card)" in s.permission_evidence
    cli.import_test(FIXTURE_NOVEL_URL, 3, "owner", wait=0)
    run_jobs()
    with session_scope() as db:
        a, b, j = _mock_models(db, 3)
        names = []
        from app.models import AIModel
        for mid in (a, b, j):
            names.append(db.get(AIModel, mid).model_name)
    base = ["benchmark-create", "--novel-url", FIXTURE_NOVEL_URL, "--chapters", "1,2,3", "--models", ",".join(names[:2]),
            "--judge", names[2], "--locales", "ru", "--name", "t", "--by", "cli"]
    cli.main(base + ["--approve-by", "owner", "--max-cost", "0.0000001"])
    assert "NOT approved" in capsys.readouterr().out
    cli.main(base + ["--reasoning", "on", "--approve-by", "owner"])
    out = capsys.readouterr().out
    assert "Approved by: owner" in out and "reasoning=on" in out
    with session_scope() as db:
        runs = db.scalars(select(BenchmarkRun).order_by(BenchmarkRun.created_at)).all()
        assert [r.status for r in runs] == ["awaiting_approval", "approved"]
        assert db.query(UsageLedger).filter_by(purpose="benchmark").count() == 0


def test_robots_txt_is_fetched_despite_path_allowlist():
    import httpx
    import pytest

    from app.core.errors import FactoryError
    from app.services.sources.fetcher import SafeFetcher

    seen = []

    def handle(req: httpx.Request):
        seen.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /secret\n")
        return httpx.Response(200, text="<html><body>ok</body></html>")

    with SafeFetcher(domain="jjwxc.net", allowed_paths=["/onebook.php"], transport=httpx.MockTransport(handle),
                     resolver=lambda h: ["93.184.216.34"], rate_limit_per_minute=600, rate_key="t-robots") as f:
        r = f.get("https://www.jjwxc.net/onebook.php?novelid=6618693&chapterid=1")
        assert r.status == 200 and seen == ["/robots.txt", "/onebook.php"]
        with pytest.raises(FactoryError):
            f.get("https://www.jjwxc.net/other.php")  # the allowlist still applies to everything else


def test_prompts_use_short_block_ids_and_answers_map_back():
    import json

    from app.services.translation.pipeline import _json, _out_blocks, restore_ids, short_ids

    ids = ["c3f1e7a0-1111-4c3b-9d4e-aaaaaaaaaaaa", "c3f1e7a0-2222-4c3b-9d4e-bbbbbbbbbbbb", "c3f1e7a0-3333-4c3b-9d4e-cccc"]
    user = json.dumps([{"block_id": i, "text": "文"} for i in ids], ensure_ascii=False)
    short, back = short_ids(user)
    assert all(i not in short for i in ids) and '"block_id": "b1"' in short and '"block_id": "b3"' in short
    answer = '{"blocks": [{"block_id": "b1", "text": "A"}, {"block_id": 2, "text": "B"}, {"block_id" : "B3", "text": "C"}]}'
    out = _out_blocks(_json(restore_ids(answer, back)), set(ids))
    assert out == {ids[0]: "A", ids[1]: "B", ids[2]: "C"}
