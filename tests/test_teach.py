"""Тесты своих курсов (раздел 9.7 ТЗ): редактор, импорт, копирование, тесты, файлы и защита архива Stepik."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests import web_fixtures as archive
from web.app import create_app
from web.archive import OWN_ID_BASE
from web.lesson_import import parse_lesson_file

FETCH_HEADERS = {'X-Requested-With': 'fetch'}
LOCAL_URL = 'http://127.0.0.1'
LOCAL_CLIENT = ('127.0.0.1', 50000)
REMOTE_CLIENT = ('192.168.1.5', 50000)


@pytest.fixture
def site_root(tmp_path: Path) -> Path:
    """Папка с синтетическим архивом Stepik."""
    archive.build_archive(tmp_path)
    return tmp_path


@pytest.fixture
def client(site_root: Path) -> TestClient:
    """Клиент сайта, открытого на этом компьютере."""
    app = create_app(site_root / 'courses', site_root / 'data', site_root)
    return TestClient(app, base_url=LOCAL_URL, client=LOCAL_CLIENT, headers=FETCH_HEADERS)


@pytest.fixture
def course_id(client: TestClient) -> int:
    """Новый свой курс с одним пустым модулем."""
    response = client.post('/api/teach/courses', json={'title': 'Мой курс', 'summary': 'Описание'})
    return int(response.json()['url'].rsplit('/', 1)[-1])


def read_sections(site_root: Path) -> list[dict[str, Any]]:
    """Модули единственного своего курса."""
    syllabus_path = next((site_root / 'data' / 'my_courses').glob('*/syllabus.json'))
    sections: list[dict[str, Any]] = json.loads(syllabus_path.read_text(encoding='utf-8'))['sections']
    return sections


def import_text(client: TestClient, course_id: int, section_id: int, text: str) -> int:
    """Загружает урок Markdown и возвращает его ID."""
    response = client.post(
        f'/api/teach/courses/{course_id}/sections/{section_id}/import',
        json={'file_name': 'урок.md', 'text': text},
    )
    assert response.status_code == 200
    return int(response.json()['url'].rsplit('/', 1)[-1])


def add_quiz(client: TestClient, course_id: int, lesson_id: int) -> int:
    """Добавляет тест с вариантами по умолчанию (верный — первый) и возвращает ID шага."""
    response = client.post(f'/api/teach/courses/{course_id}/lessons/{lesson_id}/steps', json={'type': 'choice'})
    return int(response.json()['url'].rsplit('=', 1)[-1])


def test_own_course_is_stored_outside_stepik_archive(client: TestClient, site_root: Path, course_id: int) -> None:
    """Свой курс получает отдельный ID и не попадает в папку архива, с которой работают команды."""
    archive_names = {path.name for path in (site_root / 'courses').iterdir()}

    assert course_id >= OWN_ID_BASE
    assert archive_names == {archive.COURSE_DIR_NAME, '777_old.bak'}
    assert 'Мой курс' in client.get('/').text


def test_editor_pages_open(client: TestClient, site_root: Path, course_id: int) -> None:
    """Страницы редактора и страница пустого курса отвечают кодом 200."""
    section_id = read_sections(site_root)[0]['section_id']
    empty_course = client.get(f'/course/{course_id}')
    lesson_id = import_text(client, course_id, section_id, '# Урок\n\nТекст')

    urls = ['/teach', f'/teach/{course_id}', f'/teach/{course_id}/lesson/{lesson_id}']

    assert empty_course.status_code == 200
    assert [client.get(url).status_code for url in urls] == [200, 200, 200]


@pytest.mark.parametrize('url', ['/teach', '/teach/1', '/teach/1/lesson/1'])
def test_editor_is_closed_for_other_devices(site_root: Path, url: str) -> None:
    """С другого устройства страницы редактора недоступны."""
    app = create_app(site_root / 'courses', site_root / 'data', site_root)
    remote_client = TestClient(app, base_url=LOCAL_URL, client=REMOTE_CLIENT)

    assert remote_client.get(url).status_code == 403


def test_changes_are_closed_for_other_devices_and_foreign_hosts(site_root: Path) -> None:
    """Изменения отклоняются с другого устройства и с чужого адреса сайта."""
    app = create_app(site_root / 'courses', site_root / 'data', site_root)
    remote = TestClient(app, base_url=LOCAL_URL, client=REMOTE_CLIENT, headers=FETCH_HEADERS)
    foreign_host = TestClient(app, base_url='http://evil.example', client=LOCAL_CLIENT, headers=FETCH_HEADERS)

    statuses = [item.post('/api/teach/courses', json={'title': 'x'}).status_code for item in (remote, foreign_host)]

    assert statuses == [403, 403]
    assert not (site_root / 'data' / 'my_courses').exists()


def test_stepik_course_cannot_be_changed(client: TestClient) -> None:
    """Курс из архива Stepik редактор не меняет."""
    response = client.post(f'/api/teach/courses/{archive.COURSE_ID}/sections', json={'title': 'Модуль'})

    assert response.status_code == 404


def test_imported_lesson_is_sanitized_and_searchable(client: TestClient, site_root: Path, course_id: int) -> None:
    """Скрипты из файла не попадают на страницу, а текст сразу находится поиском."""
    section_id = read_sections(site_root)[0]['section_id']
    text = '# Урок\n\nНеобыкновенность <script>alert(1)</script><img src="x" onerror="alert(2)">'

    lesson_id = import_text(client, course_id, section_id, text)
    page = client.get(f'/course/{course_id}/lesson/{lesson_id}/step/1').text
    hits = client.get('/api/search', params={'q': 'Необыкновенность'}).json()

    assert 'alert(' not in page
    assert 'Открыть на Stepik' not in page
    assert [hit['course_id'] for hit in hits] == [course_id]


def test_markdown_is_split_by_headings_outside_code() -> None:
    """# — название урока, ## — новый шаг; строки с решёткой внутри кода не считаются заголовками."""
    text = '# Название\n\nВведение\n\n## Код\n\n```python\n# комментарий\n## ещё один\n```\n'

    title, steps = parse_lesson_file('файл.md', text)

    assert title == 'Название'
    assert [step.text.splitlines()[0] for step in steps] == ['Введение', '## Код']
    assert '## ещё один' in steps[1].text


