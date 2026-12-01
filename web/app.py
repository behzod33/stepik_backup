"""Локальный учебный сайт на FastAPI: читает только архив и learning.db, в интернет не обращается (раздел 9 ТЗ)."""

import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

import config
from web.db import open_db, rebuild_search_index
from web.deps import TEMPLATES, WEB_DIR, SitePaths
from web.jobs import JobState
from web.routes import api, media, pages, tools

logger = logging.getLogger(__name__)

DB_FILE_NAME = 'learning.db'
SITE_TITLE = 'Stepik — локальный архив'
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; object-src 'none'"
)
# Страницы Swagger в режиме --dev грузят скрипты с CDN, поэтому CSP к ним не применяется
DEV_DOCS_PATHS = frozenset(['/docs', '/redoc', '/openapi.json', '/docs/oauth2-redirect'])
UNSAFE_METHODS = frozenset(['POST', 'PUT', 'PATCH', 'DELETE'])
FETCH_HEADER = 'x-requested-with'
FETCH_HEADER_VALUE = 'fetch'
FORBIDDEN = 403
JSON_PATH_PREFIXES = ('/api/', '/media/', '/subtitles/', '/static/')
ERROR_MESSAGES = {404: 'Страница не найдена', 403: 'Доступ запрещён'}


def create_app(courses_dir: Path, data_dir: Path, catalog_dir: Path, dev: bool = False) -> FastAPI:
    """Создаёт приложение сайта: миграция learning.db, обновление поискового индекса, маршруты.

    dev=True включает Swagger UI (/docs, /redoc, /openapi.json).
    """
    paths = SitePaths(
        courses_dir=courses_dir,
        data_dir=data_dir,
        catalog_dir=catalog_dir,
        db_path=data_dir / DB_FILE_NAME,
    )
    prepare_database(paths)
    app = FastAPI(
        title=SITE_TITLE,
        docs_url='/docs' if dev else None,
        redoc_url='/redoc' if dev else None,
        openapi_url='/openapi.json' if dev else None,
    )
    app.state.paths = paths
    app.state.dev = dev
    app.state.job_state = JobState(secret=config.STEPIK_CLIENT_SECRET)
    app.mount('/static', StaticFiles(directory=WEB_DIR / 'static'), name='static')
    app.include_router(api.router)
    app.include_router(media.router)
    app.include_router(pages.router)
    app.include_router(tools.router)
    app.add_exception_handler(StarletteHTTPException, handle_http_error)
    app.middleware('http')(apply_security)
    return app


def prepare_database(paths: SitePaths) -> None:
    """Создаёт или мигрирует learning.db и перестраивает индекс курсов с изменённым manifest.json."""
    connection = open_db(paths.db_path)
    connection.close()
    reindexed = rebuild_search_index(paths.db_path, paths.courses_dir)
    logger.info('Сайт: база %s готова, переиндексировано курсов: %s', paths.db_path.name, reindexed)


async def apply_security(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Отклоняет изменяющие запросы не из fetch сайта и добавляет заголовки безопасности."""
    is_unsafe = request.method in UNSAFE_METHODS
    is_from_site_script = request.headers.get(FETCH_HEADER) == FETCH_HEADER_VALUE
    if is_unsafe and not is_from_site_script:
        # Форма с чужого сайта не может добавить этот заголовок — так блокируются межсайтовые запросы
        return JSONResponse({'detail': 'Запрос отклонён: нужен заголовок X-Requested-With: fetch'}, FORBIDDEN)
    response = await call_next(request)
    is_dev_docs = request.app.state.dev and request.url.path in DEV_DOCS_PATHS
    if not is_dev_docs:
        response.headers['Content-Security-Policy'] = CONTENT_SECURITY_POLICY
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


async def handle_http_error(request: Request, error: Exception) -> Response:
    """Ошибки API и файлов — JSON {"detail": ...}; ошибки страниц — HTML-страница."""
    status_code = getattr(error, 'status_code', 500)
    detail = str(getattr(error, 'detail', '') or ERROR_MESSAGES.get(status_code, 'Ошибка'))
    is_json_path = request.url.path.startswith(JSON_PATH_PREFIXES)
    accepts_html = 'text/html' in request.headers.get('accept', '')
    if is_json_path or not accepts_html:
        return JSONResponse({'detail': detail}, status_code=status_code, headers=getattr(error, 'headers', None))
    context = {'status_code': status_code, 'title': ERROR_MESSAGES.get(status_code, 'Ошибка'), 'detail': detail}
    return TEMPLATES.TemplateResponse(request, 'error.html', context, status_code=status_code)
