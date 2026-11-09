"""Тесты манифеста и защиты от повторной загрузки (разделы 10, 15.10 «Манифест и повторная загрузка»)."""

from pathlib import Path

import pytest

import config
import exporters
from api_client import ApiClient
from core.options import BackupOptions
from core.verify_service import fix_course, verify_course
from storage.manifest import FileStatus, load_manifest
from tests.conftest import VIDEO_720_URL, FakeStepik, course_dir_of, run_backup

VIDEO_PATH = 'videos/5002_720p.mp4'


def test_first_backup_creates_archive_structure(client: ApiClient, courses_dir: Path) -> None:
    """Первая копия: структура раздела 5.1 и 6 медиафайлов."""
    report = run_backup(client, courses_dir)

    course_dir = course_dir_of(courses_dir)
    expected = [
        'course.json',
        'syllabus.json',
        'README.md',
        'manifest.json',
        'lessons/001_500_urok-pervyy/lesson.md',
        'lessons/001_500_urok-pervyy/steps/step_01_5000.json',
        'lessons/001_500_urok-pervyy/steps/step_02_5001.md',
        VIDEO_PATH,
        'videos/5002_thumb.jpg',
        'videos/5002_ru.srt',
    ]
    assert [path for path in expected if not (course_dir / path).is_file()] == []
    assert report['files']['downloaded'] == 6


