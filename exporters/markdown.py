"""Rendering of Stepik objects into readable Markdown and extraction of media links."""

from __future__ import annotations

import json
import re
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
from markdownify import markdownify

# Short answer strings like "git.py" trigger a spurious bs4 warning.
warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp"}

BLOCK_LABELS = {
    "text": "Теория",
    "video": "Видео",
    "code": "Задача на программирование",
    "choice": "Тест (выбор ответа)",
    "string": "Текстовый ответ",
    "number": "Числовой ответ",
    "free-answer": "Свободный ответ",
    "matching": "Сопоставление",
    "sorting": "Сортировка",
    "math": "Математическое выражение",
    "fill-blanks": "Заполнение пропусков",
    "table": "Табличная задача",
    "dataset": "Задача с датасетом",
    "sql": "SQL-задача",
    "html": "HTML-задача",
    "puzzle": "Пазл",
    "random-tasks": "Случайная задача",
    "chemical": "Химическая формула",
    "admin": "Admin-задача",
    "pycharm": "Задача PyCharm",
    "linux-code": "Задача Linux",
    "manual-score": "Ручная проверка",
}

LANG_HINTS = {
    "python3": "python",
    "python3.10": "python",
    "python3.12": "python",
    "c++": "cpp",
    "c++11": "cpp",
    "c++14": "cpp",
    "c++17": "cpp",
    "c++20": "cpp",
    "java": "java",
    "java8": "java",
    "java11": "java",
    "java17": "java",
    "kotlin": "kotlin",
    "javascript": "javascript",
    "go": "go",
    "rust": "rust",
    "c#": "csharp",
    "sql": "sql",
    "shell": "bash",
    "r": "r",
}


@dataclass
class MediaLinks:
    """URLs found in HTML: images, downloadable files and external (not downloaded) links."""

    images: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    external: list[str] = field(default_factory=list)


def absolutize(url: str, base_url: str) -> str:
    """Resolve protocol-relative and root-relative URLs."""
    url = url.strip()
    if url.startswith("//"):
        return "https:" + url
    return urljoin(base_url.rstrip("/") + "/", url)


def _is_image_url(url: str) -> bool:
    return any(urlparse(url).path.lower().endswith(ext) for ext in IMAGE_EXTENSIONS)


FILE_EXTENSIONS = {
    ".pdf", ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".py", ".ipynb", ".csv", ".tsv", ".txt", ".json",
    ".xml", ".sql", ".db", ".sqlite", ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt", ".odt", ".ods",
    ".md", ".r", ".java", ".cpp", ".c", ".h", ".go", ".js", ".parquet", ".pkl", ".yaml", ".yml",
    ".srt", ".vtt", ".mp3", ".wav",
}


