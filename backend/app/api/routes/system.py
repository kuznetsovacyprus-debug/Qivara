from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.api.deps import admin, operator, viewer
from app.core.db import get_db
from app.core.ratelimit import get_redis
from app.models import Job, Notification, Novel, ParserReport, Source, SourceChapter
from app.models.base import utcnow
from app.services import audit, notify, reports
from app.services.ai import budget
from app.services.audit import Actor

router = APIRouter(tags=["system"])


@router.get("/health/live")
def live():
    return {"status": "ok"}


@router.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    checks = {}
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:  # noqa: BLE001
        checks["database"] = "error"
    try:
        get_redis().ping()
        checks["redis"] = "ok"
    except Exception:  # noqa: BLE001
        checks["redis"] = "error"
    ok = all(v == "ok" for v in checks.values())
    from fastapi.responses import JSONResponse

    return JSONResponse({"status": "ready" if ok else "not_ready", "checks": checks}, status_code=200 if ok else 503)


@router.get("/api/dashboard")
def dashboard(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    now = utcnow()
    day = reports.production_stats(db, now - timedelta(days=1), now)
    return {
        "last_24h": day,
        "jobs_by_status": dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all()),
        "novels": dict(db.execute(select(Novel.import_status, func.count()).group_by(Novel.import_status)).all()),
        "chapters": dict(db.execute(select(SourceChapter.status, func.count()).group_by(SourceChapter.status)).all()),
        "sources": dict(db.execute(select(Source.status, func.count()).group_by(Source.status)).all()),
        "open_parser_reports": db.scalar(select(func.count()).select_from(ParserReport)
                                         .where(ParserReport.resolved.is_(False))) or 0,
        "budgets": budget.budget_status(db),
        "recent_failures": [{"id": str(j.id), "job_type": j.job_type, "status": j.status, "error": j.last_error,
                             "at": j.updated_at.isoformat() if j.updated_at else None}
                            for j in db.scalars(select(Job).where(Job.status.in_(("failed", "dead_letter")))
                                                .order_by(Job.updated_at.desc()).limit(10)).all()],
    }


@router.get("/api/notifications")
def notifications(limit: int = 100, actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return [{"id": str(n.id), "created_at": n.created_at.isoformat(), "severity": n.severity, "category": n.category,
             "title": n.title, "body": n.body, "status": n.status, "link": n.link, "error": n.error,
             "sent_at": n.sent_at.isoformat() if n.sent_at else None}
            for n in db.scalars(select(Notification).order_by(Notification.created_at.desc()).limit(min(limit, 500)))]


@router.post("/api/notifications/test")
def test_notification(actor: Actor = Depends(admin), db: Session = Depends(get_db)):
    notify.alert(db, "info", "report", "Qivara Factory test notification", f"Requested by {actor.label}")
    audit.record(db, actor, "notification.test")
    db.commit()
    res = notify.deliver_pending(db)
    db.commit()
    return {"configured": notify.telegram_configured(), **res}


@router.post("/api/notifications/deliver")
def deliver(actor: Actor = Depends(operator), db: Session = Depends(get_db)):
    res = notify.deliver_pending(db)
    db.commit()
    return res


@router.get("/api/reports/daily-preview")
def daily_preview(actor: Actor = Depends(viewer), db: Session = Depends(get_db)):
    return {"text": reports.build_daily_report(db, utcnow().astimezone(reports.report_tz(db)))}
