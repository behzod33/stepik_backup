"""Runtime Git safety: course data must never be tracked by Git (see docs, section 15.3)."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

from config import PROJECT_ROOT, Settings

logger = logging.getLogger(__name__)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    if shutil.which("git") is None:
        return None
    try:
        return subprocess.run(["git", *args], cwd=root, check=False, capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return None


def is_repo(root: Path = PROJECT_ROOT) -> bool:
    """True if ``root`` is inside a Git work tree."""
    result = _git(root, "rev-parse", "--is-inside-work-tree")
    return bool(result and result.returncode == 0 and result.stdout.strip() == "true")


def _inside(path: Path, root: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def data_locations(settings: Settings) -> list[Path]:
    """Folders and files that hold course material or local state."""
    return [
        settings.backup_dir, settings.data_dir, settings.log_dir, settings.backups_dir,
        settings.catalog_dir / "COURSES.md", settings.catalog_dir / "COURSES.html", settings.catalog_dir / "catalog.json",
    ]


def unignored_data_dirs(settings: Settings, root: Path = PROJECT_ROOT) -> list[str]:
    """Data locations inside the repository that Git would NOT ignore (each needs a .gitignore line)."""
    if not is_repo(root):
        return []
    problems = []
    for location in data_locations(settings):
        rel = _inside(location, root)
        if not rel or rel == ".":
            continue
        probe = rel + ("/.probe" if location.suffix == "" else "")  # check-ignore needs a path inside a dir
        result = _git(root, "check-ignore", "-q", "--no-index", probe)
        if result is not None and result.returncode == 1:
            problems.append(rel + ("/" if location.suffix == "" else ""))
    return problems


def tracked_data_files(settings: Settings, root: Path = PROJECT_ROOT) -> list[str]:
    """Course/data files already tracked by Git."""
    if not is_repo(root):
        return []
    rels = [r for loc in data_locations(settings) if (r := _inside(loc, root)) and r != "."]
    if not rels:
        return []
    result = _git(root, "ls-files", "--", *rels)
    return [line for line in (result.stdout.splitlines() if result and result.returncode == 0 else []) if line]