def test_repeated_backup_makes_no_media_requests(client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """Повторный backup неизменённого курса — ни одного запроса к медиа, включая HEAD."""
    run_backup(client, courses_dir)
    requests_before = len(fake_stepik.media_requests())

    report = run_backup(client, courses_dir)

    assert len(fake_stepik.media_requests()) == requests_before
    assert report['files']['downloaded'] == 0 and report['files']['skipped'] == 6


def test_changed_update_date_updates_only_that_step(
    client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik
) -> None:
    """Изменился update_date шага — переписывается только этот шаг, старая версия — в history/."""
    run_backup(client, courses_dir)
    fake_stepik.data['steps']['5001']['update_date'] = '2025-01-01T00:00:00Z'
    fake_stepik.data['steps']['5001']['block']['text'] = '<p>Новое условие</p>'

    report = run_backup(client, courses_dir)

    course_dir = course_dir_of(courses_dir)
    assert report['steps'] == {'added': 0, 'updated': 1, 'unchanged': 2, 'unavailable': 0}
    assert (course_dir / 'history' / '5001' / '2024-01-01T00-00-00Z.json').is_file()
    assert 'Новое условие' in (course_dir / 'lessons/001_500_urok-pervyy/steps/step_02_5001.md').read_text(
        encoding='utf-8'
    )


def test_deleted_file_is_downloaded_alone(client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """Удалённый с диска файл загружается, остальные — нет."""
    run_backup(client, courses_dir)
    (course_dir_of(courses_dir) / VIDEO_PATH).unlink()
    downloads_before = len(fake_stepik.media_downloads())

    report = run_backup(client, courses_dir)

    new_downloads = fake_stepik.media_downloads()[downloads_before:]
    assert [call['url'] for call in new_downloads] == [VIDEO_720_URL]
    assert report['files']['downloaded'] == 1


def test_interrupted_download_resumes_with_range(client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """Обрыв — .part и статус partial; следующий запуск докачивает с Range."""
    fake_stepik.truncate_once[VIDEO_720_URL] = 6000
    run_backup(client, courses_dir)
    course_dir = course_dir_of(courses_dir)
    manifest = load_manifest(course_dir) or {}
    assert manifest['files'][VIDEO_PATH]['status'] == FileStatus.PARTIAL

    report = run_backup(client, courses_dir)

    resume_calls = [call for call in fake_stepik.media_downloads() if call['headers'].get('Range') == 'bytes=6000-']
    assert resume_calls and report['files']['resumed'] == 1
    assert (course_dir / VIDEO_PATH).read_bytes() == fake_stepik.files[VIDEO_720_URL]


def test_server_without_range_restarts_download(client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """Ответ 200 вместо 206 на докачку — файл загружается заново, а не дописывается."""
    fake_stepik.truncate_once[VIDEO_720_URL] = 6000
    run_backup(client, courses_dir)
    fake_stepik.ignore_range = True

    run_backup(client, courses_dir)

    assert (course_dir_of(courses_dir) / VIDEO_PATH).read_bytes() == fake_stepik.files[VIDEO_720_URL]


def test_verify_finds_corrupted_and_fix_downloads_only_it(
    client: ApiClient,
    courses_dir: Path,
    fake_stepik: FakeStepik,
) -> None:
    """Повреждённый файл: verify находит, --fix загружает только его."""
    run_backup(client, courses_dir)
    course_dir = course_dir_of(courses_dir)
    video = course_dir / VIDEO_PATH
    video.write_bytes(b'X' * video.stat().st_size)
    downloads_before = len(fake_stepik.media_downloads())

    result = verify_course(course_dir)
    summary = fix_course(client, course_dir)

    assert result['corrupted'] == [VIDEO_PATH]
    assert [call['url'] for call in fake_stepik.media_downloads()[downloads_before:]] == [VIDEO_720_URL]
    assert summary.downloaded == 1 and verify_course(course_dir)['corrupted'] == []


def test_broken_manifest_is_rebuilt_without_downloads(
    client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik
) -> None:
    """Повреждённый манифест восстанавливается по файлам, медиа не загружаются; старый файл сохраняется."""
    run_backup(client, courses_dir)
    course_dir = course_dir_of(courses_dir)
    (course_dir / 'manifest.json').write_text('{broken', encoding='utf-8')
    downloads_before = len(fake_stepik.media_downloads())

    report = run_backup(client, courses_dir)

    assert len(fake_stepik.media_downloads()) == downloads_before
    assert report['files']['downloaded'] == 0
    assert list(course_dir.glob('manifest.json.broken-*'))


def test_export_version_change_rebuilds_markdown_without_network(
    client: ApiClient,
    courses_dir: Path,
    fake_stepik: FakeStepik,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Новая EXPORT_VERSION — Markdown пересобирается без запросов к медиафайлам."""
    run_backup(client, courses_dir)
    course_dir = course_dir_of(courses_dir)
    step_md = course_dir / 'lessons/001_500_urok-pervyy/steps/step_01_5000.md'
    step_md.write_text('устаревший формат', encoding='utf-8')
    requests_before = len(fake_stepik.media_requests())
    monkeypatch.setattr(exporters, 'EXPORT_VERSION', exporters.EXPORT_VERSION + 1)

    run_backup(client, courses_dir)

    assert len(fake_stepik.media_requests()) == requests_before
    assert '# Урок первый — шаг 1' in step_md.read_text(encoding='utf-8')
    assert (load_manifest(course_dir) or {})['export_version'] == exporters.EXPORT_VERSION


def test_unavailable_file_is_skipped_without_retry_flag(
    client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik
) -> None:
    """Файл со статусом unavailable не запрашивается снова без --retry-unavailable."""
    picture_url = 'https://stepik.org/media/pic.png'
    fake_stepik.denied_urls.add(picture_url)
    run_backup(client, courses_dir)
    calls_before = len(fake_stepik.media_requests())

    run_backup(client, courses_dir)
    repeated = [call for call in fake_stepik.media_requests()[calls_before:] if call['url'] == picture_url]
    fake_stepik.denied_urls.clear()
    report = run_backup(client, courses_dir, BackupOptions(retry_unavailable=True))

    assert repeated == []
    assert report['files']['downloaded'] == 1


def test_size_limit_marks_file_unavailable(
    client: ApiClient,
    courses_dir: Path,
    fake_stepik: FakeStepik,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Видео больше MAX_VIDEO_MB — статус unavailable, причина size_limit."""
    monkeypatch.setattr(config, 'MAX_VIDEO_MB', 1)
    fake_stepik.files[VIDEO_720_URL] = b'0' * (2 * 1024 * 1024)

    run_backup(client, courses_dir)

    record = (load_manifest(course_dir_of(courses_dir)) or {})['files'][VIDEO_PATH]
    assert record['status'] == FileStatus.UNAVAILABLE and record['reason'] == 'size_limit'
