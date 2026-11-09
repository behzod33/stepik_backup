"""Тесты синхронизации: history/, removed_upstream, переименование папки урока, видео и пропуск курса (раздел 15.10)."""

from pathlib import Path

from api_client import ApiClient
from core.options import BackupOptions
from core.sync_service import is_course_up_to_date
from storage.manifest import FileStatus, load_manifest
from tests.conftest import FakeStepik, course_dir_of, run_backup


def test_step_removed_from_api_is_marked_removed_upstream(
    client: ApiClient,
    courses_dir: Path,
    fake_stepik: FakeStepik,
) -> None:
    """Урок исчез из API — файлы остаются, шаг и его медиа получают removed_upstream."""
    run_backup(client, courses_dir)
    fake_stepik.data['sections']['100']['units'] = [1000]

    run_backup(client, courses_dir)

    course_dir = course_dir_of(courses_dir)
    manifest = load_manifest(course_dir) or {}
    assert manifest['steps']['5002']['status'] == FileStatus.REMOVED_UPSTREAM
    assert manifest['files']['videos/5002_720p.mp4']['status'] == FileStatus.REMOVED_UPSTREAM
    assert (course_dir / 'videos/5002_720p.mp4').is_file()
    assert (course_dir / 'lessons/002_501_urok-vtoroy/lesson.md').is_file()


def test_lesson_folder_is_renamed_when_order_changes(
    client: ApiClient,
    courses_dir: Path,
    fake_stepik: FakeStepik,
) -> None:
    """Порядок уроков сменился — папки переименовываются через os.replace, файлы не теряются."""
    run_backup(client, courses_dir)
    fake_stepik.data['sections']['100']['units'] = [1001, 1000]

    run_backup(client, courses_dir)

    course_dir = course_dir_of(courses_dir)
    assert (course_dir / 'lessons/001_501_urok-vtoroy/steps/step_01_5002.json').is_file()
    assert (course_dir / 'lessons/002_500_urok-pervyy/steps/step_01_5000.json').is_file()
    assert not (course_dir / 'lessons/001_500_urok-pervyy').exists()
    manifest = load_manifest(course_dir) or {}
    assert manifest['steps']['5000']['json_file'].startswith('lessons/002_500_urok-pervyy/')


def test_other_video_quality_is_kept_and_new_one_is_current(client: ApiClient, courses_dir: Path) -> None:
    """Смена качества: прежний файл не удаляется, текущим становится новый."""
    run_backup(client, courses_dir)

    run_backup(client, courses_dir, BackupOptions(video_quality='best'))

    course_dir = course_dir_of(courses_dir)
    manifest = load_manifest(course_dir) or {}
    assert (course_dir / 'videos/5002_720p.mp4').is_file() and (course_dir / 'videos/5002_1080p.mp4').is_file()
    assert manifest['files']['videos/5002_1080p.mp4']['is_current'] is True
    assert manifest['files']['videos/5002_720p.mp4']['is_current'] is False


def test_course_is_skipped_only_when_up_to_date(client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """Правило 10.7: курс пропускается при той же дате курса, тех же опциях и без недокачанных файлов."""
    course = fake_stepik.data['courses']['10']
    assert not is_course_up_to_date(course, courses_dir, BackupOptions())

    run_backup(client, courses_dir)

    assert is_course_up_to_date(course, courses_dir, BackupOptions())
    assert not is_course_up_to_date(course, courses_dir, BackupOptions(video_quality='best'))
    assert not is_course_up_to_date({**course, 'update_date': '2030-01-01T00:00:00Z'}, courses_dir, BackupOptions())


def test_closed_step_is_saved_as_unavailable(client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """Шаг с block = null сохраняется: JSON, Markdown «Недоступно», статус unavailable (closed_step)."""
    fake_stepik.data['steps']['5001']['block'] = None

    report = run_backup(client, courses_dir)

    course_dir = course_dir_of(courses_dir)
    record = (load_manifest(course_dir) or {})['steps']['5001']
    markdown = (course_dir / 'lessons/001_500_urok-pervyy/steps/step_02_5001.md').read_text(encoding='utf-8')
    assert record['status'] == FileStatus.UNAVAILABLE and record['reason'] == 'closed_step'
    assert '## Недоступно' in markdown and report['steps']['unavailable'] == 1


def test_submissions_are_saved_read_only(client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik) -> None:
    """--submissions: попытки и решения сохраняются GET-запросами, POST не отправляется."""
    run_backup(client, courses_dir, BackupOptions(submissions=True))

    progress_file = course_dir_of(courses_dir) / 'lessons/001_500_urok-pervyy/steps/step_02_5001.progress.json'
    assert progress_file.is_file() and 'print(sum' in progress_file.read_text(encoding='utf-8')
    assert {call['method'] for call in fake_stepik.session.calls} <= {'GET', 'HEAD'}
