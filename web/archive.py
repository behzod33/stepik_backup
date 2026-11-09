"""Read-only access to the local course archive for the site (never calls the Stepik API)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from storage.manifest import DOWNLOADED, MANIFEST_NAME, Manifest
from utils import read_json


@dataclass
class LessonEntry:
    """Lesson in course order."""

    id: int
    title: str
    index: int
    dir: Path | None
    step_ids: list[int]
    section_title: str
    section_position: int


@dataclass
class CourseData:
    """Parsed course archive."""

    id: int
    title: str
    path: Path
    course: dict[str, Any]
    sections: list[dict[str, Any]]
    lessons: list[LessonEntry]
    media: dict[str, str]  # URL/key → path relative to course dir (only downloaded files)
    stepik_progress: dict[str, Any] = field(default_factory=dict)

    @property
    def total_steps(self) -> int:
        """Number of steps in available lessons."""
        return sum(len(lesson.step_ids) for lesson in self.lessons)

    def lesson(self, lesson_id: int) -> LessonEntry | None:
        """Lesson by id."""
        return next((lesson for lesson in self.lessons if lesson.id == lesson_id), None)

    def stepik_passed(self) -> set[int]:
        """Steps passed on Stepik (from progress.json saved during backup)."""
        return {int(k) for k, v in (self.stepik_progress.get("steps") or {}).items() if v and v.get("is_passed")}

    def media_url(self, key: str | None) -> str | None:
        """Site URL of a local media file for a source URL / media key."""
        if not key:
            return None
        rel = self.media.get(key)
        return f"/media/{self.id}/{rel}" if rel else None


class Archive:
    """Caches parsed courses; reloads a course when its manifest changes."""

    def __init__(self, backup_dir: Path) -> None:
        self.backup_dir = backup_dir
        self._cache: dict[Path, tuple[float, CourseData]] = {}
        self._lock = threading.Lock()

    def course_dirs(self) -> list[Path]:
        """Directories that look like course archives."""
        if not self.backup_dir.is_dir():
            return []
        return sorted(
            p for p in self.backup_dir.iterdir()
            if p.is_dir() and not p.name.endswith(".bak") and (p / "course.json").is_file() and (p / "syllabus.json").is_file()
        )

    def courses(self) -> list[CourseData]:
        """All downloaded courses."""
        result = []
        for path in self.course_dirs():
            data = self._load(path)
            if data:
                result.append(data)
        return sorted(result, key=lambda c: c.title.lower())

    def get(self, course_id: int) -> CourseData | None:
        """Course by id."""
        for path in self.course_dirs():
            if path.name.split("_", 1)[0] == str(course_id):
                return self._load(path)
        return None

    def _load(self, path: Path) -> CourseData | None:
        manifest_path = path / MANIFEST_NAME
        mtime = max(manifest_path.stat().st_mtime if manifest_path.is_file() else 0, (path / "syllabus.json").stat().st_mtime)
        with self._lock:
            cached = self._cache.get(path)
            if cached and cached[0] == mtime:
                return cached[1]
        course = read_json(path / "course.json", default={}) or {}
        syllabus = read_json(path / "syllabus.json", default={}) or {}
        if not course.get("id"):
            return None
        manifest = Manifest.load(path)
        dirs = {
            int(k.split(":", 1)[1]): v.get("dir")
            for k, v in manifest.data["objects"].items()
            if k.startswith("lesson:") and v.get("dir")
        }
        lessons: list[LessonEntry] = []
        index = 0
        for section in syllabus.get("sections", []):
            for unit in section.get("units", []):
                lesson_id = unit.get("lesson_id")
                if not lesson_id or not unit.get("available", True):
                    continue
                index += 1
                rel = dirs.get(lesson_id)
                lessons.append(
                    LessonEntry(
                        id=lesson_id,
                        title=unit.get("lesson_title") or f"Урок {lesson_id}",
                        index=index,
                        dir=(path / rel) if rel else None,
                        step_ids=list(unit.get("steps") or []),
                        section_title=section.get("title") or "",
                        section_position=section.get("position") or 0,
                    )
                )
        files = manifest.files
        media = {k: rel for k, rel in manifest.data["media"].items() if files.get(rel, {}).get("status", DOWNLOADED) == DOWNLOADED and (path / rel).is_file()}
        data = CourseData(
            id=int(course["id"]),
            title=course.get("title") or path.name,
            path=path,
            course=course,
            sections=syllabus.get("sections", []),
            lessons=lessons,
            media=media,
            stepik_progress=read_json(path / "progress.json", default={}) or {},
        )
        with self._lock:
            self._cache[path] = (mtime, data)
        return data

    @staticmethod
    def load_steps(lesson: LessonEntry) -> list[dict[str, Any]]:
        """Step JSONs of a lesson (with saved attempts/submissions), ordered by position."""
        if not lesson.dir:
            return []
        steps = []
        for path in sorted((lesson.dir / "steps").glob("step_[0-9][0-9][0-9].json")):
            step = read_json(path, default=None)
            if not isinstance(step, dict):
                continue
            extra = read_json(path.with_name(f"{path.stem}.progress.json"), default={}) or {}
            step["_attempts"] = extra.get("attempts") or []
            step["_submissions"] = extra.get("submissions") or []
            steps.append(step)
        order = {sid: i for i, sid in enumerate(lesson.step_ids)}
        return sorted(steps, key=lambda s: (order.get(int(s.get("id") or 0), 10_000), s.get("position") or 0))
