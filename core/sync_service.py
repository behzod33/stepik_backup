"""Резервная копия и синхронизация курса: план (только метаданные) и выполнение (разделы 10, 11 ТЗ)."""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import exporters
from api_client import ApiClient, ApiError
from core.archive_writer import (
    build_course_dir,
    rename_moved_lesson_folders,
    save_course_files,
    save_step_json,
    save_step_progress,
    write_markdown,
    write_syllabus_and_readme,
)
from core.course_service import fetch_author_names, fetch_progresses
from core.media_links import KIND_VIDEO, MediaTask
from core.media_plan import plan_course_media
from core.media_service import (
    DownloadSummary,
    MediaAction,
    SizeEstimate,
    decide_action,
    download_tasks,
    estimate_size,
    is_remote_changed,
)
from core.options import BackupOptions
from core.structure_service import (
    CourseStructure,
    LessonEntry,
    build_syllabus,
    fetch_course,
    fetch_steps,
    fetch_structure,
)
from core.submission_service import build_progress_snapshot, fetch_step_submissions, should_fetch_submissions
from core.verify_service import adopt_existing_file, load_or_rebuild_manifest
from storage.manifest import (
    NEEDS_DOWNLOAD,
    FileStatus,
    Reason,
    get_file_status,
    now_iso,
    save_manifest,
)
from utils import say

logger = logging.getLogger(__name__)

STEP_ADDED = 'added'
STEP_UPDATED = 'updated'
STEP_UNCHANGED = 'unchanged'
BYTES_PER_MB = 1024 * 1024


@dataclass
class CoursePlan:
    """Что есть на Stepik и что нужно сделать с локальной копией курса."""

    course: dict[str, Any]
    course_dir: Path
    manifest: dict[str, Any]
    structure: CourseStructure
    steps: dict[int, dict[str, Any]]
    progresses: dict[str, dict[str, Any]]
    step_changes: dict[int, str]
    tasks: list[MediaTask]
    actions: dict[str, MediaAction]
    issues: dict[str, list[dict[str, Any]]]
    estimate: SizeEstimate = field(default_factory=SizeEstimate)


def is_course_up_to_date(course: dict[str, Any], courses_dir: Path, options: BackupOptions) -> bool:
    """Правило 10.7: дата курса, статусы файлов и опции совпадают — курс можно пропустить целиком."""
    course_dir = build_course_dir(courses_dir, course)
    manifest = load_or_rebuild_manifest(course_dir, int(course['id']), is_dry_run=True)
    has_bad_files = any(get_file_status(record) in NEEDS_DOWNLOAD for record in manifest['files'].values())
    is_same_course = manifest.get('course_update_date') == course.get('update_date')
    is_same_options = manifest.get('options') == options.manifest_options
    is_same_export = manifest.get('export_version') == exporters.EXPORT_VERSION
    return is_same_course and is_same_options and is_same_export and not has_bad_files


def prepare_course(client: ApiClient, course_id: int, options: BackupOptions, courses_dir: Path) -> CoursePlan:
    """План курса: структура, шаги, прогресс, какие шаги изменились и какие файлы нужно загрузить.

    Только запросы метаданных к API; к медиафайлам — лишь оценка размера тех файлов, которые будут загружены.
    """
    course = fetch_course(client, course_id)
    course_dir = build_course_dir(courses_dir, course)
    manifest = load_or_rebuild_manifest(course_dir, course_id, is_dry_run=False)
    structure = fetch_structure(client, course)
    steps = fetch_steps(client, structure)
    progress_ids = [course.get('progress')] + [step.get('progress') for step in steps.values()]
    progresses = fetch_progresses(client, [str(item) for item in progress_ids if item])
    plan = CoursePlan(course, course_dir, manifest, structure, steps, progresses, {}, [], {}, _empty_issues())
    plan.step_changes = classify_steps(plan, options)
    plan.tasks = plan_course_media(course, structure, steps, options, plan.issues)
    plan.actions = {task.relative_path: _decide(plan, task, options) for task in plan.tasks}
    plan.estimate = estimate_size(client, files_to_download(plan))
    return plan


