"""Pre-commit guard: no secrets, course materials, media or local state in Git.

Usage:
    python tools/check_secrets.py            # check the staged files (pre-commit hook mode)
    python tools/check_secrets.py --lint     # + run ruff and mypy (used by the installed hook)
    python tools/check_secrets.py --history  # scan the whole history for forbidden paths

Cross-platform: pure Python + the ``git`` executable, no shell.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE_BYTES = 5 * 1024 * 1024
MEDIA_EXT = {".mp4", ".webm", ".srt", ".vtt", ".mov", ".m4v"}
ALWAYS_FORBIDDEN = {".env", "COURSES.md", "COURSES.html", "catalog.json"}
FORBIDDEN_DIRS_DEFAULT = ("courses", "data", "logs", "backups", ".secrets")
SECRET_PATTERNS = [
    # a literal value (quoted or .env-style), not an expression like `current.refresh_token`
    re.compile(r"(client_secret|access_token|refresh_token)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{20,}(?=$|[\s\"',;])", re.IGNORECASE | re.MULTILINE),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-.]{20,}(?=$|[\s\"',;])", re.MULTILINE),
]
STEPIK_JSON_KEYS = ("steps", "lessons", "block")


def _git(*args: str, cwd: Path = ROOT) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def _env_dirs(root: Path) -> list[str]:
    """Forbidden top-level dirs, including COURSES_DIR / DATA_DIR / LOGS_DIR overrides from .env."""
    dirs = list(FORBIDDEN_DIRS_DEFAULT)
    env = root / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
            key, _, value = line.partition("=")
            if key.strip() in ("COURSES_DIR", "BACKUP_DIR", "DATA_DIR", "LOGS_DIR", "LOG_DIR", "BACKUPS_DIR") and value.strip():
                candidate = Path(value.strip().strip("\"'"))
                if not candidate.is_absolute():
                    dirs.append(PurePosixPath(candidate.as_posix()).as_posix().strip("/"))
    return dirs


def _looks_like_stepik_json(data: bytes) -> bool:
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if isinstance(obj, dict):
        if any(isinstance(obj.get(k), list) and obj[k] and isinstance(obj[k][0], dict) and "id" in obj[k][0] for k in ("steps", "lessons")):
            return True
        return "block" in obj and "id" in obj and "lesson" in obj
    return False


def check_paths(paths: list[str], read_blob: Callable[[str], bytes | None], root: Path = ROOT) -> list[str]:
    """Return problems for the given repository paths; ``read_blob(path) -> bytes`` reads staged content."""
    problems: list[str] = []
    forbidden_dirs = _env_dirs(root)
    for path in paths:
        p = PurePosixPath(path)
        name = p.name
        if name in ALWAYS_FORBIDDEN or (name.startswith(".env") and name != ".env.example") or ".token" in name:
            problems.append(f"{path}: секреты или каталог курсов не должны попадать в Git")
            continue
        if any(path == d or path.startswith(d + "/") for d in forbidden_dirs):
            problems.append(f"{path}: файлы курсов / локальное состояние ({path.split('/')[0]}/) не хранятся в Git")
            continue
        if p.suffix.lower() in MEDIA_EXT:
            problems.append(f"{path}: медиафайлы не хранятся в Git")
            continue
        data = read_blob(path)
        if data is None:
            continue
        if len(data) > MAX_FILE_BYTES:
            problems.append(f"{path}: файл больше 5 МБ")
            continue
        if p.suffix.lower() == ".json" and not path.startswith("tests/fixtures/") and _looks_like_stepik_json(data):
            problems.append(f"{path}: похоже на ответ Stepik API (материалы курса) — допускается только в tests/fixtures/")
            continue
        text = data.decode("utf-8", errors="ignore")
        for pattern in SECRET_PATTERNS:
            match = pattern.search(text)
            if match:
                problems.append(f"{path}: строка, похожая на секрет ({match.group(0)[:18]}…)")
                break
    return problems


def staged_paths(root: Path = ROOT) -> list[str]:
    """Added/modified files in the index."""
    out = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z", cwd=root)
    return [p for p in out.decode("utf-8").split("\0") if p]


def staged_blob(path: str, root: Path = ROOT) -> bytes | None:
    """Content of a file as staged in the index."""
    try:
        return _git("show", f":{path}", cwd=root)
    except subprocess.CalledProcessError:
        return None


def history_problems(root: Path = ROOT) -> list[str]:
    """Forbidden paths anywhere in the history (names only, content is not scanned)."""
    out = _git("log", "--all", "--name-only", "--pretty=format:", cwd=root).decode("utf-8")
    paths = sorted({line.strip() for line in out.splitlines() if line.strip()})
    return check_paths(paths, lambda _p: None, root)


def run_linters(root: Path = ROOT) -> int:
    """ruff + mypy with the project's interpreter."""
    code = 0
    for args in (["-m", "ruff", "check", "."], ["-m", "mypy", "."]):
        result = subprocess.run([sys.executable, *args], cwd=root, check=False)
        code = code or result.returncode
    return code


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--lint", action="store_true", help="also run ruff and mypy")
    parser.add_argument("--history", action="store_true", help="scan the whole history for forbidden paths")
    parser.add_argument("--root", default=os.environ.get("CHECK_SECRETS_ROOT"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else ROOT
    problems = history_problems(root) if args.history else check_paths(staged_paths(root), lambda p: staged_blob(p, root), root)
    if problems:
        print("Коммит отклонён: в индексе запрещённые файлы или секреты:", file=sys.stderr)
        for item in problems:
            print("  - " + item, file=sys.stderr)
        print("Исключить из индекса без удаления с диска: git rm -r --cached <путь>", file=sys.stderr)
        return 1
    if args.lint and run_linters(root) != 0:
        print("Коммит отклонён: ruff или mypy нашли ошибки.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
