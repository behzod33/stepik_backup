"""Загрузка медиафайлов: решение «качать или нет», оценка объёма, загрузка с докачкой (разделы 6.4, 6.5, 10.2 ТЗ)."""

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import StrEnum
from http import HTTPStatus
from pathlib import Path
from typing import Any

from tqdm import tqdm

import config
from api_client import ApiClient, ApiError, ForbiddenError, NotFoundError
from core.media_links import (
    IMAGE_EXTENSIONS,
    KIND_IMAGE,
    KIND_THUMBNAIL,
    KIND_VIDEO,
    VIDEO_FILE_EXTENSIONS,
    MediaTask,
    get_extension,
    to_direct_url,
)
from storage.manifest import (
    NEEDS_DOWNLOAD,
    FileRecord,
    FileStatus,
    Reason,
    get_file_status,
    now_iso,
    save_manifest,
    set_file_record,
    update_file_status,
)
from utils import is_interactive, normalize_url, replace_file, sha256_file

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024
BYTES_PER_MB = 1024 * 1024
BITS_PER_BYTE = 8
HTML_CONTENT_TYPE = 'text/html'
NO_ENCODING = frozenset(['', 'identity'])
# Эти файлы не бывают HTML: если сервер прислал страницу, самого файла по ссылке нет
BINARY_KINDS = frozenset([KIND_IMAGE, KIND_THUMBNAIL, KIND_VIDEO])
DOCUMENT_EXTENSIONS = frozenset(
    [
        'pdf',
        'zip',
        'rar',
        '7z',
        'tar',
        'gz',
        'xlsx',
        'xls',
        'docx',
        'doc',
        'pptx',
        'ppt',
        'odt',
        'ods',
        'mp3',
        'wav',
        'parquet',
    ],
)
BINARY_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_FILE_EXTENSIONS | DOCUMENT_EXTENSIONS
# оценка битрейта, Мбит/с, если размер видео узнать не удалось (раздел 6.5)
VIDEO_MBITS_BY_QUALITY = ((360, 0.6), (540, 1.0), (720, 2.0), (1080, 4.0))


class MediaAction(StrEnum):
    """Что сделать с файлом при синхронизации."""

    SKIP = 'skip'
    DOWNLOAD = 'download'
    RESUME = 'resume'
    SKIP_UNAVAILABLE = 'skip_unavailable'
    CHECK_REMOTE = 'check_remote'


@dataclass
class SizeEstimate:
    """Оценка объёма загрузки."""

    total_bytes: int = 0
    estimated_bytes: int = 0
    unknown_count: int = 0


@dataclass
class DownloadSummary:
    """Итог загрузки медиафайлов одного курса: problems — недоступные файлы, failures — ошибки загрузки."""

    downloaded: int = 0
    resumed: int = 0
    unavailable: int = 0
    errors: int = 0
    bytes_downloaded: int = 0
    kinds: dict[str, int] = field(default_factory=dict)
    problems: list[dict[str, Any]] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)


class SizeLimitError(Exception):
    """Файл больше лимита MAX_MEDIA_MB / MAX_VIDEO_MB."""


class IncompleteError(Exception):
    """Размер файла не совпал с обещанным; .part остаётся для докачки."""


class WebPageError(Exception):
    """По ссылке на файл сервер отдал веб-страницу."""


def decide_action(task: MediaTask, record: FileRecord | None, course_dir: Path, is_forced: bool) -> MediaAction:
    """Решение по разделу 10.2 без сетевых запросов (кроме CHECK_REMOTE — его выполняет вызывающий)."""
    if is_forced:
        return MediaAction.DOWNLOAD
    path = course_dir / task.relative_path
    if record is None:
        return MediaAction.SKIP if path.is_file() else MediaAction.DOWNLOAD
    status = get_file_status(record)
    if status == FileStatus.UNAVAILABLE:
        return MediaAction.SKIP_UNAVAILABLE
    if path.with_name(f'{path.name}.part').is_file():
        return MediaAction.RESUME
    is_present = path.is_file() and path.stat().st_size == record.get('size')
    if not is_present or status in NEEDS_DOWNLOAD:
        return MediaAction.DOWNLOAD
    is_same_source = record.get('normalized_url') == normalize_url(task.url)
    return MediaAction.SKIP if is_same_source else MediaAction.DOWNLOAD


def is_remote_changed(client: ApiClient, task: MediaTask, record: FileRecord) -> bool:
    """Файл изменённого шага: сравнение размера, ETag и Last-Modified с сервера с манифестом."""
    try:
        remote = client.probe_size(to_direct_url(task.url))
    except ApiError:
        return False
    is_size_changed = remote['size'] is not None and remote['size'] != record.get('size')
    is_etag_changed = bool(remote['etag'] and record.get('etag') and remote['etag'] != record.get('etag'))
    is_modified = bool(
        remote['last_modified']
        and record.get('last_modified')
        and remote['last_modified'] != record.get('last_modified'),
    )
    return is_size_changed or is_etag_changed or is_modified


