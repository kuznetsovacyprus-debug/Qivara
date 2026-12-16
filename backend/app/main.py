import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.deps import client_ip
from app.api.routes import (
    adaptation,
    admin,
    ai,
    ai_lab,
    ai_ops,
    auth,
    core,
    discovery,
    drama,
    edition,
    illustration,
    imports,
    jobs,
    knowledge,
    lab,
    novels,
    sources,
    system,
    translation,
    translation_engine,
)
from app.core import ratelimit
from app.core.config import get_settings
from app.core.errors import FactoryError
from app.core.logging import configure_logging, correlation_id_var, get_logger, new_correlation_id
from app.services.jobs import handlers as _handlers  # noqa: F401


def create_app() -> FastAPI:
    s = get_settings()
    configure_logging(s.log_level, s.log_json)
    s.validate_for_runtime()
    app = FastAPI(title="Qivara Factory API", version="0.2.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    log = get_logger("http")

    if s.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=True,
                           allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def mw(request: Request, call_next):
        cid = request.headers.get("x-correlation-id") or new_correlation_id()
        correlation_id_var.set(cid[:64])
        if request.url.path.startswith("/api/") and not request.url.path.startswith("/api/auth/login"):
            key = request.headers.get("authorization", "")[-16:] or client_ip(request) or "anon"
            if not ratelimit.hit(f"api:{key}", s.api_rate_limit_per_minute):
                return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429)
        t0 = time.monotonic()
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = cid[:64]
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/health"):
            log.info("request", method=request.method, path=request.url.path, status=response.status_code,
                     ms=int((time.monotonic() - t0) * 1000))
        return response

    @app.exception_handler(FactoryError)
    async def factory_error(_: Request, exc: FactoryError):
        status = {"not_found": 404, "conflict": 409, "permission_denied": 403, "validation_failed": 422,
                  "budget_exceeded": 402, "rights_violation": 403}.get(exc.code, 400)
        return JSONResponse({"detail": {"code": exc.code, "message": str(exc)}}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        return JSONResponse({"detail": exc.errors()}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        if isinstance(exc, HTTPException):
            raise exc
        log.exception("unhandled_error", error=str(exc))
        return JSONResponse({"detail": "Internal error", "correlation_id": correlation_id_var.get()}, status_code=500)

    for r in (system, auth, admin, jobs, ai, ai_lab, ai_ops, sources, novels, imports, discovery, knowledge, translation,
              drama, core, adaptation, illustration, edition, translation_engine, lab):
        app.include_router(r.router)
    app.include_router(core.public)
    app.include_router(adaptation.internal)
    try:
        from app.workers import celery_app  # noqa: F401  registers dispatcher so API-enqueued jobs are sent
    except Exception as e:  # noqa: BLE001
        log.warning("celery_unavailable", error=str(e))
    return app


app = create_app() if __name__ != "__main__" else None
