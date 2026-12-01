"""Страница «Команды» и её API: доступны только с этого компьютера (раздел 9.6 ТЗ)."""

import ipaddress
import shutil
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

import config
from web.archive import is_own_id, list_courses
from web.command_builder import COMMANDS, CommandError, build_command, describe_command, find_progress_files
from web.command_info import ADVANCED_PARAMS, CHOICE_LABELS, COMMAND_INFO, GROUPS, PARAM_HINTS
from web.deps import TEMPLATES, PathsDep, SitePaths
from web.formatting import format_size, format_time
from web.jobs import JobBusyError, JobState, get_job_snapshot, start_job, stop_job
from web.report_list import list_reports
from web.schemas import ToolRunRequest
from web.views import read_catalog

FORBIDDEN = 403
CONFLICT = 409
UNPROCESSABLE = 422
LOCAL_HOST_NAME = 'localhost'


def require_local_request(request: Request) -> None:
    """Пропускает запрос только с этого компьютера и только по локальному адресу сайта."""
    if not is_local_request(request):
        raise HTTPException(FORBIDDEN, 'Команды доступны только на этом компьютере: откройте http://127.0.0.1')


def is_local_request(request: Request) -> bool:
    """True, если сайт открыт на этом компьютере по локальному адресу."""
    client_host = request.client.host if request.client else ''
    # проверка Host защищает от чужого сайта, домен которого указывает на 127.0.0.1 (DNS rebinding)
    return _is_loopback(client_host) and _is_loopback(request.url.hostname or '')


def get_job_state(request: Request) -> JobState:
    """Состояние команды, общее для всего приложения."""
    state: JobState = request.app.state.job_state
    return state


JobStateDep = Annotated[JobState, Depends(get_job_state)]
router = APIRouter(dependencies=[Depends(require_local_request)])


@router.get('/tools', response_class=HTMLResponse)
def tools_page(request: Request, paths: PathsDep) -> Response:
    """Команды по группам, форма выбранной команды, вывод, история и отчёты."""
    catalog = read_catalog(paths.catalog_dir)
    courses = _list_picker_courses(paths, catalog)
    summary = catalog.get('summary') or {}
    context = {
        'groups': [(group, [spec for spec in COMMANDS if COMMAND_INFO[spec.key].group == group]) for group in GROUPS],
        'info': COMMAND_INFO,
        'advanced': ADVANCED_PARAMS,
        'hints': PARAM_HINTS,
        'labels': CHOICE_LABELS,
        'progress_files': find_progress_files(config.BACKUPS_DIR),
        'courses': courses,
        'downloaded': sum(1 for course in courses if course['is_local']),
        'archive_size': format_size(int(summary.get('size_bytes') or 0)),
        'free_space': format_size(shutil.disk_usage(config.PROJECT_ROOT).free),
        'catalog_time': format_time(str(summary.get('generated_at') or '')),
    }
    return TEMPLATES.TemplateResponse(request, 'tools.html', context)


@router.post('/api/tools/run')
def run_tool(body: ToolRunRequest, state: JobStateDep) -> dict[str, Any]:
    """Запускает команду из списка разрешённых."""
    try:
        command = build_command(body.command, body.values, config.BACKUPS_DIR)
        start_job(state, body.command, command, config.PROJECT_ROOT, body.values)
    except CommandError as error:
        raise HTTPException(UNPROCESSABLE, str(error)) from error
    except JobBusyError as error:
        raise HTTPException(CONFLICT, str(error)) from error
    return get_job_snapshot(state)


@router.post('/api/tools/preview')
def preview_tool(body: ToolRunRequest) -> dict[str, str]:
    """Проверяет параметры и показывает команду, но не запускает её."""
    try:
        command = build_command(body.command, body.values, config.BACKUPS_DIR)
    except CommandError as error:
        raise HTTPException(UNPROCESSABLE, str(error)) from error
    return {'text': describe_command(command)}


@router.get('/api/tools/reports')
def read_reports() -> list[dict[str, Any]]:
    """Последние отчёты, в том числе о запусках из терминала."""
    return list_reports(config.LOGS_DIR, config.STEPIK_CLIENT_SECRET)


@router.get('/api/tools/job')
def read_tool_job(state: JobStateDep) -> dict[str, Any]:
    """Состояние и вывод последней команды."""
    return get_job_snapshot(state)


@router.post('/api/tools/stop')
def stop_tool(state: JobStateDep) -> dict[str, Any]:
    """Останавливает текущую команду."""
    if not stop_job(state):
        raise HTTPException(CONFLICT, 'Сейчас ничего не выполняется')
    return get_job_snapshot(state)


def _list_picker_courses(paths: SitePaths, catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """Курсы для выбора по названию: из каталога и скачанные. Своих курсов здесь нет: команды их не читают."""
    titles = {}
    for row in catalog.get('courses') or []:
        if isinstance(row, dict) and isinstance(row.get('id'), int):
            titles[row['id']] = str(row.get('title') or row['id'])
    local_titles = {
        course.course_id: course.title for course in list_courses(paths.course_roots) if not is_own_id(course.course_id)
    }
    titles.update(local_titles)
    courses = [
        {'id': course_id, 'title': title, 'is_local': course_id in local_titles} for course_id, title in titles.items()
    ]
    return sorted(courses, key=lambda course: str(course['title']).casefold())


def _is_loopback(host: str) -> bool:
    if host == LOCAL_HOST_NAME:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
