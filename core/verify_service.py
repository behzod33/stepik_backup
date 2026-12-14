"""Проверка целостности архива, точечная перезагрузка и восстановление манифеста (разделы 10.6, 13.3 ТЗ)."""

import logging
import os
import time
from pathlib import Path
from typing import Any

import config
from api_client import ApiClient
from core.media_links import (
    IMAGE_EXTENSIONS,
    KIND_ATTACHMENT,
    KIND_IMAGE,
    KIND_SUBTITLE,
    KIND_THUMBNAIL,
    KIND_VIDEO,
    MediaTask,
    build_media_path,
    build_subtitle_tasks,
    find_step_links,
    get_extension,
)
from core.media_service import DownloadSummary, download_tasks
from storage.manifest import (
    MANIFEST_NAME,
    FileRecord,
    FileStatus,
    get_file_status,
    is_plan_only_dir,
    load_manifest,
    new_manifest,
    now_iso,
    save_manifest,
    set_file_record,
    update_file_status,
)
from utils import normalize_url, read_json, relative_posix, sha256_file

logger = logging.getLogger(__name__)

MEDIA_FOLDERS = ('images', 'attachments', 'videos')
FIXABLE_STATUSES = frozenset([FileStatus.MISSING, FileStatus.CORRUPTED, FileStatus.PARTIAL])


def load_or_rebuild_manifest(course_dir: Path, course_id: int, is_dry_run: bool) -> dict[str, Any]:
    """Манифест курса; если его нет или он повреждён, а файлы на диске есть — восстанавливается (10.6)."""
    manifest = load_manifest(course_dir)
    if manifest is not None:
        return manifest
    has_files = course_dir.is_dir() and any(path.name != MANIFEST_NAME for path in course_dir.iterdir())
    if not has_files or is_plan_only_dir(course_dir):
        return new_manifest(course_id)
    logger.warning('Манифест курса %s отсутствует или повреждён — восстанавливается по файлам', course_id)
    rebuilt = rebuild_manifest(course_dir, course_id)
    if not is_dry_run:
        _keep_broken_manifest(course_dir)
        save_manifest(course_dir, rebuilt)
    return rebuilt


def rebuild_manifest(course_dir: Path, course_id: int) -> dict[str, Any]:
    """Новый манифест по файлам на диске: шаги из step_*.json, медиафайлы по ссылкам в шагах (без сети)."""
    manifest = new_manifest(course_id)
    known_sources = _collect_known_sources(course_dir, manifest)
    for folder in MEDIA_FOLDERS:
        for path in sorted((course_dir / folder).glob('*')):
            is_media = path.is_file() and path.suffix not in ('.part', '.tmp')
            if is_media:
                relative_path = relative_posix(path, course_dir)
                source = known_sources.get(relative_path, {})
                set_file_record(manifest, relative_path, _record_from_disk(path, source))
    return manifest


def adopt_existing_file(manifest: dict[str, Any], course_dir: Path, task: MediaTask) -> None:
    """Готовый файл без записи в манифесте (например, после восстановления) — записывается без загрузки."""
    if task.relative_path in manifest['files']:
        return
    path = course_dir / task.relative_path
    if not path.is_file():
        return
    source = {'url': task.url, 'kind': task.kind, 'step_ids': task.step_ids, 'quality': task.quality}
    set_file_record(manifest, task.relative_path, _record_from_disk(path, source))


def verify_course(course_dir: Path) -> dict[str, list[str]]:
    """Полная проверка файлов манифеста: наличие, размер, SHA-256; статусы обновляются."""
    manifest = load_manifest(course_dir)
    if manifest is None:
        return {'ok': [], 'missing': [], 'corrupted': [], 'partial': [], 'no_manifest': [course_dir.name]}
    result: dict[str, list[str]] = {'ok': [], 'missing': [], 'corrupted': [], 'partial': []}
    for relative_path, record in manifest['files'].items():
        status = _check_file(course_dir, relative_path, record)
        if status is None:
            continue
        update_file_status(manifest, relative_path, status)
        record['verified_at'] = now_iso()
        result[str(status) if status != FileStatus.DOWNLOADED else 'ok'].append(relative_path)
    manifest['last_verify'] = now_iso()
    save_manifest(course_dir, manifest)
    return result


def fix_course(client: ApiClient, course_dir: Path) -> DownloadSummary:
    """Загружает только файлы со статусами missing, corrupted, partial по их исходным URL."""
    manifest = load_manifest(course_dir)
    if manifest is None:
        return DownloadSummary()
    tasks = []
    for relative_path, record in manifest['files'].items():
        is_fixable = get_file_status(record) in FIXABLE_STATUSES and record.get('source_url')
        if is_fixable:
            _move_aside_corrupted(course_dir, relative_path, record)
            tasks.append(_task_from_record(relative_path, record))
    summary = download_tasks(client, tasks, course_dir, manifest)
    save_manifest(course_dir, manifest)
    return summary


