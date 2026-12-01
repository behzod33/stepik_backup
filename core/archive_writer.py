"""Запись файлов архива курса: папки, JSON, история шагов, Markdown, syllabus.json, README (раздел 5 ТЗ)."""

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.media_links import KIND_VIDEO
from core.structure_service import CourseStructure, LessonEntry, build_step_stem
from exporters.markdown import (
    StepContext,
    build_course_readme,
    build_lesson_markdown,
    build_step_markdown,
)
from storage.json_storage import save_json_if_changed, save_step_history, save_text_if_changed
from storage.manifest import build_url_map, find_current_file
from utils import read_json, relative_posix, safe_name

logger = logging.getLogger(__name__)

SYLLABUS_NAME = 'syllabus.json'
BACKUP_SUFFIX = '.bak'
STEPIK_BASE_URL = 'https://stepik.org'


@dataclass
class LessonRenderContext:
    """Общие данные для Markdown всех шагов одного урока."""

    course_dir: Path
    steps_dir: Path
    structure: CourseStructure
    entry: LessonEntry
    manifest: dict[str, Any]
    local_links: dict[str, str]


def find_course_dir(courses_dir: Path, course_id: int) -> Path | None:
    """Существующая папка курса по ID (название в имени может устареть — ищется по ID)."""
    if not courses_dir.is_dir():
        return None
    for candidate in sorted(courses_dir.glob(f'{course_id}_*')):
        is_backup = BACKUP_SUFFIX in candidate.name
        if candidate.is_dir() and not is_backup:
            return candidate
    return None


def build_course_dir(courses_dir: Path, course: dict[str, Any]) -> Path:
    """Папка курса: существующая или <course_id>_<slug> (раздел 5.2)."""
    existing = find_course_dir(courses_dir, int(course['id']))
    if existing:
        return existing
    return courses_dir / f'{course["id"]}_{safe_name(course.get("title") or "", 40)}'


def rename_moved_lesson_folders(course_dir: Path, structure: CourseStructure, manifest: dict[str, Any]) -> int:
    """Переименовывает папки уроков, у которых сменился номер или название (os.replace, без удаления)."""
    old_syllabus = read_json(course_dir / SYLLABUS_NAME, default={}) or {}
    old_folders = {}
    for section in old_syllabus.get('sections', []):
        for lesson in section.get('lessons', []):
            old_folders[lesson.get('lesson_id')] = lesson.get('folder')
    renamed = 0
    for entry in structure.lessons:
        old_folder = old_folders.get(entry.lesson.get('id'))
        is_moved = bool(old_folder) and old_folder != entry.folder and (course_dir / str(old_folder)).is_dir()
        if not is_moved or (course_dir / entry.folder).exists():
            continue
        os.replace(course_dir / str(old_folder), course_dir / entry.folder)
        _update_step_paths(manifest, str(old_folder), entry.folder)
        renamed += 1
    return renamed


def save_course_files(course_dir: Path, structure: CourseStructure, is_markdown_only: bool) -> None:
    """course.json и lesson.json (при --format markdown не сохраняются, раздел 13.2)."""
    if is_markdown_only:
        return
    save_json_if_changed(course_dir / 'course.json', structure.course)
    for entry in structure.lessons:
        lesson_data = {'lesson': entry.lesson, 'unit': entry.unit, 'section': _section_brief(entry.section)}
        save_json_if_changed(course_dir / entry.folder / 'lesson.json', lesson_data)


def save_step_json(course_dir: Path, entry: LessonEntry, step: dict[str, Any], previous: dict[str, Any] | None) -> str:
    """Сохраняет JSON шага; прежнюю версию изменённого шага копирует в history/. Возвращает путь файла."""
    stem = build_step_stem(step, len(entry.lesson.get('steps') or []))
    json_path = course_dir / entry.folder / 'steps' / f'{stem}.json'
    if previous is not None and previous.get('update_date') != step.get('update_date'):
        old_path = course_dir / str(previous.get('json_file') or relative_posix(json_path, course_dir))
        save_step_history(course_dir, int(step['id']), previous.get('update_date'), old_path)
    save_json_if_changed(json_path, step)
    return relative_posix(json_path, course_dir)


