"""Свой курс из папки с файлами: команда import-course (раздел 9.7 ТЗ). Исходная папка не меняется.

Папка первого уровня — модуль. Файл прямо в модуле — отдельный урок, папка внутри модуля — урок, а её файлы — шаги.
"""

import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from utils import safe_name
from web import authoring
from web.archive import build_media_path, list_courses
from web.authoring import UPLOAD_FOLDERS
from web.lesson_import import HTML_SUFFIXES, MARKDOWN_SUFFIXES, NOTEBOOK_SUFFIX, parse_lesson_file
from web.own_schemas import MAX_IMPORT_LENGTH, StepDraftIn
from web.schemas import MAX_TITLE_LENGTH

PDF_SUFFIX = '.pdf'
TEXT_SUFFIXES = MARKDOWN_SUFFIXES | HTML_SUFFIXES | {NOTEBOOK_SUFFIX}
VIDEO_SUFFIXES = frozenset(suffix for suffix, folder in UPLOAD_FOLDERS.items() if folder == 'videos')
SKIPPED_FOLDERS = frozenset(['__pycache__', 'node_modules', 'venv', 'env', 'site-packages'])
SKIPPED_FILES = re.compile(r'requirements.*\.txt', re.IGNORECASE)
ROOT_SECTION_TITLE = 'Уроки'
FILES_STEP_TEXT = 'Файлы к уроку:'
STAGING_PREFIX = '.import-'
FILE_ID_LENGTH = 12
# Адрес в ![…](адрес), […](<адрес>), src="адрес" и href="адрес"
LINK_PATTERN = re.compile(r'(?P<start>\]\(\s*|\b(?:src|href)\s*=\s*["\'])(?P<target><[^>\n]+>|[^\s"\'<>)]+)')


@dataclass
class StepSource:
    """Шаг урока: текст из файла path, видео или PDF (media) либо список файлов к уроку (files)."""

    path: Path
    draft: StepDraftIn | None = None
    media: Path | None = None
    files: list[Path] = field(default_factory=list)


@dataclass
class LessonSource:
    """Урок из одного файла или из папки."""

    title: str
    steps: list[StepSource]


@dataclass
class CourseSource:
    """Прочитанная папка: модули с уроками и проблемы «файл: причина»."""

    folder: Path
    title: str
    sections: list[tuple[str, list[LessonSource]]]
    problems: list[str] = field(default_factory=list)

    @property
    def media_bytes(self) -> int:
        """Объём видео, PDF и приложенных файлов, которые будут скопированы."""
        steps = [step for _title, lessons in self.sections for lesson in lessons for step in lesson.steps]
        paths = [path for step in steps for path in (step.media, *step.files) if path]
        return sum(path.stat().st_size for path in paths)


def read_course_folder(folder: Path, title: str | None) -> CourseSource:
    """Читает папку, ничего не записывая: папки — модули, файлы и папки внутри них — уроки.

    ValueError — если это не папка или в ней нет ни одного подходящего урока.
    """
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f'Папка не найдена: {folder}')
    source = CourseSource(folder, (title or folder.name).strip()[:MAX_TITLE_LENGTH], [])
    paths = _sort_paths(folder)
    groups = [(ROOT_SECTION_TITLE, [path for path in paths if path.is_file()])]
    groups += [(path.name[:MAX_TITLE_LENGTH], _sort_paths(path)) for path in paths if path.is_dir()]
    for section_title, items in groups:
        lessons = [lesson for path in items if (lesson := _read_lesson(path, source)) is not None]
        if lessons:
            source.sections.append((section_title, lessons))
    if not source.sections:
        details = f' Не прочитаны: {"; ".join(source.problems)}' if source.problems else ''
        raise ValueError(f'В папке нет уроков: подходят .md, .txt, .html, .ipynb, .pdf, .mp4 и .webm.{details}')
    return source


def has_course_with_title(own_courses_dir: Path, title: str) -> bool:
    """Свой курс с таким названием уже есть: повторный импорт создал бы дубликат."""
    return any(course.title == title for course in list_courses((own_courses_dir,)))


