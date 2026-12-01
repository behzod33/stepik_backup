"""Отправка офлайн-прогресса на Stepik: отметка просмотра теоретических шагов (docs/DECISIONS.md).

Отправляется только то, что сайт Stepik сам отправляет при открытии шага: POST /api/views для шагов
типа text и video, отмеченных на локальном сайте «Пройдено». Задания (тесты, код и т. п.) автоматически
не отправляются; такие шаги выводятся списком со ссылками.
"""

import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from api_client import ApiClient, ApiError
from storage.manifest import FileStatus, load_manifest, save_manifest
from utils import read_json

logger = logging.getLogger(__name__)

THEORY_TYPES = frozenset(['text', 'video'])
STEPIK_BASE_URL = 'https://stepik.org'


@dataclass
class PushResult:
    """Итог отправки прогресса одного курса."""

    course_id: int
    sent: list[int] = field(default_factory=list)
    planned: list[int] = field(default_factory=list)
    tasks: list[dict[str, Any]] = field(default_factory=list)
    already_passed: int = 0
    errors: list[str] = field(default_factory=list)


def fetch_locally_passed(db_path: Path) -> set[int]:
    """ID шагов, отмеченных «Пройдено» на локальном сайте (таблица step_progress)."""
    if not db_path.is_file():
        return set()
    with closing(sqlite3.connect(db_path)) as connection:
        try:
            rows = connection.execute('SELECT step_id FROM step_progress WHERE passed = 1').fetchall()
        except sqlite3.OperationalError:
            # база ещё не создана сайтом (serve не запускался) — отмеченных шагов нет
            return set()
    return {int(row[0]) for row in rows}


def push_course_progress(client: ApiClient | None, course_dir: Path, locally_passed: set[int]) -> PushResult:
    """Отправляет просмотры теоретических шагов курса, пройденных офлайн; задания — только в список.

    client=None — режим --dry-run: план без единого запроса к Stepik.
    """
    course_id = int(course_dir.name.split('_', 1)[0])
    result = PushResult(course_id)
    manifest = load_manifest(course_dir)
    if manifest is None:
        result.errors.append('нет manifest.json — выполните backup курса')
        return result
    theory_steps = _split_steps(manifest, locally_passed, result)
    if not theory_steps:
        return result
    if client is None:
        result.planned = sorted(theory_steps)
        return result
    assignments = fetch_step_assignments(client, course_dir, theory_steps)
    for step_id in sorted(theory_steps):
        _send_view(client, step_id, assignments.get(step_id), manifest, result)
        # после каждого шага: при прерывании уже отправленное не отправится повторно
        save_manifest(course_dir, manifest)
    return result


def fetch_step_assignments(client: ApiClient, course_dir: Path, step_ids: set[int]) -> dict[int, int]:
    """Шаг → assignment (связь шага с юнитом курса), нужна для отметки просмотра."""
    syllabus = read_json(course_dir / 'syllabus.json', default={}) or {}
    unit_ids = []
    for section in syllabus.get('sections', []):
        for lesson in section.get('lessons', []):
            lesson_step_ids = {step.get('step_id') for step in lesson.get('steps', [])}
            has_needed_steps = bool(lesson_step_ids & step_ids)
            if has_needed_steps and lesson.get('unit_id'):
                unit_ids.append(lesson['unit_id'])
    units = client.get_by_ids('units', unit_ids)
    assignment_ids: list[int] = []
    for unit in units:
        assignment_ids.extend(unit.get('assignments') or [])
    assignments = client.get_by_ids('assignments', assignment_ids)
    return {int(item['step']): int(item['id']) for item in assignments if item.get('step') in step_ids}


def _split_steps(manifest: dict[str, Any], locally_passed: set[int], result: PushResult) -> set[int]:
    theory_steps = set()
    for step_id_text, record in manifest['steps'].items():
        step_id = int(step_id_text)
        is_removed = record.get('status') == FileStatus.REMOVED_UPSTREAM
        if step_id not in locally_passed or is_removed:
            continue
        if (record.get('progress_snapshot') or {}).get('is_passed'):
            result.already_passed += 1
        elif record.get('type') in THEORY_TYPES:
            theory_steps.add(step_id)
        else:
            url = f'{STEPIK_BASE_URL}/lesson/{record.get("lesson_id")}/step/{record.get("position")}'
            result.tasks.append({'step_id': step_id, 'type': record.get('type'), 'url': url})
    return theory_steps


def _send_view(
    client: ApiClient,
    step_id: int,
    assignment_id: int | None,
    manifest: dict[str, Any],
    result: PushResult,
) -> None:
    if assignment_id is None:
        result.errors.append(f'шаг {step_id}: не найден assignment (урок удалён из курса?)')
        return
    try:
        client.send_view(assignment_id, step_id)
    except ApiError as error:
        logger.warning('Просмотр шага %s не отправлен: %s', step_id, error)
        result.errors.append(f'шаг {step_id}: {error}')
        return
    snapshot = manifest['steps'][str(step_id)].setdefault('progress_snapshot', {})
    snapshot['is_passed'] = True
    result.sent.append(step_id)
