"""Тесты страниц «Каталог» и «Команды»: карточки, подсказки к командам, история и отчёты (разделы 9.2 и 9.6 ТЗ)."""

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import config
from tests import web_fixtures as archive
from tests.test_tools import FETCH_HEADERS, LOCAL_CLIENT, LOCAL_URL, make_site, wait_for_job
from web.app import create_app
from web.catalog_view import build_catalog_cards, build_catalog_stats
from web.command_builder import COMMANDS, build_command, describe_command
from web.command_info import ADVANCED_PARAMS, CHOICE_LABELS, COMMAND_INFO, GROUPS, PARAM_HINTS, describe_result
from web.formatting import format_duration, format_size, format_time
from web.jobs import MAX_HISTORY, JobState, start_job
from web.report_list import MAX_ERRORS, MAX_REPORTS, list_reports

REMOTE_CLIENT = ('192.168.1.5', 50000)
BASE_ROW = {'id': 5, 'title': 'Курс', 'progress': {'n_steps': 10, 'n_steps_passed': 5, 'percent': 50}}


def open_catalog(root: Path, rows: list[dict[str, Any]] | None, address: tuple[str, int] = LOCAL_CLIENT) -> str:
    """HTML каталога; rows=None — catalog.json из тестового архива."""
    archive.build_archive(root)
    if rows is not None:
        (root / 'catalog.json').write_text(json.dumps({'courses': rows}), encoding='utf-8')
    app = create_app(root / 'courses', root / 'data', root)
    response = TestClient(app, base_url=LOCAL_URL, client=address).get('/catalog')
    assert response.status_code == 200
    return response.text


def write_report(logs_dir: Path, number: int, data: Any) -> None:
    """Отчёт, время изменения которого соответствует его номеру."""
    logs_dir.mkdir(exist_ok=True)
    path = logs_dir / f'report_status_{number:03d}.json'
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
    os.utime(path, (number, number))


def test_catalog_links_only_prepare_commands(tmp_path: Path) -> None:
    """Скачанный курс можно открыть, нескачанный — скачать; ссылка ведёт к форме, а не запускает команду."""
    page = open_catalog(tmp_path, None)

    assert f'href="/course/{archive.COURSE_ID}' in page
    assert '/tools?command=backup&amp;ids=' in page
    assert 'id="selection-bar"' in page


def test_catalog_has_no_download_links_on_other_devices(tmp_path: Path) -> None:
    """На другом устройстве команды недоступны, поэтому ссылок на них в каталоге нет."""
    page = open_catalog(tmp_path, None, REMOTE_CLIENT)

    assert '/tools?command=' not in page
    assert 'class="select-course"' not in page


def test_empty_catalog_explains_what_to_do(tmp_path: Path) -> None:
    """Пустой каталог предлагает загрузить список курсов."""
    page = open_catalog(tmp_path, [])

    assert 'Каталог пока пуст' in page
    assert 'href="/tools?command=catalog"' in page


def test_catalog_escapes_text_and_hides_unsafe_links(tmp_path: Path) -> None:
    """Разметка из каталога показывается как текст, ссылка javascript: не выводится."""
    row = {**BASE_ROW, 'title': '<script>x</script>', 'summary': '&lt;b&gt;текст', 'url': 'javascript:alert(1)'}

    page = open_catalog(tmp_path, [row])

    assert '<script>x</script>' not in page
    assert '&lt;b&gt;текст' in page
    assert 'javascript:alert' not in page


def test_catalog_skips_damaged_rows() -> None:
    """Строки без числового ID пропускаются, недостающие поля не мешают показать курс."""
    cards = build_catalog_cards({'courses': ['строка', {'title': 'Без ID'}, {'id': 'x'}, {'id': 7}]}, [], set())

    assert [(card.course_id, card.title, card.status) for card in cards] == [(7, 'Курс 7', 'none')]


@pytest.mark.parametrize(
    ('title', 'letter'), [('«Профессия»', 'П'), ('[API] курс', 'A'), ('3D-графика', '3'), ('!!!', '?')]
)
def test_cover_shows_letter_or_digit(title: str, letter: str) -> None:
    """На обложке — первая буква или цифра названия, а не кавычка или скобка."""
    cards = build_catalog_cards({'courses': [{**BASE_ROW, 'title': title}]}, [], set())

    assert cards[0].letter == letter


def test_catalog_stats_count_groups_and_updates() -> None:
    """Счётчики считают начатые курсы и копии, которые нужно обновить."""
    rows = [
        {**BASE_ROW, 'id': 1, 'backup_status': 'outdated', 'size_bytes': 1024**3},
        {**BASE_ROW, 'id': 2, 'backup_status': 'incomplete'},
        {**BASE_ROW, 'id': 3, 'is_archived': True, 'backup_status': 'complete'},
    ]

    stats = build_catalog_stats(build_catalog_cards({'courses': rows}, [], {3}))

    assert (stats['total'], stats['in_progress'], stats['needs_update'], stats['size']) == (3, 2, 2, '1.0 ГБ')


