"""Настройки проекта: константы модуля, прочитанные из .env при импорте (раздел 2 ТЗ).

Другие модули читают настройки только отсюда и не обращаются к os.environ.
Неверное значение переменной не роняет импорт: ошибка попадает в CONFIG_ERRORS,
а main.py завершает работу с кодом 2 и понятным сообщением.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
PROJECT_VERSION = '1.0.0'
load_dotenv(PROJECT_ROOT / '.env', override=False)

CONFIG_ERRORS: list[str] = []

DEFAULT_REDIRECT_URI = 'http://127.0.0.1:8765/callback'
DEFAULT_VIDEO_QUALITY = 'best'
DEFAULT_DOWNLOAD_EXTENSIONS = (
    'pdf,zip,rar,7z,tar,gz,ipynb,py,r,sql,csv,tsv,json,xml,txt,md,xlsx,xls,docx,doc,'
    'pptx,ppt,odt,ods,png,jpg,jpeg,gif,svg,webp,mp3,wav,mp4,webm,srt,vtt,parquet'
)
LOG_LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR')


def read_env_str(name: str, default: str) -> str:
    """Возвращает строковую переменную окружения без пробелов по краям или значение по умолчанию."""
    value = os.environ.get(name, '').strip()
    return value or default


def read_env_int(name: str, default: int, min_value: int, max_value: int) -> int:
    """Возвращает целую переменную в допустимом диапазоне; при ошибке записывает её в CONFIG_ERRORS."""
    raw_value = os.environ.get(name, '').strip()
    if not raw_value:
        return default
    is_number = raw_value.isdigit()
    if not is_number or not min_value <= int(raw_value) <= max_value:
        CONFIG_ERRORS.append(f'{name}={raw_value!r}: нужно целое число от {min_value} до {max_value}')
        return default
    return int(raw_value)


def read_env_choice(name: str, default: str, choices: tuple[str, ...]) -> str:
    """Возвращает значение из списка допустимых; при ошибке записывает её в CONFIG_ERRORS."""
    value = read_env_str(name, default).upper()
    if value not in choices:
        CONFIG_ERRORS.append(f'{name}={value!r}: допустимо {", ".join(choices)}')
        return default
    return value


def resolve_project_path(value: str) -> Path:
    """Разрешает путь из .env: относительный — от корня проекта, абсолютный — как задал владелец."""
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


def read_redirect_uri() -> str:
    """Redirect URI под именем STEPIK_REDIRECT_URI или (как в существующем .env) STEPIK_REDIRECT_URIS."""
    single_value = read_env_str('STEPIK_REDIRECT_URI', '')
    if single_value:
        return single_value
    many_values = read_env_str('STEPIK_REDIRECT_URIS', '').split()
    if many_values:
        return many_values[0]
    return DEFAULT_REDIRECT_URI


def read_video_quality() -> str:
    """Качество видео: число (можно с 'p'), 'best' или 'worst'."""
    value = read_env_str('VIDEO_QUALITY', DEFAULT_VIDEO_QUALITY).lower()
    is_valid = value in ('best', 'worst') or value.removesuffix('p').isdigit()
    if not is_valid:
        CONFIG_ERRORS.append(f'VIDEO_QUALITY={value!r}: нужно число (720, 720p), best или worst')
        return DEFAULT_VIDEO_QUALITY
    return value


def read_extensions() -> frozenset[str]:
    """Расширения ссылок, которые считаются файлами (без точки, в нижнем регистре)."""
    raw_value = read_env_str('DOWNLOAD_EXTENSIONS', DEFAULT_DOWNLOAD_EXTENSIONS)
    extensions = [item.strip().lower().lstrip('.') for item in raw_value.split(',')]
    return frozenset(item for item in extensions if item)


STEPIK_CLIENT_ID = read_env_str('STEPIK_CLIENT_ID', '')
STEPIK_CLIENT_SECRET = read_env_str('STEPIK_CLIENT_SECRET', '')
STEPIK_REDIRECT_URI = read_redirect_uri()
STEPIK_API_BASE = read_env_str('STEPIK_API_BASE', 'https://stepik.org').rstrip('/')

COURSES_DIR = resolve_project_path(read_env_str('COURSES_DIR', 'courses'))
DATA_DIR = resolve_project_path(read_env_str('DATA_DIR', 'data'))
LOGS_DIR = resolve_project_path(read_env_str('LOGS_DIR', 'logs'))
BACKUPS_DIR = resolve_project_path(read_env_str('BACKUPS_DIR', 'backups'))
TOKEN_FILE = resolve_project_path(read_env_str('TOKEN_FILE', 'data/token.json'))
LEGACY_TOKEN_FILE = PROJECT_ROOT / '.secrets' / 'token.json'
CATALOG_DIR = PROJECT_ROOT

VIDEO_QUALITY = read_video_quality()
MAX_MEDIA_MB = read_env_int('MAX_MEDIA_MB', default=200, min_value=0, max_value=1_000_000)
MAX_VIDEO_MB = read_env_int('MAX_VIDEO_MB', default=0, min_value=0, max_value=1_000_000)
DOWNLOAD_WORKERS = read_env_int('DOWNLOAD_WORKERS', default=3, min_value=1, max_value=8)
API_RPS = read_env_int('API_RPS', default=5, min_value=1, max_value=50)
HTTP_CONNECT_TIMEOUT = read_env_int('HTTP_CONNECT_TIMEOUT', default=10, min_value=1, max_value=600)
HTTP_READ_TIMEOUT = read_env_int('HTTP_READ_TIMEOUT', default=60, min_value=1, max_value=3600)
HTTP_MAX_RETRIES = read_env_int('HTTP_MAX_RETRIES', default=5, min_value=0, max_value=20)
CONFIRM_DOWNLOAD_GB = read_env_int('CONFIRM_DOWNLOAD_GB', default=20, min_value=0, max_value=1_000_000)
DISK_RESERVE_GB = read_env_int('DISK_RESERVE_GB', default=2, min_value=0, max_value=1_000_000)
DOWNLOAD_EXTENSIONS = read_extensions()

WEB_HOST = read_env_str('WEB_HOST', '127.0.0.1')
WEB_PORT = read_env_int('WEB_PORT', default=8000, min_value=1, max_value=65535)
PYODIDE_ENABLED = read_env_str('PYODIDE_ENABLED', 'true').lower() == 'true'
DB_BACKUPS_KEEP = read_env_int('DB_BACKUPS_KEEP', default=10, min_value=1, max_value=1000)
LOG_LEVEL = read_env_choice('LOG_LEVEL', 'INFO', LOG_LEVELS)

USER_AGENT = f'StepikBackupManager/{PROJECT_VERSION}'