def _is_attachment_url(url: str, base_url: str) -> bool:
    """Stepik-hosted attachment or a direct link to a file with a known document/data extension."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    base_host = urlparse(base_url).hostname or ""
    if parsed.hostname == base_host and "/media/attachments/" in parsed.path:
        return True
    return Path(unquote(parsed.path)).suffix.lower() in FILE_EXTENSIONS


def attr(node: Any, name: str) -> str:
    """String value of an HTML attribute (bs4 may return a list for multi-valued ones)."""
    value = node.get(name)
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value) if value else ""


def extract_media(html: str | None, base_url: str) -> MediaLinks:
    """Find downloadable images (``<img src>``) and Stepik-hosted attachment links in HTML."""
    links = MediaLinks()
    if not html:
        return links
    soup = BeautifulSoup(html, "html.parser")
    for img in soup.find_all("img"):
        src = attr(img, "src")
        if src and not src.startswith("data:"):
            url = absolutize(src, base_url)
            if url.startswith("http") and url not in links.images:
                links.images.append(url)
    for anchor in soup.find_all("a"):
        href = attr(anchor, "href")
        if not href:
            continue
        url = absolutize(href, base_url)
        if _is_attachment_url(url, base_url):
            target = links.images if _is_image_url(url) else links.files
            if url not in target:
                target.append(url)
        elif (
            url.startswith("http")
            and (urlparse(url).hostname or "") != (urlparse(base_url).hostname or "")
            and url not in links.external
        ):
            links.external.append(url)
    for frame in soup.find_all(["iframe", "embed"]):
        src = attr(frame, "src")
        if src:
            url = absolutize(src, base_url)
            if url.startswith("http") and url not in links.external:
                links.external.append(url)
    return links


def html_to_markdown(html: str | None, base_url: str, url_map: Mapping[str, str] | None = None) -> str:
    """Convert Stepik HTML to Markdown, rewriting downloaded media to local relative paths."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    url_map = url_map or {}
    for tag, attr_name in (("img", "src"), ("a", "href")):
        for node in soup.find_all(tag):
            value = attr(node, attr_name)
            if not value or value.startswith("data:"):
                continue
            absolute = absolutize(value, base_url)
            node[attr_name] = url_map.get(absolute, absolute)
    md = markdownify(
        str(soup),
        heading_style="ATX",
        bullets="-",
        escape_underscores=False,
        escape_asterisks=False,
        code_language_callback=_code_language,
    )
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


def _code_language(el: Any) -> str | None:
    classes = el.get("class") or []
    code = el.find("code") if hasattr(el, "find") else None
    if code is not None:
        classes = classes + (code.get("class") or [])
    for cls in classes:
        if cls.startswith("language-"):
            return cls.removeprefix("language-")
        if cls in LANG_HINTS:
            return LANG_HINTS[cls]
    return None


def fence(content: str, lang: str = "") -> str:
    """Wrap content in a code fence that cannot be broken by backticks inside it."""
    ticks = "```"
    while ticks in content:
        ticks += "`"
    return f"{ticks}{lang}\n{content.rstrip()}\n{ticks}"


def _json_block(data: Any) -> str:
    return fence(json.dumps(data, ensure_ascii=False, indent=2), "json")


def step_url(base_url: str, lesson_id: int, position: int) -> str:
    """Public URL of a step."""
    return f"{base_url.rstrip('/')}/lesson/{lesson_id}/step/{position}"


@dataclass
class StepContext:
    """Everything needed to render one step."""

    base_url: str
    url_map: Mapping[str, str] = field(default_factory=dict)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    submissions: list[dict[str, Any]] = field(default_factory=list)
    heading_level: int = 1
    step_id: int | None = None


def render_step(step: dict[str, Any], ctx: StepContext) -> str:
    """Markdown for a single step of any block type."""
    ctx.step_id = step.get("id")
    block = step.get("block") or {}
    h = "#" * ctx.heading_level
    if not block:
        return (
            f"{h} Шаг {step.get('position', '?')}: содержимое недоступно\n\n"
            f"- ID шага: `{step.get('id')}`\n"
            f"- Источник: {step_url(ctx.base_url, step.get('lesson', 0), step.get('position', 0))}\n\n"
            "_API Stepik не выдал содержимое шага (платный или закрытый контент)._\n"
        )
    name = block.get("name") or "unknown"
    label = BLOCK_LABELS.get(name, f"Тип «{name}»")
    parts = [
        f"{h} Шаг {step.get('position', '?')}: {label}",
        "",
        f"- ID шага: `{step.get('id')}`",
        f"- Тип блока: `{name}`",
        f"- Обновлён: {step.get('update_date') or '—'}",
        f"- Источник: {step_url(ctx.base_url, step.get('lesson', 0), step.get('position', 0))}",
    ]
    if step.get("status") and step.get("status") != "ready":
        parts.append(f"- Статус: {step['status']}")
    parts.append("")

    text_md = html_to_markdown(block.get("text"), ctx.base_url, ctx.url_map)
    if text_md:
        parts += [text_md, ""]

    renderer = _RENDERERS.get(name, _render_generic)
    extra = renderer(block, ctx)
    if extra:
        parts += [extra, ""]

    if ctx.submissions:
        parts += [_render_submissions(ctx.submissions, ctx), ""]
    return "\n".join(parts).rstrip() + "\n"


