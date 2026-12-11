from sqlalchemy.orm import Session

from app.core.logging import correlation_id_var, get_logger
from app.models import AuditLog
from app.models.base import utcnow

log = get_logger("audit")


class Actor:
    def __init__(self, type_: str, id_: str | None, label: str | None, role: str = "viewer", ip: str | None = None,
                 scopes: list[str] | None = None, mfa: bool = False):
        self.type = type_
        self.id = id_
        self.label = label
        self.role = role
        self.ip = ip
        self.scopes = scopes or []
        self.mfa = mfa

    @classmethod
    def system(cls, label: str = "system") -> "Actor":
        return cls("system", None, label, role="admin")


def record(db: Session, actor: Actor, action: str, target_type: str | None = None, target_id=None,
           details: dict | None = None) -> None:
    db.add(AuditLog(
        created_at=utcnow(), actor_type=actor.type, actor_id=actor.id, actor_label=actor.label, action=action,
        target_type=target_type, target_id=str(target_id) if target_id else None, details=details or {},
        ip=actor.ip, correlation_id=correlation_id_var.get(),
    ))
    log.info("audit", action=action, actor=actor.label, target_type=target_type, target_id=str(target_id) if target_id else None)
