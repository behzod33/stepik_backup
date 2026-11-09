"""Тесты Markdown шагов: все типы 5.5, неизвестный тип, формулы, локальные ссылки, закрытый шаг (раздел 15.10)."""

from typing import Any

import pytest

from exporters.markdown import StepContext, build_step_markdown
from utils import normalize_url

BASE = 'https://stepik.org'


def make_step(name: str, text: str = '<p>Условие</p>', **block: Any) -> dict[str, Any]:
    """Синтетический шаг заданного типа."""
    return {'id': 1, 'lesson': 2, 'position': 3, 'update_date': 'd', 'block': {'name': name, 'text': text, **block}}


def context(**fields: Any) -> StepContext:
    """Контекст Markdown с синтетическими названиями."""
    return StepContext('Курс', 'Урок', BASE, **fields)


STEP_TYPES = [
    'text',
    'video',
    'code',
    'choice',
    'string',
    'number',
    'free-answer',
    'matching',
    'sorting',
    'math',
    'fill-blanks',
    'table',
]


@pytest.mark.parametrize('name', STEP_TYPES)
def test_every_step_type_has_header_and_content(name: str) -> None:
    """Для каждого типа — заголовок, тип, источник и содержание."""
    markdown = build_step_markdown(make_step(name), context())

    assert markdown.startswith('# Урок — шаг 3')
    assert f'- Тип: `{name}`' in markdown and 'https://stepik.org/lesson/2/step/3' in markdown
    assert 'Условие' in markdown


def test_unknown_type_keeps_content() -> None:
    """Неизвестный тип: раздел «Содержание» из block.text."""
    markdown = build_step_markdown(make_step('brand-new-type', '<p>Текст нового типа</p>'), context())

    assert '## Содержание' in markdown and 'Текст нового типа' in markdown


def test_math_tex_becomes_dollars() -> None:
    """math-tex: \\(...\\) → $...$, \\[...\\] → $$...$$."""
    text = '<p><span class="math-tex">\\(x^2\\)</span> и <span class="math-tex">\\[y=1\\]</span></p>'

    markdown = build_step_markdown(make_step('text', text), context())

    assert '$x^2$' in markdown and '$$y=1$$' in markdown


def test_media_links_are_local_relative_paths() -> None:
    """Загруженные медиа — относительные пути; незагруженные ссылки остаются исходными."""
    text = '<img src="/media/a.png"><a href="https://example.com/page">x</a>'
    links = {normalize_url('https://stepik.org/media/a.png'): '../../../images/a.png'}

    markdown = build_step_markdown(make_step('text', text), context(local_links=links))

    assert '](../../../images/a.png)' in markdown and '](https://example.com/page)' in markdown


def test_closed_step_says_unavailable() -> None:
    """Закрытый шаг (block = null) — раздел «Недоступно»."""
    step = {'id': 1, 'lesson': 2, 'position': 1, 'block': None}

    markdown = build_step_markdown(step, context())

    assert '## Недоступно' in markdown and 'шаг закрыт' in markdown


def test_choice_marks_owner_answer() -> None:
    """Варианты из попытки; выбранный владельцем отмечен [x]."""
    progress = {
        'attempts': [{'id': 9, 'dataset': {'options': ['A', 'B']}}],
        'submissions': [{'attempt': 9, 'status': 'correct', 'reply': {'choices': [False, True]}}],
    }

    markdown = build_step_markdown(make_step('choice'), context(progress=progress))

    assert '- [ ] A' in markdown and '- [x] B' in markdown


def test_choice_without_attempt_has_hint() -> None:
    """Без попытки — пометка, что варианты доступны только после попытки."""
    markdown = build_step_markdown(make_step('choice'), context())

    assert 'только после попытки' in markdown


def test_code_task_has_limits_samples_and_template() -> None:
    """Задание с кодом: языки, ограничения, примеры, шаблон."""
    options = {'code_templates': {'python3': 'print()'}, 'samples': [['1', '2']], 'execution_time_limit': 5}

    markdown = build_step_markdown(make_step('code', options=options), context())

    assert '- Языки: python3' in markdown and 'время 5 с' in markdown
    assert '```python\nprint()\n```' in markdown and '### Пример 1' in markdown


def test_video_section_links_local_file() -> None:
    """Видео — ссылка на локальный файл и длительность."""
    video = {'duration': 75, 'urls': [{'quality': '720', 'url': 'https://cdn.stepik.net/v.mp4'}]}

    markdown = build_step_markdown(make_step('video', video=video), context(video_link='v.mp4', video_quality=720))

    assert '[Видео 720p](v.mp4) · длительность 01:15' in markdown