def test_every_command_has_description_and_known_settings() -> None:
    """У каждой команды есть группа и описание; все подписи и настройки относятся к существующим параметрам."""
    params = {param.name: param for spec in COMMANDS for param in spec.params}

    assert set(COMMAND_INFO) == {spec.key for spec in COMMANDS}
    assert {info.group for info in COMMAND_INFO.values()} == set(GROUPS)
    assert (ADVANCED_PARAMS | set(PARAM_HINTS)) <= set(params)
    for name, labels in CHOICE_LABELS.items():
        assert set(labels) == set(params[name].choices)
    for spec in COMMANDS:
        assert set(COMMAND_INFO[spec.key].confirm_flags) <= {param.name for param in spec.params}


def test_required_params_are_not_hidden_in_advanced() -> None:
    """Обязательные поля и «Только показать» всегда на виду."""
    for spec in COMMANDS:
        for param in spec.params:
            must_be_visible = param.is_required or param.name == 'dry_run'
            assert not (must_be_visible and param.name in ADVANCED_PARAMS)


def test_tools_page_has_course_titles_as_safe_data(tmp_path: Path) -> None:
    """Названия курсов для выбора не могут закрыть тег с данными; свои курсы туда не попадают."""
    archive.build_archive(tmp_path)
    catalog = {'courses': [{'id': 5, 'title': '</script><script>alert(1)</script>'}]}
    (tmp_path / 'catalog.json').write_text(json.dumps(catalog), encoding='utf-8')
    site = make_site(tmp_path)
    site.post('/api/teach/courses', json={'title': 'Мой собственный курс'}, headers=FETCH_HEADERS)

    page = site.get('/tools').text
    data = page.split('id="courses-data">', 1)[1].split('</script>', 1)[0]

    assert {(course['id'], course['is_local']) for course in json.loads(data)} == {
        (5, False),
        (archive.COURSE_ID, True),
    }


def test_preview_checks_values_and_does_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Предпросмотр показывает команду или ошибку, но ничего не запускает."""
    calls: list[Any] = []
    monkeypatch.setattr('web.routes.tools.start_job', lambda *arguments: calls.append(arguments))
    site = make_site(tmp_path)
    body = {'command': 'backup', 'values': {'course_ids': '10 11', 'dry_run': True}}

    preview = site.post('/api/tools/preview', json=body, headers=FETCH_HEADERS)
    invalid = site.post('/api/tools/preview', json={'command': 'backup'}, headers=FETCH_HEADERS)

    assert preview.json()['text'] == 'python main.py backup --course-id=10 --course-id=11 --dry-run'
    assert invalid.status_code == 422
    assert calls == []


def test_shown_command_is_quoted_and_has_no_project_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Текст с пробелами и символами shell берётся в кавычки, путь к проекту не показывается."""
    monkeypatch.setattr(config, 'PROJECT_ROOT', tmp_path)
    backups_dir = tmp_path / 'backups'
    backups_dir.mkdir()
    (backups_dir / 'progress_1.json').write_text('{}', encoding='utf-8')

    search = describe_command(build_command('search', {'query': 'a; rm -rf ~'}, backups_dir))
    restore = describe_command(build_command('import-progress', {'file': 'progress_1.json'}, backups_dir))

    assert search == "python stepik_explorer.py search -- 'a; rm -rf ~'"
    assert restore == 'python main.py import-progress -- backups/progress_1.json'


@pytest.mark.parametrize('url', ['/api/tools/preview', '/api/tools/reports'])
def test_new_routes_are_closed_for_other_devices(tmp_path: Path, url: str) -> None:
    """Предпросмотр и отчёты доступны только на этом компьютере."""
    site = make_site(tmp_path, address=REMOTE_CLIENT)
    method = 'POST' if url.endswith('preview') else 'GET'

    assert site.request(method, url, json={'command': 'status'}, headers=FETCH_HEADERS).status_code == 403


def test_history_keeps_values_and_is_limited(tmp_path: Path) -> None:
    """В истории — параметры и результат последних 20 запусков, новые — первыми."""
    state = JobState()
    for number in range(MAX_HISTORY + 1):
        start_job(state, 'status', [sys.executable, '-c', 'pass'], tmp_path, {'course_ids': str(number)})
        snapshot = wait_for_job(state)

    history = snapshot['history']
    assert len(history) == MAX_HISTORY
    assert history[0]['values'] == {'course_ids': str(MAX_HISTORY)}
    assert (history[0]['state'], snapshot['state']) == ('ok', 'ok')


