"""Тесты копий своих курсов, обновления поиска и быстрого поиска шага (разделы 9.5, 9.7 и 12.1 ТЗ)."""

import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests import web_fixtures as archive
from web import own_backup
from web.app import create_app
from web.archive import find_course, find_step
from web.authoring import create_course
from web.own_backup import MEDIA_BACKUP_FOLDER, backup_after_edit, backup_own_courses

KEEP = 3
OLD_TIME = 1_000_000


@pytest.fixture
def own_dir(tmp_path: Path) -> Path:
    """Папка с одним своим курсом и картинкой."""
    path = tmp_path / 'my_courses'
    create_course(path, 'Курс', 'Описание')
    images_dir = next(path.iterdir()) / 'images'
    images_dir.mkdir()
    (images_dir / 'picture.png').write_bytes(b'image')
    (images_dir / 'broken.png.part').write_bytes(b'part')
    return path


def test_backup_can_be_restored(own_dir: Path, tmp_path: Path) -> None:
    """Архив и копия медиафайлов вместе полностью восстанавливают свои курсы."""
    backups_dir = tmp_path / 'backups'
    restored_dir = tmp_path / 'restored'

    archive_path = backup_own_courses(own_dir, backups_dir, KEEP)
    assert archive_path is not None
    shutil.copytree(backups_dir / MEDIA_BACKUP_FOLDER, restored_dir)
    with zipfile.ZipFile(archive_path) as saved:
        saved.extractall(restored_dir)

    expected = {
        path.relative_to(own_dir): path.read_bytes()
        for path in own_dir.rglob('*')
        if path.is_file() and path.suffix != '.part'
    }
    restored = {path.relative_to(restored_dir): path.read_bytes() for path in restored_dir.rglob('*') if path.is_file()}
    assert restored == expected


def test_unchanged_courses_do_not_create_new_archive(own_dir: Path, tmp_path: Path) -> None:
    """Без изменений новый архив не создаётся."""
    backup_own_courses(own_dir, tmp_path / 'backups', KEEP)

    assert backup_own_courses(own_dir, tmp_path / 'backups', KEEP) is None


def test_rotation_keeps_last_archives_media_and_other_files(own_dir: Path, tmp_path: Path) -> None:
    """Старые архивы удаляются, а медиафайлы и посторонние файлы остаются."""
    backups_dir = tmp_path / 'backups'
    backups_dir.mkdir()
    other_file = backups_dir / 'my_courses_важное.zip'
    other_file.write_bytes(b'x')
    created = []
    for number in range(KEEP + 2):
        create_course(own_dir, f'Курс {number}', '')
        created.append(backup_own_courses(own_dir, backups_dir, KEEP))

    remaining = sorted(path for path in backups_dir.glob('my_courses_*.zip') if path != other_file)

    assert remaining == created[-KEEP:]
    assert other_file.is_file()
    assert len(list((backups_dir / MEDIA_BACKUP_FOLDER).rglob('picture.png'))) == 1


def test_lost_courses_do_not_replace_existing_backups(own_dir: Path, tmp_path: Path) -> None:
    """Если папка своих курсов пропала или опустела, прежние копии не меняются."""
    backups_dir = tmp_path / 'backups'
    saved = backup_own_courses(own_dir, backups_dir, keep=1)
    own_dir.rename(tmp_path / 'moved')

    missing_result = backup_own_courses(own_dir, backups_dir, keep=1)
    own_dir.mkdir()
    empty_result = backup_own_courses(own_dir, backups_dir, keep=1)

    assert (missing_result, empty_result) == (None, None)
    assert saved is not None
    assert saved.is_file()


def test_damaged_archive_is_not_treated_as_current(own_dir: Path, tmp_path: Path) -> None:
    """Если последний архив повреждён, создаётся новый."""
    saved = backup_own_courses(own_dir, tmp_path / 'backups', KEEP)
    assert saved is not None
    saved.write_bytes(b'broken')

    assert backup_own_courses(own_dir, tmp_path / 'backups', KEEP) is not None


