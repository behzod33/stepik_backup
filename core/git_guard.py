"""Проверки Git: папки с материалами курсов должны игнорироваться и не отслеживаться (раздел 16.3 ТЗ).

Единственный внешний вызов — git через subprocess без shell (раздел 1.2, п. 3).
"""

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

GIT_TIMEOUT_SECONDS = 30
NOT_IGNORED_EXIT_CODE = 1


def run_git(root: Path, arguments: list[str]) -> subprocess.CompletedProcess[str] | None:
    """Запускает git в папке root; None — если git не установлен."""
    git_path = shutil.which('git')
    if git_path is None:
        logger.warning('git не установлен — проверки игнорирования папок пропущены')
        return None
    return subprocess.run(
        [git_path, *arguments],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=GIT_TIMEOUT_SECONDS,
    )


def is_git_repository(root: Path) -> bool:
    """True, если root находится внутри рабочего дерева Git."""
    result = run_git(root, ['rev-parse', '--is-inside-work-tree'])
    return result is not None and result.returncode == 0 and result.stdout.strip() == 'true'


def find_unignored_paths(root: Path, paths: list[Path]) -> list[str]:
    """Пути внутри проекта, которые Git не игнорирует (для них нужна строка в .gitignore)."""
    if not is_git_repository(root):
        return []
    problems = []
    for path in paths:
        relative = _relative_inside(path, root)
        if relative is None:
            continue
        # шаблон «courses/» в .gitignore относится к папке; проверяется путь внутри неё, чтобы
        # результат не зависел от того, создана ли папка
        probe = f'{relative}/.probe' if not path.suffix else relative
        result = run_git(root, ['check-ignore', '-q', '--no-index', probe])
        if result is not None and result.returncode == NOT_IGNORED_EXIT_CODE:
            problems.append(relative)
    return problems


def find_tracked_paths(root: Path, paths: list[Path]) -> list[str]:
    """Файлы курсов, каталога и локального состояния, которые уже отслеживает Git."""
    if not is_git_repository(root):
        return []
    relative_paths = []
    for path in paths:
        relative = _relative_inside(path, root)
        if relative:
            relative_paths.append(relative)
    if not relative_paths:
        return []
    result = run_git(root, ['ls-files', '--', *relative_paths])
    if result is None or result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line]


def _relative_inside(path: Path, root: Path) -> str | None:
    try:
        relative = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    return relative if relative != '.' else None