@pytest.mark.parametrize(
    ('exit_code', 'is_stopped', 'state'),
    [(None, False, 'running'), (0, False, 'ok'), (1, False, 'warning'), (3, False, 'error'), (-15, True, 'stopped'),
     (-9, False, 'error')],
)  # fmt: skip
def test_result_is_explained(exit_code: int | None, is_stopped: bool, state: str) -> None:
    """Для любого кода выхода есть состояние и понятный текст."""
    result_state, text = describe_result(exit_code, is_stopped)

    assert result_state == state
    assert text


def test_reports_are_limited_sorted_and_mask_secret(tmp_path: Path) -> None:
    """Показываются последние 10 отчётов и первые ошибки; секрет скрыт."""
    errors = [{'course_id': 5, 'object': 'файл', 'message': 'сбой my-secret-value'}] * (MAX_ERRORS + 1)
    for number in range(MAX_REPORTS + 2):
        write_report(tmp_path / 'logs', number, {'command': f'run{number}', 'exit_code': 1, 'errors': errors})

    reports = list_reports(tmp_path / 'logs', 'my-secret-value')

    assert [report['command'] for report in reports] == [f'run{n}' for n in range(MAX_REPORTS + 1, 1, -1)]
    assert (reports[0]['errors_count'], len(reports[0]['errors'])) == (MAX_ERRORS + 1, MAX_ERRORS)
    assert reports[0]['errors'][0] == 'курс 5: файл: сбой ***'


def test_damaged_and_old_reports_do_not_break_page(tmp_path: Path) -> None:
    """Повреждённые отчёты пропускаются, у отчётов старого формата показывается то, что удалось прочитать."""
    logs_dir = tmp_path / 'logs'
    times = {'started_at': '2026-01-01T10:00:00Z', 'finished_at': '2026-01-01T10:01:05Z'}
    for number, data in enumerate(['{', [], {'courses': {'a': 1}, 'errors': 'текст', 'options': []}, times]):
        write_report(logs_dir, number, data)

    reports = list_reports(logs_dir, '')

    assert [(report['duration'], report['courses'], report['state']) for report in reports] == [
        ('1 мин 5 с', 0, ''),
        ('', 0, ''),
    ]
    assert list_reports(tmp_path / 'missing', '') == []


def test_formatting() -> None:
    """Длительность, размер и неверное время показываются понятно."""
    assert [format_duration(value) for value in (-1, 59.9, 65, 3780)] == ['0 с', '59 с', '1 мин 5 с', '1 ч 3 мин']
    assert [format_size(value) for value in (0, 1024**2, 3 * 1024**3)] == ['0.0 МБ', '1.0 МБ', '3.0 ГБ']
    assert format_time('не время') == 'не время'


def test_course_taught_on_stepik_is_marked_on_all_pages(tmp_path: Path) -> None:
    """Курс, который владелец преподаёт, отмечен на всех страницах и есть в «Преподавании»."""
    archive.build_archive(tmp_path)
    rows = [{**BASE_ROW, 'id': archive.COURSE_ID, 'title': 'Мой курс на Stepik', 'category': 'teaching'}]
    (tmp_path / 'catalog.json').write_text(json.dumps({'courses': rows}), encoding='utf-8')
    site = make_site(tmp_path)

    pages = [site.get(url).text for url in ('/', '/catalog', f'/course/{archive.COURSE_ID}', '/teach')]

    assert all('вы преподаёте' in page for page in pages)
    assert f'href="/course/{archive.COURSE_ID}"' in pages[3]
    assert f'href="/teach/{archive.COURSE_ID}"' not in pages[3]
    assert 'data-preset="teaching"' in pages[1]


def test_taught_course_that_is_not_downloaded_can_be_downloaded(tmp_path: Path) -> None:
    """Нескачанный курс преподавателя тоже виден в «Преподавании», курсы ученика туда не попадают."""
    rows = [
        {**BASE_ROW, 'id': 5, 'title': 'Преподаю', 'category': 'teaching'},
        {**BASE_ROW, 'id': 6, 'title': 'Прохожу как ученик', 'category': 'enrolled'},
    ]
    (tmp_path / 'catalog.json').write_text(json.dumps({'courses': rows}), encoding='utf-8')

    page = make_site(tmp_path).get('/teach').text

    assert '/tools?command=backup&amp;ids=5' in page
    assert 'Прохожу как ученик' not in page


def test_teach_page_explains_missing_stepik_courses(tmp_path: Path) -> None:
    """Если курсов преподавателя в каталоге нет, страница предлагает обновить каталог."""
    page = make_site(tmp_path).get('/teach').text

    assert 'вы преподаёте' not in page.replace('которые вы преподаёте', '')
    assert 'href="/tools?command=catalog"' in page
