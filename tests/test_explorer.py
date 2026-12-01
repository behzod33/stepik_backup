"""Тесты обозревателя Stepik: поиск, карточка, план и открытые уроки."""

from pathlib import Path

import pytest

import commands
import config
import stepik_explorer
from api_client import ApiClient
from core.explore_service import fetch_outline
from tests.conftest import FakeStepik, course_dir_of


@pytest.fixture(autouse=True)
def isolated_explorer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: ApiClient) -> None:
    """Синтетический Stepik и временные папки вместо настоящих."""
    monkeypatch.setattr(config, 'LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(config, 'COURSES_DIR', tmp_path / 'courses')
    monkeypatch.setattr(config, 'CATALOG_DIR', tmp_path)
    monkeypatch.setattr(config, 'CONFIG_ERRORS', [])
    monkeypatch.setattr(commands, 'check_writable_dirs_ignored', lambda: True)
    monkeypatch.setattr(commands, 'make_client', lambda: client)
    monkeypatch.setattr(stepik_explorer, 'make_client', lambda: client)


def test_lesson_without_steps_is_closed(client: ApiClient, fake_stepik: FakeStepik) -> None:
    """Урок с пустым списком шагов остаётся в плане, но не считается открытым."""
    fake_stepik.data['lessons']['501']['steps'] = []

    outline = fetch_outline(client, 10)

    assert len(outline.structure.lessons) == 2
    assert [entry.lesson['id'] for entry in outline.open_lessons] == [500]


def test_plan_prints_marks_and_downloads_nothing(
    fake_stepik: FakeStepik, courses_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """plan без --with-lessons только печатает план."""
    fake_stepik.data['lessons']['501']['steps'] = []

    assert stepik_explorer.main(['plan', '--course-id', '10']) == 0

    output = capsys.readouterr().out
    assert 'уроков: 2, открытых (+): 1' in output
    assert fake_stepik.media_requests() == [] and not courses_dir.exists()


def test_plan_downloads_lessons_only_with_yes(courses_dir: Path) -> None:
    """--with-lessons без --yes — только оценка, с --yes — загрузка в архив."""
    arguments = ['plan', '--course-id', '10', '--with-lessons']

    assert stepik_explorer.main(arguments) == 0
    assert not courses_dir.exists()
    assert stepik_explorer.main([*arguments, '--yes']) == 0
    assert (course_dir_of(courses_dir) / 'manifest.json').is_file()


def test_search_sends_query_and_prints_course(fake_stepik: FakeStepik, capsys: pytest.CaptureFixture[str]) -> None:
    """Поиск передаёт запрос в /api/courses с is_public=true."""
    assert stepik_explorer.main(['search', 'тест']) == 0

    query = dict(fake_stepik.session.calls[-1]['query'])
    assert query['search'] == 'тест' and query['is_public'] == 'true'
    assert 'Тестовый курс' in capsys.readouterr().out


def test_info_and_my_print_course(capsys: pytest.CaptureFixture[str]) -> None:
    """Карточка показывает авторов, а my — группу курса."""
    assert stepik_explorer.main(['info', '--course-id', '10']) == 0
    assert stepik_explorer.main(['my']) == 0

    output = capsys.readouterr().out
    assert 'Авторы: Иван Автор' in output and 'Прохожу (1)' in output


@pytest.mark.parametrize('arguments', [['plan', '--course-id', '10', '--yes'], ['search', 'git', '--limit', '0'], []])
def test_wrong_usage_exits_2(arguments: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """--yes без --with-lessons, неверный --limit и меню без терминала — код 2."""
    monkeypatch.setattr(stepik_explorer, 'is_interactive', lambda: False)

    assert stepik_explorer.main(arguments) == 2


def test_menu_rejects_wrong_value_and_exits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Меню: неверный ID — сообщение, затем карточка курса и выход."""
    answers = iter(['3', 'abc', '3', '10', '0'])
    monkeypatch.setattr(stepik_explorer, 'is_interactive', lambda: True)
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))

    assert stepik_explorer.main([]) == 0

    captured = capsys.readouterr()
    assert 'Неверный пункт' in captured.err and '10: Тестовый курс' in captured.out
