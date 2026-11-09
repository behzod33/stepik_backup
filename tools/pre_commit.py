"""Pre-commit: проверка секретов, ruff check, ruff format --check, mypy (раздел 16.5 ТЗ).

Любая ошибка — коммит отклоняется с понятным сообщением. Вызывается hook-ом из tools/install_hooks.py.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = (
    ('проверка секретов и материалов курсов', ['tools/check_secrets.py']),
    ('ruff check', ['-m', 'ruff', 'check', '.']),
    ('ruff format --check', ['-m', 'ruff', 'format', '--check', '.']),
    ('mypy', ['-m', 'mypy', '.']),
)


def main() -> int:
    """Запускает проверки по очереди текущим интерпретатором; 1 — при первой ошибке."""
    for title, arguments in CHECKS:
        result = subprocess.run([sys.executable, *arguments], cwd=ROOT, check=False)
        if result.returncode != 0:
            sys.stderr.write(f'Коммит отклонён: не прошла проверка «{title}». Исправьте ошибки выше и повторите.\n')
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