def _check_file(course_dir: Path, relative_path: str, record: FileRecord) -> FileStatus | None:
    status = get_file_status(record)
    if status in (FileStatus.UNAVAILABLE, FileStatus.REMOVED_UPSTREAM):
        return None
    path = course_dir / relative_path
    if path.with_name(f'{path.name}.part').is_file() and not path.is_file():
        return FileStatus.PARTIAL
    if not path.is_file():
        return FileStatus.MISSING
    is_intact = path.stat().st_size == record.get('size') and sha256_file(path) == record.get('sha256')
    return FileStatus.DOWNLOADED if is_intact else FileStatus.CORRUPTED


def _move_aside_corrupted(course_dir: Path, relative_path: str, record: FileRecord) -> None:
    # повреждённый файл не удаляется (раздел 18), а сохраняется рядом с суффиксом .bak
    path = course_dir / relative_path
    if get_file_status(record) == FileStatus.CORRUPTED and path.is_file():
        os.replace(path, path.with_name(f'{path.name}.corrupted-{time.strftime("%Y%m%d-%H%M%S")}.bak'))


def _task_from_record(relative_path: str, record: FileRecord) -> MediaTask:
    return MediaTask(
        url=str(record.get('source_url')),
        relative_path=relative_path,
        kind=str(record.get('kind') or KIND_ATTACHMENT),
        step_ids=list(record.get('step_ids') or []),
        quality=record.get('quality'),
        language=record.get('language'),
    )


def _keep_broken_manifest(course_dir: Path) -> None:
    broken = course_dir / MANIFEST_NAME
    if broken.is_file():
        os.replace(broken, course_dir / f'{MANIFEST_NAME}.broken-{time.strftime("%Y%m%d-%H%M%S")}')


def _collect_known_sources(course_dir: Path, manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Шаги из step_*.json в манифест; возвращает путь файла → источник (URL, вид, шаги) по ссылкам шагов."""
    sources: dict[str, dict[str, Any]] = {}
    course = read_json(course_dir / 'course.json', default={}) or {}
    if course.get('cover'):
        cover_path = build_media_path(str(course['cover']), KIND_IMAGE)
        sources[cover_path] = {'url': course['cover'], 'kind': KIND_IMAGE, 'step_ids': []}
    for json_path in sorted(course_dir.glob('lessons/*/steps/step_*.json')):
        if json_path.name.endswith('.progress.json'):
            continue
        step = read_json(json_path, default=None)
        if isinstance(step, dict) and step.get('id'):
            _register_step(manifest, course_dir, json_path, step)
            sources.update(_step_sources(step))
    return sources


def _register_step(manifest: dict[str, Any], course_dir: Path, json_path: Path, step: dict[str, Any]) -> None:
    block = step.get('block')
    manifest['steps'][str(step['id'])] = {
        'lesson_id': step.get('lesson'),
        'position': step.get('position'),
        'type': block.get('name') if block else None,
        'update_date': step.get('update_date'),
        'json_file': relative_posix(json_path, course_dir),
        'status': str(FileStatus.DOWNLOADED if block else FileStatus.UNAVAILABLE),
        'progress_id': step.get('progress'),
        'progress_snapshot': {},
    }


def _step_sources(step: dict[str, Any]) -> dict[str, dict[str, Any]]:
    step_id = int(step['id'])
    block = step.get('block') or {}
    sources: dict[str, dict[str, Any]] = {}
    links = find_step_links(block.get('text'), config.STEPIK_API_BASE, config.DOWNLOAD_EXTENSIONS)
    for url in links.images + links.files:
        kind = KIND_IMAGE if get_extension(url) in IMAGE_EXTENSIONS else KIND_ATTACHMENT
        sources[build_media_path(url, kind)] = {'url': url, 'kind': kind, 'step_ids': [step_id]}
    video = block.get('video') or {}
    for item in video.get('urls') or []:
        quality = str(item.get('quality') or '').removesuffix('p')
        extension = get_extension(str(item.get('url') or '')) or 'mp4'
        path = f'videos/{step_id}_{quality}p.{extension}'
        source = {'url': item.get('url'), 'kind': KIND_VIDEO, 'step_ids': [step_id]}
        sources[path] = {**source, 'quality': int(quality) if quality.isdigit() else None}
    if video.get('thumbnail'):
        extension = get_extension(str(video['thumbnail'])) or 'jpg'
        sources[f'videos/{step_id}_thumb.{extension}'] = {
            'url': video['thumbnail'],
            'kind': KIND_THUMBNAIL,
            'step_ids': [step_id],
        }
    for task in build_subtitle_tasks(step, config.STEPIK_API_BASE):
        sources[task.relative_path] = {
            'url': task.url,
            'kind': KIND_SUBTITLE,
            'step_ids': [step_id],
            'language': task.language,
        }
    return sources


def _record_from_disk(path: Path, source: dict[str, Any]) -> FileRecord:
    url = str(source.get('url') or '')
    record: FileRecord = {
        'kind': str(source.get('kind') or KIND_ATTACHMENT),
        'step_ids': list(source.get('step_ids') or []),
        'source_url': url,
        'normalized_url': normalize_url(url) if url else '',
        'size': path.stat().st_size,
        'sha256': sha256_file(path),
        'etag': None,
        'last_modified': None,
        'quality': source.get('quality'),
        'language': source.get('language'),
        'is_current': True,
        'downloaded_at': None,
        'verified_at': now_iso(),
        'status': str(FileStatus.DOWNLOADED),
        'reason': None,
    }
    return record