def _sub(ctx: StepContext, title: str) -> str:
    return f"{'#' * (ctx.heading_level + 1)} {title}"


def _latest_dataset(ctx: StepContext) -> Any:
    for attempt in ctx.attempts:
        dataset = attempt.get("dataset")
        if dataset:
            return dataset
    return None


def _render_video(block: dict[str, Any], ctx: StepContext) -> str:
    video = block.get("video") or {}
    if not video:
        return ""
    lines = [_sub(ctx, "Видео"), ""]
    thumb = video.get("thumbnail")
    poster = ctx.url_map.get(f"step-thumb:{ctx.step_id}") or (ctx.url_map.get(thumb, thumb) if thumb else "")
    local = ctx.url_map.get(f"step-video:{ctx.step_id}") or next(
        (ctx.url_map[i["url"]] for i in video.get("urls") or [] if i.get("url") in ctx.url_map), None
    )
    if local:
        duration = video.get("duration")
        lines += [
            f'<video controls width="720" src="{local}"' + (f' poster="{poster}"' if poster else "") + "></video>",
            "",
            f"Локальный файл: [{local.rsplit('/', 1)[-1]}]({local})" + (f" ({int(duration) // 60}:{int(duration) % 60:02d})" if duration else ""),
            "",
        ]
    elif poster:
        lines += [f"![Превью видео]({poster})", ""]
    lines.append("Видео на Stepik (исходные ссылки):" if local else "Видео не скачано; ссылки на источник:")
    for item in video.get("urls") or []:
        lines.append(f"- {item.get('quality', '?')}p: {item.get('url')}")
    return "\n".join(lines)


def _render_code(block: dict[str, Any], ctx: StepContext) -> str:
    options = block.get("options") or {}
    lines: list[str] = []
    limits = options.get("limits") or {}
    if options.get("execution_time_limit") or limits:
        lines += [_sub(ctx, "Ограничения"), ""]
        if options.get("execution_time_limit"):
            lines.append(f"- Время: {options['execution_time_limit']} с")
        if options.get("execution_memory_limit"):
            lines.append(f"- Память: {options['execution_memory_limit']} МБ")
        for lang, lim in limits.items():
            lines.append(f"- {lang}: {lim.get('time')} с, {lim.get('memory')} МБ")
        lines.append("")
    samples = options.get("samples") or []
    if samples:
        lines += [_sub(ctx, "Примеры"), ""]
        for i, sample in enumerate(samples, 1):
            sample_in, sample_out = [*list(sample), "", ""][:2]
            lines += [f"**Пример {i} — ввод:**", "", fence(str(sample_in)), "", "**Вывод:**", "", fence(str(sample_out)), ""]
    templates = options.get("code_templates") or {}
    if templates:
        lines += [_sub(ctx, "Шаблоны кода"), ""]
        for lang, code in templates.items():
            lines += [f"**{lang}**", "", fence(code or "", LANG_HINTS.get(lang, "")), ""]
    return "\n".join(lines).rstrip()


def _choice_answer(ctx: StepContext) -> tuple[dict[str, Any], list[bool], str] | None:
    """Most relevant own answer to a choice task: (dataset, choices, status). Prefers correct ones."""
    datasets = {a.get("id"): a.get("dataset") for a in ctx.attempts if a.get("dataset")}
    ranked = sorted(ctx.submissions, key=lambda s: s.get("status") != "correct")
    for sub in ranked:
        choices = (sub.get("reply") or {}).get("choices")
        dataset = datasets.get(sub.get("attempt"))
        if isinstance(choices, list) and isinstance(dataset, dict) and len(dataset.get("options") or []) == len(choices):
            return dataset, choices, sub.get("status", "?")
    return None


