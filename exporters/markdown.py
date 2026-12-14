"""Markdown шагов, уроков и README курса из сохранённых JSON (разделы 5.4, 5.5, 5.7 ТЗ)."""

import json
import re
import warnings
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
from markdownify import markdownify

from utils import normalize_url

# короткие ответы вида «file.py» BeautifulSoup принимает за путь и предупреждает — это ложное срабатывание
warnings.filterwarnings('ignore', category=MarkupResemblesLocatorWarning)

LANGUAGE_HINTS = {
    'python3': 'python',
    'python3.10': 'python',
    'python3.12': 'python',
    'c++': 'cpp',
    'c++11': 'cpp',
    'c++14': 'cpp',
    'c++17': 'cpp',
    'c++20': 'cpp',
    'java': 'java',
    'java11': 'java',
    'java17': 'java',
    'kotlin': 'kotlin',
    'javascript': 'javascript',
    'go': 'go',
    'rust': 'rust',
    'c#': 'csharp',
    'sql': 'sql',
    'shell': 'bash',
    'r': 'r',
}
MATH_INLINE = re.compile(r'^\s*\\\((.*)\\\)\s*$', re.DOTALL)
MATH_BLOCK = re.compile(r'^\s*\\\[(.*)\\\]\s*$', re.DOTALL)
CHOICE_HINT = 'Варианты доступны только после попытки на Stepik.'
FENCE = '```'
SECONDS_PER_MINUTE = 60


@dataclass
class StepContext:
    """Всё, что нужно для Markdown одного шага."""

    course_title: str
    lesson_title: str
    base_url: str
    local_links: dict[str, str] = field(default_factory=dict)
    video_link: str | None = None
    video_quality: int | None = None
    progress: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    unavailable_reason: str | None = None


def build_step_markdown(step: dict[str, Any], context: StepContext) -> str:
    """Markdown шага по шаблону 5.4; разделы без данных пропускаются."""
    block = step.get('block') or {}
    lines = [
        f'# {context.lesson_title} — шаг {step.get("position")}',
        '',
        f'- Тип: `{block.get("name") or "недоступен"}`',
        f'- Курс: {context.course_title}',
        f'- Источник: {context.base_url}/lesson/{step.get("lesson")}/step/{step.get("position")}',
        f'- Обновлено на Stepik: {step.get("update_date") or "—"}',
    ]
    sections = [
        ('Содержание', html_to_markdown(block.get('text'), context)),
        ('Видео', _video_section(block, context)),
        ('Варианты ответа', _choices_section(block, context)),
        ('Задание с кодом', _code_section(block)),
        ('Мои решения', _submissions_section(context)),
        ('Недоступно', _unavailable_section(block, context)),
    ]
    for title, body in sections:
        if body:
            lines += ['', f'## {title}', '', body]
    return '\n'.join(lines).rstrip() + '\n'


def html_to_markdown(html: str | None, context: StepContext) -> str:
    """HTML шага → Markdown: формулы math-tex → $...$/$$...$$, ссылки на медиа → локальные пути."""
    if not html:
        return ''
    soup = BeautifulSoup(html, 'html.parser')
    _replace_math(soup)
    _localize_links(soup, context)
    text = markdownify(str(soup), heading_style='ATX', bullets='-', escape_underscores=False, escape_asterisks=False)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def build_lesson_markdown(lesson_title: str, section_title: str, steps_markdown: list[str]) -> str:
    """lesson.md: заголовок урока и все его шаги подряд."""
    lines = [f'# {lesson_title}', '', f'Модуль: {section_title}', '']
    for markdown in steps_markdown:
        lines += ['---', '', markdown.rstrip(), '']
    return '\n'.join(lines).rstrip() + '\n'


