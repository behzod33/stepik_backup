"""Последние отчёты из LOGS_DIR для страницы «Команды», включая запуски из терминала (раздел 14.3 ТЗ)."""

from datetime import datetime
from pathlib import Path
from typing import Any

from utils import mask_secrets, read_json
from web.command_info import describe_result
from web.formatting import format_duration, format_time

REPORT_PATTERN = 'report_*.json'
MAX_REPORTS = 10
MAX_ERRORS = 5
MAX_ERROR_LENGTH = 300


def list_reports(logs_dir: Path, secret: str) -> list[dict[str, Any]]:
    """Краткие данные последних отчётов, новые — первыми. Повреждённые файлы пропускаются."""
    stamped_paths = []
    for path in logs_dir.glob(REPORT_PATTERN):
        try:
            stamped_paths.append((path.stat().st_mtime_ns, path))
        except OSError:
            # отчёт могли переместить, пока сайт читал папку
            continue
    newest = sorted(stamped_paths, reverse=True)[:MAX_REPORTS]
    reports = [_read_report(path, secret) for _modified_at, path in newest]
    return [report for report in reports if report is not None]


def _read_report(path: Path, secret: str) -> dict[str, Any] | None:
    try:
        data = read_json(path, default=None)
    except OSError:
        return None
    if not isinstance(data, dict):
        return None
    exit_code = data.get('exit_code')
    # незавершённых отчётов нет, поэтому без кода выхода результат неизвестен (отчёт старого формата)
    state, result = describe_result(exit_code, is_stopped=False) if isinstance(exit_code, int) else ('', '')
    options = data.get('options')
    errors = _as_list(data.get('errors'))
    return {
        'command': str(data.get('command') or ''),
        'started_at': format_time(str(data.get('started_at') or '')),
        'duration': _find_duration(data),
        'state': state,
        'result': result or 'Результат не записан',
        'is_dry_run': isinstance(options, dict) and options.get('dry_run') is True,
        'courses': len(_as_list(data.get('courses'))),
        'errors_count': len(errors),
        'errors': [_describe_error(error, secret) for error in errors[:MAX_ERRORS]],
    }


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _find_duration(data: dict[str, Any]) -> str:
    """Длительность или пустая строка, если время в отчёте не записано или неверное."""
    try:
        started_at = datetime.fromisoformat(str(data.get('started_at')))
        finished_at = datetime.fromisoformat(str(data.get('finished_at')))
        return format_duration((finished_at - started_at).total_seconds())
    except (ValueError, TypeError):
        # TypeError — если часовой пояс указан только у одного времени
        return ''


def _describe_error(error: Any, secret: str) -> str:
    if isinstance(error, dict):
        parts = [
            f'курс {error["course_id"]}' if error.get('course_id') else '',
            error.get('object'),
            error.get('message'),
        ]
        text = ': '.join(str(part) for part in parts if part)
    else:
        text = str(error)
    return mask_secrets(text, [secret])[:MAX_ERROR_LENGTH]
