"""Данные курсов для страниц и API: прогресс, оглавление, «Продолжить», поиск (разделы 9.2, 9.3 ТЗ)."""

import html
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from config import STEPIK_API_BASE
from core.course_service import CATEGORY_TEACHING
from utils import read_json
from web import learning_store, store
from web.activity import describe_deadline
from web.archive import (
    CourseArchive,
    CourseRoots,
    LessonEntry,
    StepEntry,
    build_step_url,
    find_lesson,
    get_cover_url,
    is_own_id,
    list_course_steps,
    list_courses,
)
from web.schemas import (
    CourseDetailOut,
    CourseProgressOut,
    CourseSummaryOut,
    LessonOut,
    SearchHitOut,
    SectionOut,
    StepBriefOut,
    StepProgressOut,
)
from web.search import MARK_END, MARK_START, search_steps

CATALOG_FILE = 'catalog.json'
PERCENT = 100
ACCESS_LABELS = {'available': 'доступен', 'partial': 'частично', 'unavailable': 'недоступен'}
BACKUP_STATUS_LABELS = {
    'none': 'не загружен',
    'complete': 'загружен',
    'incomplete': 'загружен не полностью',
    'outdated': 'устарел',
}


def find_passed_steps(connection: sqlite3.Connection, course: CourseArchive) -> set[int]:
    """Пройденные шаги курса: локальная отметка или прогресс Stepik (раздел 9.5)."""
    return store.get_local_passed(connection, course.course_id) | set(course.stepik_passed)


def build_course_progress(connection: sqlite3.Connection, course: CourseArchive) -> CourseProgressOut:
    """Прогресс по каждому шагу курса и итог в процентах."""
    local_passed = store.get_local_passed(connection, course.course_id)
    steps = []
    for step in list_course_steps(course):
        step_id = step['step_id']
        is_local = step_id in local_passed
        is_stepik = step_id in course.stepik_passed
        steps.append(
            StepProgressOut(
                step_id=step_id, passed=is_local or is_stepik, local_passed=is_local, stepik_passed=is_stepik
            ),
        )
    passed_count = sum(1 for step in steps if step.passed)
    return CourseProgressOut(
        course_id=course.course_id,
        total=len(steps),
        passed=passed_count,
        percent=_get_percent(passed_count, len(steps)),
        steps=steps,
    )


def list_course_summaries(
    connection: sqlite3.Connection, roots: CourseRoots, catalog_dir: Path
) -> list[CourseSummaryOut]:
    """Карточки всех загруженных курсов."""
    access_by_course = read_access_statuses(catalog_dir)
    return [
        build_course_summary(connection, course, access_by_course.get(course.course_id))
        for course in list_courses(roots)
    ]


def build_course_summary(connection: sqlite3.Connection, course: CourseArchive, access: str | None) -> CourseSummaryOut:
    """Карточка курса: прогресс, обложка, доступ, кнопка «Продолжить»."""
    passed = find_passed_steps(connection, course)
    steps = list_course_steps(course)
    passed_count = sum(1 for step in steps if step['step_id'] in passed)
    solved = learning_store.get_solved_steps(connection, course.course_id)
    is_finished = bool(steps) and passed_count == len(steps)
    marks = learning_store.get_marks(connection, course.course_id)
    return CourseSummaryOut(
        course_id=course.course_id,
        title=course.title,
        url=f'/course/{course.course_id}',
        cover_url=get_cover_url(course),
        lessons=len(course.lessons),
        steps=len(steps),
        passed=passed_count,
        percent=_get_percent(passed_count, len(steps)),
        access=access,
        continue_url=find_continue_url(connection, course),
        has_last_viewed=store.get_last_viewed(connection, course.course_id) is not None,
        is_own=is_own_id(course.course_id),
        points=sum(step['points'] for step in steps if step['step_id'] in solved),
        max_points=sum(step['points'] for step in steps),
        # урок без шагов может быть закрытым на Stepik, тогда пройден не весь курс
        can_get_certificate=is_finished and all(lesson['steps'] for lesson in course.lessons),
        marks=marks,
        deadline_text=describe_deadline(marks.deadline, is_finished, date.today()),
    )


def build_shelves(summaries: list[CourseSummaryOut]) -> dict[str, list[CourseSummaryOut]]:
    """Курсы для вкладок главной; курсы из архива видны только во вкладке «Архив»."""
    visible = [summary for summary in summaries if not summary.marks.is_archived]
    return {
        'all': visible,
        'progress': [item for item in visible if _is_started(item) and not _is_finished(item)],
        'finished': [item for item in visible if _is_finished(item)],
        'favorite': [item for item in visible if item.marks.is_favorite],
        'wishlist': [item for item in visible if item.marks.is_wishlist],
        'archive': [item for item in summaries if item.marks.is_archived],
    }


def find_wished_catalog_rows(
    connection: sqlite3.Connection, summaries: list[CourseSummaryOut], catalog: dict[str, Any]
) -> list[dict[str, Any]]:
    """Нескачанные курсы каталога из списка «Хочу пройти»."""
    local_ids = {summary.course_id for summary in summaries}
    wished_ids = learning_store.list_wishlist_ids(connection) - local_ids
    return [row for row in catalog.get('courses') or [] if row.get('id') in wished_ids]


