"""Просмотр .ipynb на сайте без запуска ядра: код ячеек не выполняется (раздел 12.1 ТЗ)."""

import json
import re
from pathlib import Path
from typing import Any, TypedDict

from markdown_it import MarkdownIt

from web.render import sanitize_html

MAX_NOTEBOOK_BYTES = 50 * 1024 * 1024
DEFAULT_LANGUAGE = 'python'
IMAGE_MIME_TYPES = ('image/png', 'image/jpeg')
HTML_MIME = 'text/html'
TEXT_MIME = 'text/plain'
# Порядок выбора представления вывода: от самого наглядного к простому тексту
DISPLAY_MIME_ORDER = (*IMAGE_MIME_TYPES, HTML_MIME, TEXT_MIME)
ANSI_ESCAPE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
BASE64_TEXT = re.compile(r'^[A-Za-z0-9+/=\s]+$')
OUTPUT_TYPES_WITH_DATA = ('display_data', 'execute_result')


class NotebookOutput(TypedDict):
    """Вывод ячейки кода для шаблона."""

    kind: str
    text: str


class NotebookCell(TypedDict):
    """Ячейка ноутбука для шаблона."""

    kind: str
    text: str
    execution_count: int | None
    outputs: list[NotebookOutput]


class NotebookView(TypedDict):
    """Ноутбук для шаблона: язык кода и ячейки."""

    language: str
    cells: list[NotebookCell]


def render_notebook(path: Path) -> NotebookView:
    """Читает ноутбук (nbformat 4) как JSON и готовит ячейки к показу; HTML санитизирован.

    ValueError — если файл слишком большой или это не JSON-ноутбук.
    """
    if path.stat().st_size > MAX_NOTEBOOK_BYTES:
        raise ValueError('Ноутбук слишком большой для просмотра на сайте')
    try:
        notebook = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f'Файл не является ноутбуком Jupyter: {error}') from error
    if not isinstance(notebook, dict):
        raise ValueError('Файл не является ноутбуком Jupyter')
    cells = [_render_cell(cell) for cell in notebook.get('cells') or [] if isinstance(cell, dict)]
    return NotebookView(language=_find_language(notebook), cells=cells)


def render_markdown(text: str) -> str:
    """Markdown → HTML через markdown-it-py, затем санитизация nh3."""
    markdown = MarkdownIt('commonmark', {'html': True}).enable('table').enable('strikethrough')
    return sanitize_html(markdown.render(text))


def _render_cell(cell: dict[str, Any]) -> NotebookCell:
    """Одна ячейка: markdown → HTML, код — текстом для подсветки, raw — текстом."""
    cell_type = str(cell.get('cell_type') or 'raw')
    source = _join_text(cell.get('source'))
    if cell_type == 'markdown':
        return NotebookCell(kind='markdown', text=render_markdown(source), execution_count=None, outputs=[])
    if cell_type == 'code':
        outputs = [_render_output(output) for output in cell.get('outputs') or [] if isinstance(output, dict)]
        execution_count = cell.get('execution_count')
        return NotebookCell(
            kind='code',
            text=source,
            execution_count=execution_count if isinstance(execution_count, int) else None,
            outputs=outputs,
        )
    return NotebookCell(kind='raw', text=source, execution_count=None, outputs=[])


def _render_output(output: dict[str, Any]) -> NotebookOutput:
    """Вывод ячейки: stream, text/plain, image/png, image/jpeg, text/html; остальное — строка-заглушка."""
    output_type = output.get('output_type')
    if output_type == 'stream':
        return NotebookOutput(kind='text', text=_strip_ansi(_join_text(output.get('text'))))
    if output_type == 'error':
        traceback = '\n'.join(_strip_ansi(str(line)) for line in output.get('traceback') or [])
        return NotebookOutput(kind='error', text=traceback or f'{output.get("ename")}: {output.get("evalue")}')
    data = output.get('data') if output_type in OUTPUT_TYPES_WITH_DATA else None
    if not isinstance(data, dict) or not data:
        return NotebookOutput(kind='unsupported', text=f'Вывод типа {output_type} не отображается')
    return _render_mime_bundle(data)


def _render_mime_bundle(data: dict[str, Any]) -> NotebookOutput:
    """Выбирает поддерживаемое представление из mime-набора вывода."""
    for mime in DISPLAY_MIME_ORDER:
        if mime not in data:
            continue
        payload = _join_text(data[mime])
        if mime in IMAGE_MIME_TYPES:
            if not BASE64_TEXT.match(payload):
                continue
            return NotebookOutput(kind='image', text=f'data:{mime};base64,{"".join(payload.split())}')
        if mime == HTML_MIME:
            return NotebookOutput(kind='html', text=sanitize_html(payload))
        return NotebookOutput(kind='text', text=_strip_ansi(payload))
    first_mime = next(iter(data))
    return NotebookOutput(kind='unsupported', text=f'Вывод типа {first_mime} не отображается')


def _find_language(notebook: dict[str, Any]) -> str:
    """Язык кода ноутбука из metadata (для подсветки)."""
    metadata = notebook.get('metadata') or {}
    language_info = metadata.get('language_info') or {}
    kernel_spec = metadata.get('kernelspec') or {}
    language = language_info.get('name') or kernel_spec.get('language') or DEFAULT_LANGUAGE
    return str(language).lower()


def _join_text(value: Any) -> str:
    """Текст поля ноутбука: в nbformat это строка или список строк."""
    if isinstance(value, list):
        return ''.join(str(part) for part in value)
    return str(value or '')


def _strip_ansi(text: str) -> str:
    """Убирает ANSI-коды цвета из текстового вывода."""
    return ANSI_ESCAPE.sub('', text)
