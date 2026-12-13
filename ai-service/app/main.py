"""App factory. Each feature area contributes a router under /v1."""
from __future__ import annotations

import importlib
import logging

from fastapi import Depends, FastAPI

from .config import load_settings
from .security import require_service_key

log = logging.getLogger("ai-service")

# Router modules, each exposing `router`. Missing ones are skipped so areas can land independently.
ROUTER_MODULES = ("app.vertex.routes", "app.rag.routes", "app.leads.routes")


def create_app() -> FastAPI:
    settings = load_settings()
    if not settings.service_key and settings.env != "test":
        raise RuntimeError("AI_SERVICE_KEY must be set (or AI_SERVICE_ENV=test for tests)")

    app = FastAPI(title="Nexora AI service", version="1.0.0")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    for name in ROUTER_MODULES:
        try:
            mod = importlib.import_module(name)
        except ModuleNotFoundError as err:
            if err.name != name and not name.startswith(err.name or "\0"):
                raise
            log.warning("router %s not present, skipping", name)
            continue
        app.include_router(mod.router, prefix="/v1", dependencies=[Depends(require_service_key)])
    return app


app = create_app() if load_settings().service_key else None