def estimate_size(client: ApiClient, tasks: list[MediaTask]) -> SizeEstimate:
    """Объём файлов, которые будут загружены: размер с сервера или оценка по битрейту для видео."""
    estimate = SizeEstimate()
    with ThreadPoolExecutor(max_workers=config.DOWNLOAD_WORKERS) as pool:
        sizes = list(pool.map(lambda task: _probe_or_none(client, task), tasks))
    for task, size in zip(tasks, sizes, strict=True):
        if size is not None:
            estimate.total_bytes += size
            continue
        guessed = _guess_video_bytes(task)
        if guessed:
            estimate.total_bytes += guessed
            estimate.estimated_bytes += guessed
        else:
            estimate.unknown_count += 1
    return estimate


def download_tasks(
    client: ApiClient, tasks: list[MediaTask], course_dir: Path, manifest: dict[str, Any]
) -> DownloadSummary:
    """Загружает файлы параллельно (DOWNLOAD_WORKERS); манифест сохраняется после каждого файла."""
    summary = DownloadSummary()
    if not tasks:
        return summary
    progress_bar = tqdm(total=len(tasks), unit='файл', desc='  медиа', leave=False, disable=not is_interactive())
    with ThreadPoolExecutor(max_workers=config.DOWNLOAD_WORKERS) as pool:
        for task, outcome in zip(
            tasks, pool.map(lambda task: _download_safely(client, task, course_dir), tasks), strict=True
        ):
            _apply_outcome(task, outcome, manifest, summary)
            save_manifest(course_dir, manifest)
            progress_bar.update(1)
    progress_bar.close()
    return summary


def download_file(client: ApiClient, task: MediaTask, course_dir: Path) -> FileRecord:
    """Загружает один файл в <имя>.part с докачкой и атомарно переносит на место (раздел 6.4)."""
    target = course_dir / task.relative_path
    part_path = target.with_name(f'{target.name}.part')
    offset = part_path.stat().st_size if part_path.is_file() else 0
    response = _open_file(client, task, offset)
    try:
        if _is_web_page(response, task):
            raise WebPageError('по ссылке открывается веб-страница, а не файл')
        expected_size, is_append = _read_expected_size(response, offset, task)
        part_path.parent.mkdir(parents=True, exist_ok=True)
        with part_path.open('ab' if is_append else 'wb') as file:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                file.write(chunk)
            file.flush()
            os.fsync(file.fileno())
    finally:
        response.close()
    actual_size = part_path.stat().st_size
    if expected_size is not None and actual_size != expected_size:
        raise IncompleteError(f'получено {actual_size} из {expected_size} байт')
    record = _build_record(task, part_path, response.headers)
    replace_file(part_path, target)
    return record


def _open_file(client: ApiClient, task: MediaTask, offset: int) -> Any:
    """Открывает файл с докачкой; если продолжить .part нельзя, запрашивает файл целиком."""
    url = to_direct_url(task.url)
    if not offset:
        return client.open_download(url)
    response = client.open_download(url, {'Range': f'bytes={offset}-'})
    # 416 — .part не меньше файла, а в теле ответа текст ошибки; сжатую часть нельзя дописать к обычной
    is_range_wrong = response.status_code == HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE
    is_encoded_part = response.status_code == HTTPStatus.PARTIAL_CONTENT and _is_encoded(response)
    if not is_range_wrong and not is_encoded_part:
        return response
    response.close()
    return client.open_download(url)


def _is_encoded(response: Any) -> bool:
    """True, если сервер сжал ответ, хотя файл запрошен без сжатия."""
    return response.headers.get('Content-Encoding', '').strip().lower() not in NO_ENCODING


def _is_web_page(response: Any, task: MediaTask) -> bool:
    """True, если вместо картинки, видео или документа пришла веб-страница."""
    is_html = response.headers.get('Content-Type', '').strip().lower().startswith(HTML_CONTENT_TYPE)
    is_binary = task.kind in BINARY_KINDS or get_extension(task.url) in BINARY_EXTENSIONS
    return is_html and is_binary


