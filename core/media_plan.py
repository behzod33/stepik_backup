"""План медиафайлов курса: какие файлы нужны, что не загружается и почему (разделы 5.5, 6.1, 6.2 ТЗ)."""

from typing import Any

import config
from core.media_links import (
    IMAGE_EXTENSIONS,
    KIND_ATTACHMENT,
    KIND_IMAGE,
    MediaTask,
    build_media_path,
    build_subtitle_tasks,
    build_video_tasks,
    find_step_links,
    get_extension,
)
from core.options import BackupOptions
from core.structure_service import CourseStructure

KNOWN_STEP_TYPES = frozenset(
    [
        'text',
        'video',
        'code',
        'choice',
        'string',
        'number',
        'free-answer',
        'matching',
        'sorting',
        'math',
        'fill-blanks',
        'table',
        'sql',
        'dataset',
        'html',
        'puzzle',
        'random-tasks',
        'chemical',
        'admin',
        'manual-score',
        'linux-code',
        'pycharm',
    ],
)


def plan_course_media(
    course: dict[str, Any],
    structure: CourseStructure,
    steps: dict[int, dict[str, Any]],
    options: BackupOptions,
    issues: dict[str, list[dict[str, Any]]],
) -> list[MediaTask]:
    """Все медиафайлы, которые должны быть в архиве курса; проблемы записываются в issues."""
    tasks: dict[str, MediaTask] = {}
    cover = course.get('cover')
    if cover and options.wants_images:
        _add_task(tasks, MediaTask(str(cover), build_media_path(str(cover), KIND_IMAGE), KIND_IMAGE, []))
    course_id = course.get('id')
    for entry in structure.lessons:
        for step_id in entry.lesson.get('steps') or []:
            step = steps.get(step_id)
            if step is None:
                continue
            for task in plan_step_media(step, options, issues, course_id):
                _add_task(tasks, task)
    return list(tasks.values())


def plan_step_media(
    step: dict[str, Any],
    options: BackupOptions,
    issues: dict[str, list[dict[str, Any]]],
    course_id: Any,
) -> list[MediaTask]:
    """Медиафайлы одного шага; закрытые шаги, внешние ссылки, неизвестные типы и потоки — в issues."""
    step_id = int(step['id'])
    block = step.get('block')
    if not block:
        # Stepik отдаёт закрытые шаги платных курсов с block = null, это не ошибка
        issues['closed_steps'].append(
            {'course_id': course_id, 'step_id': step_id, 'url': None, 'reason': 'closed_step'}
        )
        return []
    if block.get('name') not in KNOWN_STEP_TYPES:
        issues['unknown_types'].append({'type': str(block.get('name')), 'step_id': step_id})
    links = find_step_links(block.get('text'), config.STEPIK_API_BASE, config.DOWNLOAD_EXTENSIONS)
    for url in links.external:
        issues['external_links'].append({'course_id': course_id, 'step_id': step_id, 'url': url})
    tasks: list[MediaTask] = []
    if options.wants_images:
        tasks.extend(_link_tasks(links.images + links.files, step_id))
    if options.wants_video and block.get('video'):
        video_tasks, is_protected = build_video_tasks(step, options.video_quality)
        tasks.extend(video_tasks)
        if is_protected:
            issue = {'course_id': course_id, 'step_id': step_id, 'url': None, 'reason': 'protected_stream'}
            issues['unavailable'].append(issue)
    if options.wants_video:
        tasks.extend(build_subtitle_tasks(step, config.STEPIK_API_BASE))
    return tasks


def _link_tasks(urls: list[str], step_id: int) -> list[MediaTask]:
    tasks = []
    for url in urls:
        kind = KIND_IMAGE if get_extension(url) in IMAGE_EXTENSIONS else KIND_ATTACHMENT
        tasks.append(MediaTask(url, build_media_path(url, kind), kind, [step_id]))
    return tasks


def _add_task(tasks: dict[str, MediaTask], task: MediaTask) -> None:
    # один и тот же файл может встречаться в нескольких шагах — хранится один раз (раздел 5.2)
    existing = tasks.get(task.relative_path)
    if existing is None:
        tasks[task.relative_path] = task
        return
    for step_id in task.step_ids:
        if step_id not in existing.step_ids:
            existing.step_ids.append(step_id)
