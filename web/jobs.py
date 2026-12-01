"""Запуск команд страницы «Команды» отдельным процессом: одна команда за раз, вывод хранится в памяти."""

import logging
import os
import subprocess
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from utils import mask_secrets

logger = logging.getLogger(__name__)

MAX_OUTPUT_LINES = 2000


class JobBusyError(RuntimeError):
    """Предыдущая команда ещё выполняется."""


@dataclass
class JobState:
    """Состояние последней команды; изменяется только под lock."""

    secret: str = ''
    title: str = ''
    process: subprocess.Popen[str] | None = None
    exit_code: int | None = None
    is_running: bool = False
    is_stopped: bool = False
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_OUTPUT_LINES))
    lock: threading.Lock = field(default_factory=threading.Lock)


def start_job(state: JobState, title: str, command: list[str], work_dir: Path) -> None:
    """Запускает команду без shell; JobBusyError — если предыдущая ещё выполняется."""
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
        return {
            'title': state.title,
            'is_running': state.is_running,
            'is_stopped': state.is_stopped,
            'exit_code': state.exit_code,
            'output': '\n'.join(state.lines),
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
    logger.info('Страница «Команды»: «%s» завершено, код %s', state.title, exit_code)


def _add_line(state: JobState, line: str) -> None:
    masked_line = mask_secrets(line.rstrip('\r\n'), [state.secret])
    with state.lock:
        state.lines.append(masked_line)