def build_course_detail(connection: sqlite3.Connection, course: CourseArchive) -> CourseDetailOut:
    """Оглавление курса: модули → уроки → шаги с отметками прохождения."""
    passed = find_passed_steps(connection, course)
    sections: list[SectionOut] = []
    for lesson in course.lessons:
        is_new_section = not sections or sections[-1].section_id != lesson['section_id']
        if is_new_section:
            sections.append(
                SectionOut(
                    section_id=lesson['section_id'],
                    position=lesson['section_position'],
                    title=lesson['section_title'],
                    lessons=[],
                ),
            )
        sections[-1].lessons.append(_build_lesson_out(course, lesson, passed))
    return CourseDetailOut(
        course_id=course.course_id,
        title=course.title,
        summary=html.unescape(str(course.course.get('summary') or '')),
        stepik_url=_build_stepik_course_url(course),
        sections=sections,
    )


def find_continue_url(connection: sqlite3.Connection, course: CourseArchive) -> str | None:
    """Последний открытый шаг; если его нет — первый непройденный; иначе первый шаг курса."""
    steps = list_course_steps(course)
    last_step_id = store.get_last_viewed(connection, course.course_id)
    for step in steps:
        if step['step_id'] == last_step_id:
            return build_step_url(course.course_id, step)
    passed = find_passed_steps(connection, course)
    return _find_first_unpassed_url(course, steps, passed)


def find_lesson_start_url(connection: sqlite3.Connection, course: CourseArchive, lesson_id: int) -> str | None:
    """Первый непройденный шаг урока или его первый шаг; None — если урока нет или в нём нет шагов."""
    lesson = find_lesson(course, lesson_id)
    if lesson is None:
        return None
    return _find_first_unpassed_url(course, lesson['steps'], find_passed_steps(connection, course))


def build_search_hits(
    connection: sqlite3.Connection,
    roots: CourseRoots,
    query: str,
    limit: int,
) -> list[SearchHitOut]:
    """Результаты поиска с фрагментом текста: текст экранирован, совпадения — в <mark>."""
    course_titles = {course.course_id: course.title for course in list_courses(roots)}
    hits = []
    for row in search_steps(connection, query, limit):
        snippet = html.escape(row['snippet']).replace(MARK_START, '<mark>').replace(MARK_END, '</mark>')
        hits.append(
            SearchHitOut(
                course_id=row['course_id'],
                course_title=course_titles.get(row['course_id'], str(row['course_id'])),
                lesson_id=row['lesson_id'],
                lesson_title=row['title'],
                step_id=row['step_id'],
                position=row['position'],
                snippet=snippet,
                url=f'/course/{row["course_id"]}/lesson/{row["lesson_id"]}/step/{row["position"]}',
            ),
        )
    return hits


def read_catalog(catalog_dir: Path) -> dict[str, Any]:
    """Содержимое catalog.json (пустой словарь, если каталог ещё не создан)."""
    catalog = read_json(catalog_dir / CATALOG_FILE, default=None)
    return catalog if isinstance(catalog, dict) else {}


def find_teaching_ids(catalog: dict[str, Any]) -> set[int]:
    """ID курсов каталога, которые владелец преподаёт на Stepik."""
    rows = [row for row in catalog.get('courses') or [] if isinstance(row, dict)]
    return {row['id'] for row in rows if row.get('category') == CATEGORY_TEACHING and isinstance(row.get('id'), int)}


def read_access_statuses(catalog_dir: Path) -> dict[int, str]:
    """ID курса → статус доступа из catalog.json понятным текстом (раздел 7.2)."""
    statuses = {}
    for entry in read_catalog(catalog_dir).get('courses') or []:
        if not isinstance(entry, dict) or not entry.get('id'):
            continue
        access = entry.get('access')
        if access:
            statuses[int(entry['id'])] = ACCESS_LABELS.get(str(access), str(access))
    return statuses


def _is_started(summary: CourseSummaryOut) -> bool:
    return summary.passed > 0 or summary.has_last_viewed


def _is_finished(summary: CourseSummaryOut) -> bool:
    return summary.steps > 0 and summary.passed == summary.steps


def _build_stepik_course_url(course: CourseArchive) -> str | None:
    """Адрес курса на Stepik; у своего курса его нет."""
    if is_own_id(course.course_id):
        return None
    return str(course.course.get('canonical_url') or f'{STEPIK_API_BASE}/course/{course.course_id}')


def _build_lesson_out(course: CourseArchive, lesson: LessonEntry, passed: set[int]) -> LessonOut:
    """Урок в оглавлении с шагами и числом пройденных."""
    steps = [
        StepBriefOut(
            step_id=step['step_id'],
            position=step['position'],
            type=step['type'],
            url=build_step_url(course.course_id, step),
            passed=step['step_id'] in passed,
        )
        for step in lesson['steps']
    ]
    return LessonOut(
        lesson_id=lesson['lesson_id'],
        unit_id=lesson['unit_id'],
        number=lesson['number'],
        title=lesson['title'],
        url=f'/course/{course.course_id}/lesson/{lesson["lesson_id"]}',
        total=len(steps),
        passed=sum(1 for step in steps if step.passed),
        steps=steps,
    )


def _find_first_unpassed_url(course: CourseArchive, steps: list[StepEntry], passed: set[int]) -> str | None:
    """Адрес первого непройденного шага из списка или первого шага, если пройдены все."""
    if not steps:
        return None
    for step in steps:
        if step['step_id'] not in passed:
            return build_step_url(course.course_id, step)
    return build_step_url(course.course_id, steps[0])


def _get_percent(passed: int, total: int) -> int:
    """Доля пройденного в целых процентах."""
    if not total:
        return 0
    return round(PERCENT * passed / total)
