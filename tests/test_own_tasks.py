"""Тесты заданий своих уроков и предпросмотра (раздел 9.7 ТЗ)."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests import web_fixtures as archive
from web.app import create_app

MATCHING = {'pairs': [{'first': f'Страна {n}', 'second': f'Столица {n}'} for n in range(4)]}
SORTING = {'items': ['один', 'два', 'три', 'четыре']}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """Клиент сайта, открытого на этом компьютере."""
    archive.build_archive(tmp_path)
    app = create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path)
    headers = {'X-Requested-With': 'fetch'}
    return TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000), headers=headers)


@pytest.fixture
def lesson_api(client: TestClient, tmp_path: Path) -> str:
    """Адрес API для шагов нового урока."""
    course_url = client.post('/api/teach/courses', json={'title': 'Курс'}).json()['url']
    course_id = course_url.rsplit('/', 1)[-1]
    syllabus_path = next((tmp_path / 'data' / 'my_courses').glob('*/syllabus.json'))
    section_id = json.loads(syllabus_path.read_text(encoding='utf-8'))['sections'][0]['section_id']
    api = f'/api/teach/courses/{course_id}'
    lesson_url = client.post(f'{api}/sections/{section_id}/lessons', json={'title': 'Урок'}).json()['url']
    return f'{api}/lessons/{lesson_url.rsplit("/", 1)[-1]}/steps'


def add_task(client: TestClient, lesson_api: str, step_type: str, settings: dict[str, Any]) -> int:
    """Добавляет задание с нужными настройками и возвращает ID шага."""
    step_id = int(client.post(lesson_api, json={'type': step_type}).json()['url'].rsplit('=', 1)[-1])
    assert save_task(client, lesson_api, step_id, settings) == 200
    return step_id


def save_task(client: TestClient, lesson_api: str, step_id: int, settings: dict[str, Any]) -> int:
    """Сохраняет настройки задания и возвращает код ответа."""
    course_api = lesson_api.split('/lessons/', maxsplit=1)[0]
    return client.put(f'{course_api}/steps/{step_id}', json=settings).status_code


def check(client: TestClient, step_id: int, answer: dict[str, Any]) -> bool:
    """Отправляет ответ и возвращает результат проверки."""
    response = client.post(f'/api/tasks/{step_id}/check', json=answer)
    assert response.status_code == 200
    return bool(response.json()['correct'])


@pytest.mark.parametrize(
    ('text', 'is_correct'),
    [('3.14', True), (' 3,15 ', True), ('3.13', True), ('3.1501', False), ('-3.14', False)],
)
def test_number_is_checked_with_tolerance(client: TestClient, lesson_api: str, text: str, is_correct: bool) -> None:
    """Принимаются точка и запятая; граница погрешности считается верной."""
    step_id = add_task(client, lesson_api, 'number', {'number': 3.14, 'tolerance': 0.01})

    assert check(client, step_id, {'text': text}) is is_correct


@pytest.mark.parametrize('text', ['', 'пять', 'NaN', 'Infinity', '1e999999999'])
def test_wrong_number_format_returns_clear_error(client: TestClient, lesson_api: str, text: str) -> None:
    """Не число или слишком большое число — понятная ошибка, а не сбой сервера."""
    step_id = add_task(client, lesson_api, 'number', {'number': 0})

    response = client.post(f'/api/tasks/{step_id}/check', json={'text': text})

    assert response.status_code == 422
    assert 'число' in response.json()['detail']


@pytest.mark.parametrize(
    ('is_case_sensitive', 'text', 'is_correct'),
    [
        (False, '  НОВЫЙ   год ', True),
        (False, 'новыйгод', False),
        (True, 'новый год', False),
        (True, 'Новый год', True),
    ],
)
def test_string_ignores_extra_spaces_and_optionally_case(
    client: TestClient, lesson_api: str, is_case_sensitive: bool, text: str, is_correct: bool
) -> None:
    """Лишние пробелы не важны, регистр — по настройке; подходит любой ответ из списка."""
    settings = {'answers': ['1 января', 'Новый год'], 'is_case_sensitive': is_case_sensitive}
    step_id = add_task(client, lesson_api, 'string', settings)

    assert check(client, step_id, {'text': text}) is is_correct


@pytest.mark.parametrize(
    ('step_type', 'settings', 'expected'),
    [
        ('matching', MATCHING, [pair['second'] for pair in MATCHING['pairs']]),
        ('sorting', SORTING, SORTING['items']),
    ],
)
def test_order_is_shuffled_and_checked(
    client: TestClient, lesson_api: str, step_type: str, settings: dict[str, Any], expected: list[str]
) -> None:
    """Элементы показываются не в правильном порядке; верная перестановка засчитывается."""
    step_id = add_task(client, lesson_api, step_type, settings)
    task = client.get(f'/api/steps/{step_id}').json()['task']
    shown = [option.replace('<p>', '').replace('</p>', '').strip() for option in task['options']]

    is_initial_correct = check(client, step_id, {'order': list(range(len(shown)))})
    is_fixed_correct = check(client, step_id, {'order': [shown.index(text) for text in expected]})

    assert sorted(shown) == sorted(expected)
    assert shown != expected
    assert (is_initial_correct, is_fixed_correct) == (False, True)
    assert client.get(f'/api/steps/{step_id}').json()['passed'] is True


def test_equal_sorting_items_can_be_swapped(client: TestClient, lesson_api: str) -> None:
    """Одинаковые элементы взаимозаменяемы."""
    step_id = add_task(client, lesson_api, 'sorting', {'items': ['а', 'а', 'б']})
    options = client.get(f'/api/steps/{step_id}').json()['task']['options']
    last = next(index for index, option in enumerate(options) if 'б' in option)
    first, second = (index for index in range(3) if index != last)

    results = [check(client, step_id, {'order': order}) for order in ([first, second, last], [second, first, last])]

    assert results == [True, True]


@pytest.mark.parametrize('order', [[], [0, 1], [0, 0, 1, 2], [0, 1, 2, 9], [-1, 0, 1, 2]])
def test_invalid_order_is_rejected(client: TestClient, lesson_api: str, order: list[int]) -> None:
    """Неполный порядок, повторы и неизвестные номера отклоняются."""
    step_id = add_task(client, lesson_api, 'sorting', SORTING)

    assert client.post(f'/api/tasks/{step_id}/check', json={'order': order}).status_code == 422


@pytest.mark.parametrize(
    ('step_type', 'settings'),
    [
        ('number', {'number': None}),
        ('number', {'number': 1, 'tolerance': -1}),
        ('string', {'answers': []}),
        ('string', {'answers': ['   ']}),
        ('matching', {'pairs': [{'first': 'а', 'second': 'б'}]}),
        ('matching', {'pairs': [{'first': 'а', 'second': 'в'}, {'first': 'б', 'second': 'в'}]}),
        ('matching', {'pairs': [{'first': 'а', 'second': ''}, {'first': 'б', 'second': 'в'}]}),
        ('sorting', {'items': ['а']}),
        ('sorting', {'items': ['а', 'а']}),
    ],
)
def test_invalid_task_is_not_saved(
    client: TestClient, lesson_api: str, step_type: str, settings: dict[str, Any]
) -> None:
    """Задание без ответа, без элементов или без неверных вариантов не сохраняется."""
    step_id = int(client.post(lesson_api, json={'type': step_type}).json()['url'].rsplit('=', 1)[-1])

    assert save_task(client, lesson_api, step_id, settings) == 422


@pytest.mark.parametrize('step_type', ['choice', 'number', 'string', 'matching', 'sorting'])
def test_new_task_opens_in_lesson_and_editor_without_answers(
    client: TestClient, lesson_api: str, step_type: str
) -> None:
    """Новое задание сразу открывается; в данных шага нет правильных ответов."""
    editor_url = client.post(lesson_api, json={'type': step_type}).json()['url']
    step = client.get(f'/api/steps/{editor_url.rsplit("=", 1)[-1]}').json()

    statuses = [client.get(url).status_code for url in (editor_url, step['url'])]

    assert statuses == [200, 200]
    assert set(step['task']) == {'kind', 'is_multiple', 'options', 'prompts'}
    assert 'source' not in step


def test_text_step_has_nothing_to_check(client: TestClient, lesson_api: str) -> None:
    """Шаг теории нельзя отправить на проверку."""
    step_id = client.post(lesson_api, json={'type': 'text'}).json()['url'].rsplit('=', 1)[-1]

    assert client.post(f'/api/tasks/{step_id}/check', json={'text': 'x'}).status_code == 422


def test_preview_is_sanitized_and_does_not_save(client: TestClient, lesson_api: str, tmp_path: Path) -> None:
    """Предпросмотр показывает очищенный текст и ничего не записывает."""
    course_api = lesson_api.split('/lessons/', maxsplit=1)[0]
    own_dir = tmp_path / 'data' / 'my_courses'
    before = {path: path.read_bytes() for path in own_dir.rglob('*.json')}

    html = client.post(f'{course_api}/preview', json={'text': '**важно** <script>alert(1)</script>'}).json()['html']
    after = {path: path.read_bytes() for path in own_dir.rglob('*.json')}

    assert '<strong>важно</strong>' in html
    assert 'alert' not in html
    assert before == after
