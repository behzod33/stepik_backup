"""Change-aware atomic file storage bound to a course manifest."""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import Any

from storage.manifest import DOWNLOADED, Manifest, SyncReport
from utils import atomic_write_bytes, dumps_json, sha256_bytes, sha256_file

logger = logging.getLogger(__name__)


class CourseStorage:
    """Writes files into a course directory only when their content changed.

    In ``dry_run`` mode nothing is written; the would-be status is still reported.
    """

    def __init__(self, course_dir: Path, manifest: Manifest, report: SyncReport, force: bool = False, dry_run: bool = False) -> None:
        self.course_dir = course_dir
        self.manifest = manifest
        self.report = report
        self.force = force
        self.dry_run = dry_run

    def rel(self, path: Path) -> str:
        """POSIX path relative to the course dir."""
        return path.relative_to(self.course_dir).as_posix()

    def write_bytes(self, path: Path, data: bytes, **meta: Any) -> str:
        """Write bytes if changed. Returns the status: added / updated / skipped."""
        rel = self.rel(path)
        digest = sha256_bytes(data)
        existed = path.is_file()
        if existed and not self.force:
            entry = self.manifest.get_file(rel) or {}
            trusted = entry.get("status", DOWNLOADED) == DOWNLOADED and entry.get("sha256") and entry.get("size") == path.stat().st_size
            current = entry["sha256"] if trusted else sha256_file(path)
            if current == digest:
                if not self.dry_run:
                    self.manifest.set_file(rel, digest, len(data), DOWNLOADED, **meta)
                self.report.record("skipped", rel)
                return "skipped"
        status = "updated" if existed else "added"
        self.report.record(status, rel)
        if self.dry_run:
            return status
        atomic_write_bytes(path, data)
        self.manifest.set_file(rel, digest, len(data), DOWNLOADED, **meta)
        logger.debug("%s: %s", status, rel)
        return status

    def write_text(self, path: Path, text: str, **meta: Any) -> str:
        """Write UTF-8 text if changed."""
        return self.write_bytes(path, text.encode("utf-8"), **meta)

    def write_json(self, path: Path, data: Any, **meta: Any) -> str:
        """Write JSON (stable formatting) if changed."""
        return self.write_text(path, dumps_json(data), **meta)

    def archive_previous(self, paths: list[Path], label: str) -> list[str]:
        """Copy current versions of ``paths`` into ``history/<label>/<timestamp>/`` before they change."""
        if self.dry_run:
            return []
        stamp = time.strftime("%Y%m%d_%H%M%S")
        saved = []
        for path in paths:
            if path.is_file():
                target = self.course_dir / "history" / label / stamp / path.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
                saved.append(self.rel(target))
        return saved
