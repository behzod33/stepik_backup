"""Тесты синхронизации: history/, removed_upstream, переименование папки урока, видео и пропуск курса (раздел 15.10)."""

from pathlib import Path

import pytest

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


def find_videos(courses_dir: Path) -> tuple[list[str], list[str]]:
    """Имена видео шага 5002 на диске и в манифесте."""
    course_dir = course_dir_of(courses_dir)
    on_disk = sorted(path.name for path in (course_dir / 'videos').glob('5002_*.mp4'))
    files = (load_manifest(course_dir) or {})['files']
    in_manifest = sorted(Path(name).name for name, record in files.items() if record.get('kind') == 'video')
    return on_disk, in_manifest


@pytest.mark.parametrize(('quality', 'expected'), [('best', '5002_1080p.mp4'), ('360', '5002_360p.mp4')])
def test_replaced_video_is_removed_after_quality_change(
    client: ApiClient, courses_dir: Path, quality: str, expected: str
) -> None:
    """Качество в настройке сменилось, новое видео загружено — прежний файл и его запись удалены."""
    run_backup(client, courses_dir)

    run_backup(client, courses_dir, BackupOptions(video_quality=quality))

    assert find_videos(courses_dir) == ([expected], [expected])


def test_old_video_is_kept_when_new_one_is_not_downloaded(
    client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik
) -> None:
    """Новое видео не загрузилось (403) — прежний файл остаётся."""
    run_backup(client, courses_dir)
    fake_stepik.denied_urls.add('https://cdn.stepik.net/v/1080.mp4')

    run_backup(client, courses_dir, BackupOptions(video_quality='best'))

    assert find_videos(courses_dir)[0] == ['5002_720p.mp4']


def test_old_video_is_kept_when_new_one_is_partial(
    client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik
) -> None:
    """Загрузка нового видео прервана — прежний файл остаётся до успешной загрузки."""
    run_backup(client, courses_dir)
    fake_stepik.truncate_once['https://cdn.stepik.net/v/1080.mp4'] = 100

    run_backup(client, courses_dir, BackupOptions(video_quality='best'))
    assert find_videos(courses_dir)[0] == ['5002_720p.mp4']

    run_backup(client, courses_dir, BackupOptions(video_quality='best'))
    assert (course_dir_of(courses_dir) / 'videos/5002_1080p.mp4').is_file()
    assert find_videos(courses_dir) == (['5002_1080p.mp4'], ['5002_1080p.mp4'])


def test_better_video_is_kept_when_stepik_drops_quality(
    client: ApiClient, courses_dir: Path, fake_stepik: FakeStepik
) -> None:
    """Stepik убрал 1080p, настройка прежняя (best) — лучший локальный файл не удаляется."""
    best = BackupOptions(video_quality='best')
    run_backup(client, courses_dir, best)
    video = fake_stepik.data['steps']['5002']['block']['video']
    video['urls'] = [item for item in video['urls'] if str(item['quality']) != '1080']

    run_backup(client, courses_dir, best)

    assert find_videos(courses_dir)[0] == ['5002_1080p.mp4', '5002_720p.mp4']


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