def test_notebook_import_keeps_text_and_code() -> None:
    """Из ноутбука берутся текст и код без выводов ячеек."""
    title, steps = parse_lesson_file('demo.ipynb', json.dumps(archive.build_notebook()))

    assert title == 'Заголовок ноутбука'
    assert 'import os' in steps[0].text
    assert 'результат печати' not in steps[0].text


@pytest.mark.parametrize(
    ('file_name', 'text'),
    [
        ('урок.docx', 'текст'),
        ('урок.md', '  \n'),
        ('урок.md', '# Только название'),
        ('урок.ipynb', '{'),
        ('a.ipynb', '[]'),
    ],
)
def test_bad_lesson_file_is_rejected(file_name: str, text: str) -> None:
    """Неподходящий, пустой или повреждённый файл — понятная ошибка."""
    with pytest.raises(ValueError, match=r'\w+'):
        parse_lesson_file(file_name, text)


def test_copied_lesson_keeps_media_and_does_not_change_source(
    client: TestClient, site_root: Path, course_id: int
) -> None:
    """Копия показывает картинку и видео исходного курса, исходные файлы не меняются."""
    section_id = read_sections(site_root)[0]['section_id']
    source_dir = site_root / 'courses' / archive.COURSE_DIR_NAME
    before = {path: path.read_bytes() for path in source_dir.rglob('*') if path.is_file()}

    response = client.post(
        f'/api/teach/courses/{course_id}/sections/{section_id}/copy',
        json={'course_id': archive.COURSE_ID, 'lesson_id': archive.LESSON_ONE_ID},
    )
    lesson_id = response.json()['url'].rsplit('/', 1)[-1]
    pages = [client.get(f'/course/{course_id}/lesson/{lesson_id}/step/{position}').text for position in (1, 2, 3)]

    assert f'src="/media/{archive.COURSE_ID}/{archive.IMAGE_PATH}"' in pages[0]
    assert f'src="/media/{archive.COURSE_ID}/{archive.VIDEO_PATH}"' in pages[1]
    assert 'Варианты ответа' in pages[2]
    assert {path: path.read_bytes() for path in source_dir.rglob('*') if path.is_file()} == before


