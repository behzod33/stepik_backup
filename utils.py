"""Общие функции: безопасные имена, нормализация URL, атомарная запись, хэши, логирование, вывод в консоль."""

import hashlib
import ipaddress
import json
import logging
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

T = TypeVar('T')

LOG_FILE_NAME = 'stepik_backup.log'
LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_BACKUP_COUNT = 5
LOG_FORMAT = '%(asctime)s %(levelname)s %(name)s: %(message)s'
HASH_CHUNK_SIZE = 1024 * 1024
SAFE_NAME_MAX_LEN = 40
MASK = '***'
REPLACE_ATTEMPTS = 5
REPLACE_PAUSE_SECONDS = 0.1

TRANSLIT = {
    'а': 'a',
    'б': 'b',
    'в': 'v',
    'г': 'g',
    'д': 'd',
    'е': 'e',
    'ё': 'e',
    'ж': 'zh',
    'з': 'z',
    'и': 'i',
    'й': 'y',
    'к': 'k',
    'л': 'l',
    'м': 'm',
    'н': 'n',
    'о': 'o',
    'п': 'p',
    'р': 'r',
    'с': 's',
    'т': 't',
    'у': 'u',
    'ф': 'f',
    'х': 'h',
    'ц': 'ts',
    'ч': 'ch',
    'ш': 'sh',
    'щ': 'sch',
    'ъ': '',
    'ы': 'y',
    'ь': '',
    'э': 'e',
    'ю': 'yu',
    'я': 'ya',
    'қ': 'q',
    'ғ': 'g',
    'ҳ': 'h',
    'ӯ': 'u',
    'ӣ': 'i',
    'ҷ': 'j',
    'ў': 'u',
}
WINDOWS_RESERVED_NAMES = frozenset(
    ['con', 'prn', 'aux', 'nul']
    + [f'com{number}' for number in range(1, 10)]
    + [f'lpt{number}' for number in range(1, 10)]
)
SIGNATURE_PARAMS = frozenset(['expires', 'signature', 'token', 'policy', 'key-pair-id'])
SECRET_KEYS = ('access_token', 'refresh_token', 'client_secret', 'code', 'state', 'password')


def safe_name(text: str, max_len: int = SAFE_NAME_MAX_LEN) -> str:
    """Делает из текста имя файла или папки, допустимое в Windows, Linux и macOS.

    Кириллица транслитерируется, остаются только [a-z0-9-_], повторы '-' схлопываются,
    зарезервированные имена Windows получают суффикс '-x', пустой результат — 'untitled'.
    """
    lowered = (text or '').lower()
    transliterated = ''.join(TRANSLIT.get(char, char) for char in lowered)
    cleaned = re.sub(r'[^a-z0-9_]+', '-', transliterated)
    cleaned = re.sub(r'-{2,}', '-', cleaned).strip('-_')
    shortened = cleaned[:max_len].strip('-_')
    if not shortened:
        return 'untitled'
    if shortened in WINDOWS_RESERVED_NAMES:
        return f'{shortened}-x'
    return shortened


def normalize_url(url: str) -> str:
    """Приводит URL к виду для сравнения (раздел 6.3 ТЗ).

    Схема и хост — в нижнем регистре, без фрагмента и без параметров подписи CDN.
    """
    parsed = urlparse(url.strip())
    kept_params = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        is_signature = key.lower() in SIGNATURE_PARAMS or key.lower().startswith('x-amz-')
        if not is_signature:
            kept_params.append((key, value))
    normalized = parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        query=urlencode(kept_params),
        fragment='',
    )
    return urlunparse(normalized)


def url_hash12(url: str) -> str:
    """Первые 12 символов SHA-256 от нормализованного URL — префикс имени медиафайла."""
    return hashlib.sha256(normalize_url(url).encode('utf-8')).hexdigest()[:12]


def is_local_network_url(url: str) -> bool:
    """True, если URL ведёт на localhost или в частную сеть — такие ссылки не загружаются."""
    host = (urlparse(url).hostname or '').lower()
    if host in ('localhost', ''):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def sha256_file(path: Path) -> str:
    """SHA-256 содержимого файла (читается блоками, подходит для видео)."""
    digest = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(HASH_CHUNK_SIZE), b''):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    """SHA-256 байтов."""
    return hashlib.sha256(data).hexdigest()