def save_step_progress(course_dir: Path, json_file: str, data: dict[str, list[dict[str, Any]]]) -> None:
    """Попытки и решения владельца рядом с JSON шага: <stem>.progress.json."""
    path = course_dir / json_file
    save_json_if_changed(path.with_name(path.name.replace('.json', '.progress.json')), data)


def write_markdown(
    course_dir: Path, structure: CourseStructure, steps: dict[int, dict[str, Any]], manifest: dict[str, Any]
) -> int:
    """Markdown всех шагов и уроков из JSON (без сети); пишутся только изменившиеся файлы."""
    url_map = build_url_map(manifest)
    written = 0
    for entry in structure.lessons:
        steps_dir = course_dir / entry.folder / 'steps'
        local_links = {url: relative_posix(course_dir / path, steps_dir) for url, path in url_map.items()}
        lesson_context = LessonRenderContext(course_dir, steps_dir, structure, entry, manifest, local_links)
        lesson_markdown = []
        for step_id in entry.lesson.get('steps') or []:
            step = steps.get(step_id)
            if step is None:
                continue
            markdown = build_step_markdown(step, _build_step_context(lesson_context, step))
            stem = build_step_stem(step, len(entry.lesson.get('steps') or []))
            written += int(save_text_if_changed(steps_dir / f'{stem}.md', markdown))
            lesson_markdown.append(markdown)
        lesson_text = build_lesson_markdown(
            entry.lesson.get('title') or '', entry.section.get('title') or '', lesson_markdown
        )
        written += int(save_text_if_changed(course_dir / entry.folder / 'lesson.md', lesson_text))
    return written


def write_syllabus_and_readme(
    course_dir: Path,
    syllabus: dict[str, Any],
    readme_summary: dict[str, Any],
    is_markdown_wanted: bool,
) -> None:
    """syllabus.json (всегда) и README.md курса (если нужен Markdown)."""
    save_json_if_changed(course_dir / SYLLABUS_NAME, syllabus)
    if is_markdown_wanted:
        course = read_json(course_dir / 'course.json', default=None) or readme_summary.get('course') or {}
        save_text_if_changed(course_dir / 'README.md', build_course_readme(course, syllabus, readme_summary))


def _build_step_context(lesson: LessonRenderContext, step: dict[str, Any]) -> StepContext:
    step_id = int(step['id'])
    video_path = find_current_file(lesson.manifest, step_id, KIND_VIDEO)
    video_record = lesson.manifest['files'].get(video_path or '', {})
    record = lesson.manifest['steps'].get(str(step_id)) or {}
    progress_path = lesson.course_dir / str(record.get('json_file') or 'missing.json')
    progress = read_json(progress_path.with_name(progress_path.name.replace('.json', '.progress.json')), default={})
    video_link = relative_posix(lesson.course_dir / video_path, lesson.steps_dir) if video_path else None
    return StepContext(
        course_title=lesson.structure.course.get('title') or '',
        lesson_title=lesson.entry.lesson.get('title') or '',
        base_url=STEPIK_BASE_URL,
        local_links=lesson.local_links,
        video_link=video_link,
        video_quality=video_record.get('quality'),
        progress=progress or {},
        unavailable_reason=_unavailable_note(record),
    )


def _unavailable_note(record: dict[str, Any]) -> str | None:
    if record.get('video_reason') == 'protected_stream':
        return 'Видео доступно только потоком (HLS/DASH) и не загружалось: защита видео не обходится.'
    return None


def _section_brief(section: dict[str, Any]) -> dict[str, Any]:
    return {'id': section.get('id'), 'title': section.get('title'), 'position': section.get('position')}


def _update_step_paths(manifest: dict[str, Any], old_folder: str, new_folder: str) -> None:
    for record in manifest['steps'].values():
        json_file = str(record.get('json_file') or '')
        if json_file.startswith(f'{old_folder}/'):
            record['json_file'] = new_folder + json_file[len(old_folder) :]