def test_edited_copy_of_code_task_keeps_its_templates(client: TestClient, site_root: Path, course_id: int) -> None:
    """Правка текста скопированного задания сохраняет шаблон кода и примеры."""
    section_id = read_sections(site_root)[0]['section_id']
    client.post(
        f'/api/teach/courses/{course_id}/sections/{section_id}/copy',
        json={'course_id': archive.COURSE_ID, 'lesson_id': archive.LESSON_TWO_ID},
    )
    lesson = read_sections(site_root)[0]['lessons'][0]
    step_id = lesson['steps'][0]['step_id']

    response = client.put(f'/api/teach/courses/{course_id}/steps/{step_id}', json={'text': 'Новое условие'})
    step = client.get(f'/api/steps/{step_id}').json()

    assert response.status_code == 200
    assert len(lesson['steps']) == 1  # закрытый шаг не копируется
    assert 'Новое условие' in step['html']
    assert step['code']['templates'][0]['language'] == 'python3'


def test_quiz_is_checked_without_sending_answers_to_browser(
    client: TestClient, site_root: Path, course_id: int
) -> None:
    """Неверный ответ не отмечает шаг, верный — отмечает; правильные варианты в браузер не передаются."""
    section_id = read_sections(site_root)[0]['section_id']
    lesson_id = import_text(client, course_id, section_id, 'Текст')
    step_id = add_quiz(client, course_id, lesson_id)

    before = client.get(f'/api/steps/{step_id}').json()
    wrong = client.post(f'/api/tasks/{step_id}/check', json={'choices': [False, True]}).json()
    passed_after_wrong = client.get(f'/api/steps/{step_id}').json()['passed']
    correct = client.post(f'/api/tasks/{step_id}/check', json={'choices': [True, False]}).json()
    step = client.get(f'/api/steps/{step_id}').json()

    assert (wrong['correct'], passed_after_wrong) == (False, False)
    assert (correct['correct'], step['passed']) == (True, True)
    # до первого ответа слова is_correct нет нигде, а потом оно есть только в истории ответов владельца
    assert 'is_correct' not in json.dumps(before)
    assert 'is_correct' not in json.dumps(step['task'])
    assert 'source' not in step


def test_quiz_check_rejects_stepik_step_and_wrong_number_of_choices(
    client: TestClient, site_root: Path, course_id: int
) -> None:
    """Тест Stepik и ответ с другим числом вариантов не проверяются."""
    section_id = read_sections(site_root)[0]['section_id']
    step_id = add_quiz(client, course_id, import_text(client, course_id, section_id, 'Текст'))

    stepik_response = client.post(f'/api/tasks/{archive.CHOICE_STEP_ID}/check', json={'choices': [True]})
    short_response = client.post(f'/api/tasks/{step_id}/check', json={'choices': [True]})

    assert (stepik_response.status_code, short_response.status_code) == (422, 422)


@pytest.mark.parametrize(
    'options',
    [
        [],
        [{'text': 'один', 'is_correct': True}],
        [{'text': 'а'}, {'text': 'б'}],
        [{'text': 'а', 'is_correct': True}, {'text': 'б', 'is_correct': True}],
    ],
)
def test_invalid_quiz_is_rejected(
    client: TestClient, site_root: Path, course_id: int, options: list[dict[str, Any]]
) -> None:
    """Тест без вариантов, без верного ответа или с лишним верным ответом не сохраняется."""
    section_id = read_sections(site_root)[0]['section_id']
    step_id = add_quiz(client, course_id, import_text(client, course_id, section_id, 'Текст'))

    response = client.put(f'/api/teach/courses/{course_id}/steps/{step_id}', json={'options': options})

    assert response.status_code == 422


