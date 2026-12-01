"""Чтение локального архива курсов для сайта (разделы 5.1, 5.3, 10.3 ТЗ).

Сайт только читает файлы архива и никогда не обращается к Stepik API.
Разобранный курс кэшируется и перечитывается, когда меняется course.json, syllabus.json или manifest.json.
"""

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urljoin

from config import STEPIK_API_BASE
from storage.manifest import MANIFEST_NAME, build_url_map, load_manifest
from utils import normalize_url, read_json

COURSE_FILE = 'course.json'
SYLLABUS_FILE = 'syllabus.json'
BACKUP_SUFFIX = '.bak'
COURSE_DIR_PATTERN = re.compile(r'^(\d+)_')
STEPS_DIR = 'steps'
PROGRESS_SUFFIX = '.progress.json'
LINKABLE_SCHEMES = ('http://', 'https://', '/')
# ID своих курсов, уроков и шагов начинаются с этого числа: у Stepik таких больших ID нет,
# поэтому отметки и заметки в learning.db не пересекаются. Число точно представимо в JavaScript
OWN_ID_BASE = 9_000_000_000_000

# Папки, в которых сайт ищет курсы: архив Stepik и свои курсы
CourseRoots = tuple[Path, ...]

# Кэш разобранных курсов: папка курса → (отметки времени файлов, курс)
_CACHE: dict[Path, tuple[tuple[int, ...], 'CourseArchive']] = {}
_CACHE_LOCK = threading.Lock()
# Папка, в которой шаг нашли в прошлый раз: при каждом сохранении не нужно проверять все курсы
_STEP_DIRS: dict[int, Path] = {}


class StepEntry(TypedDict):
    """Шаг урока из syllabus.json."""

    step_id: int
    position: int
    type: str
    file: str
    lesson_id: int
    points: int


class LessonEntry(TypedDict):
    """Урок из syllabus.json с данными модуля."""

    lesson_id: int
    unit_id: int
    number: int
    title: str
    folder: str
    section_id: int
    section_title: str
    section_position: int
    steps: list[StepEntry]


@dataclass
class CourseArchive:
    """Разобранная папка курса: course.json, syllabus.json и манифест."""

    course_id: int
    title: str
    course_dir: Path
    course: dict[str, Any]
    lessons: list[LessonEntry]
    manifest: dict[str, Any]
    url_map: dict[str, str]
    stepik_passed: frozenset[int]


def is_own_id(item_id: int) -> bool:
    """True для ID своего курса, урока или шага (не из Stepik)."""
    return item_id >= OWN_ID_BASE


def list_courses(roots: CourseRoots) -> list[CourseArchive]:
    """Все курсы архива и свои курсы, отсортированные по названию."""
    courses = []
    for course_dir in find_course_dirs(roots):
        course = load_course(course_dir)
        if course is not None:
            courses.append(course)
    return sorted(courses, key=_course_sort_key)


def find_course_dirs(roots: CourseRoots) -> list[Path]:
    """Папки вида <course_id>_<slug> с course.json и syllabus.json; папки *.bak пропускаются (раздел 1.3)."""
    candidates: list[Path] = []
    for root in roots:
        if root.is_dir():
            candidates.extend(sorted(root.iterdir()))
    return [path for path in candidates if _is_course_dir(path)]


def find_course(roots: CourseRoots, course_id: int) -> CourseArchive | None:
    """Курс по ID или None, если его нет в архиве."""
    for root in roots:
        # сначала сравниваются имена папок, поэтому файлы других курсов не проверяются
        for course_dir in sorted(root.glob(f'{course_id}_*')):
            if _is_course_dir(course_dir):
                return load_course(course_dir)
    return None


def load_course(course_dir: Path) -> CourseArchive | None:
    """Читает курс из папки (с кэшем); None — если course.json без ID или syllabus повреждён."""
    stamps = _get_file_stamps(course_dir)
    with _CACHE_LOCK:
        cached = _CACHE.get(course_dir)
    if cached is not None and cached[0] == stamps:
        return cached[1]
    course = _read_course(course_dir)
    if course is not None:
        with _CACHE_LOCK:
            _CACHE[course_dir] = (stamps, course)
    return course


def find_lesson(course: CourseArchive, lesson_id: int) -> LessonEntry | None:
    """Урок курса по ID."""
    for lesson in course.lessons:
        if lesson['lesson_id'] == lesson_id:
            return lesson
    return None


