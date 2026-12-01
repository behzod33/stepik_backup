"""Структура курса: модули → юниты → уроки → шаги, имена папок и файлов, syllabus.json (разделы 4.3, 5.2, 5.3 ТЗ)."""

from dataclasses import dataclass, field
from typing import Any

from api_client import ApiClient
from utils import safe_name

LESSONS_DIR = 'lessons'
WIDE_STEP_NUMBER_FROM = 100


class DataError(RuntimeError):
    """Данные API нарушают ожидаемую структуру (например, повторяющиеся ID шагов)."""


@dataclass
class LessonEntry:
    """Урок на своём месте в курсе."""

    lesson: dict[str, Any]
    unit: dict[str, Any]
    section: dict[str, Any]
    number: int
    folder: str


@dataclass
class CourseStructure:
    """Структура курса, полученная из API."""

    course: dict[str, Any]
    sections: list[dict[str, Any]] = field(default_factory=list)
    lessons: list[LessonEntry] = field(default_factory=list)
    missing_lesson_ids: list[int] = field(default_factory=list)


def fetch_course(client: ApiClient, course_id: int) -> dict[str, Any]:
    """Курс по ID."""
    course = client.get_one('courses', course_id)
    check_has_id(course, 'courses')
    return course


def fetch_structure(client: ApiClient, course: dict[str, Any]) -> CourseStructure:
    """Модули, юниты и уроки курса в порядке курса (батчами по 100 ID)."""
    sections = client.get_by_ids('sections', course.get('sections') or [])
    sections.sort(key=lambda section: (section.get('position') or 0, section.get('id') or 0))
    unit_ids: list[int] = []
    for section in sections:
        unit_ids.extend(section.get('units') or [])
    units = {unit['id']: unit for unit in client.get_by_ids('units', unit_ids)}
    check_units_unique_lessons(list(units.values()))
    lesson_ids = [unit.get('lesson') for unit in units.values() if unit.get('lesson')]
    lessons = {lesson['id']: lesson for lesson in client.get_by_ids('lessons', lesson_ids)}
    structure = CourseStructure(course=course, sections=sections)
    for section in sections:
        _append_section_lessons(structure, section, units, lessons)
    return structure


def fetch_steps(client: ApiClient, structure: CourseStructure) -> dict[int, dict[str, Any]]:
    """Все шаги курса батчами по 100 ID; проверяет уникальность ID шагов в каждом уроке."""
    step_ids: list[int] = []
    for entry in structure.lessons:
        lesson_step_ids = list(entry.lesson.get('steps') or [])
        check_unique_step_ids(entry.lesson, lesson_step_ids)
        step_ids.extend(lesson_step_ids)
    steps = client.get_by_ids('steps', step_ids)
    for step in steps:
        check_has_id(step, 'steps')
    return {int(step['id']): step for step in steps}


def build_lesson_folder(number: int, lesson: dict[str, Any]) -> str:
    """Папка урока: lessons/<NNN>_<lesson_id>_<slug> (раздел 5.2)."""
    slug = safe_name(lesson.get('title') or '', 40)
    return f'{LESSONS_DIR}/{number:03d}_{lesson.get("id")}_{slug}'


def build_step_stem(step: dict[str, Any], steps_in_lesson: int) -> str:
    """Имя файлов шага без расширения: step_<NN>_<step_id> (NN — 3 цифры, если шагов больше 99)."""
    width = 3 if steps_in_lesson >= WIDE_STEP_NUMBER_FROM else 2
    return f'step_{int(step.get("position") or 0):0{width}d}_{step.get("id")}'


def build_syllabus(structure: CourseStructure, steps: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """syllabus.json по разделу 5.3: модули → уроки → шаги с папками и именами файлов."""
    sections: list[dict[str, Any]] = []
    for section in structure.sections:
        section_lessons = [entry for entry in structure.lessons if entry.section.get('id') == section.get('id')]
        sections.append(
            {
                'section_id': section.get('id'),
                'position': section.get('position'),
                'title': section.get('title') or '',
                'lessons': [_build_syllabus_lesson(entry, steps) for entry in section_lessons],
            },
        )
    return {
        'course_id': structure.course.get('id'),
        'title': structure.course.get('title') or '',
        'sections': sections,
    }


def check_has_id(obj: dict[str, Any], resource: str) -> None:
    """У каждого объекта API должен быть id."""
    if not obj.get('id'):
        raise DataError(f'Объект {resource} без поля id в ответе API: ключи {sorted(obj)[:8]}')


def check_unique_step_ids(lesson: dict[str, Any], step_ids: list[int]) -> None:
    """ID шагов внутри урока не повторяются."""
    if len(step_ids) != len(set(step_ids)):
        raise DataError(f'В уроке {lesson.get("id")} повторяются ID шагов: {step_ids}')


def check_units_unique_lessons(units: list[dict[str, Any]]) -> None:
    """Юниты и уроки соответствуют один к одному."""
    lesson_ids = [unit.get('lesson') for unit in units if unit.get('lesson')]
    if len(lesson_ids) != len(set(lesson_ids)):
        raise DataError('Один урок привязан к нескольким юнитам курса — структура не поддерживается')


def _append_section_lessons(
    structure: CourseStructure,
    section: dict[str, Any],
    units: dict[int, dict[str, Any]],
    lessons: dict[int, dict[str, Any]],
) -> None:
    for unit_id in section.get('units') or []:
        unit = units.get(unit_id)
        if not unit or not unit.get('lesson'):
            continue
        lesson = lessons.get(unit['lesson'])
        if lesson is None:
            # API не отдаёт урок: нет доступа или урок удалён
            structure.missing_lesson_ids.append(int(unit['lesson']))
            continue
        number = len(structure.lessons) + 1
        entry = LessonEntry(lesson, unit, section, number, build_lesson_folder(number, lesson))
        structure.lessons.append(entry)


def _build_syllabus_lesson(entry: LessonEntry, steps: dict[int, dict[str, Any]]) -> dict[str, Any]:
    step_ids = list(entry.lesson.get('steps') or [])
    lesson_steps = []
    for step_id in step_ids:
        step = steps.get(step_id)
        if step is None:
            continue
        block = step.get('block') or {}
        lesson_steps.append(
            {
                'step_id': step_id,
                'position': step.get('position'),
                'type': block.get('name') if block else None,
                'file': build_step_stem(step, len(step_ids)),
            },
        )
    return {
        'lesson_id': entry.lesson.get('id'),
        'unit_id': entry.unit.get('id'),
        'number': entry.number,
        'title': entry.lesson.get('title') or '',
        'folder': entry.folder,
        'steps': lesson_steps,
    }
