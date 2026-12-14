"""Свои курсы: создание и правка файлов в DATA_DIR/my_courses (раздел 9.7 ТЗ).

Формат файлов тот же, что у архива, поэтому сайт показывает свои курсы тем же кодом. Команды архива эту папку
не читают: sync её не перезапишет, push-progress ничего из неё не отправит.
Убранные модули, уроки и шаги исчезают из syllabus.json, но их файлы остаются на диске (раздел 18 ТЗ).
"""

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from storage.manifest import find_current_file
from utils import read_json, safe_name, write_json_atomic
from web.archive import (
    COURSE_FILE,
    OWN_ID_BASE,
    PROGRESS_SUFFIX,
    STEPS_DIR,
    SYLLABUS_FILE,
    CourseArchive,
    LessonEntry,
    build_media_path,
    read_step_json,
    read_step_progress,
)
from web.db import now_iso
from web.notebook import render_markdown
from web.own_schemas import DEFAULT_POINTS, SampleIn, StepDraftIn
from web.own_tasks import DEFAULT_TASKS, check_task_draft, has_task
from web.render import render_step_html

ItemKind = Literal['section', 'lesson', 'step']

OWN_COURSES_FOLDER = 'my_courses'
PYTHON_LANGUAGE = 'python3'
CODE_STEP_TYPE = 'code'
SAMPLE_PARTS = 2
# Папка файла по расширению. HTML и SVG не принимаются: в них могут быть скрипты
UPLOAD_FOLDERS = {
    **dict.fromkeys(['.png', '.jpg', '.jpeg', '.gif', '.webp'], 'images'),
    **dict.fromkeys(['.mp4', '.webm'], 'videos'),
    **dict.fromkeys(['.pdf', '.zip', '.txt', '.csv', '.ipynb', '.docx', '.xlsx', '.pptx'], 'attachments'),
}
DEFAULT_CODE: dict[str, Any] = {
    'code_template': 'a, b = map(int, input().split())\n',
    'samples': [{'input': '2 3', 'output': '5'}],
}
DEFAULT_SECTION_TITLE = 'Модуль 1'
MILLISECONDS = 1000

# syllabus.json читается, меняется и записывается целиком: параллельные правки выполняются по очереди
WRITE_LOCK = threading.RLock()
_LAST_ID = [0]


@dataclass
class StepContent:
    """Содержимое нового шага: блок для показа, исходный текст для редактора и сохранённые попытки."""

    block: dict[str, Any]
    source: dict[str, Any]
    progress: dict[str, list[Any]] | None = None


def create_course(own_courses_dir: Path, title: str, summary: str) -> int:
    """Создаёт свой курс с одним пустым модулем и возвращает его ID."""
    with WRITE_LOCK:
        course_id = _next_id()
        course_dir = own_courses_dir / f'{course_id}_{safe_name(title)}'
        sections = [{'section_id': _next_id(), 'title': DEFAULT_SECTION_TITLE, 'lessons': []}]
        _save_syllabus(course_dir, {'course_id': course_id, 'title': title, 'sections': sections})
        write_json_atomic(course_dir / COURSE_FILE, {'id': course_id, 'title': title, 'summary': summary})
    return course_id


def update_course(course_dir: Path, title: str, summary: str) -> None:
    """Меняет название и описание курса."""
    with WRITE_LOCK:
        course = read_json(course_dir / COURSE_FILE, default={})
        write_json_atomic(course_dir / COURSE_FILE, {**course, 'title': title, 'summary': summary})
        _save_syllabus(course_dir, {**read_syllabus(course_dir), 'title': title})


def read_syllabus(course_dir: Path) -> dict[str, Any]:
    """Оглавление своего курса, включая пустые модули. LookupError — если файл повреждён."""
    syllabus = read_json(course_dir / SYLLABUS_FILE, default=None)
    if not isinstance(syllabus, dict):
        raise LookupError('Оглавление курса не найдено или повреждено')
    return syllabus


