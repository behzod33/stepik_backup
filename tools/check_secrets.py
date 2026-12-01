"""Проверка индекса Git перед коммитом: нет секретов, материалов курсов, медиа и больших файлов (раздел 16.5 ТЗ).

    python tools/check_secrets.py             # файлы в индексе (режим pre-commit)
    python tools/check_secrets.py --history   # пути во всей истории (раздел 16.3, п. 5)

Кроссплатформенно: Python и исполняемый файл git, без shell.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE_BYTES = 5 * 1024 * 1024
VENDOR_PREFIX = 'web/static/vendor/'
FIXTURES_PREFIX = 'tests/fixtures/'
MEDIA_EXTENSIONS = frozenset(['.mp4', '.webm', '.m4v', '.srt', '.vtt'])
CATALOG_FILES = frozenset(['COURSES.md', 'COURSES.html', 'catalog.json', '.env'])
DEFAULT_DIRS = {'COURSES_DIR': 'courses', 'DATA_DIR': 'data', 'LOGS_DIR': 'logs', 'BACKUPS_DIR': 'backups'}
API_RESOURCE_KEYS = ('courses', 'sections', 'units', 'lessons', 'steps')
SECRET_PATTERNS = (
    re.compile(
        r'(client_secret|access_token|refresh_token)["\']?\s*[:=]\s*["\']?[A-Za-z0-9_\-]{17,}(?=$|[\s"\',;])',
        re.IGNORECASE | re.MULTILINE,
    ),
    re.compile(r'Bearer [A-Za-z0-9_\-.]{20,}'),
)

BlobReader = Callable[[str], bytes | None]


def read_env_file(root: Path) -> dict[str, str]:
    """Переменные из .env (если он есть) — для путей и значения STEPIK_CLIENT_SECRET."""
    env_path = root / '.env'
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for line in env_path.read_text(encoding='utf-8', errors='ignore').splitlines():
        key, separator, value = line.partition('=')
        if separator and not key.strip().startswith('#'):
            values[key.strip()] = value.strip().strip('"\'')
    return values


def forbidden_prefixes(env: dict[str, str]) -> list[str]:
    """Папки с материалами курсов и локальным состоянием (относительно корня репозитория)."""
    prefixes = []
    for name, default in DEFAULT_DIRS.items():
        value = env.get(name) or default
        if not Path(value).is_absolute():
            prefixes.append(PurePosixPath(Path(value).as_posix()).as_posix().strip('/'))
    return prefixes


def find_problems(paths: list[str], read_blob: BlobReader, env: dict[str, str]) -> list[str]:
    """Проблемы для файлов индекса по правилам 1–5 раздела 16.5."""
    prefixes = forbidden_prefixes(env)
    token_file = PurePosixPath(Path(env.get('TOKEN_FILE') or 'data/token.json').as_posix()).as_posix()
    secret_value = env.get('STEPIK_CLIENT_SECRET', '')
    problems = []
    for path in paths:
        problem = check_path(path, prefixes, token_file)
        if problem is None:
            problem = check_content(path, read_blob(path), secret_value)
        if problem:
            problems.append(f'{path}: {problem}')
    return problems


def check_path(path: str, prefixes: list[str], token_file: str) -> str | None:
    """Правила 1–2: папки курсов и состояния, файлы каталога, .env, файл токенов, медиа."""
    is_in_data_dir = any(path == prefix or path.startswith(f'{prefix}/') for prefix in prefixes)
    if is_in_data_dir:
        return 'материалы курсов и локальное состояние не хранятся в Git'
    is_catalog_or_env = PurePosixPath(path).name in CATALOG_FILES or path.startswith('.env.')
    if is_catalog_or_env or path == token_file:
        is_example = path == '.env.example'
        return None if is_example else 'секреты и каталог курсов не хранятся в Git'
    if PurePosixPath(path).suffix.lower() in MEDIA_EXTENSIONS:
        return 'медиафайлы не хранятся в Git'
    return None


def check_content(path: str, data: bytes | None, secret_value: str) -> str | None:
    """Правила 3–5: размер, строки-секреты, JSON ответа Stepik API вне tests/fixtures/."""
    if data is None:
        return None
    is_vendor = path.startswith(VENDOR_PREFIX)
    if len(data) > MAX_FILE_BYTES and not is_vendor:
        return 'файл больше 5 МБ'
    text = data.decode('utf-8', errors='ignore')
    if secret_value and secret_value in text:
        return 'содержит значение STEPIK_CLIENT_SECRET'
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return 'строка, похожая на токен или секрет'
    is_api_json = path.endswith('.json') and not path.startswith(FIXTURES_PREFIX) and looks_like_api_response(text)
    return 'похоже на ответ Stepik API (материалы курса)' if is_api_json else None


def looks_like_api_response(text: str) -> bool:
    """JSON с ключом meta и одним из courses/sections/units/lessons/steps — структура ответа API."""
    try:
        data = json.loads(text)
    except ValueError:
        return False
    return isinstance(data, dict) and 'meta' in data and any(key in data for key in API_RESOURCE_KEYS)


def run_git(root: Path, arguments: list[str]) -> bytes:
    """git с аргументами; исключение, если git завершился с ошибкой."""
    git_path = shutil.which('git')
    if git_path is None:
        raise FileNotFoundError('git не установлен')
    return subprocess.run([git_path, *arguments], cwd=root, check=True, capture_output=True).stdout


def staged_paths(root: Path) -> list[str]:
    """Добавленные и изменённые файлы индекса."""
    output = run_git(root, ['diff', '--cached', '--name-only', '--diff-filter=ACMR', '-z'])
    return [path for path in output.decode('utf-8').split('\0') if path]


def read_staged(root: Path) -> BlobReader:
    """Функция чтения содержимого файла из индекса."""

    def read(path: str) -> bytes | None:
        try:
            return run_git(root, ['show', f':{path}'])
        except subprocess.CalledProcessError:
            return None

    return read


def history_paths(root: Path) -> list[str]:
    """Все пути, встречавшиеся в истории."""
    output = run_git(root, ['log', '--all', '--name-only', '--pretty=format:']).decode('utf-8')
    return sorted({line.strip() for line in output.splitlines() if line.strip()})


def main(argv: list[str] | None = None) -> int:
    """Код 0 — проблем нет, 1 — найдены запрещённые файлы или секреты."""
    parser = argparse.ArgumentParser(description='Проверка секретов и материалов курсов в Git')
    parser.add_argument('--history', action='store_true', help='проверить пути во всей истории')
    parser.add_argument('--root', default=str(ROOT), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    env = read_env_file(root)
    if args.history:
        problems = find_problems(history_paths(root), lambda path: None, env)
    else:
        problems = find_problems(staged_paths(root), read_staged(root), env)
    if not problems:
        return 0
    sys.stderr.write('Коммит отклонён: в индексе запрещённые файлы или секреты:\n')
    for problem in problems:
        sys.stderr.write(f'  - {problem}\n')
    sys.stderr.write('Убрать файл из индекса, не удаляя с диска: git rm -r --cached <путь>\n')
    return 1


if __name__ == '__main__':
    sys.exit(main())