def create_imported_course(source: CourseSource, own_courses_dir: Path) -> int:
    """Создаёт курс и возвращает его ID. Курс появляется на сайте, только когда записан целиком."""
    staging = own_courses_dir / f'{STAGING_PREFIX}{uuid.uuid4().hex[:FILE_ID_LENGTH]}'
    try:
        course_id = authoring.create_course(staging, source.title, '')
        course_dir = next(staging.iterdir())
        copier = _MediaCopier(source, course_id, course_dir)
        for index, (section_title, lessons) in enumerate(source.sections):
            _add_section(course_dir, section_title, is_first=index == 0)
            section_id = authoring.read_syllabus(course_dir)['sections'][-1]['section_id']
            for lesson in lessons:
                authoring.add_lesson(course_dir, section_id, lesson.title, copier.build_contents(lesson))
        os.replace(course_dir, own_courses_dir / course_dir.name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return course_id


class _MediaCopier:
    """Копирует в курс файлы, на которые ссылаются уроки; один файл копируется один раз."""

    def __init__(self, source: CourseSource, course_id: int, course_dir: Path) -> None:
        """Файлы ищутся только внутри папки source."""
        self.source = source
        self.course_id = course_id
        self.course_dir = course_dir
        self.urls: dict[Path, str] = {}

    def build_contents(self, lesson: LessonSource) -> list[authoring.StepContent]:
        """Шаги урока с адресами скопированных файлов."""
        return [self._build_step(step) for step in lesson.steps]

    def _build_step(self, step: StepSource) -> authoring.StepContent:
        if step.media and step.media.suffix.lower() in VIDEO_SUFFIXES:
            return authoring.build_step_content('video', StepDraftIn(video_url=self.copy(step.media)))
        if step.media:
            # PDF по такой ссылке страница шага показывает сразу (web/render.py)
            return authoring.build_step_content('text', StepDraftIn(text=self._link(step.media)))
        if step.files:
            lines = [FILES_STEP_TEXT, '', *(f'- {self._link(path)}' for path in step.files)]
            return authoring.build_step_content('text', StepDraftIn(text='\n'.join(lines)))
        draft = step.draft or StepDraftIn()
        text = LINK_PATTERN.sub(lambda match: self._replace_link(match, step.path), draft.text)
        return authoring.build_step_content('text', draft.model_copy(update={'text': text}))

    def _link(self, path: Path) -> str:
        """Ссылка Markdown; символы разметки в имени файла экранируются."""
        name = re.sub(r'([\\`*_\[\]<>$&])', r'\\\1', path.name)
        return f'[{name}]({self.copy(path)})'

    def copy(self, path: Path) -> str:
        """Копирует файл под новым именем и возвращает его адрес на сайте."""
        if path not in self.urls:
            suffix = path.suffix.lower()
            folder = UPLOAD_FOLDERS[suffix]
            name = f'{uuid.uuid4().hex[:FILE_ID_LENGTH]}_{safe_name(path.stem)}{suffix}'
            target = self.course_dir / folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            self.urls[path] = build_media_path(self.course_id, f'{folder}/{name}')
        return self.urls[path]

    def _replace_link(self, match: re.Match[str], lesson_path: Path) -> str:
        target = match['target'].strip('<>')
        try:
            parts = urlsplit(target)
        except ValueError:
            return match[0]
        if parts.scheme or parts.netloc or not parts.path or parts.path.startswith('/'):
            return match[0]
        path = (lesson_path.parent / unquote(parts.path)).resolve()
        # файл вне папки курса не копируется, даже если на него ведёт ../ или символическая ссылка
        is_allowed = path.is_relative_to(self.source.folder) and path.suffix.lower() in UPLOAD_FOLDERS
        if is_allowed and path.is_file():
            return match['start'] + self.copy(path)
        self.source.problems.append(f'{_relative(lesson_path, self.source)}: файл по ссылке не перенесён: {target}')
        return match[0]


def _read_lesson(path: Path, source: CourseSource) -> LessonSource | None:
    if path.is_dir():
        return _read_lesson_folder(path, source)
    title, steps = _read_steps(path, source)
    return LessonSource(title, steps) if steps else None


def _read_lesson_folder(folder: Path, source: CourseSource) -> LessonSource | None:
    """Урок из папки: файлы — шаги, а файлы, которые нельзя показать (.zip, .csv и другие), — последним шагом."""
    steps: list[StepSource] = []
    files: list[Path] = []
    for path in _find_files(folder):
        _title, file_steps = _read_steps(path, source)
        steps.extend(file_steps)
        is_readable = path.suffix.lower() in TEXT_SUFFIXES and not SKIPPED_FILES.fullmatch(path.name)
        if not file_steps and not is_readable and UPLOAD_FOLDERS.get(path.suffix.lower()) == 'attachments':
            files.append(path)
    if files:
        steps.append(StepSource(folder, files=files))
    return LessonSource(folder.name[:MAX_TITLE_LENGTH], steps) if steps else None


def _read_steps(path: Path, source: CourseSource) -> tuple[str, list[StepSource]]:
    """Название и шаги из одного файла; без шагов — если файл не подходит или не прочитан."""
    suffix = path.suffix.lower()
    if suffix in VIDEO_SUFFIXES or suffix == PDF_SUFFIX:
        return path.stem[:MAX_TITLE_LENGTH], [StepSource(path, media=path)]
    if suffix not in TEXT_SUFFIXES or SKIPPED_FILES.fullmatch(path.name):
        return '', []
    try:
        if path.stat().st_size > MAX_IMPORT_LENGTH:
            raise ValueError('файл слишком большой')
        title, drafts = parse_lesson_file(path.name, path.read_text(encoding='utf-8-sig'))
    except UnicodeDecodeError:
        source.problems.append(f'{_relative(path, source)}: нужна кодировка UTF-8')
        return '', []
    except (ValueError, OSError) as error:
        source.problems.append(f'{_relative(path, source)}: {error}')
        return '', []
    return title, [StepSource(path, draft=draft) for draft in drafts]


def _add_section(course_dir: Path, title: str, is_first: bool) -> None:
    if is_first:
        # у нового курса уже есть один пустой модуль
        section_id = authoring.read_syllabus(course_dir)['sections'][0]['section_id']
        authoring.rename_item(course_dir, 'section', section_id, title)
    else:
        authoring.add_section(course_dir, title)


def _find_files(folder: Path) -> list[Path]:
    """Файлы папки и всех вложенных папок по порядку."""
    files: list[Path] = []
    for path in _sort_paths(folder):
        if path.is_dir():
            files.extend(_find_files(path))
        else:
            files.append(path)
    return files


def _sort_paths(folder: Path) -> list[Path]:
    """Содержимое папки: сначала файлы, номера сравниваются как числа («2» раньше «10»)."""
    paths = [path for path in folder.iterdir() if _is_visible(path)]
    return sorted(paths, key=lambda path: (path.is_dir(), _natural_key(path.name)))


def _is_visible(path: Path) -> bool:
    is_hidden = path.name.startswith('.') or path.is_symlink()
    return not is_hidden and not (path.is_dir() and path.name in SKIPPED_FOLDERS)


def _natural_key(name: str) -> list[Any]:
    return [(0, int(part), '') if part.isdecimal() else (1, 0, part.lower()) for part in re.split(r'(\d+)', name)]


def _relative(path: Path, source: CourseSource) -> str:
    return path.relative_to(source.folder).as_posix()
