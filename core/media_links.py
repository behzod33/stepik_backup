"""Какие медиафайлы есть у шага: ссылки в тексте, видео, превью, субтитры; имена файлов (разделы 5.2, 6.1, 6.2 ТЗ)."""

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from utils import is_local_network_url, safe_name, url_hash12

KIND_IMAGE = 'image'
KIND_ATTACHMENT = 'attachment'
KIND_VIDEO = 'video'
KIND_THUMBNAIL = 'thumbnail'
KIND_SUBTITLE = 'subtitle'
KIND_FOLDERS = {
    KIND_IMAGE: 'images',
    KIND_ATTACHMENT: 'attachments',
    KIND_VIDEO: 'videos',
    KIND_THUMBNAIL: 'videos',
    KIND_SUBTITLE: 'videos',
}
IMAGE_EXTENSIONS = frozenset(['png', 'jpg', 'jpeg', 'gif', 'svg', 'webp', 'bmp'])
VIDEO_FILE_EXTENSIONS = frozenset(['mp4', 'webm', 'm4v', 'mov'])
STREAM_EXTENSIONS = frozenset(['m3u8', 'mpd'])
SUBTITLE_EXTENSIONS = frozenset(['srt', 'vtt'])
STEPIK_ATTACHMENT_PATH = '/media/attachments/'
MAX_EXTENSION_LENGTH = 10
GITHUB_HOST = 'github.com'
# путь файла на GitHub: /<owner>/<repo>/blob/<ref>/<path>
GITHUB_FILE_PATH = re.compile(r'^/([^/]*)/([^/]*)/blob/([^/]*)(?:/(.*))?$', re.DOTALL)


@dataclass
class MediaTask:
    """Один медиафайл, который должен лежать в архиве."""

    url: str
    relative_path: str
    kind: str
    step_ids: list[int] = field(default_factory=list)
    quality: int | None = None
    language: str | None = None
    duration: float | None = None


@dataclass
class StepLinks:
    """Ссылки из текста шага, разобранные по назначению."""

    images: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    external: list[str] = field(default_factory=list)


def find_step_links(html: str | None, base_url: str, extensions: frozenset[str]) -> StepLinks:
    """Картинки, ссылки на файлы (по расширению) и внешние ссылки из HTML шага (раздел 6.1)."""
    links = StepLinks()
    if not html:
        return links
    soup = BeautifulSoup(html, 'html.parser')
    for image in soup.find_all('img'):
        _add_unique(links.images, _absolute_http_url(image.get('src'), base_url))
    for anchor in soup.find_all('a'):
        url = _absolute_http_url(anchor.get('href'), base_url)
        if url and is_file_link(url, base_url, extensions):
            _add_unique(links.files, url)
        elif url:
            _add_unique(links.external, url)
    for frame in soup.find_all(['iframe', 'embed']):
        _add_unique(links.external, _absolute_http_url(frame.get('src'), base_url))
    return links


def is_file_link(url: str, base_url: str, extensions: frozenset[str]) -> bool:
    """Ссылка на файл: вложение Stepik или расширение из DOWNLOAD_EXTENSIONS; GitHub blob тоже файл."""
    parsed = urlparse(url)
    is_stepik_attachment = parsed.hostname == urlparse(base_url).hostname and STEPIK_ATTACHMENT_PATH in parsed.path
    return is_stepik_attachment or get_extension(url) in extensions


def to_direct_url(url: str) -> str:
    """github.com/<owner>/<repo>/blob/<ref>/<path> → raw.githubusercontent.com/...; остальные URL без изменений."""
    parsed = urlparse(url)
    match = GITHUB_FILE_PATH.match(parsed.path)
    if parsed.hostname != GITHUB_HOST or match is None:
        return url
    owner_and_repo = f'{match.group(1)}/{match.group(2)}'
    return f'https://raw.githubusercontent.com/{owner_and_repo}/{match.group(3)}/{match.group(4) or ""}'


