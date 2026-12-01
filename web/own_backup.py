"""Резервные копии своих курсов (раздел 12.1 ТЗ).

Тексты и задания сохраняются в ZIP, хранится несколько последних архивов. Картинки, видео и вложения копируются
один раз: загруженный файл не меняется, а его копия в каждом архиве быстро заняла бы весь диск.
"""

import logging
import re
import shutil
import time
import zipfile
import zlib
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from config import DISK_RESERVE_GB
from utils import relative_posix, replace_file, write_bytes_atomic
from web.authoring import WRITE_LOCK

logger = logging.getLogger(__name__)

ARCHIVE_PREFIX = 'my_courses_'
ARCHIVE_NAME_PATTERN = re.compile(r'^my_courses_\d{8}-\d{6}-\d{6}\.zip$')
ARCHIVE_TIME_FORMAT = '%Y%m%d-%H%M%S-%f'
MEDIA_BACKUP_FOLDER = 'my_courses_media'
TEXT_SUFFIX = '.json'
PART_SUFFIX = '.part'
SKIPPED_SUFFIXES = frozenset(['.part', '.tmp'])
EDIT_INTERVAL_SECONDS = 30 * 60
BYTES_PER_GB = 1024**3


def backup_own_courses(own_courses_dir: Path, backups_dir: Path, keep: int) -> Path | None:
    """Копирует новые медиафайлы и сохраняет ZIP, если тексты изменились.

    Возвращает путь нового архива или None, если изменений нет. Пустая папка не копируется, поэтому случайное
    удаление своих курсов не вытеснит прежние архивы.
    """
    if not own_courses_dir.is_dir():
        return None
    _copy_new_media(own_courses_dir, backups_dir / MEDIA_BACKUP_FOLDER)
    # во время чтения редактор не должен менять файлы: шаги и оглавление в архиве должны совпадать
    with WRITE_LOCK:
        texts = {
            relative_posix(path, own_courses_dir): path.read_bytes()
            for path in sorted(own_courses_dir.rglob(f'*{TEXT_SUFFIX}'))
        }
    archives = _list_archives(backups_dir)
    is_unchanged = bool(archives) and _read_checksums(archives[-1]) == _build_checksums(texts)
    if not texts or is_unchanged:
        return None
    target = backups_dir / f'{ARCHIVE_PREFIX}{datetime.now(UTC).strftime(ARCHIVE_TIME_FORMAT)}.zip'
    write_bytes_atomic(target, _build_zip(texts))
    _rotate_archives(backups_dir, keep)
    return target


def backup_after_edit(own_courses_dir: Path, backups_dir: Path, keep: int) -> None:
    """Копия после правки, не чаще раза в 30 минут; ошибка копии не мешает редактору."""
    archives = _list_archives(backups_dir)
    is_recent = bool(archives) and time.time() - archives[-1].stat().st_mtime < EDIT_INTERVAL_SECONDS
    if is_recent:
        return
    try:
        backup_own_courses(own_courses_dir, backups_dir, keep)
    except OSError as error:
        logger.warning('Копия своих курсов не создана: %s', error)


def _copy_new_media(own_courses_dir: Path, media_dir: Path) -> None:
    """Копирует медиафайлы, которых ещё нет в копии или размер которых отличается."""
    for source in sorted(own_courses_dir.rglob('*')):
        is_media = source.is_file() and source.suffix not in {TEXT_SUFFIX, *SKIPPED_SUFFIXES}
        target = media_dir / source.relative_to(own_courses_dir)
        if not is_media or _has_same_size(source, target):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        free_bytes = shutil.disk_usage(target.parent).free - DISK_RESERVE_GB * BYTES_PER_GB
        if source.stat().st_size > free_bytes:
            logger.warning('Нет места для копии файла %s, он пропущен', source.name)
            continue
        part_path = target.with_name(target.name + PART_SUFFIX)
        shutil.copy2(source, part_path)
        replace_file(part_path, target)


def _has_same_size(source: Path, target: Path) -> bool:
    return target.is_file() and target.stat().st_size == source.stat().st_size


def _build_zip(texts: dict[str, bytes]) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in texts.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _build_checksums(texts: dict[str, bytes]) -> dict[str, int]:
    return {name: zlib.crc32(data) for name, data in texts.items()}


def _read_checksums(archive_path: Path) -> dict[str, int]:
    """Контрольные суммы файлов архива; у повреждённого архива — пустой словарь, тогда создаётся новый."""
    try:
        with zipfile.ZipFile(archive_path) as archive:
            return {item.filename: item.CRC for item in archive.infolist()}
    except zipfile.BadZipFile:
        logger.warning('Архив %s повреждён', archive_path.name)
        return {}


def _list_archives(backups_dir: Path) -> list[Path]:
    """Архивы от старых к новым: время записано в имени."""
    if not backups_dir.is_dir():
        return []
    return sorted(path for path in backups_dir.iterdir() if ARCHIVE_NAME_PATTERN.match(path.name))


def _rotate_archives(backups_dir: Path, keep: int) -> None:
    """Удаляет старые архивы сверх keep (разрешено разделом 18, п. 4); копии медиафайлов не удаляются."""
    archives = _list_archives(backups_dir)
    for old_archive in archives[: max(len(archives) - keep, 0)]:
        old_archive.unlink()
        logger.info('Удалён старый архив своих курсов %s', old_archive.name)
