"""Operational commands: python -m app.cli <command>"""
import argparse
import getpass
import json
import os
import sys

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.crypto import generate_key
from app.core.db import session_scope
from app.core.security import hash_password


def create_admin(email: str | None, password: str | None) -> None:
    from app.models import User

    s = get_settings()
    email = (email or s.bootstrap_admin_email or input("Admin email: ")).lower()
    password = password or s.bootstrap_admin_password or getpass.getpass("Password (min 10 chars): ")
    with session_scope() as db:
        if db.scalar(select(User).where(User.email == email)):
            print("User exists")
            return
        db.add(User(email=email, password_hash=hash_password(password), role="admin", display_name="Administrator"))
    print(f"Admin {email} created")


def seed_dev() -> None:
    """Development seed: mock AI provider + routes, and the bundled fixture source. Clearly labelled as mock."""
    from app.models import AIModel, AIProvider, AITaskRoute, Source, SourceAdapter
    from app.models.ai import TASK_TYPES
    from app.services.sources.config_schema import validate_config
    from tests.fixture_config import FIXTURE_ADAPTER_CONFIG, FIXTURE_DOMAIN

    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(AIProvider).where(AIProvider.kind == "mock")) == 0:
            p = AIProvider(name="mock (development only)", kind="mock", is_mock=True)
            db.add(p)
            db.flush()
            m = AIModel(provider_id=p.id, model_name="mock-model", display_name="Mock model (no real AI)",
                        input_price_per_mtok=0, output_price_per_mtok=0)
            db.add(m)
            db.flush()
            for t in TASK_TYPES:
                db.add(AITaskRoute(task_type=t, primary_model_id=m.id))
        if not db.scalar(select(Source).where(Source.domain == FIXTURE_DOMAIN)):
            # The fixture novel is original synthetic text written for tests, so no third-party work rights apply.
            s = Source(name="Fixture novel site (offline test data)", domain=FIXTURE_DOMAIN, status="active",
                       collection_allowed=True, permission_evidence="Synthetic novel written for Qivara tests",
                       base_url=f"https://{FIXTURE_DOMAIN}/", rate_limit_per_minute=600, metadata_allowed=True,
                       work_rights_required=False, roles=["metadata", "text"], source_kind="web",
                       health_status="ok")
            db.add(s)
            db.flush()
            a = SourceAdapter(source_id=s.id, version=1, kind="fixture", status="active", origin="manual",
                              config=validate_config(FIXTURE_ADAPTER_CONFIG).model_dump(exclude_none=True),
                              created_by="seed")
            db.add(a)
            db.flush()
            s.active_adapter_id = a.id
    print("Development seed applied (mock AI provider, fixture source).")


PRIORITY_CSV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data",
                            "priority_novels_2026-12-10.csv")


def seed_priority_novels(path: str = PRIORITY_CSV) -> list[dict]:
    """The owner's 16 drama-adapted novels (2026-12-10) as discovery candidates. Idempotent. Drama links from
    the owner's list are 'probable' at most; 'confirmed' needs official credits naming novel and author."""
    from app.services import discovery

    with open(path, encoding="utf-8") as f:
        text = f.read()
    with session_scope() as db:
        res = discovery.import_csv(db, text, "owner list 2026-12-10")
    ok = sum(1 for r in res if r["ok"])
    print(f"Priority novels: {ok}/{len(res)} rows imported as discovery candidates")
    for r in res:
        if not r["ok"]:
            print(f"  row {r['row']}: {r['error']}")
    return res