def select_video(video: dict[str, Any], quality: str) -> tuple[str, int] | None:
    """Выбирает URL и качество видео по правилам 6.2; None — если прямых ссылок на файл нет."""
    variants = []
    for item in video.get('urls') or []:
        quality_text = str(item.get('quality') or '').lower().removesuffix('p')
        url = str(item.get('url') or '')
        is_file = get_extension(url) in VIDEO_FILE_EXTENSIONS
        if quality_text.isdigit() and is_file:
            variants.append((int(quality_text), url))
    if not variants:
        return None
    if quality == 'best':
        chosen = max(variants)
    elif quality == 'worst':
        chosen = min(variants)
    else:
        wanted = int(quality.lower().removesuffix('p'))
        lower_or_equal = [variant for variant in variants if variant[0] <= wanted]
        chosen = max(lower_or_equal) if lower_or_equal else min(variants)
    return chosen[1], chosen[0]


def is_protected_stream(video: dict[str, Any]) -> bool:
    """Видео отдаётся только потоком HLS/DASH — такое не загружается (раздел 18.1)."""
    extensions = {get_extension(str(item.get('url') or '')) for item in video.get('urls') or []}
    return bool(extensions & STREAM_EXTENSIONS) and not extensions & VIDEO_FILE_EXTENSIONS


def build_media_path(url: str, kind: str) -> str:
    """Путь файла в архиве: <папка>/<hash12>_<safe_name>.<ext> (раздел 5.2)."""
    file_name = unquote(PurePosixPath(urlparse(url).path).name)
    stem = PurePosixPath(file_name).stem
    extension = get_extension(url)
    suffix = f'.{extension}' if extension else ''
    return f'{KIND_FOLDERS[kind]}/{url_hash12(url)}_{safe_name(stem, 40)}{suffix}'


def build_video_tasks(step: dict[str, Any], quality: str) -> tuple[list[MediaTask], bool]:
    """Задачи для видео шага (файл и превью); второй элемент — видео доступно только потоком."""
    step_id = int(step['id'])
    video = (step.get('block') or {}).get('video') or {}
    tasks: list[MediaTask] = []
    selected = select_video(video, quality)
    if selected:
        url, chosen_quality = selected
        extension = get_extension(url) or 'mp4'
        path = f'videos/{step_id}_{chosen_quality}p.{extension}'
        tasks.append(MediaTask(url, path, KIND_VIDEO, [step_id], chosen_quality, None, video.get('duration')))
    thumbnail = video.get('thumbnail')
    if thumbnail:
        extension = get_extension(thumbnail) or 'jpg'
        tasks.append(MediaTask(thumbnail, f'videos/{step_id}_thumb.{extension}', KIND_THUMBNAIL, [step_id]))
    return tasks, selected is None and is_protected_stream(video)


def build_subtitle_tasks(step: dict[str, Any], base_url: str) -> list[MediaTask]:
    """Задачи для субтитров шага: videos/<step_id>_<lang>.<srt|vtt>.

    Формат элементов subtitle_files не подтверждён реальным ответом (docs/DECISIONS.md):
    принимается строка-URL или объект с url/file и language/lang.
    """
    step_id = int(step['id'])
    tasks = []
    for index, item in enumerate((step.get('block') or {}).get('subtitle_files') or [], start=1):
        is_text = isinstance(item, str)
        url = item if is_text else str(item.get('url') or item.get('file') or '')
        if not url:
            continue
        language = '' if is_text else str(item.get('language') or item.get('lang') or '')
        language = safe_name(language or f'sub{index}', 12)
        absolute_url = urljoin(f'{base_url}/', url)
        extension = get_extension(absolute_url) if get_extension(absolute_url) in SUBTITLE_EXTENSIONS else 'srt'
        path = f'videos/{step_id}_{language}.{extension}'
        tasks.append(MediaTask(absolute_url, path, KIND_SUBTITLE, [step_id], None, language))
    return tasks


def get_extension(url: str) -> str:
    """Расширение файла из пути URL (без точки, нижний регистр); '' — если его нет."""
    suffix = PurePosixPath(unquote(urlparse(url).path)).suffix.lower().lstrip('.')
    is_reasonable = suffix.isalnum() and len(suffix) <= MAX_EXTENSION_LENGTH
    return suffix if is_reasonable else ''


def _absolute_http_url(value: Any, base_url: str) -> str:
    text = ' '.join(value) if isinstance(value, list) else str(value or '')
    if not text or text.startswith(('data:', '#', 'mailto:', 'javascript:')):
        return ''
    if text.startswith('//'):
        text = f'https:{text}'
    absolute = urljoin(f'{base_url}/', text.strip())
    is_http = urlparse(absolute).scheme in ('http', 'https')
    if not is_http or is_local_network_url(absolute):
        return ''
    return absolute


def _add_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)
