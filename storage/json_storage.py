"""Запись файлов архива: только при изменении содержимого, атомарно; история изменённых шагов."""

import shutil
from pathlib import Path
from typing import Any

from utils import sha256_bytes, sha256_file, to_json_text, write_bytes_atomic

HISTORY_DIR = 'history'


def save_bytes_if_changed(path: Path, data: bytes) -> bool:
    """Записывает файл, только если его нет или содержимое отличается; True — файл записан."""
    is_same = path.is_file() and path.stat().st_size == len(data) and sha256_file(path) == sha256_bytes(data)
    if is_same:
        return False
    write_bytes_atomic(path, data)
    return True


def save_text_if_changed(path: Path, text: str) -> bool:
    """Текст в UTF-8 с переводами строк '\\n'; True — файл записан."""
    return save_bytes_if_changed(path, text.replace('\r\n', '\n').encode('utf-8'))


def save_json_if_changed(path: Path, data: Any) -> bool:
    """JSON со стабильным форматированием; True — файл записан."""
    return save_text_if_changed(path, to_json_text(data))


def save_step_history(course_dir: Path, step_id: int, update_date: str | None, json_path: Path) -> Path | None:
    """Копирует прежнюю версию JSON шага в history/<step_id>/<update_date>.json перед перезаписью."""
    if not json_path.is_file():
        return None
    # двоеточия недопустимы в именах файлов Windows
    version_name = (update_date or 'unknown').replace(':', '-')
    target = course_dir / HISTORY_DIR / str(step_id) / f'{version_name}.json'
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(json_path, target)
    return target