def find_step_in_lesson(lesson: LessonEntry, position: int) -> StepEntry | None:
    """Шаг урока по позиции."""
    for step in lesson['steps']:
        if step['position'] == position:
            return step
    return None


def list_course_steps(course: CourseArchive) -> list[StepEntry]:
    """Все шаги курса по порядку уроков и позиций."""
    steps: list[StepEntry] = []
    for lesson in course.lessons:
        steps.extend(lesson['steps'])
    return steps


def find_step(roots: CourseRoots, step_id: int) -> tuple[CourseArchive, LessonEntry, StepEntry] | None:
    """Курс, урок и шаг по ID шага; None — если шага нет в архиве."""
    known_dir = _STEP_DIRS.get(step_id)
    is_known = known_dir is not None and known_dir.parent in roots and _is_course_dir(known_dir)
    known_course = load_course(known_dir) if known_dir is not None and is_known else None
    courses = [known_course] if known_course is not None else []
    location = _find_step_in_courses(courses, step_id)
    if location is None:
        location = _find_step_in_courses(list_courses(roots), step_id)
    if location is not None:
        _STEP_DIRS[step_id] = location[0].course_dir
    return location


def read_step_json(course: CourseArchive, lesson: LessonEntry, step: StepEntry) -> dict[str, Any] | None:
    """Сохранённый объект шага Stepik или None, если файла нет."""
    path = course.course_dir / lesson['folder'] / STEPS_DIR / f'{step["file"]}.json'
    data = read_json(path, default=None)
    if not isinstance(data, dict):
        return None
    return data


def read_step_progress(course: CourseArchive, lesson: LessonEntry, step: StepEntry) -> dict[str, list[Any]]:
    """Попытки и решения владельца из <file>.progress.json (пустые списки, если файла нет)."""
    path = course.course_dir / lesson['folder'] / STEPS_DIR / f'{step["file"]}{PROGRESS_SUFFIX}'
    data = read_json(path, default=None)
    if not isinstance(data, dict):
        data = {}
    attempts = data.get('attempts')
    submissions = data.get('submissions')
    return {
        'attempts': attempts if isinstance(attempts, list) else [],
        'submissions': submissions if isinstance(submissions, list) else [],
    }


def build_media_url(course: CourseArchive, url: str) -> str | None:
    """Адрес локальной копии файла на сайте для исходного URL; None — если файл не загружен."""
    absolute_url = resolve_stepik_url(url)
    relative_path = course.url_map.get(normalize_url(absolute_url))
    if relative_path is None:
        return None
    return build_media_path(course.course_id, relative_path)


def build_media_path(course_id: int, relative_path: str) -> str:
    """Адрес маршрута /media для файла курса."""
    return f'/media/{course_id}/{relative_path}'


def build_step_url(course_id: int, step: StepEntry) -> str:
    """Адрес страницы шага на сайте."""
    return f'/course/{course_id}/lesson/{step["lesson_id"]}/step/{step["position"]}'


def build_stepik_step_url(step: StepEntry) -> str:
    """Адрес шага на Stepik (ссылка «Открыть на Stepik»)."""
    return f'{STEPIK_API_BASE}/lesson/{step["lesson_id"]}/step/{step["position"]}'


def resolve_stepik_url(url: str) -> str:
    """Делает относительную ссылку Stepik абсолютной (от STEPIK_API_BASE)."""
    return urljoin(f'{STEPIK_API_BASE}/', url.strip())


def is_linkable_url(url: str) -> bool:
    """True для ссылок, которые могут вести на файл курса (http, https или путь от корня сайта)."""
    return url.strip().lower().startswith(LINKABLE_SCHEMES)


def get_cover_url(course: CourseArchive) -> str | None:
    """Локальный адрес обложки курса: запись image с normalized_url, равным URL обложки."""
    cover = course.course.get('cover') or ''
    if not cover:
        return None
    normalized_cover = normalize_url(resolve_stepik_url(cover))
    for relative_path, record in course.manifest.get('files', {}).items():
        is_cover = record.get('kind') == 'image' and record.get('normalized_url') == normalized_cover
        if is_cover:
            return build_media_path(course.course_id, relative_path)
    return None