def _read_expected_size(response: Any, offset: int, task: MediaTask) -> tuple[int | None, bool]:
    # ответ 200 на запрос с Range значит, что сервер не умеет докачку — загружаем заново
    is_append = response.status_code == HTTPStatus.PARTIAL_CONTENT and offset > 0
    if is_append:
        total = response.headers.get('Content-Range', '').rsplit('/', 1)[-1]
        expected = int(total) if total.isdigit() else None
    else:
        length = response.headers.get('Content-Length', '')
        expected = int(length) if length.isdigit() else None
    limit_mb = config.MAX_VIDEO_MB if task.kind == KIND_VIDEO else config.MAX_MEDIA_MB
    is_too_big = bool(limit_mb) and expected is not None and expected > limit_mb * BYTES_PER_MB
    if is_too_big:
        raise SizeLimitError(f'{(expected or 0) // BYTES_PER_MB} МБ больше лимита {limit_mb} МБ')
    # requests распаковывает сжатый ответ, поэтому размер файла не равен Content-Length
    return (None if _is_encoded(response) else expected), is_append


def _build_record(task: MediaTask, part_path: Path, headers: Any) -> FileRecord:
    record: FileRecord = {
        'kind': task.kind,
        'step_ids': list(task.step_ids),
        'source_url': task.url,
        'normalized_url': normalize_url(task.url),
        'size': part_path.stat().st_size,
        'sha256': sha256_file(part_path),
        'etag': headers.get('ETag'),
        'last_modified': headers.get('Last-Modified'),
        'quality': task.quality,
        'is_current': True,
        'downloaded_at': now_iso(),
        'verified_at': None,
        'status': str(FileStatus.DOWNLOADED),
        'reason': None,
    }
    if task.language:
        record['language'] = task.language
    return record


def _download_safely(client: ApiClient, task: MediaTask, course_dir: Path) -> FileRecord | Exception:
    try:
        return download_file(client, task, course_dir)
    except (SizeLimitError, WebPageError, ApiError, IncompleteError, OSError) as error:
        return error


def _apply_outcome(
    task: MediaTask, outcome: FileRecord | Exception, manifest: dict[str, Any], summary: DownloadSummary
) -> None:
    if not isinstance(outcome, Exception):
        was_partial = get_file_status(manifest['files'].get(task.relative_path, {})) == FileStatus.PARTIAL
        set_file_record(manifest, task.relative_path, outcome)
        summary.resumed += int(was_partial)
        summary.downloaded += 1
        summary.bytes_downloaded += int(outcome.get('size') or 0)
        summary.kinds[task.kind] = summary.kinds.get(task.kind, 0) + 1
        return
    reason = _reason_for(outcome)
    status = FileStatus.PARTIAL if isinstance(outcome, IncompleteError) else FileStatus.UNAVAILABLE
    if reason is None:
        status = FileStatus.PARTIAL if isinstance(outcome, (ApiError, OSError)) else status
    update_file_status(manifest, task.relative_path, status, reason or Reason.ERROR)
    _remember_source(manifest, task)
    if status == FileStatus.UNAVAILABLE:
        summary.unavailable += 1
        summary.problems.append({'url': task.url, 'step_ids': task.step_ids, 'reason': str(reason or Reason.ERROR)})
    else:
        summary.errors += 1
        summary.failures.append({'object': task.relative_path, 'message': _describe_error(outcome)})
    logger.warning('Файл не загружен (%s): %s — %s', reason or 'ошибка', task.relative_path, outcome)


def _describe_error(error: Exception) -> str:
    """Текст ошибки для отчёта. В сетевых ошибках бывает полный URL с подписью, поэтому берётся только их название."""
    has_safe_text = isinstance(error, (ApiError, IncompleteError))
    return str(error) if has_safe_text else f'сбой сети или диска ({error.__class__.__name__})'


def _reason_for(error: Exception) -> Reason | None:
    if isinstance(error, SizeLimitError):
        return Reason.SIZE_LIMIT
    if isinstance(error, ForbiddenError):
        return Reason.FORBIDDEN
    if isinstance(error, NotFoundError):
        return Reason.NOT_FOUND
    if isinstance(error, WebPageError):
        return Reason.EXTERNAL
    return None


def _remember_source(manifest: dict[str, Any], task: MediaTask) -> None:
    record = manifest['files'][task.relative_path]
    record.setdefault('kind', task.kind)
    record.setdefault('step_ids', list(task.step_ids))
    record['source_url'] = task.url
    record['normalized_url'] = normalize_url(task.url)


def _probe_or_none(client: ApiClient, task: MediaTask) -> int | None:
    try:
        size = client.probe_size(to_direct_url(task.url))['size']
    except ApiError:
        return None
    return int(size) if size is not None else None


def _guess_video_bytes(task: MediaTask) -> int:
    if task.kind != KIND_VIDEO or not task.duration:
        return 0
    mbits = VIDEO_MBITS_BY_QUALITY[-1][1]
    for max_quality, quality_mbits in VIDEO_MBITS_BY_QUALITY:
        if (task.quality or 0) <= max_quality:
            mbits = quality_mbits
            break
    return int(float(task.duration) * mbits * BYTES_PER_MB / BITS_PER_BYTE)
