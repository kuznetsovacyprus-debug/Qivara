"""Daily production report (Telegram) and statistics used by the dashboard."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Job, Notification, Novel, ParserReport, SourceChapter, UsageLedger
from app.services import settings_store


def report_tz(db: Session) -> ZoneInfo:
    return ZoneInfo(settings_store.get(db, "report_timezone") or get_settings().report_timezone)


def report_hour(db: Session) -> int:
    h = settings_store.get(db, "daily_report_hour")
    return int(h if h is not None else get_settings().daily_report_hour)


def production_stats(db: Session, since: datetime, until: datetime) -> dict:
    jobs = dict(db.execute(select(Job.status, func.count()).where(Job.updated_at >= since, Job.updated_at < until)
                           .group_by(Job.status)).all())
    cost_rows = db.execute(
        select(UsageLedger.currency, func.coalesce(func.sum(UsageLedger.actual_cost), 0), func.count())
        .where(UsageLedger.created_at >= since, UsageLedger.created_at < until, UsageLedger.status == "settled")
        .group_by(UsageLedger.currency)
    ).all()
    new_chapters = db.scalar(select(func.count()).select_from(SourceChapter)
                             .where(SourceChapter.fetched_at >= since, SourceChapter.fetched_at < until)) or 0
    parser_errors = db.scalar(select(func.count()).select_from(ParserReport)
                              .where(ParserReport.created_at >= since, ParserReport.created_at < until)) or 0
    alerts = db.scalar(select(func.count()).select_from(Notification)
                       .where(Notification.created_at >= since, Notification.created_at < until,
                              Notification.severity == "critical")) or 0
    return {
        "jobs_by_status": jobs,
        "ai_cost": [{"currency": c, "amount": float(a), "calls": n} for c, a, n in cost_rows],
        "chapters_fetched": new_chapters,
        "parser_reports": parser_errors,
        "critical_alerts": alerts,
        "novels_total": db.scalar(select(func.count()).select_from(Novel)) or 0,
        "backlog": db.scalar(select(func.count()).select_from(Job).where(Job.status.in_(("queued", "retry_scheduled")))) or 0,
        "dead_letter": db.scalar(select(func.count()).select_from(Job).where(Job.status == "dead_letter")) or 0,
    }


def source_intelligence_stats(db: Session, since: datetime, until: datetime) -> dict:
    """Milestone E daily summary inputs. Counts only; no chapter text, no secrets."""
    from app.models import AdapterHeal, DiscoveryCandidate, OutboxEvent, Source

    def events(t):
        return db.scalar(select(func.count()).select_from(OutboxEvent).where(
            OutboxEvent.event_type == t, OutboxEvent.created_at >= since, OutboxEvent.created_at < until)) or 0

    not_modified = db.scalar(select(func.count()).select_from(Job).where(
        Job.job_type == "chapter.fetch", Job.finished_at >= since, Job.finished_at < until,
        Job.result["status"].astext == "not_modified")) or 0
    locked = db.scalar(select(func.count()).select_from(SourceChapter).where(
        SourceChapter.created_at >= since, SourceChapter.created_at < until,
        SourceChapter.is_paid_or_locked.is_(True))) or 0
    failed = db.execute(select(Job.job_type, func.count()).where(
        Job.status.in_(("failed", "dead_letter")), Job.updated_at >= since, Job.updated_at < until)
        .group_by(Job.job_type)).all()
    new_cands = db.scalars(select(DiscoveryCandidate).where(
        DiscoveryCandidate.first_seen_at >= since, DiscoveryCandidate.first_seen_at < until)
        .order_by(DiscoveryCandidate.score.desc().nulls_last()).limit(50)).all()
    drama_alerts = db.scalars(select(Notification.title).where(
        Notification.category == "drama", Notification.created_at >= since, Notification.created_at < until)).all()
    heals = dict(db.execute(select(AdapterHeal.status, func.count()).where(
        AdapterHeal.created_at >= since, AdapterHeal.created_at < until).group_by(AdapterHeal.status)).all())
    blocked = db.scalars(select(Source.domain).where(Source.health_status.in_(("blocked_access", "circuit_open")))).all()
    review = db.scalar(select(func.count()).select_from(DiscoveryCandidate)
                       .where(DiscoveryCandidate.review_status == "new")) or 0
    return {"imported": events("chapter.ingested"), "changed": events("chapter.revised"),
            "novels_imported": events("novel.imported"), "skipped_unchanged": not_modified, "skipped_locked": locked,
            "failed_jobs": {t: n for t, n in failed}, "new_candidates": len(new_cands),
            "top_candidates": [(c.title_zh, c.score, c.score_coverage) for c in new_cands[:3]],
            "candidates_to_review": review, "drama_alerts": list(drama_alerts)[:10], "heals": heals,
            "blocked_sources": list(blocked)}


def build_daily_report(db: Session, day_local: datetime) -> str:
    tz = report_tz(db)
    start = datetime(day_local.year, day_local.month, day_local.day, tzinfo=tz)
    end = start + timedelta(days=1)
    st = production_stats(db, start, end)
    si = source_intelligence_stats(db, start, end)
    base = get_settings().public_base_url.rstrip("/")
    cost = ", ".join(f"{c['amount']:.2f} {c['currency']} ({c['calls']} calls)" for c in st["ai_cost"]) or "0"
    jobs = ", ".join(f"{k}: {v}" for k, v in sorted(st["jobs_by_status"].items())) or "none"
    failed = ", ".join(f"{k} {v}" for k, v in sorted(si["failed_jobs"].items())) or "none"
    lines = [
        f"Date: {start.date().isoformat()} ({tz.key})",
        f"Chapters fetched: {st['chapters_fetched']}",
        f"Chapters: {si['imported']} imported, {si['changed']} changed, "
        f"{si['skipped_unchanged']} skipped unchanged, {si['skipped_locked']} locked/VIP not fetched",
        f"Novels finished importing: {si['novels_imported']}",
        f"Jobs: {jobs}",
        f"Failed jobs: {failed}; backlog {st['backlog']}, dead-letter {st['dead_letter']}",
        f"Discovery: {si['new_candidates']} new candidate(s), {si['candidates_to_review']} waiting for review",
    ]
    for title, score, cov in si["top_candidates"]:
        lines.append(f"  · {title}: score {score if score is not None else 'n/a'}"
                     f"{f' (coverage {cov:.0%})' if cov is not None else ''}")
    if si["drama_alerts"]:
        lines.append("Adaptation alerts: " + "; ".join(si["drama_alerts"]))
    if si["heals"]:
        lines.append("Parser self-healing: " + ", ".join(f"{k} {v}" for k, v in sorted(si["heals"].items())))
    if si["blocked_sources"]:
        lines.append("Sources blocked/paused: " + ", ".join(si["blocked_sources"]))
    lines += [
        f"AI spend: {cost}",
        f"Parser reports: {st['parser_reports']}, critical alerts: {st['critical_alerts']}",
        f"Novels: {st['novels_total']}",
        f"Review: {base}/discovery · {base}/imports · {base}/jobs · {base}/reports",
    ]
    return "\n".join(lines)
