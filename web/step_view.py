"""Данные шага для страницы и API: текст, видео, тест, задание с кодом, решения (раздел 9.2 ТЗ)."""

import json
import re
import sqlite3
from typing import Any

from storage.manifest import FileStatus, find_current_file, get_file_status
from web import store
from web.archive import (
    CourseArchive,
    LessonEntry,
    StepEntry,
    build_media_path,
    build_step_url,
    build_stepik_step_url,
    is_own_id,
    list_course_steps,
    read_step_json,
    read_step_progress,
)
from web.attempts import build_task_state
from web.own_tasks import build_task
from web.render import find_notebook_links, find_pdf_links, render_step_html
from web.schemas import (
    ChoiceOptionOut,
    ChoiceOut,
    CodeSampleOut,
    CodeTaskOut,
    CodeTemplateOut,
    NotebookLinkOut,
    PdfLinkOut,
    StepOut,
    SubmissionOut,
    VideoOut,
    VideoTrackOut,
)

STEP_TYPE_LABELS = {
    'text': 'Теория',
    'video': 'Видео',
    'code': 'Код',
    'choice': 'Тест',
    'string': 'Ответ строкой',
    'number': 'Число',
    'matching': 'Сопоставление',
    'sorting': 'Сортировка',
    'free-answer': 'Свободный ответ',
    'sql': 'SQL',
    'table': 'Таблица',
    'fill-blanks': 'Пропуски',
    'math': 'Формула',
}
# Языки Stepik → классы highlight.js
HIGHLIGHT_LANGUAGES = {
    'python3': 'python',
    'python3.10': 'python',
    'python': 'python',
    'c++': 'cpp',
    'c++11': 'cpp',
    'c++17': 'cpp',
    'c': 'c',
    'java': 'java',
    'java11': 'java',
    'java17': 'java',
    'javascript': 'javascript',
    'kotlin': 'kotlin',
    'go': 'go',
    'rust': 'rust',
    'sql': 'sql',
    'shell': 'bash',
    'r': 'r',
    'haskell': 'haskell',
    'csharp': 'csharp',
    'ruby': 'ruby',
    'php': 'php',
}
UNAVAILABLE_REASONS = {
    'forbidden': 'Stepik отказал в доступе к шагу (403).',
    'not_found': 'Шаг не найден на Stepik (404).',
    'closed_step': 'Stepik не выдал содержимое шага: платный или закрытый контент.',
    'error': 'Шаг не удалось загрузить: ошибка при резервном копировании.',
}
DEFAULT_UNAVAILABLE_REASON = 'Stepik не выдал содержимое шага (block = null): платный или закрытый контент.'
MISSING_FILE_REASON = 'Файл шага отсутствует в архиве: выполните резервное копирование курса повторно.'
SUBTITLE_KIND = 'subtitle'
SUBTITLE_NAME = re.compile(r'^\d+_(?P<language>[A-Za-z0-9-]+)\.(srt|vtt)$')
CODE_STEP_TYPES = frozenset(['code', 'sql'])
SAMPLE_PARTS = 2
MAX_SUBMISSIONS = 20
SUBMISSION_TIME_LENGTH = 16


def build_step_view(
    connection: sqlite3.Connection,
    course: CourseArchive,
    lesson: LessonEntry,
    step: StepEntry,
) -> StepOut:
    """Собирает всё, что показывается на странице шага."""
    step_id = step['step_id']
    step_json = read_step_json(course, lesson, step)
    block = (step_json or {}).get('block')
    is_available = isinstance(block, dict)
    block_data: dict[str, Any] = block if isinstance(block, dict) else {}
    step_type = str(block_data.get('name') or step['type'])
    progress = read_step_progress(course, lesson, step)
    local_passed = step_id in store.get_local_passed(connection, course.course_id)
    prev_url, next_url = find_neighbour_urls(course, step)
    is_own = is_own_id(course.course_id)
    task = build_task(step_type, step_json or {}, course) if is_own else None
    return StepOut(
        step_id=step_id,
        course_id=course.course_id,
        lesson_id=lesson['lesson_id'],
        position=step['position'],
        type=step_type,
        type_label=STEP_TYPE_LABELS.get(step_type, step_type or 'Шаг'),
        lesson_title=lesson['title'],
        url=build_step_url(course.course_id, step),
        stepik_url=None if is_own else build_stepik_step_url(step),
        is_own=is_own,
        is_available=is_available,
        unavailable_reason=None if is_available else _find_unavailable_reason(course, step_id, step_json),
        html=render_step_html(block_data.get('text'), course),
        video=_build_video(course, step_id, block_data),
        code=_build_code_task(step_type, block_data),
        choice=_build_choice(progress, course) if step_type == 'choice' and task is None else None,
        task=task,
        task_state=build_task_state(connection, course, step_type, step_json or {}) if is_own else None,
        code_draft=store.get_step_text(connection, 'code_drafts', step_id)[0],
        submissions=_build_submissions(progress['submissions']),
        notebooks=[NotebookLinkOut(**link) for link in find_notebook_links(block_data.get('text'), course)],
        pdfs=[PdfLinkOut(**link) for link in find_pdf_links(block_data.get('text'), course)],
        passed=local_passed or step_id in course.stepik_passed,
        local_passed=local_passed,
        stepik_passed=step_id in course.stepik_passed,
        note=store.get_step_text(connection, 'notes', step_id)[0],
        answer=store.get_step_text(connection, 'answers', step_id)[0],
        video_position=store.get_video_position(connection, step_id),
        prev_url=prev_url,
        next_url=next_url,
    )