def _render_choice(block: dict[str, Any], ctx: StepContext) -> str:
    answer = _choice_answer(ctx)
    if answer:
        dataset, choices, status = answer
        kind = "несколько вариантов" if dataset.get("is_multiple_choice") else "один вариант"
        lines = [_sub(ctx, f"Варианты ответа ({kind}); [x] — мой ответ, статус `{status}`"), ""]
        for opt, chosen in zip(dataset["options"], choices, strict=False):
            lines.append(f"- [{'x' if chosen else ' '}] {html_to_markdown(str(opt), ctx.base_url, ctx.url_map)}")
        return "\n".join(lines)
    dataset = _latest_dataset(ctx)
    options = None
    multiple = (block.get("options") or {}).get("is_multiple_choice")
    if isinstance(dataset, dict):
        options = dataset.get("options")
        multiple = dataset.get("is_multiple_choice", multiple)
    source_opts = (block.get("source") or {}).get("options")
    if not options and source_opts:
        options = [o.get("text") for o in source_opts]
    if not options:
        return "_Варианты ответа выдаются при попытке решения и в архив не попали (попыток нет)._"
    kind = "несколько вариантов" if multiple else "один вариант"
    lines = [_sub(ctx, f"Варианты ответа ({kind})"), ""]
    for opt in options:
        lines.append(f"- [ ] {html_to_markdown(str(opt), ctx.base_url, ctx.url_map)}")
    return "\n".join(lines)


def _render_matching(block: dict[str, Any], ctx: StepContext) -> str:
    dataset = _latest_dataset(ctx)
    pairs = dataset.get("pairs") if isinstance(dataset, dict) else None
    if not pairs:
        return _render_generic(block, ctx)
    lines = [_sub(ctx, "Пары для сопоставления"), "", "| Левая часть | Правая часть |", "|---|---|"]
    for pair in pairs:
        first = html_to_markdown(str(pair.get("first", "")), ctx.base_url).replace("\n", " ").replace("|", "\\|")
        second = html_to_markdown(str(pair.get("second", "")), ctx.base_url).replace("\n", " ").replace("|", "\\|")
        lines.append(f"| {first} | {second} |")
    return "\n".join(lines)


def _render_sorting(block: dict[str, Any], ctx: StepContext) -> str:
    dataset = _latest_dataset(ctx)
    options = dataset.get("options") if isinstance(dataset, dict) else None
    if not options:
        return _render_generic(block, ctx)
    lines = [_sub(ctx, "Элементы для сортировки"), ""]
    lines += [f"1. {html_to_markdown(str(o), ctx.base_url)}" for o in options]
    return "\n".join(lines)


def _render_answer_input(block: dict[str, Any], ctx: StepContext) -> str:
    hint = {
        "string": "Ответ вводится строкой.",
        "number": "Ответ вводится числом.",
        "free-answer": "Свободный развёрнутый ответ (проверяется вручную или рецензентами).",
        "math": "Ответ вводится математическим выражением.",
    }.get(block.get("name", ""), "")
    extra = _render_generic(block, ctx)
    return "\n\n".join(x for x in (f"_{hint}_" if hint else "", extra) if x)


def _render_text(block: dict[str, Any], ctx: StepContext) -> str:
    return _render_video(block, ctx) if block.get("video") else ""


def _render_generic(block: dict[str, Any], ctx: StepContext) -> str:
    lines: list[str] = []
    options = block.get("options")
    if options:
        lines += [_sub(ctx, "Параметры блока"), "", _json_block(options), ""]
    dataset = _latest_dataset(ctx)
    if dataset:
        lines += [_sub(ctx, "Данные задания (из моей попытки)"), "", _json_block(dataset), ""]
    if block.get("source"):
        lines += [_sub(ctx, "Исходные данные задания (доступны автору)"), "", _json_block(block["source"]), ""]
    return "\n".join(lines).rstrip()


