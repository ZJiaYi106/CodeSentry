"""FastAPI application entry point for CodeSentry."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app import db
from app.audit.logger import flush_pending_writes
from app.config import get_settings
from app.security.accounts import initialize

logger = logging.getLogger(__name__)

# 12 MiB of images encoded as base64, plus text and JSON overhead.
TASK_BODY_LIMIT = 17 * 1024 * 1024


class TaskBodyLimit:
    """Apply the same bound before JSON decoding even for chunked task uploads."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != "/api/v1/tasks":
            return await self.app(scope, receive, send)
        remaining = TASK_BODY_LIMIT

        async def limited():
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413, "任务内容过大，图片合计不能超过 12 MB")
            return message

        await self.app(scope, limited, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown logic."""
    settings = get_settings()
    logger.info(
        "CodeSentry starting | provider=%s model=%s workspace=%s",
        settings.model_provider.value,
        settings.model_name,
        settings.workspace_root,
    )
    initialize()
    try:
        await db.init_db()
    except Exception as exc:
        logger.warning("Audit storage unavailable (%s). Using memory only.", type(exc).__name__)
    try:
        yield
    finally:
        from app.api.routes import shutdown_tasks

        logger.info("CodeSentry shutting down")
        try:
            await shutdown_tasks()
        finally:
            try:
                await flush_pending_writes()
            finally:
                await db.close_db()


def create_app() -> FastAPI:
    """Build and return the configured FastAPI application."""
    settings = get_settings()

    app = FastAPI(
        title="CodeSentry",
        description="AI Coding Agent — analyze, plan, and modify code repositories",
        version="0.1.0",
        lifespan=lifespan,
    )

    # CORS
    app.add_middleware(TaskBodyLimit)
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def protect_sessions(request: Request, call_next):
        if request.url.path.startswith("/api/v1/"):
            origin = request.headers.get("origin")
            if origin and origin not in origins and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "请求来源不受信任"}, status_code=403)
            if request.method not in ("GET", "OPTIONS", "HEAD"):
                mime = request.headers.get("content-type", "").split(";")[0].lower()
                if mime != "application/json" and request.headers.get("x-codesentry") != "1":
                    return JSONResponse({"detail": "请使用 JSON 请求"}, status_code=415)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # FastAPI's default validation responses can echo raw API keys or passwords.
        return JSONResponse(status_code=422, content={"detail": [
            {"loc": e["loc"], "msg": e["msg"].removeprefix("Value error, ")}
            for e in exc.errors()
        ]})

    # Health check
    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "version": "0.1.0",
            "provider": settings.model_provider.value,
            "model": settings.model_name,
        }

    # API routes
    from app.api.accounts import router as account_router
    from app.api.models import router as model_router
    from app.api.routes import router as api_router
    app.include_router(account_router)
    app.include_router(model_router)
    app.include_router(api_router)

    return app


# Application instance for uvicorn
app = create_app()
