"""Owner operations on a source shared by the admin API and the CLI: attestation (approve) and adapter test."""
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import FactoryError
from app.models import Source, SourceAdapter
from app.services import audit
from app.services.sources import analyzer, healing
from app.services.sources.config_schema import validate_config
from app.services.sources.fetcher import SafeFetcher


def approve(db: Session, s: Source, actor: audit.Actor) -> SourceAdapter | None:
    """Owner attestation in one step. Returns the preset draft adapter added, if any."""
    from app.services.sources.presets import PRESETS

    today = date.today()
    s.is_candidate = False
    s.terms_reviewed_at = s.terms_reviewed_at or today
    s.metadata_allowed = s.collection_allowed = True
    s.permission_evidence = (f"Owner attestation by {actor.label} on {today.isoformat()} "
                             "(rights treated as granted unless a work's rights record says otherwise)")
    if s.status == "disabled":
        s.status = "paused"
    preset = PRESETS.get(s.domain)
    adapter = None
    if preset:
        for k, v in preset["source"].items():
            setattr(s, k, v)
        has = db.scalar(select(SourceAdapter.id).where(SourceAdapter.source_id == s.id,
                                                       SourceAdapter.origin == "preset"))
        if not has:
            version = (db.scalar(select(func.max(SourceAdapter.version)).where(SourceAdapter.source_id == s.id))
                       or 0) + 1
            adapter = SourceAdapter(source_id=s.id, version=version, kind="declarative_html",
                                    config=validate_config(preset["adapter"]).model_dump(exclude_none=True),
                                    status="draft", origin="preset", created_by=actor.label, notes=preset["notes"])
            db.add(adapter)
            db.flush()
    audit.record(db, actor, "source.approved", "source", s.id,
                 {"domain": s.domain, "preset_adapter": str(adapter.id) if adapter else None})
    return adapter


def test_adapter(db: Session, s: Source, a: SourceAdapter, novel_url: str, sample_chapters: int,
                 actor: audit.Actor) -> dict:
    try:
        with SafeFetcher.for_source(s, a.config) as f:
            rep = analyzer.test_config(f, a.config, novel_url, min(max(sample_chapters, 1), 5))
    except FactoryError as e:
        rep = {"ok": False, "errors": [f"{e.code}: {e}"]}
    baseline = healing.baseline_for(db, a)
    rep["regression"] = healing.regression(rep, baseline) if baseline else None
    a.validation_report = rep
    if rep.get("ok"):
        a.status = "validated" if a.status in ("draft", "broken", "rolled_back") else a.status
        a.structure_signature = rep.get("structure_signature")
    healing.record_test(db, s.id, a.id, "manual", rep, regression_result=rep["regression"], by=actor.label)
    audit.record(db, actor, "adapter.tested", "source_adapter", a.id, {"ok": rep.get("ok")})
    return rep
