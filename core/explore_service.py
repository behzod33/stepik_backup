"""Поиск курсов и план курса на Stepik: только чтение через API."""

from dataclasses import dataclass
from typing import Any

from api_client import ApiClient
from core.structure_service import CourseStructure, LessonEntry, fetch_course, fetch_structure

MAX_SEARCH_PAGES = 5


@dataclass
class CourseOutline:
    """План курса: структура и уроки, содержимое которых открыто."""

    structure: CourseStructure
    open_lessons: list[LessonEntry]


def search_courses(client: ApiClient, query: str, limit: int) -> list[dict[str, Any]]:
    """Публичные курсы по запросу, не больше limit."""
    found: list[dict[str, Any]] = []
    # без is_public страница ответа бывает пустой, хотя следующие страницы есть (docs/DECISIONS.md)
    for page in range(1, MAX_SEARCH_PAGES + 1):
        data = client.get_json('courses', {'search': query, 'is_public': 'true', 'page': page})
        found.extend(data.get('courses') or [])
        has_next = (data.get('meta') or {}).get('has_next')
        if len(found) >= limit or not has_next:
            break
    return found[:limit]


def fetch_outline(client: ApiClient, course_id: int) -> CourseOutline:
    """План курса. У закрытого урока API возвращает пустой список steps."""
    structure = fetch_structure(client, fetch_course(client, course_id))
    open_lessons = [entry for entry in structure.lessons if entry.lesson.get('steps')]
    return CourseOutline(structure, open_lessons)