def _is_course_dir(path: Path) -> bool:
    """True для папки курса с нужными файлами; папки *.bak не подходят."""
    is_course_name = COURSE_DIR_PATTERN.match(path.name) is not None and not path.name.endswith(BACKUP_SUFFIX)
    return is_course_name and (path / COURSE_FILE).is_file() and (path / SYLLABUS_FILE).is_file()


def _find_step_in_courses(
    courses: list[CourseArchive], step_id: int
) -> tuple[CourseArchive, LessonEntry, StepEntry] | None:
    """Первый курс из списка, в котором есть шаг."""
    for course in courses:
        location = _find_step_in_course(course, step_id)
        if location is not None:
            return course, *location
    return None


def _find_step_in_course(course: CourseArchive, step_id: int) -> tuple[LessonEntry, StepEntry] | None:
    """Урок и шаг курса по ID шага; None — если шага в курсе нет."""
    for lesson in course.lessons:
        for step in lesson['steps']:
            if step['step_id'] == step_id:
                return lesson, step
    return None


def _read_course(course_dir: Path) -> CourseArchive | None:
    """Разбирает файлы курса без кэша."""
    course = read_json(course_dir / COURSE_FILE, default=None)
    syllabus = read_json(course_dir / SYLLABUS_FILE, default=None)
    is_valid = isinstance(course, dict) and isinstance(syllabus, dict) and bool(course.get('id'))
    if not is_valid:
        return None
    manifest = load_manifest(course_dir) or {'steps': {}, 'files': {}}
    return CourseArchive(
        course_id=int(course['id']),
        title=str(course.get('title') or syllabus.get('title') or course_dir.name),
        course_dir=course_dir,
        course=course,
        lessons=_build_lessons(syllabus),
        manifest=manifest,
        url_map=build_url_map(manifest),
        stepik_passed=_find_stepik_passed(manifest),
    )


def _build_lessons(syllabus: dict[str, Any]) -> list[LessonEntry]:
    """Плоский список уроков курса в порядке модулей."""
    lessons: list[LessonEntry] = []
    for section in syllabus.get('sections') or []:
        for lesson in section.get('lessons') or []:
            lesson_id = int(lesson.get('lesson_id') or 0)
            if not lesson_id or not lesson.get('folder'):
                continue
            steps = [_build_step_entry(step, lesson_id) for step in lesson.get('steps') or []]
            lessons.append(
                LessonEntry(
                    lesson_id=lesson_id,
                    unit_id=int(lesson.get('unit_id') or 0),
                    number=int(lesson.get('number') or len(lessons) + 1),
                    title=str(lesson.get('title') or f'Урок {lesson_id}'),
                    folder=str(lesson['folder']),
                    section_id=int(section.get('section_id') or 0),
                    section_title=str(section.get('title') or ''),
                    section_position=int(section.get('position') or 0),
                    steps=sorted(steps, key=_step_sort_key),
                ),
            )
    return lessons


def _build_step_entry(step: dict[str, Any], lesson_id: int) -> StepEntry:
    """Запись шага из syllabus.json."""
    return StepEntry(
        step_id=int(step.get('step_id') or 0),
        position=int(step.get('position') or 0),
        type=str(step.get('type') or ''),
        file=str(step.get('file') or ''),
        lesson_id=lesson_id,
        points=int(step.get('points') or 0),
    )


def _find_stepik_passed(manifest: dict[str, Any]) -> frozenset[int]:
    """ID шагов, пройденных на Stepik по progress_snapshot последней синхронизации (раздел 9.5)."""
    passed = set()
    for step_id, record in manifest.get('steps', {}).items():
        snapshot = record.get('progress_snapshot') or {}
        if snapshot.get('is_passed') and str(step_id).isdigit():
            passed.add(int(step_id))
    return frozenset(passed)


def _get_file_stamps(course_dir: Path) -> tuple[int, ...]:
    """Время изменения и размер файлов курса — признак, что кэш устарел."""
    stamps: list[int] = []
    for name in (COURSE_FILE, SYLLABUS_FILE, MANIFEST_NAME):
        path = course_dir / name
        if path.is_file():
            stat = path.stat()
            stamps.extend([stat.st_mtime_ns, stat.st_size])
        else:
            stamps.extend([0, 0])
    return tuple(stamps)


def _course_sort_key(course: CourseArchive) -> str:
    """Ключ сортировки курсов по названию без учёта регистра."""
    return course.title.casefold()


def _step_sort_key(step: StepEntry) -> int:
    """Ключ сортировки шагов по позиции."""
    return step['position']