def find_neighbour_urls(course: CourseArchive, step: StepEntry) -> tuple[str | None, str | None]:
    """Адреса предыдущего и следующего шага курса (через границы уроков)."""
    steps = list_course_steps(course)
    step_ids = [entry['step_id'] for entry in steps]
    index = step_ids.index(step['step_id'])
    prev_url = build_step_url(course.course_id, steps[index - 1]) if index > 0 else None
    next_url = build_step_url(course.course_id, steps[index + 1]) if index + 1 < len(steps) else None
    return prev_url, next_url


def _find_unavailable_reason(course: CourseArchive, step_id: int, step_json: dict[str, Any] | None) -> str:
    """Причина недоступности шага из манифеста понятным текстом."""
    if step_json is None:
        return MISSING_FILE_REASON
    record = course.manifest.get('steps', {}).get(str(step_id)) or {}
    return UNAVAILABLE_REASONS.get(str(record.get('reason')), DEFAULT_UNAVAILABLE_REASON)


def _build_video(course: CourseArchive, step_id: int, block: dict[str, Any]) -> VideoOut | None:
    """Видео шага: локальный файл, превью, субтитры; None — если в шаге нет видео."""
    if is_own_id(course.course_id) and 'site_video' in block:
        return VideoOut(src=block['site_video'] or None, poster=None, duration=None, tracks=[])
    video = block.get('video')
    if not isinstance(video, dict):
        return None
    video_path = find_current_file(course.manifest, step_id, 'video')
    poster_path = find_current_file(course.manifest, step_id, 'thumbnail')
    duration = video.get('duration')
    return VideoOut(
        src=build_media_path(course.course_id, video_path) if video_path else None,
        poster=build_media_path(course.course_id, poster_path) if poster_path else None,
        duration=float(duration) if isinstance(duration, int | float) else None,
        tracks=_build_tracks(course, step_id),
    )


def _build_tracks(course: CourseArchive, step_id: int) -> list[VideoTrackOut]:
    """Загруженные субтитры шага; язык — из записи манифеста или из имени <step_id>_<lang>.srt|vtt."""
    tracks = []
    for relative_path, record in sorted(course.manifest.get('files', {}).items()):
        is_step_subtitle = record.get('kind') == SUBTITLE_KIND and step_id in record.get('step_ids', [])
        is_downloaded = get_file_status(record) == FileStatus.DOWNLOADED
        if not is_step_subtitle or not is_downloaded:
            continue
        match = SUBTITLE_NAME.match(relative_path.rsplit('/', 1)[-1])
        language = record.get('language') or (match.group('language') if match else 'und')
        tracks.append(VideoTrackOut(language=str(language), src=f'/subtitles/{course.course_id}/{relative_path}'))
    return tracks


