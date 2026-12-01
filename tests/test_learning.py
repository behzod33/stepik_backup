"""Тесты баллов, попыток, отметок курсов, сертификата и заданий с кодом (разделы 9.7–9.10 ТЗ)."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests import web_fixtures as archive
from web import store
from web.app import create_app
from web.db import connect_db, open_db

CATALOG_ONLY_TITLE = 'Незагруженный курс'
PARALLEL_REQUESTS = 8


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """Клиент сайта, открытого на этом компьютере."""
    archive.build_archive(tmp_path)
    app = create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path)
    headers = {'X-Requested-With': 'fetch'}
    return TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000), headers=headers)


@pytest.fixture
def course_api(client: TestClient) -> str:
    """Адрес API нового своего курса."""
    url = client.post('/api/teach/courses', json={'title': 'Мой курс'}).json()['url']
    return f'/api/teach/courses/{url.rsplit("/", 1)[-1]}'


def find_own_file(root: Path, pattern: str) -> Path:
    """Файл единственного своего курса."""
    return next((root / 'data' / 'my_courses').glob(pattern))


def add_step(client: TestClient, course_api: str, root: Path, step_type: str, draft: dict[str, Any]) -> int:
    """Создаёт урок с одним шагом нужного типа и возвращает ID шага."""
    syllabus = json.loads(find_own_file(root, '*/syllabus.json').read_text(encoding='utf-8'))
    section_id = syllabus['sections'][0]['section_id']
    lesson_url = client.post(f'{course_api}/sections/{section_id}/lessons', json={'title': 'Урок'}).json()['url']
    lesson_id = lesson_url.rsplit('/', 1)[-1]
    url = client.post(f'{course_api}/lessons/{lesson_id}/steps', json={'type': step_type}).json()['url']
    step_id = int(url.rsplit('=', 1)[-1])
    assert client.put(f'{course_api}/steps/{step_id}', json=draft).status_code == 200
    return step_id


def answer(client: TestClient, step_id: int, text: str) -> Any:
    """Отправляет ответ строкой или числом."""
    return client.post(f'/api/tasks/{step_id}/check', json={'text': text})


def test_hint_and_explanation_open_at_the_right_time(client: TestClient, course_api: str, tmp_path: Path) -> None:
    """Подсказка видна после ошибки, пояснение и баллы — после верного ответа; до этого их нет в данных страницы."""
    draft = {'number': 4, 'points': 3, 'hint': 'ПОДСКАЗКА', 'explanation': 'ПОЯСНЕНИЕ<script>x</script>'}
    step_id = add_step(client, course_api, tmp_path, 'number', draft)
    before = client.get(f'/api/steps/{step_id}').text

    wrong = answer(client, step_id, '5').json()['state']
    correct = answer(client, step_id, '4').json()['state']

    assert 'ПОДСКАЗКА' not in before
    assert 'ПОЯСНЕНИЕ' not in before
    assert 'ПОДСКАЗКА' in wrong['hint']
    assert (wrong['explanation'], wrong['points'], wrong['max_points']) == (None, 0, 3)
    assert 'ПОЯСНЕНИЕ' in correct['explanation']
    assert 'script' not in correct['explanation']
    assert (correct['points'], correct['hint']) == (3, None)
    assert [item['answer'] for item in correct['attempts']] == ['4', '5']


def test_attempt_limit_blocks_answers_and_opens_explanation(
    client: TestClient, course_api: str, tmp_path: Path
) -> None:
    """Ответ в неверном формате не тратит попытку; после последней ошибки даже верный ответ не принимается."""
    step_id = add_step(client, course_api, tmp_path, 'number', {'number': 4, 'max_attempts': 2, 'explanation': 'Ура'})

    invalid = answer(client, step_id, 'не число')
    first = answer(client, step_id, '1').json()['state']
    second = answer(client, step_id, '2').json()['state']
    late = answer(client, step_id, '4')

    assert invalid.status_code == 422
    assert (first['attempts_left'], second['attempts_left']) == (1, 0)
    assert 'Ура' in second['explanation']
    assert late.status_code == 409
    assert client.get(f'/api/steps/{step_id}').json()['passed'] is False


def test_limit_does_not_apply_after_correct_answer(client: TestClient, course_api: str, tmp_path: Path) -> None:
    """После верного ответа можно отвечать ещё, баллы сохраняются."""
    step_id = add_step(client, course_api, tmp_path, 'string', {'answers': ['да'], 'max_attempts': 1, 'points': 2})

    states = [answer(client, step_id, text).json()['state'] for text in ('да', 'нет')]

    assert [(state['points'], state['attempts_left']) for state in states] == [(2, None), (2, None)]


def test_parallel_answers_do_not_exceed_limit(client: TestClient, course_api: str, tmp_path: Path) -> None:
    """Несколько ответов одновременно не обходят лимит попыток."""
    step_id = add_step(client, course_api, tmp_path, 'number', {'number': 4, 'max_attempts': 3})

    with ThreadPoolExecutor(PARALLEL_REQUESTS) as pool:
        statuses = list(pool.map(lambda _: answer(client, step_id, '0').status_code, range(PARALLEL_REQUESTS)))

    assert sorted(statuses) == [200] * 3 + [409] * (PARALLEL_REQUESTS - 3)


def test_course_points_count_only_solved_tasks(client: TestClient, course_api: str, tmp_path: Path) -> None:
    """Баллы курса: сумма за решённые задания; отметка «Пройдено» вручную баллов не даёт."""
    solved = add_step(client, course_api, tmp_path, 'number', {'number': 1, 'points': 5})
    marked = add_step(client, course_api, tmp_path, 'number', {'number': 1, 'points': 2})
    answer(client, solved, '1')
    client.put(f'/api/progress/{marked}', json={'passed': True})

    summary = next(course for course in client.get('/api/courses').json() if course['is_own'])

    assert (summary['points'], summary['max_points']) == (5, 7)


@pytest.mark.parametrize(
    'case',
    [
        ('choice', {'options': [{'text': 'а', 'is_correct': True}, {'text': 'б'}]}, {'choices': [False, True]}, 'б'),
        ('sorting', {'items': ['а', 'б']}, {'order': [0, 1]}, 'б → а'),
        ('sorting', {'items': ['а', 'б']}, {'order': [1, 0]}, 'а → б'),
        (
            'matching',
            {'pairs': [{'first': '1', 'second': 'а'}, {'first': '2', 'second': 'б'}]},
            {'order': [1, 0]},
            '1 — а; 2 — б',
        ),
    ],
)
def test_history_keeps_readable_answer(
    client: TestClient, course_api: str, tmp_path: Path, case: tuple[str, dict[str, Any], dict[str, Any], str]
) -> None:
    """В истории — то, что выбрал владелец, понятным текстом."""
    step_type, draft, reply = case[:3]
    step_id = add_step(client, course_api, tmp_path, step_type, draft)

    state = client.post(f'/api/tasks/{step_id}/check', json=reply).json()['state']

    assert [item['answer'] for item in state['attempts']] == [case[3]]


def test_step_from_previous_version_opens_and_is_checked(client: TestClient, course_api: str, tmp_path: Path) -> None:
    """Шаг без новых полей (баллы, попытки, подсказка) открывается, проверяется и редактируется."""
    step_id = add_step(client, course_api, tmp_path, 'number', {'number': 4})
    path = find_own_file(tmp_path, f'*/lessons/*/steps/step_{step_id}.json')
    step_json = json.loads(path.read_text(encoding='utf-8'))
    for name in ('points', 'max_attempts', 'hint', 'explanation', 'samples', 'code_template'):
        del step_json['source'][name]
    path.write_text(json.dumps(step_json), encoding='utf-8')
    step = client.get(f'/api/steps/{step_id}').json()
    editor_url = f'/teach/{step["course_id"]}/lesson/{step["lesson_id"]}?step={step_id}'

    statuses = [client.get(url).status_code for url in (step['url'], editor_url)]

    assert statuses == [200, 200]
    assert answer(client, step_id, '4').json()['state']['points'] == 1
    assert client.put(f'{course_api}/steps/{step_id}', json={'number': 5}).status_code == 200


def test_own_code_task_is_shown_and_draft_is_saved(client: TestClient, course_api: str, tmp_path: Path) -> None:
    """Задание с кодом показывает примеры и редактор; сохранённый код открывается снова."""
    draft = {'code_template': 'print(1)', 'samples': [{'input': ' 1\n2 ', 'output': '3\n'}]}
    step_id = add_step(client, course_api, tmp_path, 'code', draft)

    client.put(f'/api/code/{step_id}', json={'text': 'print("</textarea><script>")'})
    step = client.get(f'/api/steps/{step_id}').json()
    page = client.get(step['url']).text

    assert step['code']['python_template'] == 'print(1)'
    assert step['code']['samples'] == [{'input': ' 1\n2 ', 'output': '3\n'}]
    assert step['task'] is None
    assert 'id="python-runner"' in page
    assert '/static/js/python.js' in page
    assert '&lt;/textarea&gt;&lt;script&gt;' in page


def test_copied_code_task_can_be_edited_without_losing_limits(
    client: TestClient, course_api: str, tmp_path: Path
) -> None:
    """Примеры и шаблон копии попадают в редактор, ограничения задания сохраняются."""
    syllabus = json.loads(find_own_file(tmp_path, '*/syllabus.json').read_text(encoding='utf-8'))
    section_id = syllabus['sections'][0]['section_id']
    ids = {'course_id': archive.COURSE_ID, 'lesson_id': archive.LESSON_TWO_ID}
    client.post(f'{course_api}/sections/{section_id}/copy', json=ids)
    path = find_own_file(tmp_path, '*/lessons/*/steps/step_*[0-9].json')
    source = json.loads(path.read_text(encoding='utf-8'))['source']
    step_id = int(path.stem.rsplit('_', 1)[-1])

    changed = {**source, 'samples': [{'input': '5', 'output': '6'}]}
    client.put(f'{course_api}/steps/{step_id}', json=changed)
    code = client.get(f'/api/steps/{step_id}').json()['code']

    assert source['samples'] == [{'input': '1 2', 'output': '3'}]
    assert source['code_template'].startswith('a, b')
    assert code['samples'] == [{'input': '5', 'output': '6'}]
    assert code['time_limit'] == 5


def test_marks_change_only_sent_fields(client: TestClient) -> None:
    """Изменение одной отметки не сбрасывает остальные; срок можно убрать."""
    url = f'/api/courses/{archive.COURSE_ID}/marks'
    client.put(url, json={'is_favorite': True, 'rating': 4, 'deadline': '2027-01-31'})

    changed = client.put(url, json={'review': 'Отзыв'}).json()
    cleared = client.put(url, json={'deadline': None}).json()

    assert (changed['is_favorite'], changed['rating'], changed['deadline']) == (True, 4, '2027-01-31')
    assert (cleared['review'], cleared['deadline'], cleared['rating']) == ('Отзыв', None, 4)


@pytest.mark.parametrize(
    ('course_id', 'data', 'status'),
    [(archive.COURSE_ID, {'rating': 6}, 422), (archive.COURSE_ID, {'deadline': 'завтра'}, 422), (1, {}, 404)],
)
def test_wrong_marks_are_rejected(client: TestClient, course_id: int, data: dict[str, Any], status: int) -> None:
    """Неверная оценка, срок и неизвестный курс отклоняются."""
    assert client.put(f'/api/courses/{course_id}/marks', json=data).status_code == status


def test_home_tabs_filter_courses(client: TestClient) -> None:
    """Курс из архива виден только во вкладке «Архив»; неизвестная вкладка открывает все курсы."""
    marks_url = f'/api/courses/{archive.COURSE_ID}/marks'
    card = f'href="/course/{archive.COURSE_ID}"'
    client.put(marks_url, json={'is_favorite': True})
    favorite = client.get('/?tab=favorite').text
    unknown = client.get('/?tab=unknown').text

    client.put(marks_url, json={'is_archived': True})
    pages = {tab: client.get(f'/?tab={tab}').text for tab in ('all', 'favorite', 'progress', 'archive')}

    assert card in favorite
    assert card in unknown
    assert [tab for tab, page in pages.items() if card in page] == ['archive']


def test_course_that_is_not_downloaded_can_be_wished(client: TestClient, tmp_path: Path) -> None:
    """Курс из каталога можно добавить в «Хочу пройти» до скачивания."""
    catalog = json.loads((tmp_path / 'catalog.json').read_text(encoding='utf-8'))
    course_id = next(row['id'] for row in catalog['courses'] if row['title'] == CATALOG_ONLY_TITLE)

    client.put(f'/api/courses/{course_id}/marks', json={'is_wishlist': True})

    assert CATALOG_ONLY_TITLE in client.get('/?tab=wishlist').text
    assert CATALOG_ONLY_TITLE not in client.get('/').text
    assert 'aria-pressed="true"' in client.get('/catalog').text


def test_certificate_needs_all_steps_and_says_it_is_not_from_stepik(
    client: TestClient, course_api: str, tmp_path: Path
) -> None:
    """Сертификат есть только после всех шагов и явно отличается от сертификата Stepik."""
    step_id = add_step(client, course_api, tmp_path, 'number', {'number': 1})
    url = f'/course/{client.get(f"/api/steps/{step_id}").json()["course_id"]}/certificate'
    syllabus = json.loads(find_own_file(tmp_path, '*/syllabus.json').read_text(encoding='utf-8'))
    step_ids = [step['step_id'] for step in syllabus['sections'][0]['lessons'][0]['steps']]
    client.put(f'/api/progress/{step_ids[0]}', json={'passed': True})
    before = client.get(url).status_code

    client.put(f'/api/progress/{step_ids[1]}', json={'passed': True})
    page = client.get(url)

    assert before == 404
    assert page.status_code == 200
    assert 'Это не сертификат Stepik' in page.text


def test_course_with_empty_lesson_has_no_certificate(client: TestClient, tmp_path: Path) -> None:
    """Если в курсе есть урок без шагов (например, закрытый), сертификата нет."""
    for step_id in (
        archive.TEXT_STEP_ID,
        archive.VIDEO_STEP_ID,
        archive.CHOICE_STEP_ID,
        archive.CODE_STEP_ID,
        archive.CLOSED_STEP_ID,
    ):
        client.put(f'/api/progress/{step_id}', json={'passed': True})
    url = f'/course/{archive.COURSE_ID}/certificate'
    before = client.get(url).status_code
    path = tmp_path / 'courses' / archive.COURSE_DIR_NAME / 'syllabus.json'
    syllabus = json.loads(path.read_text(encoding='utf-8'))
    closed_lesson = {'lesson_id': 999, 'title': 'Закрытый', 'folder': 'lessons/999', 'steps': []}

    syllabus['sections'][0]['lessons'].append(closed_lesson)
    path.write_text(json.dumps(syllabus), encoding='utf-8')

    assert before == 200
    assert client.get(url).status_code == 404


def test_activity_page_and_daily_goal(client: TestClient) -> None:
    """Цель сохраняется и видна на странице; неверная цель отклоняется."""
    client.put(f'/api/progress/{archive.VIDEO_STEP_ID}', json={'passed': True})
    saved = client.put('/api/settings/daily-goal', json={'steps': 12})
    rejected = client.put('/api/settings/daily-goal', json={'steps': 0})
    page = client.get('/activity').text

    assert (saved.status_code, rejected.status_code) == (200, 422)
    assert 'id="goal-text">12<' in page
    assert 'Тестовый курс' in page


def test_database_of_previous_version_is_upgraded_without_data_loss(tmp_path: Path) -> None:
    """База версии 1 получает новые таблицы, прежние данные остаются."""
    db_path = tmp_path / 'learning.db'
    with closing(open_db(db_path)) as connection:
        store.save_step_text(connection, 'notes', 1, 1, 'важная заметка')
        with connection:
            for table in ('task_attempts', 'course_marks', 'settings', 'code_drafts'):
                connection.execute(f'DROP TABLE {table}')
            connection.execute('PRAGMA user_version = 1')

    with closing(open_db(db_path)) as connection:
        note = store.get_step_text(connection, 'notes', 1)[0]
        count = connection.execute('SELECT COUNT(*) FROM task_attempts').fetchone()[0]

    assert (note, count) == ('важная заметка', 0)


def test_failed_check_leaves_database_unlocked(client: TestClient, course_api: str, tmp_path: Path) -> None:
    """После ошибки в ответе транзакция закрыта, и базу можно менять."""
    step_id = add_step(client, course_api, tmp_path, 'number', {'number': 1})
    answer(client, step_id, 'ошибка')

    with closing(connect_db(tmp_path / 'data' / 'learning.db')) as connection:
        connection.execute('PRAGMA busy_timeout = 100')
        try:
            connection.execute('BEGIN IMMEDIATE')
            is_locked = False
        except sqlite3.OperationalError:
            is_locked = True

    assert is_locked is False
