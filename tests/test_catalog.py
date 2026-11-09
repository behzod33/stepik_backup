"""Тесты каталога: доступ загруженного и незагруженного курса, сортировки, COURSES.html без внешних ссылок."""

import json
import re
from pathlib import Path
from typing import Any

from api_client import ApiClient
from core.course_service import ACCESS_AVAILABLE, ACCESS_PARTIAL, ACCESS_UNAVAILABLE, check_remote_access
from exporters.catalog import build_catalog_rows, sort_rows, write_catalog
from tests.conftest import FakeStepik, run_backup


def test_remote_access_of_not_downloaded_course(client: ApiClient, fake_stepik: FakeStepik) -> None:
    """Незагруженный курс: доступ по шагам первого, среднего и последнего урока."""
    course = fake_stepik.data['courses']['10']
    assert check_remote_access(client, course) == (ACCESS_AVAILABLE, None)

    fake_stepik.data['steps']['5002']['block'] = None

    assert check_remote_access(client, course) == (ACCESS_PARTIAL, 'closed_steps')


def test_course_without_sections_is_empty(client: ApiClient) -> None:
    """Курс без модулей — unavailable, причина empty_course."""
    assert check_remote_access(client, {'id': 1, 'sections': []}) == (ACCESS_UNAVAILABLE, 'empty_course')


def test_catalog_rows_have_all_fields(client: ApiClient, courses_dir: Path, tmp_path: Path) -> None:
    """Строка каталога содержит поля раздела 7.2; загруженный курс получает статус копии и доступ по шагам."""
    run_backup(client, courses_dir)

    rows = build_catalog_rows(client, 'all', courses_dir, tmp_path)

    row = rows[0]
    expected_keys = {
        'id', 'title', 'url', 'category', 'is_favorite', 'is_pinned', 'is_archived', 'authors', 'language', 'summary',
        'n_sections', 'n_lessons', 'n_steps', 'n_videos', 'progress', 'access', 'access_reason', 'backup_status',
        'last_sync', 'size_bytes', 'local_readme',
    }  # fmt: skip
    assert expected_keys <= set(row)
    assert row['authors'] == ['Иван Автор'] and row['is_favorite'] is True
    assert row['backup_status'] == 'complete' and row['access'] == ACCESS_AVAILABLE and row['n_videos'] == 1
    assert row['progress'] == {'n_steps_passed': 1, 'n_steps': 3, 'percent': 33}


def make_row(course_id: int, title: str, percent: int, access: str, size: int) -> dict[str, Any]:
    """Минимальная строка каталога для проверки сортировок."""
    return {
        'id': course_id,
        'title': title,
        'category': 'enrolled',
        'progress': {'percent': percent},
        'access': access,
        'size_bytes': size,
        'last_sync': None,
    }


def test_catalog_sorting() -> None:
    """Сортировка по названию, прогрессу, доступу и размеру."""
    rows: list[dict[str, Any]] = [
        make_row(3, 'Б', percent=10, access='unavailable', size=5),
        make_row(1, 'А', percent=90, access='available', size=1),
        make_row(2, 'В', percent=50, access='partial', size=9),
    ]

    assert [row['id'] for row in sort_rows(rows, 'title', False)] == [1, 3, 2]
    assert [row['id'] for row in sort_rows(rows, 'progress', True)] == [1, 2, 3]
    assert [row['id'] for row in sort_rows(rows, 'access', False)] == [1, 2, 3]
    assert [row['id'] for row in sort_rows(rows, 'size', True)] == [2, 3, 1]


def test_catalog_files_and_html_without_external_resources(
    client: ApiClient, courses_dir: Path, tmp_path: Path
) -> None:
    """Три файла каталога; COURSES.html самодостаточен — без внешних скриптов, стилей и картинок."""
    rows = build_catalog_rows(client, 'all', courses_dir, tmp_path)

    paths = write_catalog(rows, tmp_path, 'title', False)

    assert [path.name for path in paths] == ['COURSES.md', 'catalog.json', 'COURSES.html']
    page = (tmp_path / 'COURSES.html').read_text(encoding='utf-8')
    assert not re.search(r'<(script|link|img)[^>]+(src|href)="https?://', page)
    data = json.loads((tmp_path / 'catalog.json').read_text(encoding='utf-8'))
    assert data['summary']['total'] == 1 and data['courses'][0]['backup_status'] == 'none'
