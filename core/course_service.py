"""Курсы владельца: категории, прогресс, авторы, доступность (разделы 4.2, 7.3 ТЗ)."""

import logging
from dataclasses import dataclass
from typing import Any

from api_client import ApiClient, ApiError, ForbiddenError, NotFoundError

logger = logging.getLogger(__name__)

SCOPES = ('enrolled', 'teaching', 'all')
CATEGORY_ENROLLED = 'enrolled'
CATEGORY_TEACHING = 'teaching'
ACCESS_AVAILABLE = 'available'
ACCESS_PARTIAL = 'partial'
ACCESS_UNAVAILABLE = 'unavailable'


@dataclass
class CourseInfo:
    """Курс из списка доступных с категорией и флагами /api/user-courses."""

    course: dict[str, Any]
    category: str
    is_favorite: bool
    is_pinned: bool
    is_archived: bool
    enrollment_id: int | None = None


def fetch_available_courses(client: ApiClient, scope: str) -> list[CourseInfo]:
    """Курсы владельца выбранной категории: enrolled (включая купленные), teaching или all."""
    user_courses: dict[int, dict[str, Any]] = {}
    if scope in ('enrolled', 'all'):
        for record in client.paginate('user-courses'):
            if record.get('course'):
                user_courses[int(record['course'])] = record
    teaching_ids: list[int] = []
    if scope in ('teaching', 'all'):
        teaching_ids = fetch_teaching_course_ids(client)
    all_ids = list(dict.fromkeys([*user_courses, *teaching_ids]))
    courses = client.get_by_ids('courses', all_ids)
    return [_build_course_info(course, user_courses, teaching_ids) for course in courses]


def fetch_teaching_course_ids(client: ApiClient) -> list[int]:
    """ID курсов, где владелец преподаватель или автор (`/api/courses?teacher=<user_id>`)."""
    user_id = client.get_current_user_id()
    return [int(course['id']) for course in client.paginate('courses', {'teacher': user_id}) if course.get('id')]


def fetch_progresses(client: ApiClient, progress_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Прогресс курсов или шагов (`/api/progresses`); при ошибке — пустой словарь и запись в лог."""
    known_ids = [progress_id for progress_id in progress_ids if progress_id]
    if not known_ids:
        return {}
    try:
        return {str(item['id']): item for item in client.get_by_ids('progresses', known_ids)}
    except ApiError as error:
        logger.warning('Прогресс недоступен: %s', error)
        return {}


def fetch_author_names(client: ApiClient, user_ids: list[int]) -> dict[int, str]:
    """Имена авторов (`/api/users` → full_name)."""
    if not user_ids:
        return {}
    try:
        users = client.get_by_ids('users', user_ids)
    except ApiError as error:
        logger.warning('Профили авторов недоступны: %s', error)
        return {}
    return {int(user['id']): str(user.get('full_name') or user['id']) for user in users}


def check_remote_access(client: ApiClient, course: dict[str, Any]) -> tuple[str, str | None]:
    """Доступ к незагруженному курсу: закрытые уроки и шаги трёх открытых уроков (раздел 7.3)."""
    if not course.get('sections'):
        return ACCESS_UNAVAILABLE, 'empty_course'
    try:
        lessons = _fetch_lessons(client, course)
        open_lessons = [lesson for lesson in lessons if lesson.get('steps')]
        probe_step_ids = _pick_probe_step_ids(open_lessons)
        steps = client.get_by_ids('steps', probe_step_ids)
    except ForbiddenError:
        return ACCESS_UNAVAILABLE, 'forbidden'
    except NotFoundError:
        return ACCESS_UNAVAILABLE, 'not_found'
    open_count = sum(1 for step in steps if step.get('block'))
    return classify_access(open_count, len(probe_step_ids), len(lessons) - len(open_lessons))


def classify_access(open_steps: int, total_steps: int, closed_lessons: int) -> tuple[str, str | None]:
    """Доступ и его причина по числу открытых шагов, всех шагов и закрытых уроков (раздел 7.3)."""
    if total_steps == 0:
        return ACCESS_UNAVAILABLE, 'closed_lessons' if closed_lessons else 'empty_course'
    if open_steps == 0:
        return ACCESS_UNAVAILABLE, 'closed_steps'
    if closed_lessons:
        return ACCESS_PARTIAL, 'closed_lessons'
    if open_steps < total_steps:
        return ACCESS_PARTIAL, 'closed_steps'
    return ACCESS_AVAILABLE, None


def _build_course_info(
    course: dict[str, Any],
    user_courses: dict[int, dict[str, Any]],
    teaching_ids: list[int],
) -> CourseInfo:
    record = user_courses.get(int(course['id']), {})
    category = CATEGORY_TEACHING if int(course['id']) in teaching_ids else CATEGORY_ENROLLED
    return CourseInfo(
        course=course,
        category=category,
        is_favorite=bool(record.get('is_favorite')),
        is_pinned=bool(record.get('is_pinned')),
        is_archived=bool(record.get('is_archived')),
        enrollment_id=record.get('id'),
    )


def _fetch_lessons(client: ApiClient, course: dict[str, Any]) -> list[dict[str, Any]]:
    sections = client.get_by_ids('sections', course.get('sections') or [])
    unit_ids: list[int] = []
    for section in sections:
        unit_ids.extend(section.get('units') or [])
    units = client.get_by_ids('units', unit_ids)
    return client.get_by_ids('lessons', [unit.get('lesson') for unit in units if unit.get('lesson')])


def _pick_probe_step_ids(lessons: list[dict[str, Any]]) -> list[int]:
    # одного первого урока мало: у платных курсов первые уроки часто открыты как превью
    if not lessons:
        return []
    picked = [lessons[0], lessons[len(lessons) // 2], lessons[-1]]
    unique_lessons = {lesson['id']: lesson for lesson in picked}
    return [int(lesson['steps'][-1]) for lesson in unique_lessons.values()]