def add_section(course_dir: Path, title: str) -> None:
    """Добавляет пустой модуль в конец курса."""
    with WRITE_LOCK:
        syllabus = read_syllabus(course_dir)
        syllabus['sections'].append({'section_id': _next_id(), 'title': title, 'lessons': []})
        _save_syllabus(course_dir, syllabus)


def add_lesson(course_dir: Path, section_id: int, title: str, contents: list[StepContent]) -> int:
    """Добавляет урок с готовыми шагами в конец модуля и возвращает ID урока."""
    with WRITE_LOCK:
        syllabus = read_syllabus(course_dir)
        siblings, index = _find_item(syllabus, 'section', section_id)
        lesson_id = _next_id()
        lesson: dict[str, Any] = {
            'lesson_id': lesson_id,
            'title': title,
            'folder': f'lessons/{lesson_id}_{safe_name(title)}',
            'steps': [],
        }
        for content in contents:
            lesson['steps'].append(_write_new_step(course_dir, lesson, content))
        siblings[index]['lessons'].append(lesson)
        _save_syllabus(course_dir, syllabus)
    return lesson_id


def add_step(course_dir: Path, lesson_id: int, content: StepContent) -> int:
    """Добавляет шаг в конец урока и возвращает ID шага."""
    with WRITE_LOCK:
        syllabus = read_syllabus(course_dir)
        siblings, index = _find_item(syllabus, 'lesson', lesson_id)
        lesson = siblings[index]
        step = _write_new_step(course_dir, lesson, content)
        lesson['steps'].append(step)
        _save_syllabus(course_dir, syllabus)
    return int(step['step_id'])


def read_step(course_dir: Path, step_id: int) -> dict[str, Any]:
    """JSON шага с исходным текстом для редактора. LookupError — если шага нет."""
    step_json = read_json(_find_step_path(course_dir, step_id), default=None)
    if not isinstance(step_json, dict):
        raise LookupError(f'Файл шага {step_id} не найден или повреждён')
    # в шаге из прежней версии сайта может не быть новых полей
    step_json['source'] = {**StepDraftIn().model_dump(), **step_json['source']}
    return step_json


def save_step(course_dir: Path, step_id: int, draft: StepDraftIn) -> None:
    """Сохраняет шаг из редактора; тип шага не меняется. ValueError — если задание заполнено неверно."""
    with WRITE_LOCK:
        step_json = read_step(course_dir, step_id)
        step_type = step_json['block']['name']
        # у скопированного задания Stepik нет правильного ответа, поэтому можно менять только его текст
        is_task_required = has_task(step_type, step_json['source'])
        content = build_step_content(step_type, draft, is_task_required)
        # у скопированных заданий остаются остальные поля блока: примеры, шаблоны кода, ограничения
        options = step_json['block'].get('options') or {}
        step_json['block'] = {**step_json['block'], **content.block}
        if step_type == CODE_STEP_TYPE:
            step_json['block']['options'] = _merge_code_options(options, draft)
        step_json['source'] = content.source
        write_json_atomic(_find_step_path(course_dir, step_id), step_json)
        syllabus = read_syllabus(course_dir)
        siblings, index = _find_item(syllabus, 'step', step_id)
        siblings[index]['points'] = _get_points(step_type, content.source)
        # новое updated_at сбрасывает кэш курса и запускает переиндексацию
        _save_syllabus(course_dir, syllabus)


def rename_item(course_dir: Path, kind: ItemKind, item_id: int, title: str) -> None:
    """Меняет название модуля или урока; папка урока не переименовывается."""
    with WRITE_LOCK:
        syllabus = read_syllabus(course_dir)
        siblings, index = _find_item(syllabus, kind, item_id)
        siblings[index]['title'] = title
        _save_syllabus(course_dir, syllabus)


