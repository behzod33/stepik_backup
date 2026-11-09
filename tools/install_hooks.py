"""Install the Git pre-commit hook that runs tools/check_secrets.py (+ ruff, mypy).

    python tools/install_hooks.py

The hook calls the interpreter this script was started with (the project's venv), so it works the
same on Windows (Git for Windows runs hooks via its bundled sh), Linux and macOS.
"""

from __future__ import annotations

import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    """Write .git/hooks/pre-commit."""
    git_dir = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()
    hooks = (ROOT / git_dir / "hooks") if not Path(git_dir).is_absolute() else Path(git_dir) / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    python = Path(sys.executable).as_posix()
    hook = hooks / "pre-commit"
    if hook.exists():
        backup = hook.with_name("pre-commit.bak")
        hook.replace(backup)
        print(f"Прежний hook сохранён: {backup}")
    hook.write_text(f'#!/bin/sh\nexec "{python}" tools/check_secrets.py --lint\n', encoding="utf-8", newline="\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Установлен pre-commit hook: {hook}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
