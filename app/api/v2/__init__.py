"""Chief of Staff 2.0 API. `install(app)` mounts it at /api/v2 with its error format and timings."""
from __future__ import annotations

import logging
import time

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from app.engine.errors import EngineError

log = logging.getLogger("cos.api")
SLOW_MS = 150
PREFIX = "/api/v2"


def install(app: FastAPI) -> None:
    from app.api.v2 import routes, stream
    from app.modules import runway

    api = APIRouter()
    api.include_router(routes.router)
    api.include_router(stream.router)
    api.include_router(runway.router)
    app.include_router(api, prefix=PREFIX, tags=["Chief of Staff 2.0"])

    # the 2.0 screens (plain HTML/CSS/JS, no build step), same origin as the API: /cos/
    from pathlib import Path
    from fastapi.staticfiles import StaticFiles
    web = Path(__file__).resolve().parents[2] / "web" / "cos"
    if web.is_dir():
        class Fresh(StaticFiles):
            # no build step means no hashed file names: make browsers check (ETag) so an update reaches everyone at once
            def file_response(self, *a, **kw):
                r = super().file_response(*a, **kw)
                r.headers["Cache-Control"] = "no-cache"
                return r
        app.mount("/cos", Fresh(directory=web, html=True), name="cos2-web")

    @app.exception_handler(EngineError)
    async def engine_error(_: Request, exc: EngineError):
        return JSONResponse(status_code=exc.status,
                            content={"error": {"code": exc.code, "message": exc.message, **exc.extra}})

    @app.middleware("http")
    async def timing(request: Request, call_next):
        if not request.url.path.startswith(PREFIX) or request.url.path.endswith("/stream"):
            return await call_next(request)
        t0 = time.perf_counter()
        response = await call_next(request)
        ms = (time.perf_counter() - t0) * 1000
        response.headers["Server-Timing"] = f"app;dur={ms:.1f}"
        if ms > SLOW_MS:
            log.warning("SLOW %s %s took %.0f ms (limit %d ms)", request.method, request.url.path, ms, SLOW_MS)
        return response
