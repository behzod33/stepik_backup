"""Тесты каталога: доступ загруженного и незагруженного курса, сортировки, COURSES.html без внешних ссылок."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from api_client import ApiClient
from core.course_service import (
    ACCESS_AVAILABLE,
    ACCESS_PARTIAL,
    ACCESS_UNAVAILABLE,
    check_remote_access,
    classify_access,
)
from exporters.catalog import build_catalog_rows, refresh_catalog_locally, sort_rows, write_catalog
from exporters.course_groups import split_by_group
from tests.conftest import FakeStepik, run_backup


def test_remote_access_of_not_downloaded_course(client: ApiClient, fake_stepik: FakeStepik) -> None:
    """Незагруженный курс: доступ по шагам первого, среднего и последнего урока."""
    course = fake_stepik.data['courses']['10']
    assert check_remote_access(client, course) == (ACCESS_AVAILABLE, None)

    fake_stepik.data['steps']['5002']['block'] = None

    assert check_remote_access(client, course) == (ACCESS_PARTIAL, 'closed_steps')


def test_remote_course_with_closed_lessons(client: ApiClient, fake_stepik: FakeStepik) -> None:
    """Незагруженный курс: закрыт один урок — partial, закрыты все — unavailable."""
    course = fake_stepik.data['courses']['10']
    fake_stepik.data['lessons']['501']['steps'] = []
    assert check_remote_access(client, course) == (ACCESS_PARTIAL, 'closed_lessons')

    fake_stepik.data['lessons']['500']['steps'] = []

    assert check_remote_access(client, course) == (ACCESS_UNAVAILABLE, 'closed_lessons')


def test_downloaded_course_with_closed_lesson_is_partial(
    client: ApiClient, courses_dir: Path, tmp_path: Path, fake_stepik: FakeStepik
) -> None:
    """Загруженный курс: все сохранённые шаги открыты, но один урок закрыт — partial."""
    fake_stepik.data['lessons']['501']['steps'] = []
    run_backup(client, courses_dir)

    row = build_catalog_rows(client, 'all', courses_dir, tmp_path)[0]

    assert (row['access'], row['access_reason']) == (ACCESS_PARTIAL, 'closed_lessons')


@pytest.mark.parametrize(
    ('open_steps', 'total_steps', 'closed_lessons', 'expected'),
    [
        (3, 3, 0, (ACCESS_AVAILABLE, None)),
        (2, 3, 0, (ACCESS_PARTIAL, 'closed_steps')),
        (3, 3, 1, (ACCESS_PARTIAL, 'closed_lessons')),
        (0, 3, 1, (ACCESS_UNAVAILABLE, 'closed_steps')),
        (0, 0, 1, (ACCESS_UNAVAILABLE, 'closed_lessons')),
        (0, 0, 0, (ACCESS_UNAVAILABLE, 'empty_course')),
    ],
)
def test_access_by_steps_and_lessons(
    open_steps: int, total_steps: int, closed_lessons: int, expected: tuple[str, str | None]
) -> None:
    """Все сочетания открытых шагов и закрытых уроков."""
    assert classify_access(open_steps, total_steps, closed_lessons) == expected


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


def make_group_row(course_id: int, enrollment_id: int, passed: int, is_archived: bool = False) -> dict[str, Any]:
    """Строка каталога для проверки групп: 10 шагов в курсе."""
    row = make_row(course_id, f'Курс {course_id}', percent=passed * 10, access='available', size=0)
    row['progress'] = {'n_steps': 10, 'n_steps_passed': passed, 'percent': passed * 10}
    return {**row, 'is_archived': is_archived, 'enrollment_id': enrollment_id}


def test_courses_are_grouped_and_new_enrollments_are_last() -> None:
    """Порядок групп: Архив, Пройдены, Не начаты, Прохожу; внутри группы новые записи — внизу."""
    rows = [
        make_group_row(1, enrollment_id=50, passed=5),
        make_group_row(2, enrollment_id=20, passed=3),
        make_group_row(3, enrollment_id=30, passed=0),
        make_group_row(4, enrollment_id=40, passed=10),
        make_group_row(5, enrollment_id=10, passed=10, is_archived=True),
    ]

    groups = split_by_group(sort_rows(rows, 'group', False))

    assert [(group, [row['id'] for row in group_rows]) for group, group_rows in groups] == [
        ('archived', [5]),
        ('passed', [4]),
        ('not_started', [3]),
        ('in_progress', [2, 1]),
    ]


def test_catalog_files_show_groups(client: ApiClient, courses_dir: Path, tmp_path: Path) -> None:
    """COURSES.md — таблица на группу, COURSES.html — колонка «Группа», catalog.json — поле group."""
    rows = build_catalog_rows(client, 'all', courses_dir, tmp_path)

    write_catalog(rows, tmp_path, 'group', False)

    assert '## Прохожу (1)' in (tmp_path / 'COURSES.md').read_text(encoding='utf-8')
    page = (tmp_path / 'COURSES.html').read_text(encoding='utf-8')
    assert '>Группа</th>' in page and '>Прохожу</td>' in page
    data = json.loads((tmp_path / 'catalog.json').read_text(encoding='utf-8'))
    assert data['courses'][0]['group'] == 'in_progress'


def test_local_refresh_keeps_not_enrolled(
    client: ApiClient, courses_dir: Path, tmp_path: Path, fake_stepik: FakeStepik
) -> None:
    """Локальное обновление каталога сохраняет пометку not_enrolled, а доступ считает заново."""
    run_backup(client, courses_dir)
    fake_stepik.data['user_courses'] = []
    write_catalog(build_catalog_rows(client, 'all', courses_dir, tmp_path), tmp_path, 'group', False)
    fake_stepik.data['lessons']['501']['steps'] = []
    run_backup(client, courses_dir)

    assert refresh_catalog_locally(tmp_path, courses_dir)

    row = json.loads((tmp_path / 'catalog.json').read_text(encoding='utf-8'))['courses'][0]
    assert (row['backup_status'], row['access_reason']) == ('outdated', 'not_enrolled')
    assert row['access'] == ACCESS_PARTIAL
