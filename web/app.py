"""Local learning site (FastAPI + Jinja2). Reads only the local archive; works fully offline."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from config import Settings
from web.archive import Archive
from web.context import WEB_DIR, SiteContext
from web.routes import api, pages
from web.store import Store

logger = logging.getLogger(__name__)

CSP = (
    "default-src 'self'; img-src 'self' data: https: http:; media-src 'self'; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; font-src 'self' data:; object-src 'none'; frame-src 'none'; base-uri 'none'"
)


def create_app(settings: Settings, dev: bool = False) -> FastAPI:
    """Application factory. ``dev`` enables Swagger UI at /docs (it loads JS/CSS from a CDN)."""
    app = FastAPI(
        title="Stepik — локальный архив",
        docs_url="/docs" if dev else None,
        redoc_url=None,
        openapi_url="/openapi.json" if dev else None,
    )
    store = Store(settings.data_dir / "learning.db")
    try:
        store.update_index(settings.backup_dir)
    except Exception as exc:  # noqa: BLE001 - search index is optional at startup
        logger.warning("Индекс поиска не обновлён: %s", exc)
    app.state.ctx = SiteContext(settings, Archive(settings.backup_dir), store, Jinja2Templates(directory=str(WEB_DIR / "templates")))
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
    app.include_router(api.router)
    app.include_router(pages.router)

    @app.middleware("http")
    async def security(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.method == "POST" and request.headers.get("x-requested-with") != "fetch":
            return JSONResponse({"detail": "forbidden"}, status_code=403)  # blocks cross-site form posts
        response = await call_next(request)
        if not (dev and request.url.path in ("/docs", "/openapi.json")):
            response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    return app
