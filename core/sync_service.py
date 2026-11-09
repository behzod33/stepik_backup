"""Operations over local archives: sync, status, verify (+fix, +rebuild manifest)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from api_client import ApiError
from storage.manifest import (
    CORRUPTED,
    DOWNLOADED,
    MANIFEST_NAME,
    MISSING,
    Manifest,
    SyncReport,
)
from utils import read_json

logger = logging.getLogger(__name__)


@dataclass
class LocalCourse:
    """A course archive found on disk."""

    course_id: int
    title: str
    path: Path
    manifest: Manifest


def find_local_courses(backup_dir: Path) -> list[LocalCourse]:
    """All course directories with a manifest (or at least course.json)."""
    result: list[LocalCourse] = []
    if not backup_dir.is_dir():
        return result
    for course_dir in sorted(p for p in backup_dir.iterdir() if p.is_dir() and not p.name.endswith(".bak")):
        if not (course_dir / MANIFEST_NAME).is_file() and not (course_dir / "course.json").is_file():
            continue
        manifest = Manifest.load(course_dir)
        course_id = manifest.data.get("course_id")
        if course_id is None:
            course_id = (read_json(course_dir / "course.json", default={}) or {}).get("id")
        if course_id is None:
            continue
        title = manifest.data.get("title") or (read_json(course_dir / "course.json", default={}) or {}).get("title") or ""
        result.append(LocalCourse(int(course_id), title, course_dir, manifest))
    return result


def dir_size(path: Path) -> int:
    """Total size of files under ``path``."""
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


class SyncService:
    """High-level operations over all local archives."""

    def __init__(self, manager: Any) -> None:
        self.manager = manager

    def status(self) -> list[dict[str, Any]]:
        """Per-course summary: files by status, size, last backup / verification."""
        rows = []
        for local in find_local_courses(self.manager.settings.backup_dir):
            counts = local.manifest.count_by_status()
            files = local.manifest.files
            rows.append(
                {
                    "course_id": local.course_id,
                    "title": local.title,
                    "path": str(local.path),
                    "last_backup": local.manifest.data.get("last_backup"),
                    "last_verified": local.manifest.data.get("last_verified"),
                    "lessons": sum(1 for k, v in local.manifest.data["objects"].items() if k.startswith("lesson:") and v.get("status") != "removed_upstream"),
                    "steps": sum(1 for k, v in local.manifest.data["objects"].items() if k.startswith("step:") and v.get("status") != "removed_upstream"),
                    "statuses": counts,
                    "images": sum(1 for rel in files if rel.startswith("images/")),
                    "attachments": sum(1 for rel in files if rel.startswith("attachments/")),
                    "videos": sum(1 for rel, e in files.items() if rel.startswith("videos/") and rel.endswith((".mp4", ".webm", ".mov", ".m4v")) and e.get("status") == DOWNLOADED),
                    "size_mb": round(dir_size(local.path) / 1024 / 1024, 2),
                }
            )
        return rows

    def verify(self, course_ids: list[int] | None = None, fix: bool = False) -> dict[int, dict[str, list[str]]]:
        """Full SHA-256 check; with ``fix`` re-fetch only the problematic files."""
        results: dict[int, dict[str, list[str]]] = {}
        for local in find_local_courses(self.manager.settings.backup_dir):
            if course_ids and local.course_id not in course_ids:
                continue
            result = local.manifest.verify()
            local.manifest.save()
            if fix and (result["missing"] or result["corrupted"] or result["partial"]):
                result["fixed"], result["fix_failed"] = self._fix(local, result)
            results[local.course_id] = result
        return results

    def _fix(self, local: LocalCourse, result: dict[str, list[str]]) -> tuple[list[str], list[str]]:
        """Re-download broken media by their source URL; re-render broken JSON/Markdown of their steps."""
        from backup_manager import BackupOptions
        from core.media_service import MediaService
        from storage.json_storage import CourseStorage

        manifest = local.manifest
        broken = [r for r in result["missing"] + result["corrupted"] + result["partial"] if manifest.files.get(r, {}).get("status") != "removed_upstream"]
        report = SyncReport()
        options = BackupOptions(force=False)
        storage = CourseStorage(local.path, manifest, report)
        media = MediaService(self.manager.client, self.manager.settings, storage, options)
        needs_content = False
        for rel in broken:
            entry = manifest.files.get(rel, {})
            if entry.get("source_url"):
                if (local.path / rel).is_file():  # corrupted: move aside so it is re-downloaded
                    (local.path / rel).replace(local.path / (rel + ".corrupted.bak"))
                media.jobs[rel] = _job_for(entry["source_url"], rel)
            else:
                needs_content = True
                for meta in manifest.data["objects"].values():
                    if rel in (meta.get("files") or []):
                        meta["update_date"] = None  # forces re-render of exactly this step / lesson
        if media.jobs:
            media.run()
        if needs_content:
            manifest.save()
            try:
                self.manager.backup_course(local.course_id, options, mode="verify-fix")
            except ApiError as exc:
                logger.error("verify --fix: курс %s: %s", local.course_id, exc)
        fresh = Manifest.load(local.path)
        fixed: list[str] = []
        failed: list[str] = []
        for rel in broken:
            entry = fresh.files.get(rel, {})
            path = local.path / rel
            ok = path.is_file() and entry.get("size") == path.stat().st_size and entry.get("status") == DOWNLOADED
            (fixed if ok else failed).append(rel)
        return fixed, failed

    def rebuild_manifests(self, course_ids: list[int] | None = None) -> dict[int, int]:
        """Recreate manifests from files on disk (previous manifest kept as manifest.json.bak)."""
        done: dict[int, int] = {}
        for local in find_local_courses(self.manager.settings.backup_dir):
            if course_ids and local.course_id not in course_ids:
                continue
            old = local.path / MANIFEST_NAME
            if old.is_file():
                old.replace(local.path / (MANIFEST_NAME + ".bak"))
            manifest = self.manager.rebuild_manifest(local.path)
            done[local.course_id] = len(manifest.files)
        return done


def _job_for(url: str, rel: str) -> Any:
    from core.media_service import MediaJob

    kind = "video" if rel.startswith("videos/") and "_thumb" not in rel else "image" if rel.startswith(("images/", "videos/")) else "attachment"
    return MediaJob(url=url, rel=rel, kind=kind)


__all__ = ["CORRUPTED", "MISSING", "LocalCourse", "SyncService", "dir_size", "find_local_courses"]