def classify_steps(plan: CoursePlan, options: BackupOptions) -> dict[int, str]:
    """Шаг добавлен, изменён (update_date, нет JSON на диске, --force) или не изменился (раздел 10.2)."""
    changes: dict[int, str] = {}
    for step_id, step in plan.steps.items():
        previous = plan.manifest['steps'].get(str(step_id))
        json_file = (previous or {}).get('json_file')
        is_json_missing = not json_file or not (plan.course_dir / str(json_file)).is_file()
        is_date_changed = (previous or {}).get('update_date') != step.get('update_date')
        is_outdated = options.is_forced or is_json_missing or is_date_changed
        if previous is None:
            changes[step_id] = STEP_ADDED
        elif is_outdated:
            changes[step_id] = STEP_UPDATED
        else:
            changes[step_id] = STEP_UNCHANGED
    return changes


def files_to_download(plan: CoursePlan) -> list[MediaTask]:
    """Файлы, которые будут загружены (по плану, без учёта CHECK_REMOTE)."""
    wanted = (MediaAction.DOWNLOAD, MediaAction.RESUME)
    return [task for task in plan.tasks if plan.actions.get(task.relative_path) in wanted]


def execute_plan(client: ApiClient, plan: CoursePlan, options: BackupOptions, user_id: int | None) -> dict[str, Any]:
    """Выполняет план: JSON шагов, решения, медиа, Markdown, syllabus, манифест. Возвращает отчёт курса."""
    plan.course_dir.mkdir(parents=True, exist_ok=True)
    rename_moved_lesson_folders(plan.course_dir, plan.structure, plan.manifest)
    save_course_files(plan.course_dir, plan.structure, options.format == 'markdown')
    _save_changed_steps(client, plan, options, user_id)
    summary = _download_media(client, plan, options)
    _mark_current_videos(plan)
    _remove_replaced_videos(plan, options)
    _mark_removed_upstream(plan)
    _finish_manifest(plan, options)
    syllabus = build_syllabus(plan.structure, plan.steps)
    if options.wants_markdown:
        write_markdown(plan.course_dir, plan.structure, plan.steps, plan.manifest)
    write_syllabus_and_readme(plan.course_dir, syllabus, _readme_summary(client, plan), options.wants_markdown)
    save_manifest(plan.course_dir, plan.manifest)
    return build_course_report(plan, summary)


def build_course_report(plan: CoursePlan, summary: DownloadSummary | None) -> dict[str, Any]:
    """Строка отчёта по курсу (раздел 14.3)."""
    counts = {STEP_ADDED: 0, STEP_UPDATED: 0, STEP_UNCHANGED: 0}
    for change in plan.step_changes.values():
        counts[change] += 1
    skipped = sum(1 for action in plan.actions.values() if action == MediaAction.SKIP)
    unavailable_files = sum(1 for action in plan.actions.values() if action == MediaAction.SKIP_UNAVAILABLE)
    summary = summary or DownloadSummary()
    return {
        'course_id': plan.course.get('id'),
        'title': plan.course.get('title'),
        'skipped_up_to_date': False,
        'steps': {**counts, 'unavailable': len(plan.issues['closed_steps'])},
        'files': {
            'downloaded': summary.downloaded,
            'resumed': summary.resumed,
            'skipped': skipped,
            'unavailable': unavailable_files + summary.unavailable,
            'errors': summary.errors,
        },
        'bytes_downloaded': summary.bytes_downloaded,
        'kinds': summary.kinds,
        'estimate_bytes': plan.estimate.total_bytes,
        'estimate_is_partial': plan.estimate.estimated_bytes > 0,
    }


def _empty_issues() -> dict[str, list[dict[str, Any]]]:
    return {'closed_steps': [], 'external_links': [], 'unknown_types': [], 'unavailable': [], 'errors': []}