def _build_code_task(step_type: str, block: dict[str, Any]) -> CodeTaskOut | None:
    """Ограничения, примеры и шаблоны задания с кодом; None — если шаг не задание с кодом."""
    options = block.get('options') or {}
    templates = options.get('code_templates') or {}
    has_code_parts = bool(templates) or bool(options.get('samples'))
    if step_type not in CODE_STEP_TYPES and not has_code_parts:
        return None
    samples = []
    for sample in options.get('samples') or []:
        parts = [str(part) for part in sample][:SAMPLE_PARTS] if isinstance(sample, list) else []
        parts += [''] * (SAMPLE_PARTS - len(parts))
        samples.append(CodeSampleOut(input=parts[0], output=parts[1]))
    return CodeTaskOut(
        time_limit=_to_number(options.get('execution_time_limit')),
        memory_limit=_to_number(options.get('execution_memory_limit')),
        samples=samples,
        templates=[
            CodeTemplateOut(language=str(language), highlight=_find_highlight(str(language)), code=str(code or ''))
            for language, code in templates.items()
        ],
        python_template=_find_python_template(step_type, templates),
    )


def _find_python_template(step_type: str, templates: dict[str, Any]) -> str | None:
    """Шаблон Python для запуска в браузере; None — если задание на другом языке."""
    if step_type != 'code':
        return None
    for language, code in templates.items():
        if str(language).lower().startswith('python3'):
            return str(code or '')
    return None


def _build_choice(progress: dict[str, list[Any]], course: CourseArchive) -> ChoiceOut | None:
    """Варианты теста из сохранённой попытки и отметки владельца из его решения."""
    datasets = _collect_datasets(progress['attempts'])
    for submission in _sort_submissions(progress['submissions']):
        reply = submission.get('reply') or {}
        choices = reply.get('choices') if isinstance(reply, dict) else None
        dataset = datasets.get(submission.get('attempt'))
        if not isinstance(choices, list) or dataset is None:
            continue
        if len(dataset['options']) == len(choices):
            return _build_choice_out(dataset, [bool(choice) for choice in choices], submission.get('status'), course)
    if not datasets:
        return None
    first_dataset = next(iter(datasets.values()))
    return _build_choice_out(first_dataset, [False] * len(first_dataset['options']), None, course)


def _collect_datasets(attempts: list[Any]) -> dict[Any, dict[str, Any]]:
    """ID попытки → dataset с вариантами ответа."""
    datasets = {}
    for attempt in attempts:
        dataset = attempt.get('dataset') if isinstance(attempt, dict) else None
        if isinstance(dataset, dict) and isinstance(dataset.get('options'), list):
            datasets[attempt.get('id')] = dataset
    return datasets


def _build_choice_out(
    dataset: dict[str, Any],
    chosen: list[bool],
    status: Any,
    course: CourseArchive,
) -> ChoiceOut:
    """Модель вариантов ответа; текст варианта санитизирован."""
    options = [
        ChoiceOptionOut(html=render_step_html(str(option), course), is_chosen=is_chosen)
        for option, is_chosen in zip(dataset['options'], chosen, strict=True)
    ]
    return ChoiceOut(
        is_multiple=bool(dataset.get('is_multiple_choice')),
        status=str(status) if status else None,
        options=options,
    )


def _build_submissions(submissions: list[Any]) -> list[SubmissionOut]:
    """Последние решения владельца: код с подсветкой или ответ JSON-текстом."""
    result = []
    for submission in _sort_submissions(submissions)[:MAX_SUBMISSIONS]:
        reply = submission.get('reply')
        is_code_reply = isinstance(reply, dict) and 'code' in reply
        code = str(reply.get('code') or '') if is_code_reply and isinstance(reply, dict) else None
        language = str(reply.get('language') or '') if is_code_reply and isinstance(reply, dict) else ''
        result.append(
            SubmissionOut(
                time=str(submission.get('time') or '')[:SUBMISSION_TIME_LENGTH].replace('T', ' '),
                status=str(submission.get('status') or ''),
                code=code,
                highlight=_find_highlight(language),
                reply=None if is_code_reply else json.dumps(reply, ensure_ascii=False, indent=2),
            ),
        )
    return result


def _sort_submissions(submissions: list[Any]) -> list[dict[str, Any]]:
    """Решения от новых к старым."""
    valid = [submission for submission in submissions if isinstance(submission, dict)]
    return sorted(valid, key=_submission_time, reverse=True)


def _submission_time(submission: dict[str, Any]) -> str:
    """Ключ сортировки решений по времени."""
    return str(submission.get('time') or '')


def _find_highlight(language: str) -> str:
    """Класс языка highlight.js для языка Stepik ('' — автоопределение)."""
    return HIGHLIGHT_LANGUAGES.get(language.lower(), '')


def _to_number(value: Any) -> float | None:
    """Число из поля ограничений или None."""
    if isinstance(value, int | float):
        return float(value)
    return None
