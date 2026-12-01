"""Страница «Команды» и её API: доступны только с этого компьютера (раздел 9.6 ТЗ)."""

import ipaddress
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

import config
from web.command_builder import COMMANDS, CommandError, build_command, find_progress_files
from web.deps import TEMPLATES
from web.jobs import JobBusyError, JobState, get_job_snapshot, start_job, stop_job
from web.schemas import ToolRunRequest

FORBIDDEN = 403
CONFLICT = 409
UNPROCESSABLE = 422
LOCAL_HOST_NAME = 'localhost'


def require_local_request(request: Request) -> None:
    """Пропускает запрос только с этого компьютера и только по локальному адресу сайта."""
    client_host = request.client.host if request.client else ''
    # проверка Host защищает от чужого сайта, домен которого указывает на 127.0.0.1 (DNS rebinding)
    is_local = _is_loopback(client_host) and _is_loopback(request.url.hostname or '')
    if not is_local:
        raise HTTPException(FORBIDDEN, 'Команды доступны только на этом компьютере: откройте http://127.0.0.1')


def get_job_state(request: Request) -> JobState:
    """Состояние команды, общее для всего приложения."""
    state: JobState = request.app.state.job_state
    return state


JobStateDep = Annotated[JobState, Depends(get_job_state)]
router = APIRouter(dependencies=[Depends(require_local_request)])


@router.get('/tools', response_class=HTMLResponse)
def tools_page(request: Request) -> Response:
    """Формы запуска всех команд и вывод последней команды."""
    context = {'commands': COMMANDS, 'progress_files': find_progress_files(config.BACKUPS_DIR)}
    return TEMPLATES.TemplateResponse(request, 'tools.html', context)


@router.post('/api/tools/run')
def run_tool(body: ToolRunRequest, state: JobStateDep) -> dict[str, Any]:
    """Запускает команду из списка разрешённых."""
    try:
        command = build_command(body.command, body.values, config.BACKUPS_DIR)
        start_job(state, body.command, command, config.PROJECT_ROOT)
    except CommandError as error:
        raise HTTPException(UNPROCESSABLE, str(error)) from error
    except JobBusyError as error:
        raise HTTPException(CONFLICT, str(error)) from error
    return get_job_snapshot(state)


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


def _is_loopback(host: str) -> bool:
    if host == LOCAL_HOST_NAME:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