def move_item(course_dir: Path, kind: ItemKind, item_id: int, offset: int) -> None:
    """Меняет элемент местами с соседним; на краю списка ничего не делает."""
    with WRITE_LOCK:
        syllabus = read_syllabus(course_dir)
        siblings, index = _find_item(syllabus, kind, item_id)
        target = index + offset
        if 0 <= target < len(siblings):
            siblings[index], siblings[target] = siblings[target], siblings[index]
            _save_syllabus(course_dir, syllabus)


def remove_item(course_dir: Path, kind: ItemKind, item_id: int) -> None:
    """Убирает модуль, урок или шаг из оглавления; файлы остаются на диске."""
    with WRITE_LOCK:
        syllabus = read_syllabus(course_dir)
        siblings, index = _find_item(syllabus, kind, item_id)
        del siblings[index]
        _save_syllabus(course_dir, syllabus)


def build_new_step(step_type: str) -> StepContent:
    """Содержимое нового шага; у задания сразу есть пример правильного ответа."""
    defaults = {**DEFAULT_TASKS, CODE_STEP_TYPE: DEFAULT_CODE}
    draft = StepDraftIn.model_validate(defaults.get(step_type, {}))
    return build_step_content(step_type, draft, is_task_required=step_type in DEFAULT_TASKS)


def build_step_content(step_type: str, draft: StepDraftIn, is_task_required: bool = False) -> StepContent:
    """Готовит шаг к записи: проверяет задание и превращает Markdown в HTML.

    HTML очищается при показе, как и у шагов Stepik (web/render.py).
    """
    source = draft.model_dump()
    if is_task_required or has_task(step_type, source):
        check_task_draft(step_type, draft)
    block: dict[str, Any] = {'name': step_type, 'text': build_text_html(draft)}
    if step_type == 'video':
        block['site_video'] = draft.video_url
    elif step_type == CODE_STEP_TYPE:
        block['options'] = _merge_code_options({}, draft)
    return StepContent(block=block, source=source)


def build_text_html(draft: StepDraftIn) -> str:
    """HTML текста шага; перед показом его нужно очистить через render_step_html."""
    return render_markdown(draft.text) if draft.format == 'markdown' else draft.text


def copy_lesson_steps(course: CourseArchive, lesson: LessonEntry) -> list[StepContent]:
    """Содержимое доступных шагов урока для копии. Медиафайлы не копируются: ссылки ведут на исходный курс."""
    contents = []
    for step in lesson['steps']:
        step_json = read_step_json(course, lesson, step) or {}
        block = step_json.get('block')
        if not isinstance(block, dict):
            continue
        html = render_step_html(block.get('text'), course)
        source = step_json.get('source') or StepDraftIn(format='html', text=html).model_dump()
        copied_block = {**block, 'text': html}
        if block.get('name') == 'video' and 'site_video' not in block:
            video_path = find_current_file(course.manifest, step['step_id'], 'video')
            copied_block['site_video'] = build_media_path(course.course_id, video_path) if video_path else ''
            source['video_url'] = copied_block['site_video']
        if block.get('name') == CODE_STEP_TYPE and 'source' not in step_json:
            source.update(_read_code_source(block))
        contents.append(StepContent(copied_block, source, read_step_progress(course, lesson, step)))
    return contents


def _merge_code_options(options: dict[str, Any], draft: StepDraftIn) -> dict[str, Any]:
    """Заменяет примеры и шаблон Python, если они есть в запросе; остальные языки и ограничения сохраняются."""
    merged = dict(options)
    if 'samples' in draft.model_fields_set:
        merged['samples'] = [[sample.input, sample.output] for sample in draft.samples]
    templates = dict(merged.get('code_templates') or {})
    # пустой шаблон не добавляется: иначе запуск Python появился бы у задания на другом языке
    has_python = bool(draft.code_template) or PYTHON_LANGUAGE in templates
    if 'code_template' in draft.model_fields_set and has_python:
        templates[PYTHON_LANGUAGE] = draft.code_template
    merged['code_templates'] = templates
    return merged


