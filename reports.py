"""Отчёт запуска команды (logs/report_<команда>_<время>.json) и краткая сводка в консоль (раздел 14.3 ТЗ)."""

import time
from pathlib import Path
from typing import Any

from utils import say, write_json_atomic

BYTES_PER_MB = 1024 * 1024
MAX_LISTED_PROBLEMS = 10


def new_run_report(command: str, options: dict[str, Any]) -> dict[str, Any]:
    """Пустой отчёт запуска."""
    return {
        'command': command,
        'started_at': _now(),
        'finished_at': None,
        'exit_code': None,
        'options': options,
        'courses': [],
        'unavailable': [],
        'external_links': [],
        'unknown_step_types': [],
        'errors': [],
    }


def add_course_result(
    report: dict[str, Any], course_report: dict[str, Any], issues: dict[str, list[dict[str, Any]]]
) -> None:
    """Добавляет итог курса и его проблемы (закрытые шаги, недоступные файлы, внешние ссылки, типы шагов)."""
    report['courses'].append(course_report)
    course_id = course_report.get('course_id')
    for item in issues.get('closed_steps', []) + issues.get('unavailable', []):
        report['unavailable'].append({'course_id': course_id, **item})
    report['external_links'].extend(issues.get('external_links', []))
    for item in issues.get('unknown_types', []):
        if item['type'] not in report['unknown_step_types']:
            report['unknown_step_types'].append(item['type'])
    report['errors'].extend(issues.get('errors', []))


def add_error(report: dict[str, Any], course_id: Any, obj: str, message: str) -> None:
    """Ошибка обработки объекта (курс, файл) — работа над остальными продолжается."""
    report['errors'].append({'course_id': course_id, 'object': obj, 'message': message})


def finish_report(report: dict[str, Any], exit_code: int, logs_dir: Path) -> Path:
    """Записывает отчёт в logs/report_<команда>_<YYYYMMDD-HHMMSS>.json."""
    report['finished_at'] = _now()
    report['exit_code'] = exit_code
    path = logs_dir / f'report_{report["command"]}_{time.strftime("%Y%m%d-%H%M%S")}.json'
    write_json_atomic(path, report)
    return path


def print_backup_summary(report: dict[str, Any]) -> None:
    """Краткая сводка тех же чисел, что в отчёте."""
    totals = {'downloaded': 0, 'resumed': 0, 'skipped': 0, 'unavailable': 0, 'errors': 0}
    bytes_downloaded = 0
    for course in report['courses']:
        for key in totals:
            totals[key] += int(course.get('files', {}).get(key, 0))
        bytes_downloaded += int(course.get('bytes_downloaded') or 0)
    skipped_courses = sum(1 for course in report['courses'] if course.get('skipped_up_to_date'))
    say(
        f'Итого: курсов {len(report["courses"])} (актуальных, пропущено: {skipped_courses}); '
        f'файлов загружено {totals["downloaded"]} (докачано {totals["resumed"]}), пропущено {totals["skipped"]}, '
        f'недоступно {totals["unavailable"]}, ошибок {totals["errors"]}; объём '
        f'{bytes_downloaded / BYTES_PER_MB:.1f} МБ',
    )
    say(
        f'Недоступно объектов: {len(report["unavailable"])}; внешних ссылок: {len(report["external_links"])}; '
        f'неизвестные типы шагов: {", ".join(report["unknown_step_types"]) or "нет"}; ошибок: {len(report["errors"])}',
    )
    for error in report['errors'][:MAX_LISTED_PROBLEMS]:
        say(f'  ошибка: курс {error.get("course_id")}: {error.get("object")} — {error.get("message")}')


def print_course_line(course_report: dict[str, Any]) -> None:
    """Одна строка итога по курсу."""
    if course_report.get('skipped_up_to_date'):
        say(f'Курс {course_report["course_id"]} актуален, пропущен')
        return
    steps = course_report['steps']
    files = course_report['files']
    say(
        f'Курс {course_report["course_id"]}: шагов +{steps["added"]} ~{steps["updated"]} ={steps["unchanged"]} '
        f'(закрыто {steps["unavailable"]}); файлов загружено {files["downloaded"]}, пропущено {files["skipped"]}, '
        f'недоступно {files["unavailable"]}, ошибок {files["errors"]}; '
        f'{int(course_report.get("bytes_downloaded") or 0) / BYTES_PER_MB:.1f} МБ',
    )


def _now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
