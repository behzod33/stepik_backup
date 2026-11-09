"""Images, attachments and videos: planning, resumable parallel downloads, disk-space checks."""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from tqdm import tqdm

from api_client import ApiError, ForbiddenError, NotFoundError, StepikClient
from config import Settings
from storage.json_storage import CourseStorage
from storage.manifest import CORRUPTED, DOWNLOADED, MISSING, PARTIAL, UNAVAILABLE
from utils import normalize_url, rel_posix, safe_segment, sha256_file, slugify

logger = logging.getLogger(__name__)

KIND_DIRS = {"image": "images", "attachment": "attachments", "video": "videos", "thumb": "videos", "subtitle": "videos"}
REPORT_COUNTERS = {"image": "images", "thumb": "images", "attachment": "attachments", "subtitle": "attachments", "video": "videos"}
# Fallback bitrate (bytes per second of video) when no sample could be measured.
FALLBACK_BYTES_PER_SEC = {240: 25_000, 360: 45_000, 540: 80_000, 720: 120_000, 1080: 250_000}

SKIP, DOWNLOAD, RESUME, SKIP_UNAVAILABLE = "skip", "download", "resume", "skip-unavailable"


class SizeLimitError(Exception):
    """File exceeds the configured limit."""


class IncompleteDownloadError(Exception):
    """Fewer bytes received than announced; the ``.part`` file is kept for resuming."""


@dataclass
class MediaJob:
    """One file to keep locally."""

    url: str
    rel: str
    kind: str
    keys: tuple[str, ...] = ()
    source_updated: str | None = None
    check_remote: bool = False
    duration: float | None = None
    quality: int | None = None


def direct_url(url: str) -> str:
    """GitHub ``/blob/`` pages → raw file URL; other URLs unchanged."""
    parsed = urlparse(url)
    parts = parsed.path.split("/")
    if parsed.hostname == "github.com" and len(parts) > 4 and parts[3] == "blob":
        return f"https://raw.githubusercontent.com/{parts[1]}/{parts[2]}/{'/'.join(parts[4:])}"
    return url


def pick_video_url(video: dict[str, Any], quality: int | str) -> tuple[str, int] | None:
    """Choose a video URL.

    ``best`` → highest, ``worst`` → lowest, number → nearest not above it; if every variant
    is above the requested one — the nearest above (closest to the request).
    """
    variants: list[tuple[int, str]] = []
    for item in video.get("urls") or []:
        q = str(item.get("quality", "")).rstrip("p")
        url = item.get("url") or ""
        if url and q.isdigit() and urlparse(url).path.lower().endswith((".mp4", ".webm", ".mov", ".m4v")):
            variants.append((int(q), url))
    if not variants:
        return None
    if quality == "best":
        chosen = max(variants)
    elif quality == "worst":
        chosen = min(variants)
    else:
        lower = [v for v in variants if v[0] <= int(quality)]
        chosen = max(lower) if lower else min(variants)
    return chosen[1], chosen[0]


def file_name_for(url: str, name: str | None = None) -> str:
    """Deterministic, collision-free local name: ``<sha1[:10]>_<slug>.<ext>``."""
    short = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    original = name or unquote(Path(urlparse(url).path).name)
    stem, suffix = Path(original).stem, Path(original).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix or ""):
        suffix = ""
    return safe_segment(f"{short}_{slugify(stem, 50)}{suffix}")