def prepare_source(domain: str, novel_url: str, by: str) -> bool:
    """Owner attestation for a source + test of its preset adapter on one novel + activation if the test passes.
    Same steps as the admin buttons Approve, Test, Activate. robots.txt, rate limits and no-bypass still apply."""
    from app.models import Source, SourceAdapter
    from app.services import audit
    from app.services.sources import healing, owner_ops
    from app.services.sources.registry import seed_candidates

    actor = audit.Actor("user", None, by, role="admin")
    with session_scope() as db:
        s = db.scalar(select(Source).where(Source.domain == domain))
        if s is None:
            seed_candidates(db)
            db.flush()
            s = db.scalar(select(Source).where(Source.domain == domain))
        if s is None:
            print(f"No source for {domain}")
            return False
        owner_ops.approve(db, s, actor)
        a = db.get(SourceAdapter, s.active_adapter_id) if s.active_adapter_id else None
        if a is None:
            a = db.scalar(select(SourceAdapter).where(SourceAdapter.source_id == s.id, SourceAdapter.origin == "preset")
                          .order_by(SourceAdapter.version.desc()))
        if a is None:
            print("No preset adapter for this domain")
            return False
        rep = owner_ops.test_adapter(db, s, a, novel_url, 3, actor)
        print(f"Adapter v{a.version} test: {'OK' if rep.get('ok') else 'FAILED'}")
        for e in rep.get("errors") or []:
            print(f"  error: {e}")
        for w in (rep.get("warnings") or [])[:10]:
            print(f"  warning: {w}")
        if not rep.get("ok"):
            return False
        if a.status != "active":
            healing.activate(db, s, a, actor)
        s.status = "active"
        print(f"Source {domain}: active, adapter v{a.version} active")
    return True


def import_test(url: str, limit: int, by: str, wait: int) -> bool:
    """Add a novel and import its first `limit` free chapters (mode test_10). Waits up to `wait` seconds."""
    import time

    from app.models import ImportRun, SourceChapter
    from app.services import imports
    from app.services.sources import ingest

    with session_scope() as db:
        novel, _ = ingest.add_novel(db, url, by, monitoring=False)
        novel.monitoring_enabled = False  # a test import must not grow on its own; the owner turns monitoring on
        run, _ = imports.create_run(db, novel_id=novel.id, mode="test_10", requested_by=by, chapter_limit=limit)
        rid, nid = run.id, novel.id
        print(f"Novel {nid}, import run {rid}: {run.status} {run.error or ''}")
    deadline = time.monotonic() + wait
    while True:
        with session_scope() as db:
            r = db.get(ImportRun, rid)
            imports.refresh(db, rid)
            status, counts = r.status, r.counts
        if status not in imports.ACTIVE or time.monotonic() > deadline:
            break
        time.sleep(5)
    with session_scope() as db:
        chs = db.scalars(select(SourceChapter).where(SourceChapter.novel_id == nid)
                         .order_by(SourceChapter.sequence).limit(limit + 2)).all()
        print(f"Import run: {status} {json.dumps(counts, ensure_ascii=False)}")
        for c in chs:
            print(f"  #{c.sequence} {c.title_zh or ''} status={c.status} rev={c.current_revision} "
                  f"locked={c.is_paid_or_locked}")
    return status == "completed"


def _model_id(db, name: str):
    from app.models import AIModel

    m = db.scalar(select(AIModel).where(AIModel.model_name == name))
    if m is None:
        raise SystemExit(f"model not found: {name}")
    return m.id


def benchmark_create(a) -> None:
    from app.models import Novel, SourceChapter
    from app.services.ai import benchmark

    with session_scope() as db:
        novel = db.scalar(select(Novel).where(Novel.source_url == a.novel_url))
        if novel is None:
            raise SystemExit("novel not found; import it first")
        seqs = [int(x) for x in a.chapters.split(",")]
        chs = db.scalars(select(SourceChapter).where(SourceChapter.novel_id == novel.id,
                                                     SourceChapter.sequence.in_(seqs))).all()
        missing = [c.sequence for c in chs if c.current_revision == 0]
        if len(chs) != len(seqs) or missing:
            raise SystemExit(f"chapters without text: {missing or 'not all found'}")
        run = benchmark.create_run(
            db, name=a.name, locales=a.locales.split(","), model_ids=[_model_id(db, x) for x in a.models.split(",")],
            chapter_ids=[c.id for c in sorted(chs, key=lambda c: c.sequence)], custom_text=None, include_edit=True,
            judge_model_id=_model_id(db, a.judge) if a.judge else None, by=a.by, reasoning=a.reasoning)
        est = run.estimate_details
        print(f"Benchmark {run.id} '{a.name}' reasoning={a.reasoning}: estimate ${est['total']:.4f} "
              f"(judge ${est['judge']:.4f}, {est['chinese_chars']} Chinese chars)")
        for v in est["per_model"].values():
            print(f"  {v['model_name']:<34} ${v['estimated_cost']:.4f}")
        if a.approve_by:
            if a.max_cost is not None and est["total"] > a.max_cost:
                print(f"NOT approved: estimate above --max-cost {a.max_cost}")
                return
            benchmark.approve(db, run, a.approve_by)
            print(f"Approved by: {a.approve_by}; queued")


