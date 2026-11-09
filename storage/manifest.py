"""Per-course manifest: file statuses, hashes, source URLs/timestamps and sync history."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from utils import atomic_write_json, read_json, sha256_file

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 2

# File statuses (see docs/TZ.md §9.2)
DOWNLOADED = "downloaded"
PARTIAL = "partial"
OUTDATED = "outdated"
MISSING = "missing"
CORRUPTED = "corrupted"
UNAVAILABLE = "unavailable"
REMOVED_UPSTREAM = "removed_upstream"
STATUSES = (DOWNLOADED, PARTIAL, OUTDATED, MISSING, CORRUPTED, UNAVAILABLE, REMOVED_UPSTREAM)

# Files kept outside the hash registry
SKIP_NAMES = {MANIFEST_NAME}


@dataclass
class SyncReport:
    """Counters and messages for one backup/sync run (thread-safe via ``lock``)."""

    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    external: list[str] = field(default_factory=list)
    unknown_types: list[str] = field(default_factory=list)
    removed_upstream: list[str] = field(default_factory=list)
    lessons_saved: int = 0
    steps_saved: int = 0
    steps_changed: int = 0
    images: int = 0
    attachments: int = 0
    videos: int = 0
    files_downloaded: int = 0
    bytes_downloaded: int = 0
    course_skipped: bool = False
    dry_run: dict[str, Any] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def record(self, status: str, rel_path: str) -> None:
        """Add a file path to the list matching ``status`` (added/updated/skipped)."""
        with self.lock:
            getattr(self, status).append(rel_path)

    def add(self, attr: str, value: Any) -> None:
        """Thread-safe append/increment."""
        with self.lock:
            current = getattr(self, attr)
            if isinstance(current, list):
                if value not in current:
                    current.append(value)
            else:
                setattr(self, attr, current + value)

    def merge(self, other: SyncReport) -> None:
        """Accumulate another report into this one."""
        for name in ("added", "updated", "skipped", "failed", "unavailable", "external", "unknown_types", "removed_upstream"):
            getattr(self, name).extend(getattr(other, name))
        for name in ("lessons_saved", "steps_saved", "steps_changed", "images", "attachments", "videos", "files_downloaded", "bytes_downloaded"):
            setattr(self, name, getattr(self, name) + getattr(other, name))

    def summary(self) -> dict[str, Any]:
        """Short numeric summary."""
        return {
            "added": len(self.added),
            "updated": len(self.updated),
            "skipped": len(self.skipped),
            "failed": len(self.failed),
            "unavailable": len(self.unavailable),
            "external_links": len(self.external),
            "removed_upstream": len(self.removed_upstream),
            "lessons": self.lessons_saved,
            "steps": self.steps_saved,
            "steps_changed": self.steps_changed,
            "images": self.images,
            "attachments": self.attachments,
            "videos": self.videos,
            "files_downloaded": self.files_downloaded,
            "mb_downloaded": round(self.bytes_downloaded / 1024 / 1024, 2),
            "course_skipped": self.course_skipped,
        }

    def to_dict(self) -> dict[str, Any]:
        """Full serializable report."""
        return {
            "summary": self.summary(),
            "added": self.added,
            "updated": self.updated,
            "failed": self.failed,
            "unavailable": self.unavailable,
            "external_links": self.external,
            "unknown_step_types": self.unknown_types,
            "removed_upstream": self.removed_upstream,
            "dry_run": self.dry_run,
        }


class Manifest:
    """Tracks every file of a course backup.

    ``files``: POSIX path relative to the course dir → ``{sha256, size, status, source_url?,
    source_updated?, etag?, last_modified?, saved_at, reason?}``.
    ``objects``: ``lesson:<id>`` / ``step:<id>`` → metadata (update_date, dir, files, ...).
    ``media``: source URL (or ``step-video:<id>`` / ``step-thumb:<id>``) → local relative path.
    """

    def __init__(self, course_dir: Path, data: dict[str, Any] | None = None, loaded_ok: bool = True) -> None:
        self.course_dir = course_dir
        self.data: dict[str, Any] = data or {}
        self.data["version"] = MANIFEST_VERSION
        for key in ("files", "objects", "media", "external_links"):
            self.data.setdefault(key, {})
        self.data.setdefault("history", [])
        self.loaded_ok = loaded_ok
        self.lock = threading.RLock()
        self.read_only = False

    @property
    def path(self) -> Path:
        """Location of manifest.json."""
        return self.course_dir / MANIFEST_NAME

    @classmethod
    def load(cls, course_dir: Path) -> Manifest:
        """Load the manifest of a course directory (or an empty one; ``loaded_ok`` tells which)."""
        data = read_json(course_dir / MANIFEST_NAME, default=None)
        ok = isinstance(data, dict) and "files" in data
        return cls(course_dir, data if ok else None, loaded_ok=ok)

    def save(self) -> None:
        """Atomically persist the manifest (no-op in dry-run)."""
        if self.read_only:
            return
        with self.lock:
            atomic_write_json(self.path, self.data)

    # --- files ---
    @property
    def files(self) -> dict[str, dict[str, Any]]:
        """File entries."""
        return self.data["files"]

    def get_file(self, rel: str) -> dict[str, Any] | None:
        """Entry for a file or None."""
        return self.files.get(rel)

    def set_file(self, rel: str, sha256: str, size: int, status: str = DOWNLOADED, **extra: Any) -> None:
        """Record a saved file."""
        entry = {"sha256": sha256, "size": size, "status": status, "saved_at": now_iso()}
        entry.update({k: v for k, v in extra.items() if v is not None})
        with self.lock:
            self.files[rel] = entry

    def set_status(self, rel: str, status: str, reason: str | None = None, **extra: Any) -> None:
        """Change (or create) a file entry's status."""
        with self.lock:
            entry = self.files.setdefault(rel, {})
            entry["status"] = status
            if reason:
                entry["reason"] = reason
            else:
                entry.pop("reason", None)
            entry.update({k: v for k, v in extra.items() if v is not None})

    def count_by_status(self, check_disk: bool = True) -> dict[str, int]:
        """Number of files per status; ``missing`` is detected by checking the disk."""
        counts = dict.fromkeys(STATUSES, 0)
        for rel, entry in self.files.items():
            status = entry.get("status", DOWNLOADED)
            if check_disk and status == DOWNLOADED and not (self.course_dir / rel).is_file():
                status = MISSING
            counts[status] = counts.get(status, 0) + 1
        return counts

    # --- objects ---
    def get_object(self, key: str) -> dict[str, Any] | None:
        """Metadata for an API object, e.g. ``lesson:42`` or ``step:7``."""
        return self.data["objects"].get(key)

    def set_object(self, key: str, **meta: Any) -> None:
        """Store metadata for an API object."""
        with self.lock:
            self.data["objects"][key] = {k: v for k, v in meta.items() if v is not None}

    # --- media ---
    def get_media(self, url: str) -> str | None:
        """Local relative path for a downloaded media URL / key."""
        return self.data["media"].get(url)

    def set_media(self, url: str, rel: str) -> None:
        """Remember where a media URL was saved."""
        with self.lock:
            self.data["media"][url] = rel

    # --- history ---
    def add_history(self, report: SyncReport, mode: str) -> None:
        """Append a run summary (keeps the last 50)."""
        with self.lock:
            self.data["history"].append({"at": now_iso(), "mode": mode, **report.summary()})
            self.data["history"] = self.data["history"][-50:]
            self.data["last_backup"] = now_iso()

    def verify(self) -> dict[str, list[str]]:
        """Full check: existence, size and SHA-256 of every downloaded file; updates statuses."""
        result: dict[str, list[str]] = {"ok": [], "missing": [], "corrupted": [], "partial": [], "unavailable": []}
        for rel, entry in list(self.files.items()):
            status = entry.get("status", DOWNLOADED)
            if status == UNAVAILABLE:
                result["unavailable"].append(rel)
                continue
            if status == PARTIAL:
                result["partial"].append(rel)
                continue
            path = self.course_dir / rel
            if not path.is_file():
                if status != REMOVED_UPSTREAM:
                    self.set_status(rel, MISSING)
                result["missing"].append(rel)
            elif path.stat().st_size != entry.get("size") or sha256_file(path) != entry.get("sha256"):
                self.set_status(rel, CORRUPTED)
                result["corrupted"].append(rel)
            else:
                if status in (MISSING, CORRUPTED):
                    self.set_status(rel, DOWNLOADED)
                result["ok"].append(rel)
        self.data["last_verified"] = now_iso()
        return result


def now_iso() -> str:
    """Current UTC time in ISO format."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
