"""Устанавливает Git pre-commit hook, который запускает tools/pre_commit.py (раздел 16.5 ТЗ).

    python tools/install_hooks.py

Hook вызывает тот интерпретатор, которым запущен этот скрипт (venv проекта); работает в Windows
(Git for Windows запускает hook через свой sh), Linux и macOS. Прежний hook сохраняется как pre-commit.bak.
"""

import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    """Создаёт .git/hooks/pre-commit."""
    git_path = shutil.which('git')
    if git_path is None:
        sys.stderr.write('git не установлен\n')
        return 1
    result = subprocess.run([git_path, 'rev-parse', '--git-dir'], cwd=ROOT, check=True, capture_output=True, text=True)
    git_dir = Path(result.stdout.strip())
    hooks_dir = git_dir if git_dir.is_absolute() else ROOT / git_dir
    hook_path = hooks_dir / 'hooks' / 'pre-commit'
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    if hook_path.exists():
        hook_path.replace(hook_path.with_name('pre-commit.bak'))
        sys.stdout.write('Прежний hook сохранён как pre-commit.bak\n')
    python_path = Path(sys.executable).as_posix()
    hook_path.write_text(f'#!/bin/sh\nexec "{python_path}" tools/pre_commit.py\n', encoding='utf-8', newline='\n')
    hook_path.chmod(hook_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    sys.stdout.write(f'Установлен pre-commit hook: {hook_path}\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