def benchmark_show(run_id: str) -> None:
    from app.models import BenchmarkRun

    with session_scope() as db:
        r = db.get(BenchmarkRun, run_id)
        if r is None:
            raise SystemExit("run not found")
        print(f"{r.name}: {r.status} reasoning={r.reasoning} estimate ${float(r.estimated_cost or 0):.4f} "
              f"actual ${float(r.actual_cost or 0):.4f} {r.error or ''}")
        print(json.dumps(r.summary or {}, ensure_ascii=False, indent=1))


def core_match(a) -> int:
    """Mass matching of the existing catalogs. --inline runs everything here (handy on a laptop without workers)."""
    from sqlalchemy import select

    from app.models import Drama, Work
    from app.services.jobs import engine
    from app.services.qcore import matching

    if not a.inline:
        from app.models.base import utcnow

        run = utcnow().strftime("%Y%m%d%H%M%S")
        with session_scope() as db:
            job, _ = engine.enqueue(db, "core.bulk_match", {"scope": a.scope, "use_sources": not a.no_sources,
                                                            "run": run}, idempotency_key=f"core.bulk_match:{run}",
                                    created_by="cli")
            print(f"queued core.bulk_match job {job.id}")
        return 0
    from app.models import DiscoveryCandidate, Novel
    from app.services.qcore import registry

    with session_scope() as db:
        for nv in db.scalars(select(Novel).where(Novel.title_zh.isnot(None))).all():
            registry.ensure_work_for_novel(db, nv)
        for c in db.scalars(select(DiscoveryCandidate)).all():
            registry.ensure_work_for_candidate(db, c)
        drama_ids = [d for (d,) in db.execute(select(Drama.id)).all()]
        work_ids = [w for (w,) in db.execute(select(Work.id).where(Work.merged_into_id.is_(None))).all()]
    stats = {"dramas": 0, "works": 0, "links": 0, "errors": 0}
    if a.scope in ("all", "dramas"):
        for did in drama_ids:
            with session_scope() as db:
                out = matching.match_drama(db, did, use_sources=not a.no_sources)
            stats["dramas"] += 1
            stats["links"] += len(out.get("links", []))
            stats["errors"] += len(out.get("errors", []))
            print(f"drama {did}: {len(out.get('links', []))} link(s) {'; '.join(out.get('errors', []))}")
    if a.scope in ("all", "works"):
        for wid in work_ids:
            with session_scope() as db:
                out = matching.match_work(db, wid, use_sources=not a.no_sources)
            stats["works"] += 1
            stats["links"] += len(out.get("links", []))
    print(stats)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-admin")
    c.add_argument("--email")
    c.add_argument("--password")
    sub.add_parser("gen-key")
    sub.add_parser("seed-dev")
    sub.add_parser("seed-candidates")
    sub.add_parser("seed-priority-novels")
    sub.add_parser("seed-ai-catalog")
    sub.add_parser("seed-model-families", help="add model families missing from the registry (keeps admin edits)")
    sub.add_parser("lab-demo", help="offline Translation Lab demo: labelled mock provider and two [MOCK] experiments")
    adp = sub.add_parser("ai-add-provider", help="register a provider from a preset (no key printed, nothing called)")
    adp.add_argument("--preset", required=True, help="openrouter | atlas_cloud | direct:<family>")
    sub.add_parser("ai-check")
    rm = sub.add_parser("ai-remote-models", help="free: list a provider's models with prices (default Atlas Cloud)")
    rm.add_argument("--provider", default="Atlas Cloud")
    rm.add_argument("--match", default=None, help="comma-separated substrings, e.g. glm,minimax,kimi")
    im = sub.add_parser("ai-import-models", help="add models from the provider's list (imported disabled)")
    im.add_argument("--provider", default="Atlas Cloud")
    im.add_argument("--ids", required=True, help="comma-separated model ids exactly as the provider lists them")
    pp = sub.add_parser("ai-apply-profile")
    pp.add_argument("name", choices=["economy", "balanced", "premium"])
    ps = sub.add_parser("prepare-source")
    ps.add_argument("domain")
    ps.add_argument("--novel-url", required=True)
    ps.add_argument("--by", required=True)
    it = sub.add_parser("import-test")
    it.add_argument("url")
    it.add_argument("--limit", type=int, default=3)
    it.add_argument("--by", required=True)
    it.add_argument("--wait", type=int, default=600)
    bc = sub.add_parser("benchmark-create")
    bc.add_argument("--novel-url", required=True)
    bc.add_argument("--chapters", required=True)
    bc.add_argument("--models", required=True)
    bc.add_argument("--judge")
    bc.add_argument("--locales", default="ru,en")
    bc.add_argument("--reasoning", default="off", choices=["default", "off", "on"])
    bc.add_argument("--name", required=True)
    bc.add_argument("--by", required=True)
    bc.add_argument("--approve-by")
    bc.add_argument("--max-cost", type=float)
    bs = sub.add_parser("benchmark-show")
    bs.add_argument("run_id")
    sub.add_parser("drama-seed-providers")
    di = sub.add_parser("drama-import")
    di.add_argument("file")
    di.add_argument("--type", default="long", choices=["long", "short"])
    di.add_argument("--country", default="CN")
    di.add_argument("--year", type=int)
    di.add_argument("--title-field", default="title_ru", choices=["title_ru", "title_en", "title_original"])
    di.add_argument("--by", required=True)
    dc = sub.add_parser("drama-check")
    dc.add_argument("--providers", required=True, help="comma-separated provider slugs")
    dc.add_argument("--segment", default="both", choices=["long", "short", "both"])
    dc.add_argument("--by", required=True)
    dc.add_argument("--inline", action="store_true", help="run in this process instead of the worker queue")
    dc.add_argument("--out", help="write the report JSON here")
    cm = sub.add_parser("core-match", help="Qivara Core: backfill the registry and match Factory <-> Drama")
    cm.add_argument("--scope", default="all", choices=["all", "works", "dramas"])
    cm.add_argument("--no-sources", action="store_true", help="registry only: no external queries, no AI")
    cm.add_argument("--inline", action="store_true", help="run matching in this process instead of the queue")
    sub.add_parser("core-tick", help="Qivara Core: sync translation statuses and recompute priorities")
    a = ap.parse_args(argv)
    if a.cmd == "gen-key":
        print(generate_key())
    elif a.cmd == "create-admin":
        create_admin(a.email, a.password)
    elif a.cmd == "lab-demo":
        from app.services.lab import demo

        for eid in demo.run_demo():
            print(f"experiment {eid}")
    elif a.cmd == "seed-dev":
        seed_dev()
    elif a.cmd == "seed-candidates":
        from app.services.sources.registry import seed_candidates

        with session_scope() as db:
            added = seed_candidates(db)
        print(f"Candidate sources added (disabled, unreviewed): {', '.join(added) or 'none (already present)'}")
    elif a.cmd == "seed-priority-novels":
        seed_priority_novels()
    elif a.cmd == "seed-ai-catalog":
        from app.services.ai import catalog

        with session_scope() as db:
            print(catalog.seed_catalog(db))
    elif a.cmd == "seed-model-families":
        from app.services.ai import families

        with session_scope() as db:
            print(families.seed_families(db))
            print(families.reclassify(db))
    elif a.cmd == "ai-add-provider":
        return ai_add_provider(a.preset)
    elif a.cmd == "ai-check":
        ai_check()
    elif a.cmd in ("ai-remote-models", "ai-import-models"):
        return ai_registry_cmd(a)
    elif a.cmd == "ai-apply-profile":
        from app.services.ai import catalog

        with session_scope() as db:
            print(catalog.apply_profile(db, a.name, "cli"))
    elif a.cmd == "prepare-source":
        return 0 if prepare_source(a.domain, a.novel_url, a.by) else 1
    elif a.cmd == "import-test":
        return 0 if import_test(a.url, a.limit, a.by, a.wait) else 1
    elif a.cmd == "benchmark-create":
        benchmark_create(a)
    elif a.cmd == "benchmark-show":
        benchmark_show(a.run_id)
    elif a.cmd == "core-match":
        return core_match(a)
    elif a.cmd == "core-tick":
        from app.services.qcore import jobs as core_jobs

        with session_scope() as db:
            print(core_jobs.tick(db))
    elif a.cmd == "drama-seed-providers":
        if not _video_features_on():
            print("Archived: video providers / Provider Tester are off (ADR-0002, drama_video_providers_enabled).")
            return 2
        from app.services.drama import providers

        with session_scope() as db:
            print(f"Drama providers added: {', '.join(providers.seed(db)) or 'none (already present)'}")
    elif a.cmd == "drama-import":
        return drama_import(a)
    elif a.cmd == "drama-check":
        if not _video_features_on():
            print("Archived: video providers / Provider Tester are off (ADR-0002, drama_video_providers_enabled).")
            return 2
        return drama_check(a)
    return 0


