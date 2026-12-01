"""Изолированная страница для запуска Python в браузере (раздел 9.8 ТЗ).

Код задания не должен обращаться к API сайта: через страницу «Команды» он мог бы запустить программу на
компьютере. Поэтому CSP даёт странице отдельный пустой origin (sandbox) и разрешает загружать только Pyodide.
"""

import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

import config
from web.deps import NOT_FOUND

router = APIRouter()

BAD_REQUEST = 400
FRAME_SCRIPT = '/static/js/python-frame.js'
WORKER_SCRIPT = '/static/js/python-worker.js'
PYODIDE_FOLDER = '/static/vendor/pyodide/'
# У фрейма пустой origin, поэтому браузеру нужно явно разрешить эти файлы. Личных данных в них нет
SHARED_PATHS = (WORKER_SCRIPT, PYODIDE_FOLDER)
# Адрес сайта попадает в заголовок CSP: другие символы могли бы изменить его правила
SAFE_HOST_PATTERN = re.compile(r'[A-Za-z0-9.\-]+(:\d+)?|\[[0-9A-Fa-f:]+\](:\d+)?')


@router.get('/sandbox/python', response_class=HTMLResponse)
def python_sandbox(request: Request) -> HTMLResponse:
    """Страница фрейма с Python; без PYODIDE_ENABLED — 404."""
    if not config.PYODIDE_ENABLED:
        raise HTTPException(NOT_FOUND, 'Запуск Python выключен')
    if SAFE_HOST_PATTERN.fullmatch(request.url.netloc) is None:
        raise HTTPException(BAD_REQUEST, 'Неверный адрес сайта')
    site = f'{request.url.scheme}://{request.url.netloc}'
    html = f'<!doctype html><meta charset="utf-8"><title>Python</title><script src="{FRAME_SCRIPT}"></script>'
    return HTMLResponse(html, headers={'Content-Security-Policy': build_sandbox_policy(site)})


def build_sandbox_policy(site: str) -> str:
    """CSP фрейма: свой origin, запуск только скриптов песочницы, загрузка только файлов Pyodide."""
    return '; '.join(
        [
            'sandbox allow-scripts',
            "default-src 'none'",
            f"script-src {site}{FRAME_SCRIPT} {site}{WORKER_SCRIPT} {site}{PYODIDE_FOLDER} blob: 'wasm-unsafe-eval'",
            'worker-src blob:',
            f'connect-src {site}{PYODIDE_FOLDER}',
            "base-uri 'none'",
            "form-action 'none'",
            f'frame-ancestors {site}',
        ],
    )
