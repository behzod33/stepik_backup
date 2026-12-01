"""Запуск команд страницы «Команды» отдельным процессом: одна команда за раз, вывод хранится в памяти."""

import logging
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from utils import mask_secrets
from web.command_builder import ParamValues
from web.command_info import describe_result
from web.db import now_iso
from web.formatting import format_duration, format_time

logger = logging.getLogger(__name__)

MAX_OUTPUT_LINES = 2000
MAX_HISTORY = 20


class JobBusyError(RuntimeError):
    """Предыдущая команда ещё выполняется."""


@dataclass(frozen=True)
class JobRecord:
    """Завершённый запуск для истории; values нужны, чтобы снова заполнить форму."""

    title: str
    values: ParamValues
    started_at: str
    seconds: float
    exit_code: int
    is_stopped: bool


@dataclass
class JobState:
    """Состояние последней команды; изменяется только под lock."""

    secret: str = ''
    title: str = ''
    process: subprocess.Popen[str] | None = None
    exit_code: int | None = None
    is_running: bool = False
    is_stopped: bool = False
    values: ParamValues = field(default_factory=dict)
    started_at: str = ''
    start_clock: float = 0
    seconds: float = 0
    history: deque[JobRecord] = field(default_factory=lambda: deque(maxlen=MAX_HISTORY))
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_OUTPUT_LINES))
    lock: threading.Lock = field(default_factory=threading.Lock)


def start_job(
    state: JobState, title: str, command: list[str], work_dir: Path, values: ParamValues | None = None
) -> None:
    """Запускает команду без shell; JobBusyError — если предыдущая ещё выполняется.

    values — параметры из формы, они сохраняются только в истории.
    """
    with state.lock:
        if state.is_running:
            raise JobBusyError('Дождитесь завершения текущей команды')
        process = subprocess.Popen(
            command,
            cwd=work_dir,
            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            shell=False,
        )
        state.title = title
        state.process = process
        state.exit_code = None
        state.is_running = True
        state.is_stopped = False
        state.values = dict(values or {})
        state.started_at = now_iso()
        # системные часы могут перевести, поэтому длительность считается по монотонным
        state.start_clock = time.monotonic()
        state.lines.clear()
    logger.info('Страница «Команды»: запущено «%s»', title)
    threading.Thread(target=_read_output, args=(state, process), daemon=True).start()


def stop_job(state: JobState) -> bool:
    """Останавливает текущую команду; False — если ничего не выполняется."""
    with state.lock:
        if not state.is_running or state.process is None:
            return False
        state.is_stopped = True
        state.process.terminate()
        return True


def get_job_snapshot(state: JobState) -> dict[str, Any]:
    """Состояние и вывод последней команды для страницы."""
    with state.lock:
        seconds = time.monotonic() - state.start_clock if state.is_running else state.seconds
        result_state, result = describe_result(state.exit_code, state.is_stopped)
        return {
            'title': state.title,
            'values': state.values,
            'is_running': state.is_running,
            'is_stopped': state.is_stopped,
            'exit_code': state.exit_code,
            'state': result_state if state.title else '',
            'result': result if state.title else '',
            'started_at': format_time(state.started_at),
            'seconds': int(seconds),
            'output': '\n'.join(state.lines),
            'history': [_describe_record(record) for record in state.history],
        }


def _describe_record(record: JobRecord) -> dict[str, Any]:
    result_state, result = describe_result(record.exit_code, record.is_stopped)
    return {
        'title': record.title,
        'values': record.values,
        'started_at': format_time(record.started_at),
        'duration': format_duration(record.seconds),
        'state': result_state,
        'result': result,
    }


def _read_output(state: JobState, process: subprocess.Popen[str]) -> None:
    if process.stdout is not None:
        with process.stdout:
            for line in process.stdout:
                _add_line(state, line)
    exit_code = process.wait()
    with state.lock:
        state.exit_code = exit_code
        state.is_running = False
        state.seconds = time.monotonic() - state.start_clock
        record = JobRecord(
            title=state.title,
            values=state.values,
            started_at=state.started_at,
            seconds=state.seconds,
            exit_code=exit_code,
            is_stopped=state.is_stopped,
        )
        state.history.appendleft(record)
    logger.info('Страница «Команды»: «%s» завершено, код %s', state.title, exit_code)


def _add_line(state: JobState, line: str) -> None:
    masked_line = mask_secrets(line.rstrip('\r\n'), [state.secret])
    with state.lock:
        state.lines.append(masked_line)