def _decide(plan: CoursePlan, task: MediaTask, options: BackupOptions) -> MediaAction:
    record = plan.manifest['files'].get(task.relative_path)
    action = decide_action(task, record, plan.course_dir, options.is_forced)
    if action == MediaAction.SKIP_UNAVAILABLE and options.retry_unavailable:
        return MediaAction.DOWNLOAD
    is_step_changed = any(plan.step_changes.get(step_id) == STEP_UPDATED for step_id in task.step_ids)
    should_check_remote = action == MediaAction.SKIP and record is not None and is_step_changed
    if should_check_remote:
        return MediaAction.CHECK_REMOTE
    return action


def _save_changed_steps(client: ApiClient, plan: CoursePlan, options: BackupOptions, user_id: int | None) -> None:
    for entry in plan.structure.lessons:
        for step_id in entry.lesson.get('steps') or []:
            step = plan.steps.get(step_id)
            if step is not None:
                _save_one_step(client, plan, (entry, step), options, user_id)


def _save_one_step(
    client: ApiClient,
    plan: CoursePlan,
    entry_and_step: tuple[LessonEntry, dict[str, Any]],
    options: BackupOptions,
    user_id: int | None,
) -> None:
    entry, step = entry_and_step
    step_id = int(step['id'])
    previous = plan.manifest['steps'].get(str(step_id))
    record = dict(previous or {})
    if plan.step_changes[step_id] != STEP_UNCHANGED:
        record['json_file'] = save_step_json(plan.course_dir, entry, step, previous)
    snapshot = build_progress_snapshot(plan.progresses.get(str(step.get('progress') or '')))
    is_fetch_needed = options.submissions and user_id is not None and should_fetch_submissions(step, previous, snapshot)
    if is_fetch_needed and user_id is not None:
        save_step_progress(plan.course_dir, record['json_file'], fetch_step_submissions(client, step_id, user_id))
        record['submissions_saved'] = True
    block = step.get('block')
    protected_steps = {
        issue['step_id'] for issue in plan.issues['unavailable'] if issue.get('reason') == 'protected_stream'
    }
    record['video_reason'] = 'protected_stream' if step_id in protected_steps else None
    record.update(
        lesson_id=entry.lesson.get('id'),
        position=step.get('position'),
        type=block.get('name') if block else None,
        update_date=step.get('update_date'),
        status=str(FileStatus.DOWNLOADED if block else FileStatus.UNAVAILABLE),
        reason=None if block else str(Reason.CLOSED_STEP),
        progress_id=step.get('progress'),
        progress_snapshot=snapshot,
    )
    plan.manifest['steps'][str(step_id)] = record


def _download_media(client: ApiClient, plan: CoursePlan, options: BackupOptions) -> DownloadSummary:
    to_download: list[MediaTask] = []
    for task in plan.tasks:
        action = plan.actions[task.relative_path]
        if action == MediaAction.CHECK_REMOTE:
            record = plan.manifest['files'][task.relative_path]
            action = MediaAction.DOWNLOAD if is_remote_changed(client, task, record) else MediaAction.SKIP
            plan.actions[task.relative_path] = action
        if action == MediaAction.SKIP:
            adopt_existing_file(plan.manifest, plan.course_dir, task)
        if action in (MediaAction.DOWNLOAD, MediaAction.RESUME):
            to_download.append(task)
    if to_download:
        say(f'  загрузка файлов: {len(to_download)}')
    summary = download_tasks(client, to_download, plan.course_dir, plan.manifest)
    plan.issues['unavailable'].extend(summary.problems)
    for failure in summary.failures:
        plan.issues['errors'].append({'course_id': plan.course.get('id'), **failure})
    return summary


def _mark_current_videos(plan: CoursePlan) -> None:
    # «текущим» считается только видео выбранного качества (раздел 6.2)
    chosen = {task.relative_path for task in plan.tasks if task.kind == KIND_VIDEO}
    chosen_steps: set[int] = set()
    for task in plan.tasks:
        if task.kind == KIND_VIDEO:
            chosen_steps.update(task.step_ids)
    for relative_path, record in plan.manifest['files'].items():
        is_video_of_chosen_step = record.get('kind') == KIND_VIDEO and set(record.get('step_ids', [])) & chosen_steps
        if is_video_of_chosen_step:
            record['is_current'] = relative_path in chosen