def test_lessons_are_moved_renamed_and_removed_without_deleting_files(
    client: TestClient, site_root: Path, course_id: int
) -> None:
    """Порядок и название меняются; убранный урок исчезает с сайта и из поиска, но его файлы остаются."""
    section_id = read_sections(site_root)[0]['section_id']
    first = import_text(client, course_id, section_id, '# Первый\n\nУникальность')
    second = import_text(client, course_id, section_id, '# Второй\n\nТекст')
    items = f'/api/teach/courses/{course_id}/items/lesson'

    client.post(f'{items}/{second}/move', json={'offset': -1})
    client.put(f'{items}/{second}', json={'title': 'Новое название'})
    client.delete(f'{items}/{first}')
    lessons = read_sections(site_root)[0]['lessons']
    saved_steps = list((site_root / 'data' / 'my_courses').glob(f'*/lessons/{first}_*/steps/*.json'))

    assert [(lesson['number'], lesson['title']) for lesson in lessons] == [(1, 'Новое название')]
    assert len(saved_steps) == 1
    assert client.get('/api/search', params={'q': 'Уникальность'}).json() == []


def test_uploaded_image_is_shown_in_step(client: TestClient, site_root: Path, course_id: int) -> None:
    """Загруженная картинка открывается, и её адрес в шаге остаётся локальным."""
    section_id = read_sections(site_root)[0]['section_id']
    upload = client.put(
        f'/api/teach/courses/{course_id}/files', params={'name': '../../Фото.PNG'}, content=b'image-bytes'
    )
    url = upload.json()['url']

    lesson_id = import_text(client, course_id, section_id, f'![Фото]({url})')
    page = client.get(f'/course/{course_id}/lesson/{lesson_id}/step/1').text

    assert url.startswith(f'/media/{course_id}/images/')
    assert client.get(url).content == b'image-bytes'
    assert f'src="{url}"' in page
    assert not list(site_root.rglob('*.part'))


@pytest.mark.parametrize(('name', 'content'), [('page.html', b'x'), ('icon.svg', b'x'), ('photo.png', b'')])
def test_unsafe_or_empty_upload_is_rejected(client: TestClient, course_id: int, name: str, content: bytes) -> None:
    """HTML, SVG и пустые файлы не принимаются."""
    response = client.put(f'/api/teach/courses/{course_id}/files', params={'name': name}, content=content)

    assert response.status_code == 422


def test_too_large_upload_is_rejected_and_leaves_no_files(
    client: TestClient, site_root: Path, course_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Файл больше лимита отклоняется, незаконченный файл не остаётся."""
    monkeypatch.setattr('web.routes.teach.MAX_UPLOAD_BYTES', 3)

    response = client.put(f'/api/teach/courses/{course_id}/files', params={'name': 'a.png'}, content=b'1234')

    assert response.status_code == 413
    assert not list((site_root / 'data' / 'my_courses').glob('*/images/*'))


def test_video_address_outside_site_is_rejected(client: TestClient, site_root: Path, course_id: int) -> None:
    """Видео можно взять только с этого сайта."""
    section_id = read_sections(site_root)[0]['section_id']
    lesson_id = import_text(client, course_id, section_id, 'Текст')
    response = client.post(f'/api/teach/courses/{course_id}/lessons/{lesson_id}/steps', json={'type': 'video'})
    step_id = response.json()['url'].rsplit('=', 1)[-1]

    saved = client.put(
        f'/api/teach/courses/{course_id}/steps/{step_id}', json={'video_url': 'https://example.com/a.mp4'}
    )

    assert saved.status_code == 422


def test_theme_icons_exist(client: TestClient) -> None:
    """Значки вкладки для обеих тем есть среди файлов сайта."""
    statuses = [client.get(f'/static/img/stepik-icon-{theme}.svg').status_code for theme in ('light', 'dark')]

    assert statuses == [200, 200]
