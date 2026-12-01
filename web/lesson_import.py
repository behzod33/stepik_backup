"""Готовые уроки из файлов .md, .txt, .html и .ipynb (раздел 9.7 ТЗ). Код из файлов не выполняется."""

import json
from pathlib import PurePath
from typing import Any

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

from web.own_schemas import MAX_LESSON_TEXT_LENGTH, StepDraftIn
from web.schemas import MAX_TITLE_LENGTH

MARKDOWN_SUFFIXES = frozenset(['.md', '.markdown', '.txt'])
HTML_SUFFIXES = frozenset(['.html', '.htm'])
NOTEBOOK_SUFFIX = '.ipynb'
TITLE_TAG = 'h1'
STEP_TAG = 'h2'
# Ограждение длиннее обычного: в коде ячейки могут встретиться строки с ```
CODE_FENCE = '`````'


def parse_lesson_file(file_name: str, text: str) -> tuple[str, list[StepDraftIn]]:
    """Название урока и его шаги. ValueError — если файл пустой, слишком большой или его формат не подходит."""
    suffix = PurePath(file_name).suffix.lower()
    default_title = PurePath(file_name).stem
    if suffix in MARKDOWN_SUFFIXES:
        title, parts = _split_markdown(text)
        text_format = 'markdown'
    elif suffix in HTML_SUFFIXES:
        title, parts = _find_html_title(text), [text]
        text_format = 'html'
    elif suffix == NOTEBOOK_SUFFIX:
        title, parts = _split_markdown(_convert_notebook(text))
        text_format = 'markdown'
    else:
        raise ValueError('Подходят файлы .md, .txt, .html и .ipynb')
    filled_parts = [part.strip() for part in parts if part.strip()]
    if not filled_parts:
        raise ValueError('В файле нет текста урока')
    if max(len(part) for part in filled_parts) > MAX_LESSON_TEXT_LENGTH:
        raise ValueError('Слишком большой шаг: разделите текст заголовками второго уровня (##)')
    steps = [StepDraftIn.model_validate({'format': text_format, 'text': part}) for part in filled_parts]
    return (title or default_title)[:MAX_TITLE_LENGTH], steps


def _split_markdown(text: str) -> tuple[str, list[str]]:
    """Первый заголовок # становится названием урока, каждый заголовок ## начинает новый шаг.

    Заголовки ищет разборщик Markdown, поэтому строки «# …» внутри блоков кода не считаются заголовками.
    """
    lines = text.splitlines()
    tokens = MarkdownIt('commonmark').parse(text)
    title = ''
    title_lines: range = range(0)
    starts = [0]
    for index, token in enumerate(tokens):
        is_top_heading = token.type == 'heading_open' and token.level == 0 and token.map is not None
        if not is_top_heading or token.map is None:
            continue
        if token.tag == TITLE_TAG and not title:
            title = tokens[index + 1].content.strip()
            title_lines = range(token.map[0], token.map[1])
        elif token.tag == STEP_TAG:
            starts.append(token.map[0])
    parts = []
    for start, end in zip(starts, [*starts[1:], len(lines)], strict=True):
        part_lines = [lines[number] for number in range(start, end) if number not in title_lines]
        parts.append('\n'.join(part_lines))
    return title, parts


def _find_html_title(text: str) -> str:
    soup = BeautifulSoup(text, 'html.parser')
    heading = soup.find(TITLE_TAG) or soup.find('title')
    return heading.get_text(' ', strip=True) if heading else ''


def _convert_notebook(text: str) -> str:
    """Ячейки ноутбука в Markdown: текст — как есть, код — блоками. Выводы ячеек не переносятся."""
    try:
        notebook = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError('Файл .ipynb повреждён') from error
    cells = notebook.get('cells') if isinstance(notebook, dict) else None
    if not isinstance(cells, list):
        raise ValueError('В файле .ipynb нет ячеек (нужен формат nbformat 4)')
    language = _find_language(notebook)
    parts = []
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        source = cell.get('source') or ''
        cell_text = ''.join(str(line) for line in source) if isinstance(source, list) else str(source)
        if cell.get('cell_type') == 'code' and cell_text.strip():
            parts.append(f'{CODE_FENCE}{language}\n{cell_text}\n{CODE_FENCE}')
        elif cell.get('cell_type') == 'markdown':
            parts.append(cell_text)
    return '\n\n'.join(parts)


def _find_language(notebook: dict[str, Any]) -> str:
    metadata = notebook.get('metadata')
    info = metadata.get('language_info') if isinstance(metadata, dict) else None
    name = info.get('name') if isinstance(info, dict) else None
    return name if isinstance(name, str) and name.isalnum() else 'python'