def build_course_readme(course: dict[str, Any], syllabus: dict[str, Any], summary: dict[str, Any]) -> str:
    """README.md курса: название, ссылка, авторы, описание, сводка и оглавление (раздел 5.7)."""
    lines = [
        f'# {course.get("title") or course.get("id")}',
        '',
        f'- Ссылка: https://stepik.org/course/{course.get("id")}',
        f'- Авторы: {", ".join(summary.get("authors") or []) or "—"}',
        f'- Модулей: {summary.get("n_sections", 0)}, уроков: {summary.get("n_lessons", 0)}, '
        f'шагов: {summary.get("n_steps", 0)}, видео: {summary.get("n_videos", 0)}, '
        f'объём: {summary.get("size_mb", 0)} МБ',
    ]
    description = html_to_markdown(course.get('summary') or course.get('description'), StepContext('', '', ''))
    if description:
        lines += ['', '## Описание', '', description]
    lines += ['', '## Оглавление']
    for section in syllabus.get('sections', []):
        lines += ['', f'### {section.get("position")}. {section.get("title")}', '']
        for lesson in section.get('lessons', []):
            lines.append(f'- [{lesson.get("title")}]({lesson.get("folder")}/lesson.md)')
    for lesson_id in summary.get('missing_lesson_ids') or []:
        lines.append(f'- Урок {lesson_id} — недоступен (API не отдаёт урок)')
    return '\n'.join(lines).rstrip() + '\n'


def build_plan_readme(
    course: dict[str, Any], syllabus: dict[str, Any], authors: list[str], missing_lesson_ids: list[int]
) -> str:
    """README.md для backup --plan-only: модули и уроки без ссылок на файлы, закрытые уроки отмечены."""
    lessons = [lesson for section in syllabus['sections'] for lesson in section['lessons']]
    open_count = sum(1 for lesson in lessons if lesson['is_open'])
    lines = [
        f'# {course.get("title") or course.get("id")}',
        '',
        'Сохранён только план курса, уроки не скачаны.',
        '',
        f'- Ссылка: https://stepik.org/course/{course.get("id")}',
        f'- Авторы: {", ".join(authors) or "—"}',
        f'- Модулей: {len(syllabus["sections"])}, уроков: {len(lessons)}, открытых: {open_count}',
    ]
    description = html_to_markdown(course.get('summary') or course.get('description'), StepContext('', '', ''))
    if description:
        lines += ['', '## Описание', '', description]
    lines += ['', '## Оглавление']
    for section in syllabus['sections']:
        lines += ['', f'### {section["position"]}. {section["title"]}', '']
        for lesson in section['lessons']:
            mark = '' if lesson['is_open'] else ' — закрыт'
            lines.append(f'- {lesson["title"]}{mark}')
    if missing_lesson_ids:
        lines += ['', '## Недоступные уроки', '']
        lines += [f'- Урок {lesson_id} — API не отдаёт урок' for lesson_id in missing_lesson_ids]
    return '\n'.join(lines).rstrip() + '\n'


def _replace_math(soup: BeautifulSoup) -> None:
    # Stepik размечает формулы как <span class="math-tex">\(...\)</span> или \[...\]
    for span in soup.select('span.math-tex'):
        text = span.get_text()
        inline = MATH_INLINE.match(text)
        block = MATH_BLOCK.match(text)
        if block:
            span.replace_with(f'$${block.group(1).strip()}$$')
        elif inline:
            span.replace_with(f'${inline.group(1).strip()}$')


def _localize_links(soup: BeautifulSoup, context: StepContext) -> None:
    for tag_name, attribute in (('img', 'src'), ('a', 'href')):
        for node in soup.find_all(tag_name):
            value = str(node.get(attribute) or '')
            if not value or value.startswith(('data:', '#', 'mailto:')):
                continue
            absolute = urljoin(f'{context.base_url}/', value)
            node[attribute] = context.local_links.get(normalize_url(absolute), absolute)


