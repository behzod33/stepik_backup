"""Backup / incremental sync of one course: structure, steps, Markdown, media, manifest."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from api_client import ApiError, StepikClient
from config import Settings
from core.course_service import CourseService
from core.lesson_service import LessonService
from core.media_service import MediaService, file_name_for, pick_video_url
from exporters.markdown import (
    BLOCK_LABELS,
    StepContext,
    absolutize,
    extract_media,
    render_course_readme,
    render_lesson,
    render_step,
)
from storage.json_storage import CourseStorage
from storage.manifest import (
    DOWNLOADED,
    MANIFEST_NAME,
    REMOVED_UPSTREAM,
    Manifest,
    SyncReport,
    now_iso,
)
from utils import dumps_json, read_json, sha256_bytes, sha256_file, translit_slug

logger = logging.getLogger(__name__)

FORMATS = ("json", "markdown", "both")
# Bump when Markdown/JSON layout changes so content is re-rendered (no re-download).
EXPORT_VERSION = 5
NO_SUBMISSION_TYPES = {"text", "video"}


@dataclass
class BackupOptions:
    """User-selected options for a backup run."""

    fmt: str = "both"
    force: bool = False
    media: bool = True
    submissions: bool = False
    video: bool = True
    video_quality: int | str = 720
    video_only: bool = False
    retry_unavailable: bool = False
    dry_run: bool = False

    @property
    def want_json(self) -> bool:
        """Raw JSON per lesson/step requested."""
        return self.fmt in ("json", "both")

    @property
    def want_markdown(self) -> bool:
        """Markdown requested."""
        return self.fmt in ("markdown", "both")

    @property
    def want_images(self) -> bool:
        """Images (incl. video thumbnails) are downloaded."""
        return self.media and not self.video_only

    @property
    def want_attachments(self) -> bool:
        """Attachments and linked files are downloaded."""
        return self.media and not self.video_only

    @property
    def want_video(self) -> bool:
        """Videos are downloaded."""
        return self.media and (self.video or self.video_only)

    def formats(self) -> list[str]:
        """Concrete formats list."""
        return [f for f, on in (("json", self.want_json), ("markdown", self.want_markdown)) if on]

    def signature(self) -> dict[str, Any]:
        """What a 'current' backup must have been made with."""
        return {
            "formats": self.formats(),
            "images": self.want_images,
            "attachments": self.want_attachments,
            "video_quality": self.video_quality if self.want_video else None,
            "submissions": self.submissions,
        }


def _progress_mark(progress: dict[str, Any] | None) -> list[Any] | None:
    if not progress:
        return None
    return [progress.get("score"), progress.get("n_steps_passed"), progress.get("n_steps_attempted"), progress.get("is_passed")]


class BackupManager:
    """Creates and incrementally updates local course archives. Never deletes local files."""

    def __init__(
        self,
        settings: Settings,
        client: StepikClient,
        courses: CourseService | None = None,
        lessons: LessonService | None = None,
    ) -> None:
        self.settings = settings
        self.client = client
        self.courses = courses or CourseService(client)
        self.lessons = lessons or LessonService(client)

    # --- paths ------------------------------------------------------------------
    def find_course_dir(self, course_id: int) -> Path | None:
        """Existing local directory for a course id (matched by id, so renames don't duplicate)."""
        root = self.settings.backup_dir
        if not root.is_dir():
            return None
        for candidate in sorted(root.glob(f"{course_id}_*")):
            if candidate.is_dir() and not candidate.name.endswith(".bak"):
                return candidate
        return None

    def course_dir_for(self, course: dict[str, Any]) -> Path:
        """Directory for a course: existing one or ``<id>_<transliterated-title>``."""
        return self.find_course_dir(course["id"]) or self.settings.backup_dir / f"{course['id']}_{translit_slug(course.get('title', ''))}"

    # --- course-level skip (backup-all) -----------------------------------------------
    def is_course_current(self, course: dict[str, Any], options: BackupOptions, course_progress: dict[str, Any] | None = None) -> bool:
        """True if the local copy is complete and the course did not change on Stepik."""
        if options.force or options.retry_unavailable:
            return False
        course_dir = self.find_course_dir(course["id"])
        if not course_dir:
            return False
        manifest = Manifest.load(course_dir)
        meta = manifest.data
        if not manifest.loaded_ok or meta.get("course_update_date") != course.get("update_date"):
            return False
        if meta.get("export_version") != EXPORT_VERSION or meta.get("options") != options.signature():
            return False
        if options.submissions and meta.get("course_progress_mark") != _progress_mark(course_progress):
            return False
        for rel, entry in manifest.files.items():
            status = entry.get("status", DOWNLOADED)
            if status in ("partial", "outdated", "missing", "corrupted"):
                return False
            if status == DOWNLOADED and not (course_dir / rel).is_file():
                return False
        return True

    # --- main entry ---------------------------------------------------------------
    def backup_course(
        self,
        course_id: int,
        options: BackupOptions,
        mode: str = "backup",
        course: dict[str, Any] | None = None,
    ) -> SyncReport:
        """Backup / sync one course; only new, changed, missing or partial content is fetched."""
        report = SyncReport()
        dry = options.dry_run
        course = course or self.courses.get_course(course_id)
        course_dir = self.course_dir_for(course)
        manifest = Manifest.load(course_dir)
        if not manifest.loaded_ok and _has_content(course_dir):
            print("  manifest.json отсутствует или повреждён — восстанавливаю по файлам на диске", flush=True)
            manifest = self.rebuild_manifest(course_dir, save=not dry)
        manifest.read_only = dry
        storage = CourseStorage(course_dir, manifest, report, force=options.force, dry_run=dry)
        print(f"Курс {course['id']}: {course.get('title')}{' [dry-run]' if dry else ''}", flush=True)

        syllabus = self.courses.get_syllabus(course)
        for lesson_id in syllabus.missing_lessons:
            report.add("unavailable", f"lesson:{lesson_id} (API не выдаёт урок — нет доступа или удалён)")
        all_step_ids = [sid for ref in syllabus.lessons for sid in (ref.lesson.get("steps") or [])]
        steps_by_id = self.lessons.get_steps_bulk(all_step_ids)
        # dry-run: step progress is irrelevant for the estimate — save ~N/100 requests per course
        progresses = self.courses.get_progresses(
            [course.get("progress")] + ([] if dry else [s.get("progress") for s in steps_by_id.values()])
        )
        user_id = self.courses.current_user()["id"] if options.submissions and not dry else None

        media = MediaService(self.client, self.settings, storage, options)
        if options.want_images and course.get("cover"):
            media.add(course["cover"], "image")
        if options.want_attachments:
            for att in self.lessons.get_attachments(course_id=course["id"]):
                if att.get("file") or att.get("url"):
                    media.add(absolutize(att.get("file") or att["url"], self.settings.base_url), "attachment", name=att.get("name"))

        seen: set[str] = set()
        work: list[dict[str, Any]] = []
        for ref in syllabus.lessons:
            lesson = ref.lesson
            lkey = f"lesson:{lesson['id']}"
            seen.add(lkey)
            saved_lesson = manifest.get_object(lkey) or {}
            lesson_dir = course_dir / (saved_lesson.get("dir") or f"lessons/{ref.index:03d}_{translit_slug(lesson.get('title', ''))}")
            lesson_changed = options.force or saved_lesson.get("update_date") != lesson.get("update_date")
            # one request per lesson (~1 s each): only for new/changed lessons, and never in dry-run
            if options.want_attachments and not dry and (lesson_changed or not saved_lesson.get("attachments_checked")):
                for att in self.lessons.get_attachments(lesson_id=lesson["id"]):
                    if att.get("file") or att.get("url"):
                        media.add(absolutize(att.get("file") or att["url"], self.settings.base_url), "attachment", name=att.get("name"))
            item: dict[str, Any] = {"ref": ref, "dir": lesson_dir, "changed": lesson_changed, "steps": []}
            for sid in lesson.get("steps") or []:
                step = steps_by_id.get(sid)
                if step is None:
                    report.add("unavailable", f"step:{sid} (урок {lesson['id']}: API не выдал шаг)")
                    continue
                seen.add(f"step:{sid}")
                item["steps"].append(self._plan_step(step, lesson_dir, storage, media, options, progresses, user_id))
            work.append(item)

        media_summary = media.run(dry_run=dry)
        if dry:
            report.dry_run = {
                "course_id": course["id"],
                "title": course.get("title"),
                "lessons": len(syllabus.lessons),
                "steps": len(steps_by_id),
                "steps_new_or_changed": sum(1 for it in work for s in it["steps"] if s["changed"]),
                "unavailable": len(report.unavailable),
                **media_summary,
            }
            return report

        course_dir.mkdir(parents=True, exist_ok=True)
        storage.write_json(course_dir / "course.json", course, source_updated=course.get("update_date"))
        syllabus_json = syllabus.to_json()
        storage.write_json(course_dir / "syllabus.json", syllabus_json)
        storage.write_json(
            course_dir / "progress.json",
            {
                "course": progresses.get(course.get("progress") or ""),
                "steps": {
                    str(s["id"]): {k: p.get(k) for k in ("is_passed", "score", "cost", "last_viewed")}
                    for s in steps_by_id.values()
                    if (p := progresses.get(s.get("progress") or ""))
                },
            },
        )

        lesson_dirs: dict[int, str] = {}
        for item in work:
            self._write_lesson(item, storage, media, options)
            lesson_dirs[item["ref"].lesson["id"]] = storage.rel(item["dir"])

        self._mark_removed(seen, storage)
        if options.want_markdown:
            storage.write_text(
                course_dir / "README.md",
                render_course_readme(course, syllabus_json, lesson_dirs, self.settings.base_url, media.relative_map(course_dir)),
            )
        manifest.data.update(
            course_id=course["id"],
            title=course.get("title"),
            course_update_date=course.get("update_date"),
            export_version=EXPORT_VERSION,
            options=options.signature(),
            course_progress_mark=_progress_mark(progresses.get(course.get("progress") or "")),
        )
        manifest.add_history(report, mode)
        manifest.save()
        return report

    # --- steps --------------------------------------------------------------------
    def _plan_step(
        self,
        step: dict[str, Any],
        lesson_dir: Path,
        storage: CourseStorage,
        media: MediaService,
        options: BackupOptions,
        progresses: dict[str, dict[str, Any]],
        user_id: int | None,
    ) -> dict[str, Any]:
        """Decide what to do with a step and register its media jobs."""
        report = storage.report
        sid = step["id"]
        saved = storage.manifest.get_object(f"step:{sid}") or {}
        block = step.get("block") or {}
        name = block.get("name")
        changed = options.force or not saved or saved.get("update_date") != step.get("update_date")
        check_remote = changed and bool(saved)
        if not block:
            report.add("unavailable", f"step:{sid} (урок {step.get('lesson')}: содержимое закрыто — платный/недоступный контент)")
        elif name not in BLOCK_LABELS:
            report.add("unknown_types", name or "?")

        if block:
            found = extract_media(block.get("text"), self.settings.base_url)
            if options.want_images:
                for url in found.images:
                    media.add(url, "image", source_updated=step.get("update_date"), check_remote=check_remote)
            if options.want_attachments:
                for url in found.files:
                    media.add(url, "attachment", source_updated=step.get("update_date"), check_remote=check_remote)
            if options.want_video or options.want_attachments:
                # subtitle_files is empty in every course checked so far; its item format is not
                # confirmed by a real response, so both a plain URL and a dict are accepted.
                for i, sub in enumerate(block.get("subtitle_files") or []):
                    sub_url = sub if isinstance(sub, str) else str(sub.get("url") or sub.get("file") or "")
                    if not sub_url:
                        continue
                    lang = "" if isinstance(sub, str) else str(sub.get("language") or sub.get("lang") or "")
                    lang = translit_slug(lang or f"sub{i + 1}", 12)
                    url = absolutize(sub_url, self.settings.base_url)
                    suffix = Path(urlparse(url).path).suffix.lower() if Path(urlparse(url).path).suffix.lower() in (".srt", ".vtt") else ".srt"
                    media.add(url, "subtitle", rel=f"videos/{sid}_{lang}{suffix}", keys=(f"step-sub:{sid}:{lang}",))
            for url in found.external:
                report.add("external", url)
                if not storage.dry_run:
                    storage.manifest.data["external_links"].setdefault(url, f"step:{sid}")
            if block.get("video"):
                media.add_video(sid, block["video"], step.get("update_date"), check_remote)

        progress = progresses.get(step.get("progress") or "")
        mark = _progress_mark(progress)
        need_subs = (
            options.submissions
            and user_id is not None
            and bool(block)
            and name not in NO_SUBMISSION_TYPES
            and (changed or not saved.get("submissions") or saved.get("progress_mark") != mark)
        )
        stem = f"step_{int(step.get('position') or 0):03d}"
        progress_path = lesson_dir / "steps" / f"{stem}.progress.json"
        attempts: list[dict[str, Any]] = []
        submissions: list[dict[str, Any]] = []
        if need_subs and user_id is not None:
            try:
                attempts = self.lessons.get_my_attempts(sid, user_id)
                submissions = self.lessons.get_my_submissions(sid, user_id)
            except ApiError as exc:
                logger.info("Решения шага %s недоступны: %s", sid, exc)
        else:
            stored = read_json(progress_path, default={}) or {}
            attempts, submissions = stored.get("attempts", []), stored.get("submissions", [])
        if changed:
            report.add("steps_changed", 1)
        return {
            "step": step, "stem": stem, "changed": changed, "had_saved": bool(saved), "mark": mark,
            "attempts": attempts, "submissions": submissions, "fetched_subs": need_subs,
        }

    def _write_lesson(self, item: dict[str, Any], storage: CourseStorage, media: MediaService, options: BackupOptions) -> None:
        ref, lesson_dir = item["ref"], item["dir"]
        lesson = ref.lesson
        steps_dir = lesson_dir / "steps"
        report = storage.report
        steps_md: list[str] = []
        lesson_touched = item["changed"]
        step_map = media.relative_map(steps_dir)
        lesson_map = media.relative_map(lesson_dir)
        for plan in item["steps"]:
            step, stem = plan["step"], plan["stem"]
            json_path = steps_dir / f"{stem}.json"
            md_path = steps_dir / f"{stem}.md"
            progress_path = steps_dir / f"{stem}.progress.json"
            files: list[str] = []
            if plan["changed"] and plan["had_saved"] and json_path.is_file():
                new_hash = sha256_bytes(dumps_json(step).encode("utf-8"))
                if new_hash != sha256_file(json_path):
                    saved = storage.archive_previous([json_path, md_path], f"{lesson_dir.name}/{stem}")
                    logger.info("Шаг %s изменён, предыдущая версия: %s", step["id"], saved)
            statuses = []
            if options.want_json:
                statuses.append(storage.write_json(json_path, step, source_updated=step.get("update_date")))
                files.append(storage.rel(json_path))
            if plan["attempts"] or plan["submissions"]:
                storage.write_json(progress_path, {"attempts": plan["attempts"], "submissions": plan["submissions"]})
                files.append(storage.rel(progress_path))
            if options.want_markdown:
                ctx = StepContext(self.settings.base_url, step_map, plan["attempts"], plan["submissions"], heading_level=1)
                statuses.append(storage.write_text(md_path, render_step(step, ctx), source_updated=step.get("update_date")))
                files.append(storage.rel(md_path))
                steps_md.append(
                    render_step(step, StepContext(self.settings.base_url, lesson_map, plan["attempts"], plan["submissions"], heading_level=2))
                )
            if any(s != "skipped" for s in statuses):
                report.add("steps_saved", 1)
                lesson_touched = True
            saved_obj = storage.manifest.get_object(f"step:{step['id']}") or {}
            storage.manifest.set_object(
                f"step:{step['id']}",
                lesson=lesson["id"],
                position=step.get("position"),
                update_date=step.get("update_date"),
                type=(step.get("block") or {}).get("name"),
                files=files,
                progress_mark=plan["mark"],
                submissions=bool(plan["fetched_subs"] or saved_obj.get("submissions")),
                fetched_at=now_iso() if plan["changed"] else saved_obj.get("fetched_at"),
            )

        lesson_files = []
        if options.want_json:
            path = lesson_dir / "lesson.json"
            section = {k: ref.section.get(k) for k in ("id", "title", "position", "course")}
            if storage.write_json(path, {"lesson": lesson, "unit": ref.unit, "section": section}, source_updated=lesson.get("update_date")) != "skipped":
                lesson_touched = True
            lesson_files.append(storage.rel(path))
        if options.want_markdown:
            path = lesson_dir / "lesson.md"
            if storage.write_text(path, render_lesson(lesson, ref.section, steps_md, self.settings.base_url, lesson_map), source_updated=lesson.get("update_date")) != "skipped":
                lesson_touched = True
            lesson_files.append(storage.rel(path))
        if lesson_touched:
            report.add("lessons_saved", 1)
        storage.manifest.set_object(
            f"lesson:{lesson['id']}",
            dir=storage.rel(lesson_dir),
            index=ref.index,
            title=lesson.get("title"),
            section=ref.section.get("id"),
            update_date=lesson.get("update_date"),
            steps=list(lesson.get("steps") or []),
            files=lesson_files,
            attachments_checked=options.want_attachments or None,
        )

    def _mark_removed(self, seen: set[str], storage: CourseStorage) -> None:
        """Objects that disappeared from the API keep their files, marked ``removed_upstream``."""
        manifest = storage.manifest
        for key, meta in list(manifest.data["objects"].items()):
            if key in seen or meta.get("status") == REMOVED_UPSTREAM:
                continue
            meta["status"] = REMOVED_UPSTREAM
            meta["removed_at"] = now_iso()
            for rel in meta.get("files") or []:
                if rel in manifest.files:
                    manifest.set_status(rel, REMOVED_UPSTREAM, "объект исчез из API")
            storage.report.add("removed_upstream", key)

    # --- manifest recovery ------------------------------------------------------------
    def rebuild_manifest(self, course_dir: Path, save: bool = True) -> Manifest:
        """Recreate manifest.json from files on disk (no network): hashes, objects and media map."""
        manifest = Manifest(course_dir)
        course = read_json(course_dir / "course.json", default={}) or {}
        manifest.data.update(course_id=course.get("id"), title=course.get("title"), rebuilt_at=now_iso())
        for path in sorted(course_dir.rglob("*")):
            if not path.is_file() or path.name == MANIFEST_NAME or path.name.endswith((".part", ".tmp")):
                continue
            rel = path.relative_to(course_dir).as_posix()
            if rel.startswith("history/"):
                continue
            manifest.set_file(rel, sha256_file(path), path.stat().st_size, DOWNLOADED)

        def adopt(url: str, rel: str, *keys: str) -> None:
            if rel in manifest.files:
                manifest.files[rel]["source_url"] = url
                manifest.set_media(url, rel)
                for key in keys:
                    manifest.set_media(key, rel)

        if course.get("cover"):
            adopt(course["cover"], f"images/{file_name_for(course['cover'])}")
        for lesson_json in sorted(course_dir.glob("lessons/*/lesson.json")):
            data = read_json(lesson_json, default={}) or {}
            lesson = data.get("lesson") or {}
            if not lesson.get("id"):
                continue
            lesson_dir = lesson_json.parent
            manifest.set_object(
                f"lesson:{lesson['id']}",
                dir=lesson_dir.relative_to(course_dir).as_posix(),
                title=lesson.get("title"),
                update_date=lesson.get("update_date"),
                steps=lesson.get("steps"),
                files=[p.relative_to(course_dir).as_posix() for p in (lesson_json, lesson_dir / "lesson.md") if p.is_file()],
            )
            for step_json in sorted((lesson_dir / "steps").glob("step_[0-9][0-9][0-9].json")):
                step = read_json(step_json, default={}) or {}
                if not step.get("id"):
                    continue
                sid = step["id"]
                stem = step_json.stem
                files = [
                    p.relative_to(course_dir).as_posix()
                    for p in (step_json, step_json.with_suffix(".md"), step_json.with_name(f"{stem}.progress.json"))
                    if p.is_file()
                ]
                manifest.set_object(
                    f"step:{sid}", lesson=lesson["id"], position=step.get("position"),
                    update_date=step.get("update_date"), type=(step.get("block") or {}).get("name"), files=files,
                )
                block = step.get("block") or {}
                found = extract_media(block.get("text"), self.settings.base_url)
                for url in found.images:
                    adopt(url, f"images/{file_name_for(url)}")
                for url in found.files:
                    adopt(url, f"attachments/{file_name_for(url)}")
                video = block.get("video") or {}
                for item in video.get("urls") or []:
                    q = str(item.get("quality", ""))
                    for candidate in course_dir.glob(f"videos/{sid}_{q}.*"):
                        adopt(item["url"], candidate.relative_to(course_dir).as_posix(), f"step-video:{sid}")
                if video.get("thumbnail"):
                    for candidate in course_dir.glob(f"videos/{sid}_thumb.*"):
                        adopt(video["thumbnail"], candidate.relative_to(course_dir).as_posix(), f"step-thumb:{sid}")
        if save:
            manifest.save()
        return manifest


def _has_content(course_dir: Path) -> bool:
    return course_dir.is_dir() and any(p.name != MANIFEST_NAME for p in course_dir.iterdir())


__all__ = ["EXPORT_VERSION", "FORMATS", "BackupManager", "BackupOptions", "pick_video_url"]