class MediaService:
    """Collects media jobs for a course and downloads only what is needed."""

    def __init__(self, client: StepikClient, settings: Settings, storage: CourseStorage, options: Any) -> None:
        self.client = client
        self.settings = settings
        self.storage = storage
        self.options = options
        self.jobs: dict[str, MediaJob] = {}
        self._by_url: dict[str, str] = {}

    # --- planning ----------------------------------------------------------------
    def add(self, url: str, kind: str, *, name: str | None = None, rel: str | None = None, **extra: Any) -> MediaJob | None:
        """Register a file to keep (deduplicated by URL and target path)."""
        if not url.startswith(("http://", "https://")):
            return None
        existing_rel = self._by_url.get(url)
        if existing_rel:
            job = self.jobs[existing_rel]
            job.keys = tuple(dict.fromkeys(job.keys + tuple(extra.get("keys", ()))))
            job.check_remote = job.check_remote or bool(extra.get("check_remote"))
            return job
        if rel is None:
            rel = self.storage.manifest.get_media(url) or f"{KIND_DIRS[kind]}/{file_name_for(url, name)}"
        job = MediaJob(url=url, rel=rel, kind=kind, **extra)
        self.jobs[rel] = job
        self._by_url[url] = rel
        return job

    def add_video(self, step_id: int, video: dict[str, Any], source_updated: str | None, check_remote: bool) -> None:
        """Register the video file and thumbnail of a video step."""
        if self.options.want_video:
            picked = pick_video_url(video, self.options.video_quality)
            if picked:
                url, quality = picked
                suffix = Path(urlparse(url).path).suffix.lower() or ".mp4"
                self.add(
                    url, "video", rel=f"videos/{step_id}_{quality}{suffix}", keys=(f"step-video:{step_id}",),
                    source_updated=source_updated, check_remote=check_remote, duration=video.get("duration"), quality=quality,
                )
            elif video.get("urls"):
                self.storage.report.add("unavailable", f"step:{step_id} видео: нет прямой ссылки на файл (поток/защита)")
        thumb = video.get("thumbnail")
        if thumb and (self.options.want_images or self.options.want_video):
            suffix = Path(urlparse(thumb).path).suffix.lower() or ".jpg"
            self.add(thumb, "thumb", rel=f"videos/{step_id}_thumb{suffix}", keys=(f"step-thumb:{step_id}",), source_updated=source_updated)

    def decide(self, job: MediaJob) -> str:
        """Decide without network whether a file must be (re)downloaded."""
        manifest = self.storage.manifest
        path = self.storage.course_dir / job.rel
        entry = manifest.get_file(job.rel)
        if self.options.force:
            return DOWNLOAD
        if entry and entry.get("status") == UNAVAILABLE and not self.options.retry_unavailable:
            return SKIP_UNAVAILABLE
        if path.with_name(path.name + ".part").is_file():
            return RESUME
        if path.is_file():
            if entry is None:
                return SKIP  # complete file from an earlier run (atomic rename) — adopt it
            same_size = entry.get("size") == path.stat().st_size
            same_url = normalize_url(entry.get("source_url") or job.url) == normalize_url(job.url)
            if same_size and same_url and entry.get("status", DOWNLOADED) in (DOWNLOADED, MISSING):
                return SKIP
        return DOWNLOAD

    # --- execution ---------------------------------------------------------------
    def run(self, dry_run: bool = False) -> dict[str, Any]:
        """Download all needed files (parallel); returns a plan/estimate summary."""
        plan: dict[str, list[MediaJob]] = {SKIP: [], DOWNLOAD: [], RESUME: [], SKIP_UNAVAILABLE: []}
        for job in self.jobs.values():
            decision = self.decide(job)
            if decision == SKIP and job.check_remote and not dry_run and self._changed_remotely(job):
                decision = DOWNLOAD
            plan[decision].append(job)

        for job in plan[SKIP]:
            self._adopt(job)
        for job in plan[SKIP_UNAVAILABLE]:
            entry = self.storage.manifest.get_file(job.rel) or {}
            self.storage.report.add("unavailable", f"{job.url} ({entry.get('reason', 'недоступен')}; повтор: --retry-unavailable)")

        todo = plan[DOWNLOAD] + plan[RESUME]
        summary = self._estimate(todo, sample=dry_run)
        if dry_run or not todo:
            return summary

        videos = [j for j in todo if j.kind == "video"]
        if videos and not self._enough_space(videos):
            todo = [j for j in todo if j.kind != "video"]

        workers = max(1, self.settings.download_workers)
        bar = tqdm(total=len(todo), unit="файл", desc="  медиа", leave=False, dynamic_ncols=True)
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(self._download_job, job): job for job in todo}
                for future in as_completed(futures):
                    future.result()
                    bar.update(1)
                    bar.set_postfix_str(f"{self.storage.report.bytes_downloaded / 1024 / 1024:.1f} МБ")
        finally:
            bar.close()
            self.storage.manifest.save()
        return summary

    def _adopt(self, job: MediaJob) -> None:
        """Keep an existing file: make sure manifest/media map know it, without hashing known files."""
        manifest = self.storage.manifest
        path = self.storage.course_dir / job.rel
        entry = manifest.get_file(job.rel)
        if entry is None:
            manifest.set_file(job.rel, sha256_file(path), path.stat().st_size, DOWNLOADED, source_url=job.url, source_updated=job.source_updated)
        elif entry.get("status") == MISSING:
            manifest.set_status(job.rel, DOWNLOADED)
        self._map(job, job.rel)
        self.storage.report.record("skipped", job.rel)

    def _map(self, job: MediaJob, rel: str) -> None:
        self.storage.manifest.set_media(job.url, rel)
        for key in job.keys:
            self.storage.manifest.set_media(key, rel)

    def _changed_remotely(self, job: MediaJob) -> bool:
        """HEAD check (Content-Length / ETag / Last-Modified) for files of changed steps."""
        entry = self.storage.manifest.get_file(job.rel) or {}
        try:
            remote = self.client.probe(direct_url(job.url))
        except ApiError:
            return False
        if remote["size"] is not None and entry.get("size") is not None and remote["size"] != entry["size"]:
            return True
        return any(remote.get(key) and entry.get(key) and remote[key] != entry[key] for key in ("etag", "last_modified"))

    def _limit_bytes(self, job: MediaJob) -> int | None:
        mb = self.settings.max_video_mb if job.kind == "video" else self.settings.max_media_mb
        return mb * 1024 * 1024 if mb else None

    def _download_job(self, job: MediaJob) -> None:
        report = self.storage.report
        manifest = self.storage.manifest
        course_dir = self.storage.course_dir
        target = course_dir / job.rel
        part = target.with_name(target.name + ".part")
        try:
            size, sha, final_rel, headers = self._fetch(job, target, part)
        except SizeLimitError:
            part.unlink(missing_ok=True)
            reason = f"больше лимита {(self._limit_bytes(job) or 0) // 1024 // 1024} МБ"
            manifest.set_status(job.rel, UNAVAILABLE, reason, source_url=job.url)
            report.add("unavailable", f"{job.url} ({reason})")
        except (ForbiddenError, NotFoundError) as exc:
            part.unlink(missing_ok=True)
            manifest.set_status(job.rel, UNAVAILABLE, str(exc), source_url=job.url)
            report.add("unavailable", f"{job.url} ({exc})")
        except (ApiError, OSError, IncompleteDownloadError) as exc:
            if part.is_file():
                manifest.set_status(job.rel, PARTIAL, f"прервано: {exc}", source_url=job.url, part_size=part.stat().st_size)
            logger.warning("Не удалось скачать %s: %s", urlparse(job.url).path, exc)
            report.add("failed", f"{job.url} ({exc})")
        else:
            existed_entry = manifest.get_file(final_rel)
            manifest.set_file(
                final_rel, sha, size, DOWNLOADED, source_url=job.url, source_updated=job.source_updated,
                etag=headers.get("ETag"), last_modified=headers.get("Last-Modified"),
            )
            self._map(job, final_rel)
            status = "updated" if existed_entry and existed_entry.get("status") in (DOWNLOADED, CORRUPTED, MISSING) else "added"
            report.record(status, final_rel)
            report.add(REPORT_COUNTERS[job.kind], 1)
            report.add("files_downloaded", 1)
        finally:
            manifest.save()  # persisted after every file: an interruption never loses finished downloads

    def _fetch(self, job: MediaJob, target: Path, part: Path) -> tuple[int, str, str, dict[str, str]]:
        url = direct_url(job.url)
        offset = part.stat().st_size if part.is_file() else 0
        response = self.client.download(url, {"Range": f"bytes={offset}-"} if offset else None)
        if response.status_code == 416:  # stale part file — start over
            response.close()
            part.unlink(missing_ok=True)
            offset = 0
            response = self.client.download(url)
        try:
            headers = {k: v for k, v in response.headers.items() if k in ("ETag", "Last-Modified", "Content-Type")}
            if response.status_code == 206 and offset:
                mode = "ab"
                content_range = response.headers.get("Content-Range", "")
                total = int(content_range.rsplit("/", 1)[-1]) if content_range.rsplit("/", 1)[-1].isdigit() else None
            else:
                mode, offset = "wb", 0
                length = response.headers.get("Content-Length")
                total = int(length) if length and length.isdigit() else None
            limit = self._limit_bytes(job)
            if limit and total and total > limit:
                raise SizeLimitError(job.url)
            part.parent.mkdir(parents=True, exist_ok=True)
            received = offset
            with part.open(mode) as fh:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    received += len(chunk)
                    if limit and received > limit:
                        raise SizeLimitError(job.url)
                    fh.write(chunk)
                    self.storage.report.add("bytes_downloaded", len(chunk))
                fh.flush()
                os.fsync(fh.fileno())
        finally:
            response.close()
        size = part.stat().st_size
        if total is not None and size != total:
            raise IncompleteDownloadError(f"получено {size} из {total} байт")
        final = target
        if not target.suffix and headers.get("Content-Type"):
            ext = mimetypes.guess_extension(headers["Content-Type"].split(";")[0].strip()) or ""
            final = target.with_name(target.name + ext)
        sha = sha256_file(part)
        os.replace(part, final)
        return size, sha, self.storage.rel(final), headers

    # --- estimates & disk space -------------------------------------------------
    def _estimate(self, todo: list[MediaJob], sample: bool) -> dict[str, Any]:
        videos = [j for j in todo if j.kind == "video"]
        rates: dict[int, float] = {}
        if sample:
            for job in videos[:3]:  # measure real bitrate on a few files (HEAD / 1-byte ranged GET)
                try:
                    size = self.client.probe(job.url)["size"]
                except ApiError:
                    continue
                if size and job.duration:
                    rates.setdefault(job.quality or 0, size / max(1.0, float(job.duration)))
        total_video = 0.0
        for job in videos:
            rate = rates.get(job.quality or 0) or FALLBACK_BYTES_PER_SEC.get(job.quality or 720, 120_000)
            total_video += rate * float(job.duration or 0)
        return {
            "files_to_download": len(todo),
            "files_skipped": len(self.jobs) - len(todo),
            "videos_to_download": len(videos),
            "video_seconds": int(sum(float(j.duration or 0) for j in videos)),
            "video_bytes_estimate": int(total_video),
            "images_to_download": sum(1 for j in todo if j.kind in ("image", "thumb")),
            "attachments_to_download": sum(1 for j in todo if j.kind in ("attachment", "subtitle")),
            "bitrate_measured": bool(rates),
        }

    def _enough_space(self, videos: list[MediaJob]) -> bool:
        """Probe every pending video's size, compare the total with free disk space (minus reserve)."""
        needed = 0
        for job in videos:
            try:
                size = self.client.probe(job.url)["size"]
            except ApiError:
                size = None
            done = (self.storage.course_dir / job.rel).with_name(Path(job.rel).name + ".part")
            already = done.stat().st_size if done.is_file() else 0
            fallback = int(float(job.duration or 0) * FALLBACK_BYTES_PER_SEC.get(job.quality or 720, 120_000))
            needed += (size if size else fallback) - already
        self.storage.course_dir.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.storage.course_dir).free - self.settings.min_free_space_mb * 1024 * 1024
        if needed > free:
            msg = (
                f"Недостаточно места для видео: нужно ≈{needed / 1024**3:.2f} ГБ, свободно "
                f"{max(free, 0) / 1024**3:.2f} ГБ (с учётом резерва {self.settings.min_free_space_mb} МБ). Видео пропущены."
            )
            print("  " + msg, flush=True)
            logger.warning(msg)
            self.storage.report.add("unavailable", f"видео курса: {msg}")
            return False
        return True

    def relative_map(self, from_dir: Path) -> dict[str, str]:
        """URL/key → path relative to ``from_dir`` for every locally available media file."""
        course_dir = self.storage.course_dir
        files = self.storage.manifest.files
        return {
            url: rel_posix(course_dir / rel, from_dir)
            for url, rel in self.storage.manifest.data["media"].items()
            if files.get(rel, {}).get("status", DOWNLOADED) == DOWNLOADED
        }