def _video_section(block: dict[str, Any], context: StepContext) -> str:
    video = block.get('video') or {}
    if not video:
        return ''
    duration = int(video.get('duration') or 0)
    minutes, seconds = divmod(duration, SECONDS_PER_MINUTE)
    length = f' · длительность {minutes:02d}:{seconds:02d}' if duration else ''
    if context.video_link:
        return f'[Видео {context.video_quality}p]({context.video_link}){length}'
    sources = [f'- {item.get("quality")}p: {item.get("url")}' for item in video.get('urls') or []]
    return '\n'.join(['Видео не загружено; ссылки на источник:', *sources])


def _choices_section(block: dict[str, Any], context: StepContext) -> str:
    name = block.get('name')
    if name not in ('choice', 'matching', 'sorting'):
        return ''
    dataset, chosen = _latest_dataset_and_choice(context)
    if not dataset:
        return CHOICE_HINT
    if name == 'matching':
        rows = [f'- {_plain(pair.get("first"))} → {_plain(pair.get("second"))}' for pair in dataset.get('pairs') or []]
        return '\n'.join(rows)
    options = dataset.get('options') or []
    marks = chosen if len(chosen) == len(options) else [False] * len(options)
    rows = []
    for option, is_chosen in zip(options, marks, strict=True):
        mark = 'x' if is_chosen else ' '
        rows.append(f'- [{mark}] {_plain(option)}')
    return '\n'.join(rows)


def _latest_dataset_and_choice(context: StepContext) -> tuple[dict[str, Any], list[bool]]:
    attempts = {attempt.get('id'): attempt.get('dataset') for attempt in context.progress.get('attempts', [])}
    for submission in context.progress.get('submissions', []):
        dataset = attempts.get(submission.get('attempt'))
        choices = (submission.get('reply') or {}).get('choices')
        if isinstance(dataset, dict) and isinstance(choices, list):
            return dataset, [bool(choice) for choice in choices]
    for dataset in attempts.values():
        if isinstance(dataset, dict):
            return dataset, []
    return {}, []


def _code_section(block: dict[str, Any]) -> str:
    options = block.get('options') or {}
    templates = options.get('code_templates') or {}
    is_code_task = block.get('name') == 'code' or bool(templates)
    if not is_code_task:
        return ''
    languages = sorted(set(templates) | set(options.get('limits') or {}))
    lines = [
        f'- Языки: {", ".join(languages) or "—"}',
        f'- Ограничения: время {options.get("execution_time_limit") or "—"} с, '
        f'память {options.get("execution_memory_limit") or "—"} МБ',
    ]
    for number, sample in enumerate(options.get('samples') or [], start=1):
        sample_input, sample_output = [*list(sample), '', ''][:2]
        lines += ['', f'### Пример {number}', '', _fence(str(sample_input)), '', _fence(str(sample_output))]
    for language, code in templates.items():
        lines += ['', f'### Шаблон кода ({language})', '', _fence(code or '', LANGUAGE_HINTS.get(language, ''))]
    return '\n'.join(lines)


def _submissions_section(context: StepContext) -> str:
    lines = []
    for submission in context.progress.get('submissions', []):
        reply = submission.get('reply') or {}
        lines.append(f'- {submission.get("time") or "—"} — `{submission.get("status") or "—"}`')
        if isinstance(reply, dict) and reply.get('code'):
            language = LANGUAGE_HINTS.get(str(reply.get('language') or ''), '')
            lines += ['', _fence(str(reply['code']), language), '']
        elif reply:
            lines += ['', _fence(json.dumps(reply, ensure_ascii=False, indent=2), 'json'), '']
    return '\n'.join(lines).rstrip()


def _unavailable_section(block: dict[str, Any], context: StepContext) -> str:
    if not block:
        return 'Содержимое недоступно: шаг закрыт (API отдаёт шаг без содержимого).'
    return context.unavailable_reason or ''


def _plain(value: Any) -> str:
    text = BeautifulSoup(str(value or ''), 'html.parser').get_text(' ', strip=True)
    return text.replace('|', '\\|')


def _fence(content: str, language: str = '') -> str:
    ticks = FENCE
    while ticks in content:
        ticks += '`'
    return f'{ticks}{language}\n{content.rstrip()}\n{ticks}'