def _remove_replaced_videos(plan: CoursePlan, options: BackupOptions) -> None:
    """Удаляет видео прежнего качества, если новое видео того же шага загружено полностью (раздел 6.2)."""
    previous_quality = plan.manifest.get('options', {}).get('video_quality')
    is_setting_changed = previous_quality is not None and previous_quality != options.video_quality
    for task in plan.tasks:
        new_record = plan.manifest['files'].get(task.relative_path, {})
        is_ready = task.kind == KIND_VIDEO and _is_complete_on_disk(plan.course_dir / task.relative_path, new_record)
        if not is_ready:
            continue
        for old_path in _find_old_videos(plan.manifest, task):
            old_quality = plan.manifest['files'][old_path].get('quality') or 0
            # Stepik может убрать высокое качество; при прежней настройке лучший файл остаётся
            is_replaceable = is_setting_changed or 0 < old_quality < (task.quality or 0)
            if is_replaceable:
                _remove_video(plan, old_path)


def _is_complete_on_disk(path: Path, record: dict[str, Any]) -> bool:
    is_downloaded = record.get('status') == FileStatus.DOWNLOADED
    return is_downloaded and path.is_file() and path.stat().st_size == record.get('size')


def _find_old_videos(manifest: dict[str, Any], task: MediaTask) -> list[str]:
    return [
        relative_path
        for relative_path, record in manifest['files'].items()
        if _is_other_video_of_step(relative_path, record, task)
    ]


def _is_other_video_of_step(relative_path: str, record: dict[str, Any], task: MediaTask) -> bool:
    is_same_step = record.get('kind') == KIND_VIDEO and record.get('step_ids') == task.step_ids
    return is_same_step and relative_path != task.relative_path


def _remove_video(plan: CoursePlan, relative_path: str) -> None:
    try:
        (plan.course_dir / relative_path).unlink(missing_ok=True)
    except OSError as error:
        # в Windows файл может быть открыт в плеере: запись остаётся, архив не повреждён
        logger.warning('Видео прежнего качества не удалено: %s — %s', relative_path, error)
        return
    del plan.manifest['files'][relative_path]
    save_manifest(plan.course_dir, plan.manifest)
    logger.info('Удалено видео прежнего качества (новое загружено): %s', relative_path)


def _mark_removed_upstream(plan: CoursePlan) -> None:
    # удалять ничего нельзя: исчезнувшее из API получает статус removed_upstream (раздел 11)
    for step_id, record in plan.manifest['steps'].items():
        if int(step_id) not in plan.steps:
            record['status'] = str(FileStatus.REMOVED_UPSTREAM)
    current_steps = set(plan.steps)
    for record in plan.manifest['files'].values():
        step_ids = set(record.get('step_ids', []))
        if step_ids and not step_ids & current_steps:
            record['status'] = str(FileStatus.REMOVED_UPSTREAM)


def _finish_manifest(plan: CoursePlan, options: BackupOptions) -> None:
    plan.manifest.update(
        course_id=plan.course.get('id'),
        course_update_date=plan.course.get('update_date'),
        export_version=exporters.EXPORT_VERSION,
        options=options.manifest_options,
        last_sync=now_iso(),
        course_progress=plan.progresses.get(str(plan.course.get('progress') or ''), {}),
    )


def _readme_summary(client: ApiClient, plan: CoursePlan) -> dict[str, Any]:
    try:
        authors = fetch_author_names(client, list(plan.course.get('authors') or []))
    except ApiError:
        authors = {}
    files = plan.manifest['files'].values()
    videos = [record for record in files if record.get('kind') == KIND_VIDEO]
    return {
        'course': plan.course,
        'authors': list(authors.values()),
        'n_sections': len(plan.structure.sections),
        'n_lessons': len(plan.structure.lessons),
        'n_steps': len(plan.steps),
        'n_videos': sum(1 for record in videos if record.get('is_current')),
        'size_mb': round(sum(int(record.get('size') or 0) for record in files) / BYTES_PER_MB, 1),
        'missing_lesson_ids': plan.structure.missing_lesson_ids,
    }