def _video_features_on() -> bool:
    from app.services import settings_store

    with session_scope() as db:
        return bool(settings_store.get(db, "drama_video_providers_enabled"))


def drama_import(a) -> int:
    from app.services import audit
    from app.services.drama import importer

    with open(a.file, "rb") as f:
        content = f.read()
    actor = audit.Actor("user", None, a.by, role="editor")
    defaults = {"drama_type": a.type, "country": a.country, "year": a.year, "year_verified": False,
                "title_field": a.title_field}
    with session_scope() as db:
        job = importer.run_import(db, content, os.path.basename(a.file), actor, defaults)
        print(f"rows {job.total}: created {job.created}, updated {job.updated}, unchanged {job.unchanged}, "
              f"errors {len(job.errors)}")
        for e in job.errors:
            print(f"  row {e['row']}: {e['code']} {e['error']}")
    return 0


def drama_check(a) -> int:
    import time

    from app.models import VideoProvider
    from app.services import audit
    from app.services.drama import tester

    actor = audit.Actor("user", None, a.by, role="operator")
    slugs = [x.strip() for x in a.providers.split(",") if x.strip()]
    with session_scope() as db:
        ids = [str(p.id) for p in db.scalars(select(VideoProvider).where(VideoProvider.slug.in_(slugs))).all()]
        run = tester.create_run(db, actor, ids, None, a.segment, f"cli {','.join(slugs)}")
        run_id, job_id = run.id, run.job_id
    print(f"check run {run_id} queued (job {job_id})")
    if not a.inline:
        return 0
    from app.services.jobs import engine

    for _ in range(10):
        st = engine.execute(job_id, worker_id="cli")
        if st != "retry_scheduled":
            break
        with session_scope() as db:
            j = db.get(engine.Job, job_id)
            wait = max(0, (j.next_run_at - j.updated_at).total_seconds()) if j.next_run_at else 5
        time.sleep(min(wait, 120))
    with session_scope() as db:
        rep = tester.latest_report(db, run_id)
    for p in rep["providers"]:
        t = p["total"]
        print(f"{p['slug']:<14} mock={p['is_mock']!s:<5} checked={t['checked']} found={t['exact_found']} "
              f"statuses={t['by_status']} error_rate={t['error_rate']} units={t['cost_units']}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=2)
        print(f"report written to {a.out}")
    return 0


def ai_registry_cmd(a) -> int:
    """Provider Registry from the command line. Free: reads the provider's model list only. Prints no keys."""
    from sqlalchemy import select

    from app.core.errors import FactoryError
    from app.models import AIProvider
    from app.services.ai import registry

    with session_scope() as db:
        p = db.scalar(select(AIProvider).where(AIProvider.name == a.provider))
        if p is None:
            print(f"provider '{a.provider}' not found")
            return 2
        try:
            if a.cmd == "ai-remote-models":
                rep = registry.remote_models(db, p, a.match)
                print(f"{p.name}: {rep['connection_status']} {rep['connection_error'] or ''}, "
                      f"{rep['remote_model_count']} models offered; prices from {rep['price_source']}")
                for m in rep["models"]:
                    price = (f"in {m['input_price_per_million']} out {m['output_price_per_million']} USD/1M"
                             if m["priced"] else "NO PRICE")
                    reg = "in registry" + (" (enabled)" if m["enabled"] else " (disabled)") if m["in_registry"] else ""
                    mt = " MT" if m.get("model_type") == "machine_translation" else ""
                    print(f"  {m['external_model_id']:<48} {price:<34} ctx {m['context_window'] or '-':<8} "
                          f"out {m['max_output_tokens'] or '-':<7}{mt} {reg}")
            else:
                rep = registry.import_models(db, p, a.ids.split(","), by="cli")
                print(json.dumps(rep, ensure_ascii=False, indent=1))
        except FactoryError as e:
            print(f"{p.name}: {e.code}: {str(e)[:300]}")
            return 1
    return 0


def ai_add_provider(preset: str) -> int:
    from sqlalchemy import select

    from app.models import AIProvider
    from app.services.ai import registry

    with session_scope() as db:
        pr = {p["key"]: p for p in registry.PRESETS + registry.direct_presets(db)}.get(preset)
        if pr is None or not pr["name"] or not pr["base_url"]:
            print(f"preset '{preset}' unknown or needs a name/base URL: add it in the admin instead")
            return 2
        if db.scalar(select(AIProvider).where(AIProvider.name == pr["name"])):
            print(f"provider '{pr['name']}' already registered")
            return 0
        db.add(AIProvider(name=pr["name"], kind=pr["kind"], base_url=pr["base_url"], api_key_env=pr["api_key_env"] or None,
                          enabled=True, is_mock=False, extra=pr.get("extra") or {}, auth_type=pr.get("auth_type", "bearer")))
        print(f"provider '{pr['name']}' registered; key read from env {pr['api_key_env'] or '-'}")
    return 0


def ai_check() -> None:
    """Free availability check: provider model lists only, no generation. Prints no keys."""
    from app.services.ai import catalog

    with session_scope() as db:
        rep = catalog.check_availability(db)
    for p in rep["providers"]:
        state = "OK" if p["ok"] else f"FAILED ({p['error']})"
        print(f"\n{p['provider']}: key {'set' if p['key_configured'] else 'MISSING'} [{p['key_source']}], list {state}, "
              f"{p['remote_count']} models offered")
        for m in p["models"]:
            avail = {True: "available", False: "NOT available", None: "unchecked"}[m["available"]]
            cached = "-" if m["cached"] is None else m["cached"]
            print(f"  {m['model_name']:<26} {avail:<14} in {m['input']:<6} cached {cached:<6} out {m['output']:<6} USD/1M"
                  f"{'  rules: ' + json.dumps(m['price_rules']) if m['price_rules'] else ''}")
        if p["ok"]:
            extra = [x for x in p["remote_models"] if x not in {m["model_name"] for m in p["models"]}]
            print(f"  other models offered: {', '.join(extra[:60])}{' ...' if len(extra) > 60 else ''}")


if __name__ == "__main__":
    sys.exit(main())
