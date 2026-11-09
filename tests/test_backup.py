"""Backup, incremental sync, resume, verify/fix, manifest recovery — against a fake API."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from api_client import StepikClient
from backup_manager import BackupManager, BackupOptions
from core.media_service import pick_video_url
from core.sync_service import SyncService
from storage.manifest import Manifest
from tests.conftest import FakeSession
from utils import atomic_write_text

COURSE = "10_testovyy-kurs"
L1 = "lessons/001_urok-1"
L2 = "lessons/002_urok-2"


@pytest.fixture
def env(settings, fake_stepik):
    session = FakeSession(fake_stepik.handle)
    client = StepikClient(settings, token_provider=lambda force: "T", session=session, sleep=lambda s: None)
    return BackupManager(settings, client), session, fake_stepik


def course_dir(settings):
    return settings.backup_dir / COURSE


def test_full_backup_layout(env, settings):
    manager, _, fake = env
    fake.add_video_step()
    report = manager.backup_course(10, BackupOptions())
    cd = course_dir(settings)
    for rel in [
        "course.json", "syllabus.json", "README.md", "manifest.json", "progress.json",
        f"{L1}/lesson.json", f"{L1}/lesson.md", f"{L1}/steps/step_001.json", f"{L1}/steps/step_001.md",
        f"{L1}/steps/step_002.md", f"{L2}/steps/step_001.md", "videos/5002_720.mp4", "videos/5002_thumb.jpg",
    ]:
        assert (cd / rel).is_file(), rel
    assert report.images == 3 and report.attachments == 2 and report.videos == 1  # cover, pic, thumb; csv + subtitles
    assert report.files_downloaded == 6
    assert (cd / "videos/5002_ru.srt").is_file()
    assert "https://example.com/page" in report.external
    step_md = (cd / f"{L1}/steps/step_001.md").read_text(encoding="utf-8")
    assert "](../../../images/" in step_md and "](../../../attachments/" in step_md
    video_md = (cd / f"{L2}/steps/step_001.md").read_text(encoding="utf-8")
    assert 'src="../../../videos/5002_720.mp4"' in video_md and 'poster="../../../videos/5002_thumb.jpg"' in video_md
    manifest = Manifest.load(cd)
    entry = manifest.files["videos/5002_720.mp4"]
    assert entry["status"] == "downloaded" and entry["source_url"].endswith("720.mp4") and entry["size"] == 15000
    assert json.loads((cd / "progress.json").read_text(encoding="utf-8"))["steps"]["5000"]["is_passed"] is True


def test_repeat_backup_downloads_nothing(env):
    manager, session, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions())
    before = len(session.calls)
    report = manager.backup_course(10, BackupOptions())
    new_calls = session.calls[before:]
    assert fake.media_gets(new_calls) == []
    assert not any(c["method"] == "HEAD" for c in new_calls)
    assert report.files_downloaded == 0 and report.added == [] and report.updated == []
    assert len(report.skipped) > 10


def test_changed_step_updates_only_that_step(env, settings):
    manager, _, fake = env
    manager.backup_course(10, BackupOptions())
    fake.steps[5001]["update_date"] = "2025-01-01T00:00:00Z"
    fake.steps[5001]["block"]["text"] = "<p>Новое условие</p>"
    report = manager.backup_course(10, BackupOptions())
    changed = set(report.updated)
    assert f"{L1}/steps/step_002.json" in changed and f"{L1}/steps/step_002.md" in changed
    assert not any("step_001" in r for r in changed)
    assert f"{L2}/steps/step_001.md" not in changed
    assert report.steps_changed == 1
    hist = list((course_dir(settings) / "history").rglob("step_002.json"))
    assert hist and "Сложите числа" in hist[0].read_text(encoding="utf-8")


def test_changed_step_media_is_rechecked_remotely(env, settings):
    manager, session, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions())
    url = "https://cdn.stepik.net/v/720.mp4"
    fake.files[url] = b"NEW!!" * 3500  # replaced on the CDN (different size)
    fake.steps[5002]["update_date"] = "2025-02-02T00:00:00Z"
    before = len(session.calls)
    report = manager.backup_course(10, BackupOptions())
    calls = session.calls[before:]
    probes = [c for c in calls if c["url"] == url and c["headers"].get("Range") == "bytes=0-0"]
    assert probes, "size probe via 1-byte ranged GET (CDN rejects HEAD)"
    assert report.videos == 1
    assert (course_dir(settings) / "videos/5002_720.mp4").read_bytes() == fake.files[url]


def test_deleted_file_is_redownloaded_alone(env, settings):
    manager, session, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions())
    (course_dir(settings) / "videos/5002_720.mp4").unlink()
    before = len(session.calls)
    report = manager.backup_course(10, BackupOptions())
    gets = fake.media_gets(session.calls[before:])
    assert [c["url"] for c in gets] == ["https://cdn.stepik.net/v/720.mp4"]
    assert report.files_downloaded == 1


def test_interrupted_download_resumes_with_range(env, settings):
    manager, session, fake = env
    fake.add_video_step()
    fake.truncate_once["https://cdn.stepik.net/v/720.mp4"] = 6000
    report = manager.backup_course(10, BackupOptions())
    cd = course_dir(settings)
    part = cd / "videos/5002_720.mp4.part"
    assert part.is_file() and part.stat().st_size == 6000
    assert any("720.mp4" in f for f in report.failed)
    assert Manifest.load(cd).files["videos/5002_720.mp4"]["status"] == "partial"
    before = len(session.calls)
    manager.backup_course(10, BackupOptions())
    gets = [c for c in fake.media_gets(session.calls[before:]) if c["url"].endswith("720.mp4")]
    assert gets and gets[0]["headers"].get("Range") == "bytes=6000-"
    assert (cd / "videos/5002_720.mp4").read_bytes() == fake.files["https://cdn.stepik.net/v/720.mp4"]
    assert not part.exists()
    assert Manifest.load(cd).files["videos/5002_720.mp4"]["status"] == "downloaded"


def test_verify_and_fix_only_broken_file(env, settings):
    manager, session, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions())
    cd = course_dir(settings)
    video = cd / "videos/5002_720.mp4"
    video.write_bytes(b"X" * video.stat().st_size)  # same size, wrong content
    service = SyncService(manager)
    result = service.verify()[10]
    assert result["corrupted"] == ["videos/5002_720.mp4"] and result["missing"] == []
    assert Manifest.load(cd).files["videos/5002_720.mp4"]["status"] == "corrupted"
    before = len(session.calls)
    fixed = service.verify(fix=True)[10]
    assert fixed["fixed"] == ["videos/5002_720.mp4"] and fixed["fix_failed"] == []
    gets = fake.media_gets(session.calls[before:])
    assert [c["url"] for c in gets] == ["https://cdn.stepik.net/v/720.mp4"]
    assert video.read_bytes() == fake.files["https://cdn.stepik.net/v/720.mp4"]
    assert service.verify()[10]["corrupted"] == []


def test_verify_fix_restores_markdown_without_media(env, settings):
    manager, session, fake = env
    manager.backup_course(10, BackupOptions())
    md = course_dir(settings) / f"{L1}/steps/step_002.md"
    atomic_write_text(md, "испорчено")
    before = len(session.calls)
    res = SyncService(manager).verify(fix=True)[10]
    assert res["fixed"] == [f"{L1}/steps/step_002.md"]
    assert "Сложите числа" in md.read_text(encoding="utf-8")
    assert fake.media_gets(session.calls[before:]) == []


def test_unavailable_not_retried_unless_asked(env):
    manager, session, fake = env
    fake.denied_files.add("https://stepik.org/media/pic.png")
    report = manager.backup_course(10, BackupOptions())
    assert any("pic.png" in u for u in report.unavailable)
    before = len(session.calls)
    manager.backup_course(10, BackupOptions())
    assert not any(c["url"].endswith("pic.png") for c in session.calls[before:])
    fake.denied_files.clear()
    report = manager.backup_course(10, BackupOptions(retry_unavailable=True))
    assert report.images == 1


def test_removed_upstream_kept_and_marked(env, settings):
    manager, _, fake = env
    manager.backup_course(10, BackupOptions())
    fake.sections[100]["units"] = [1000]
    report = manager.backup_course(10, BackupOptions())
    cd = course_dir(settings)
    assert (cd / f"{L2}/lesson.md").is_file()
    assert "lesson:501" in report.removed_upstream and "step:5002" in report.removed_upstream
    assert Manifest.load(cd).files[f"{L2}/steps/step_001.md"]["status"] == "removed_upstream"


def test_lost_manifest_is_rebuilt_without_redownload(env, settings):
    manager, session, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions())
    (course_dir(settings) / "manifest.json").write_text("{broken", encoding="utf-8")
    before = len(session.calls)
    report = manager.backup_course(10, BackupOptions())
    assert fake.media_gets(session.calls[before:]) == []
    assert report.files_downloaded == 0
    assert Manifest.load(course_dir(settings)).get_media("step-video:5002") == "videos/5002_720.mp4"


def test_rebuild_manifest_command(env, settings):
    manager, _, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions())
    service = SyncService(manager)
    counts = service.rebuild_manifests()
    assert counts[10] > 10
    assert (course_dir(settings) / "manifest.json.bak").is_file()
    assert service.verify()[10]["corrupted"] == []


def test_dry_run_writes_nothing(env, settings):
    manager, session, fake = env
    fake.add_video_step()
    report = manager.backup_course(10, BackupOptions(dry_run=True))
    assert not settings.backup_dir.exists()
    assert fake.media_gets(session.calls) == []
    d = report.dry_run
    assert d["lessons"] == 2 and d["steps"] == 3 and d["videos_to_download"] == 1
    assert d["files_to_download"] == 6 and d["video_seconds"] == 75
    assert d["video_bytes_estimate"] == 15000  # measured from HEAD: 15000 bytes / 75 s * 75 s


def test_course_level_skip(env):
    manager, _, fake = env
    options = BackupOptions()
    course = fake.courses[10]
    assert not manager.is_course_current(course, options)
    manager.backup_course(10, options)
    assert manager.is_course_current(course, options)
    assert not manager.is_course_current(course, replace(options, video_quality=1080))
    assert not manager.is_course_current({**course, "update_date": "2030-01-01T00:00:00Z"}, options)


def test_video_quality_and_flags(env, settings):
    manager, _, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions(video_quality=720))
    manager.backup_course(10, BackupOptions(video_quality="best"))
    cd = course_dir(settings)
    assert (cd / "videos/5002_720.mp4").is_file() and (cd / "videos/5002_1080.mp4").is_file()
    md = (cd / f"{L2}/steps/step_001.md").read_text(encoding="utf-8")
    assert "videos/5002_1080.mp4" in md.split("Видео на Stepik")[0]


def test_no_video_and_video_only(env, settings, fake_stepik):
    manager, session, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions(video=False))
    assert not any(c["url"].endswith(".mp4") for c in session.calls)
    report = manager.backup_course(10, BackupOptions(video_only=True))
    assert report.videos == 1 and report.images == 0


def test_not_enough_disk_space_skips_videos(env, settings, monkeypatch):
    import shutil as _shutil

    manager, session, fake = env
    fake.add_video_step()
    monkeypatch.setattr("core.media_service.shutil.disk_usage", lambda p: _shutil._ntuple_diskusage(10**9, 10**9 - 100, 100))
    report = manager.backup_course(10, BackupOptions())
    assert report.videos == 0 and any("Недостаточно места" in u for u in report.unavailable)
    assert not any(c["url"].endswith(".mp4") for c in fake.media_gets(session.calls))


def test_locked_step_reported_and_marked(env, settings):
    manager, _, fake = env
    fake.steps[5002]["block"] = None
    report = manager.backup_course(10, BackupOptions())
    assert any("step:5002" in u for u in report.unavailable)
    md = (course_dir(settings) / f"{L2}/steps/step_001.md").read_text(encoding="utf-8")
    assert "содержимое недоступно" in md


def test_unknown_type_reported(env):
    manager, _, _ = env
    assert "puzzle-xyz" in manager.backup_course(10, BackupOptions()).unknown_types


def test_json_only_and_no_media(env, settings):
    manager, session, fake = env
    manager.backup_course(10, BackupOptions(fmt="json", media=False))
    cd = course_dir(settings)
    assert (cd / f"{L1}/steps/step_001.json").is_file()
    assert not (cd / f"{L1}/steps/step_001.md").exists()
    assert fake.media_gets(session.calls) == []


def test_pick_video_url():
    video = {"urls": [{"quality": "1080", "url": "a.mp4"}, {"quality": "720", "url": "b.mp4"}, {"quality": "360", "url": "c.mp4"}]}
    assert pick_video_url(video, 720) == ("b.mp4", 720)
    assert pick_video_url(video, 540) == ("c.mp4", 360)
    assert pick_video_url(video, "best") == ("a.mp4", 1080)
    assert pick_video_url(video, "worst") == ("c.mp4", 360)
    assert pick_video_url({"urls": [{"quality": "1080", "url": "a.mp4"}]}, 360) == ("a.mp4", 1080)
    assert pick_video_url({"urls": [{"quality": "720", "url": "s.m3u8"}]}, 720) is None  # stream, not a file


def test_atomic_write_leaves_no_temp_files(tmp_path):
    target = tmp_path / "a" / "f.txt"
    atomic_write_text(target, "1")
    atomic_write_text(target, "2")
    assert target.read_text() == "2"
    assert [p.name for p in target.parent.iterdir()] == ["f.txt"]


def test_export_version_change_rerenders_without_media_requests(env, settings, monkeypatch):
    manager, session, fake = env
    fake.add_video_step()
    manager.backup_course(10, BackupOptions())
    monkeypatch.setattr("backup_manager.EXPORT_VERSION", 999)
    monkeypatch.setattr("exporters.markdown.BLOCK_LABELS", {**__import__("exporters.markdown", fromlist=["x"]).BLOCK_LABELS, "code": "Задача (новый формат)"})
    monkeypatch.setattr("backup_manager.BLOCK_LABELS", __import__("exporters.markdown", fromlist=["x"]).BLOCK_LABELS)
    before = len(session.calls)
    report = manager.backup_course(10, BackupOptions())
    assert fake.media_gets(session.calls[before:]) == []
    assert not any(c["url"] in fake.files for c in session.calls[before:])  # no probes either
    assert f"{L1}/steps/step_002.md" in report.updated
    assert "Задача (новый формат)" in (course_dir(settings) / f"{L1}/steps/step_002.md").read_text(encoding="utf-8")
    assert Manifest.load(course_dir(settings)).data["export_version"] == 999