def test_media_is_skipped_without_free_space_but_texts_are_saved(
    own_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Когда на диске мало места, медиафайл пропускается, а тексты сохраняются."""
    monkeypatch.setattr(own_backup, 'DISK_RESERVE_GB', 1_000_000_000)

    saved = backup_own_courses(own_dir, tmp_path / 'backups', KEEP)

    assert saved is not None
    assert not list((tmp_path / 'backups').rglob('picture.png'))


def test_edit_backup_is_limited_by_interval(own_dir: Path, tmp_path: Path) -> None:
    """После правок архив создаётся не чаще раза в 30 минут."""
    backups_dir = tmp_path / 'backups'
    backup_after_edit(own_dir, backups_dir, KEEP)
    create_course(own_dir, 'Второй', '')
    backup_after_edit(own_dir, backups_dir, KEEP)
    recent_archives = list(backups_dir.glob('*.zip'))

    os.utime(recent_archives[0], (OLD_TIME, OLD_TIME))
    backup_after_edit(own_dir, backups_dir, KEEP)

    assert len(recent_archives) == 1
    assert len(list(backups_dir.glob('*.zip'))) == len(recent_archives) + 1


def test_site_creates_backup_after_edit(tmp_path: Path) -> None:
    """После создания курса на сайте появляется архив."""
    app = create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path, backups_dir=tmp_path / 'backups')
    client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))

    client.post('/api/teach/courses', json={'title': 'Курс'}, headers={'X-Requested-With': 'fetch'})

    assert len(list((tmp_path / 'backups').glob('my_courses_*.zip'))) == 1


def test_search_finds_course_downloaded_while_site_is_running(tmp_path: Path) -> None:
    """Курс, появившийся после запуска сайта, сразу находится поиском."""
    client = TestClient(create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path))
    before = client.get('/api/search', params={'q': archive.SEARCH_WORD}).json()

    archive.build_archive(tmp_path)
    after = client.get('/api/search', params={'q': archive.SEARCH_WORD}).json()
    page = client.get('/search', params={'q': archive.SEARCH_WORD}).text

    assert before == []
    assert [hit['step_id'] for hit in after] == [archive.TEXT_STEP_ID]
    assert 'Введение' in page


def test_search_index_is_not_rebuilt_without_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Если курсы не изменились, повторный поиск не пересчитывает хэши."""
    archive.build_archive(tmp_path)
    client = TestClient(create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path))
    client.get('/api/search', params={'q': 'x'})
    calls: list[Path] = []
    monkeypatch.setattr('web.search.sha256_file', calls.append)

    client.get('/api/search', params={'q': 'x'})

    assert calls == []


def test_known_step_is_found_after_course_folder_is_renamed(tmp_path: Path) -> None:
    """Запомненная папка шага не мешает найти его после переименования, а удалённый шаг не находится."""
    courses_dir = archive.build_archive(tmp_path)
    roots = (courses_dir,)
    renamed_dir = courses_dir / f'{archive.COURSE_ID}_novoe-imya'
    assert find_step(roots, archive.TEXT_STEP_ID) is not None

    (courses_dir / archive.COURSE_DIR_NAME).rename(renamed_dir)
    found = find_step(roots, archive.TEXT_STEP_ID)
    syllabus = json.loads((renamed_dir / 'syllabus.json').read_text(encoding='utf-8'))
    (renamed_dir / 'syllabus.json').write_text(json.dumps({**syllabus, 'sections': []}), encoding='utf-8')

    assert found is not None
    assert found[0].course_dir == renamed_dir
    assert find_step(roots, archive.TEXT_STEP_ID) is None


def test_course_backup_folder_is_not_opened(tmp_path: Path) -> None:
    """Папка *.bak не открывается как курс."""
    courses_dir = archive.build_archive(tmp_path)
    source = courses_dir / archive.COURSE_DIR_NAME
    source.rename(source.with_name(f'{source.name}.bak'))

    assert find_course((courses_dir,), archive.COURSE_ID) is None