def _read_code_source(block: dict[str, Any]) -> dict[str, Any]:
    """Примеры и шаблон Python скопированного задания в формате редактора."""
    options = block.get('options') or {}
    pairs = [item for item in options.get('samples') or [] if isinstance(item, list) and len(item) == SAMPLE_PARTS]
    samples = [SampleIn(input=str(given), output=str(expected)).model_dump() for given, expected in pairs]
    template = (options.get('code_templates') or {}).get(PYTHON_LANGUAGE) or ''
    return {'samples': samples, 'code_template': str(template)}


def _get_points(step_type: str, source: dict[str, Any]) -> int:
    """Баллы за шаг; без правильного ответа проверять нечего, поэтому баллов нет."""
    return int(source.get('points', DEFAULT_POINTS)) if has_task(step_type, source) else 0


def _write_new_step(course_dir: Path, lesson: dict[str, Any], content: StepContent) -> dict[str, Any]:
    """Записывает файлы шага и возвращает его запись для syllabus.json."""
    step_id = _next_id()
    step = {
        'step_id': step_id,
        'type': content.block['name'],
        'file': f'step_{step_id}',
        'points': _get_points(content.block['name'], content.source),
    }
    steps_dir = course_dir / lesson['folder'] / STEPS_DIR
    step_json = {'id': step_id, 'lesson': lesson['lesson_id'], 'block': content.block, 'source': content.source}
    write_json_atomic(steps_dir / f'{step["file"]}.json', step_json)
    if content.progress and any(content.progress.values()):
        write_json_atomic(steps_dir / f'{step["file"]}{PROGRESS_SUFFIX}', content.progress)
    return step


def _find_step_path(course_dir: Path, step_id: int) -> Path:
    for section in read_syllabus(course_dir)['sections']:
        for lesson in section['lessons']:
            files = [step['file'] for step in lesson['steps'] if step['step_id'] == step_id]
            if files:
                return course_dir / lesson['folder'] / STEPS_DIR / f'{files[0]}.json'
    raise LookupError(f'Шаг {step_id} не найден')


def _find_item(syllabus: dict[str, Any], kind: ItemKind, item_id: int) -> tuple[list[dict[str, Any]], int]:
    """Список, в котором лежит элемент, и его номер в этом списке."""
    for siblings in _list_siblings(syllabus, kind):
        for index, item in enumerate(siblings):
            if item[f'{kind}_id'] == item_id:
                return siblings, index
    raise LookupError('Модуль, урок или шаг не найден: обновите страницу')


def _list_siblings(syllabus: dict[str, Any], kind: ItemKind) -> list[list[dict[str, Any]]]:
    """Все списки элементов нужного вида: модули курса, уроки модулей или шаги уроков."""
    sections = syllabus['sections']
    if kind == 'section':
        return [sections]
    if kind == 'lesson':
        return [section['lessons'] for section in sections]
    step_lists: list[list[dict[str, Any]]] = []
    for section in sections:
        step_lists.extend(lesson['steps'] for lesson in section['lessons'])
    return step_lists


def _save_syllabus(course_dir: Path, syllabus: dict[str, Any]) -> None:
    """Нумерует модули, уроки и шаги по порядку и записывает оглавление."""
    lesson_number = 0
    for position, section in enumerate(syllabus['sections'], start=1):
        section['position'] = position
        for lesson in section['lessons']:
            lesson_number += 1
            lesson['number'] = lesson_number
            _number_steps(lesson['steps'])
    syllabus['updated_at'] = now_iso()
    write_json_atomic(course_dir / SYLLABUS_FILE, syllabus)


def _number_steps(steps: list[dict[str, Any]]) -> None:
    for position, step in enumerate(steps, start=1):
        step['position'] = position


def _next_id() -> int:
    """Новый ID по времени: ID убранных шагов не используются снова, и чужие отметки к новому шагу не попадут."""
    with WRITE_LOCK:
        time_id = OWN_ID_BASE + int(time.time() * MILLISECONDS)
        _LAST_ID[0] = max(_LAST_ID[0] + 1, time_id)
        return _LAST_ID[0]