def replace_file(source: Path, target: Path) -> None:
    """os.replace с несколькими повторами: в Windows только что записанный файл ненадолго
    блокирует антивирус или индексатор, и замена падает с PermissionError."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(REPLACE_PAUSE_SECONDS * (attempt + 1))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    """Пишет файл атомарно: временный файл рядом, fsync, затем os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=f'{path.name}.', suffix='.tmp', dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, 'wb') as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        replace_file(temp_path, path)
    except BaseException:
        # временный файл не нужен, если замена не состоялась; целевой файл не тронут
        temp_path.unlink(missing_ok=True)
        raise


def write_text_atomic(path: Path, text: str) -> None:
    """Пишет текст в UTF-8 с переводами строк '\\n' атомарно."""
    write_bytes_atomic(path, text.replace('\r\n', '\n').encode('utf-8'))


def to_json_text(data: Any) -> str:
    """JSON со стабильным порядком ключей и отступами."""
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n'


def write_json_atomic(path: Path, data: Any) -> None:
    """Сериализует данные в JSON и пишет атомарно."""
    write_text_atomic(path, to_json_text(data))


def read_json(path: Path, default: Any = None) -> Any:
    """Читает JSON; если файла нет или он повреждён — возвращает default."""
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError):
        logging.getLogger(__name__).warning('Повреждённый JSON: %s', path.name)
        return default


def make_stamp() -> str:
    """Местное время для имён файлов: YYYYMMDD-HHMMSS."""
    return time.strftime('%Y%m%d-%H%M%S')


def chunked(items: Iterable[T], size: int) -> Iterator[list[T]]:
    """Делит последовательность на списки не длиннее size."""
    batch: list[T] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def relative_posix(path: Path, start: Path) -> str:
    """Относительный путь с разделителем '/' (для Markdown и манифеста)."""
    return Path(os.path.relpath(path, start)).as_posix()


def mask_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Заменяет на *** токены, секреты, code/state в URL и JSON (раздел 14.2 ТЗ)."""
    masked = re.sub(r'(Bearer\s+)\S+', rf'\1{MASK}', text, flags=re.IGNORECASE)
    for key in SECRET_KEYS:
        json_pattern = rf'("{key}"\s*:\s*")[^"]*(")'
        masked = re.sub(json_pattern, rf'\1{MASK}\2', masked, flags=re.IGNORECASE)
        query_pattern = rf'(\b{key}=)[^&\s"\']+'
        masked = re.sub(query_pattern, rf'\1{MASK}', masked, flags=re.IGNORECASE)
    for secret in extra_secrets:
        if secret:
            masked = masked.replace(secret, MASK)
    return masked


def build_masking_filter(extra_secrets: Iterable[str] = ()) -> Callable[[logging.LogRecord], bool]:
    """Создаёт фильтр логирования (обычную функцию), который маскирует секреты в каждой записи."""
    secrets = tuple(secret for secret in extra_secrets if secret)

    def mask_record(record: logging.LogRecord) -> bool:
        masked = mask_secrets(record.getMessage(), secrets)
        if record.exc_info:
            # трассировка тоже может содержать URL с токеном — маскируем и её
            traceback_text = logging.Formatter().formatException(record.exc_info)
            masked = f'{masked}\n{mask_secrets(traceback_text, secrets)}'
            record.exc_info = None
        record.msg = masked
        record.args = ()
        return True

    return mask_record


def setup_logging(logs_dir: Path, level: str, extra_secrets: Iterable[str] = ()) -> None:
    """Настраивает лог-файл с ротацией (10 МБ × 5); в консоль пишутся только ошибки."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    masking_filter = build_masking_filter(extra_secrets)
    file_handler = RotatingFileHandler(
        logs_dir / LOG_FILE_NAME,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding='utf-8',
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    file_handler.addFilter(masking_filter)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)
    for noisy_logger in ('urllib3', 'requests', 'httpx', 'multipart'):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)


def say(text: str = '') -> None:
    """Выводит сообщение владельцу в консоль (stdout)."""
    sys.stdout.write(f'{text}\n')
    sys.stdout.flush()


def say_error(text: str) -> None:
    """Выводит сообщение об ошибке в stderr."""
    sys.stderr.write(f'{text}\n')
    sys.stderr.flush()


def is_interactive() -> bool:
    """True, если программа запущена в терминале (есть TTY)."""
    return sys.stdout.isatty()