_RENDERERS = {
    "text": _render_text,
    "video": _render_video,
    "code": _render_code,
    "choice": _render_choice,
    "matching": _render_matching,
    "sorting": _render_sorting,
    "string": _render_answer_input,
    "number": _render_answer_input,
    "free-answer": _render_answer_input,
    "math": _render_answer_input,
}


def _render_submissions(submissions: list[dict[str, Any]], ctx: StepContext) -> str:
    lines = [_sub(ctx, f"Мои решения (последние {len(submissions)})"), ""]
    for sub in submissions:
        lines.append(f"**{sub.get('time', '?')}** — статус: `{sub.get('status', '?')}`")
        if sub.get("hint"):
            lines.append(f"> {sub['hint']}")
        reply = sub.get("reply") or {}
        if isinstance(reply, dict) and "code" in reply:
            lang = reply.get("language", "")
            lines += ["", fence(reply.get("code") or "", LANG_HINTS.get(lang, ""))]
        elif reply:
            lines += ["", _json_block(reply)]
        lines.append("")
    return "\n".join(lines).rstrip()


def render_lesson(
    lesson: dict[str, Any],
    section: dict[str, Any] | None,
    steps_md: list[str],
    base_url: str,
    url_map: Mapping[str, str] | None = None,
) -> str:
    """Markdown for a whole lesson: header plus all steps."""
    url = lesson.get("canonical_url") or f"{base_url.rstrip('/')}/lesson/{lesson.get('id')}"
    lines = [f"# {lesson.get('title') or 'Урок ' + str(lesson.get('id'))}", ""]
    if section:
        lines.append(f"- Модуль: {section.get('position', '')}. {section.get('title', '')}")
    lines += [
        f"- ID урока: `{lesson.get('id')}`",
        f"- Обновлён: {lesson.get('update_date') or '—'}",
        f"- Шагов: {len(lesson.get('steps') or [])}",
        f"- Источник: {url}",
        "",
    ]
    if lesson.get("cover_url"):
        cover = lesson["cover_url"]
        lines += [f"![Обложка]({(url_map or {}).get(cover, cover)})", ""]
    for md in steps_md:
        lines += ["---", "", md.rstrip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def render_course_readme(
    course: dict[str, Any],
    syllabus_json: dict[str, Any],
    lesson_dirs: Mapping[int, str],
    base_url: str,
    url_map: Mapping[str, str] | None = None,
) -> str:
    """Course README with description and a linked table of contents."""
    url_map = url_map or {}
    lines = [f"# {course.get('title') or 'Курс ' + str(course.get('id'))}", ""]
    cover = course.get("cover")
    if cover:
        lines += [f"![Обложка курса]({url_map.get(cover, cover)})", ""]
    lines += [
        f"- ID курса: `{course.get('id')}`",
        f"- Ссылка: {course.get('canonical_url') or base_url.rstrip('/') + '/course/' + str(course.get('id'))}",
        f"- Язык: {course.get('language') or '—'}",
        f"- Обновлён: {course.get('update_date') or '—'}",
        f"- Уроков: {course.get('lessons_count') or '—'}",
        "",
    ]
    for field_name, title in (("summary", "Кратко"), ("description", "Описание"), ("requirements", "Требования"), ("target_audience", "Для кого")):
        text = html_to_markdown(course.get(field_name), base_url, url_map)
        if text:
            lines += [f"## {title}", "", text, ""]
    lines += ["## Содержание", ""]
    for section in syllabus_json.get("sections", []):
        lines.append(f"### {section.get('position')}. {section.get('title')}")
        lines.append("")
        for unit in section.get("units", []):
            lesson_id = unit.get("lesson_id")
            title = unit.get("lesson_title") or f"Урок {lesson_id}"
            rel = lesson_dirs.get(lesson_id) if lesson_id else None
            if rel:
                lines.append(f"- [{title}]({rel}/lesson.md)")
            else:
                lines.append(f"- {title} _(недоступен)_")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
