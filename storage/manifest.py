"""Манифест курса: какие шаги и файлы сохранены, их размеры, хэши и статусы (раздел 10 ТЗ)."""

import threading
import time
from enum import StrEnum
from pathlib import Path
from typing import Any, TypedDict

from utils import read_json, write_json_atomic

MANIFEST_NAME = 'manifest.json'
MANIFEST_VERSION = 1
README_NAME = 'README.md'
# Только эти файлы создаёт backup --plan-only
PLAN_FILES = frozenset(['syllabus.json', README_NAME])

# Запись манифеста выполняется под одной блокировкой: файлы загружаются в нескольких потоках (раздел 10.5)
_WRITE_LOCK = threading.Lock()


class FileStatus(StrEnum):
    """Статус файла или шага в манифесте (раздел 10.4)."""

    DOWNLOADED = 'downloaded'
    PARTIAL = 'partial'
    OUTDATED = 'outdated'
    MISSING = 'missing'
    CORRUPTED = 'corrupted'
    UNAVAILABLE = 'unavailable'
    REMOVED_UPSTREAM = 'removed_upstream'


class Reason(StrEnum):
    """Причина статуса unavailable (раздел 10.4)."""

    FORBIDDEN = 'forbidden'
    NOT_FOUND = 'not_found'
    CLOSED_STEP = 'closed_step'
    PROTECTED_STREAM = 'protected_stream'
    SIZE_LIMIT = 'size_limit'
    EXTERNAL = 'external'
    ERROR = 'error'


NEEDS_DOWNLOAD = frozenset(
    [FileStatus.PARTIAL, FileStatus.OUTDATED, FileStatus.MISSING, FileStatus.CORRUPTED],
)


class StepRecord(TypedDict, total=False):
    """Запись о шаге в манифесте."""

    lesson_id: int
    position: int
    type: str
    update_date: str | None
    json_file: str
    status: str
    reason: str | None
    progress_id: str | None
    progress_snapshot: dict[str, Any]
    submissions_saved: bool


class FileRecord(TypedDict, total=False):
    """Запись о медиафайле в манифесте."""

    kind: str
    step_ids: list[int]
    source_url: str
    normalized_url: str
    size: int
    sha256: str
    etag: str | None
    last_modified: str | None
    quality: int | None
    language: str | None
    is_current: bool
    downloaded_at: str | None
    verified_at: str | None
    status: str
    reason: str | None


def now_iso() -> str:
    """Текущее время UTC в формате ISO 8601."""
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def new_manifest(course_id: int) -> dict[str, Any]:
    """Пустой манифест курса."""
    return {
        'manifest_version': MANIFEST_VERSION,
        'export_version': 0,
        'course_id': course_id,
        'course_update_date': None,
        'last_sync': None,
        'last_verify': None,
        'options': {},
        'steps': {},
        'files': {},
    }


def load_manifest(course_dir: Path) -> dict[str, Any] | None:
    """Читает manifest.json; None — если файла нет или он повреждён."""
    data = read_json(course_dir / MANIFEST_NAME, default=None)
    is_valid = isinstance(data, dict) and isinstance(data.get('files'), dict) and isinstance(data.get('steps'), dict)
    if not is_valid:
        return None
    return data


def is_plan_only_dir(course_dir: Path) -> bool:
    """В папке только план курса (backup --plan-only), а не копия."""
    if not course_dir.is_dir():
        return False
    names = {path.name for path in course_dir.iterdir()}
    return bool(names) and names <= PLAN_FILES


def save_manifest(course_dir: Path, manifest: dict[str, Any]) -> None:
    """Атомарно записывает манифест (под общей блокировкой)."""
    with _WRITE_LOCK:
        write_json_atomic(course_dir / MANIFEST_NAME, manifest)


def set_file_record(manifest: dict[str, Any], relative_path: str, record: FileRecord) -> None:
    """Добавляет или заменяет запись о файле (под общей блокировкой)."""
    with _WRITE_LOCK:
        manifest['files'][relative_path] = record


def update_file_status(
    manifest: dict[str, Any],
    relative_path: str,
    status: FileStatus,
    reason: Reason | None = None,
) -> None:
    """Меняет статус записи о файле (создаёт запись, если её не было)."""
    with _WRITE_LOCK:
        record = manifest['files'].setdefault(relative_path, {})
        record['status'] = str(status)
        record['reason'] = str(reason) if reason else None


def get_file_status(record: FileRecord) -> str:
    """Статус записи; у записей без статуса — downloaded."""
    return record.get('status') or FileStatus.DOWNLOADED


def count_file_statuses(manifest: dict[str, Any], course_dir: Path) -> dict[str, int]:
    """Количество файлов по статусам; отсутствие файла на диске учитывается как missing."""
    counts = {str(status): 0 for status in FileStatus}
    for relative_path, record in manifest['files'].items():
        status = get_file_status(record)
        is_lost = status == FileStatus.DOWNLOADED and not (course_dir / relative_path).is_file()
        if is_lost:
            status = FileStatus.MISSING
        counts[status] = counts.get(status, 0) + 1
    return counts


def find_current_file(manifest: dict[str, Any], step_id: int, kind: str) -> str | None:
    """Путь текущего файла нужного вида (video, thumbnail …) для шага; None — если нет."""
    for relative_path, record in manifest['files'].items():
        is_match = record.get('kind') == kind and step_id in record.get('step_ids', [])
        is_usable = record.get('is_current', True) and get_file_status(record) == FileStatus.DOWNLOADED
        if is_match and is_usable:
            return relative_path
    return None


def build_url_map(manifest: dict[str, Any]) -> dict[str, str]:
    """Нормализованный URL → путь загруженного файла (для замены ссылок на локальные)."""
    url_map: dict[str, str] = {}
    for relative_path, record in manifest['files'].items():
        is_downloaded = get_file_status(record) == FileStatus.DOWNLOADED
        if is_downloaded and record.get('normalized_url'):
            url_map[record['normalized_url']] = relative_path
    return url_map
