"""Тесты локального сайта (раздел 15.10, строка «Сайт»): маршруты 9.2 и 9.3, безопасность, медиа."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests import web_fixtures as archive
from web.app import CONTENT_SECURITY_POLICY, create_app
from web.render import sanitize_html

FETCH_HEADERS = {'X-Requested-With': 'fetch'}
HTML_HEADERS = {'Accept': 'text/html'}
COURSE = archive.COURSE_ID
STEP_PAGE = f'/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}/step/1'
NOTEBOOK_PAGE = f'/course/{COURSE}/notebook/{archive.NOTEBOOK_PATH}'


@pytest.fixture
def site_root(tmp_path: Path) -> Path:
    """Папка с синтетическим архивом и catalog.json."""
    archive.build_archive(tmp_path)
    return tmp_path


@pytest.fixture
def client(site_root: Path) -> TestClient:
    """Клиент сайта без режима --dev."""
    app = create_app(site_root / 'courses', site_root / 'data', site_root)
    return TestClient(app)


@pytest.mark.parametrize(
    'url',
    [
        '/',
        '/catalog',
        f'/course/{COURSE}',
        STEP_PAGE,
        f'/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}/step/2',
        f'/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}/step/3',
        f'/course/{COURSE}/lesson/{archive.LESSON_TWO_ID}/step/1',
        f'/course/{COURSE}/lesson/{archive.LESSON_TWO_ID}/step/2',
        f'/search?q={archive.SEARCH_WORD}',
        NOTEBOOK_PAGE,
        '/static/css/app.css',
        '/static/js/app.js',
        '/static/vendor/katex/katex.min.js',
    ],
)
def test_page_routes_respond_ok(client: TestClient, url: str) -> None:
    """Страницы и статические файлы отвечают кодом 200."""
    response = client.get(url)

    assert response.status_code == 200


def test_index_shows_course_card_with_progress_and_access(client: TestClient) -> None:
    """Карточка курса показывает прогресс и доступ."""
    response = client.get('/')

    assert 'Тестовый курс' in response.text
    assert '1 / 5 пройдено (20%)' in response.text
    assert 'доступ: доступен' in response.text


def test_catalog_lists_course_that_is_not_downloaded(client: TestClient) -> None:
    """В каталоге есть незагруженный курс."""
    response = client.get('/catalog')

    assert 'Незагруженный курс' in response.text
    assert 'не загружен' in response.text


def test_lesson_route_redirects_to_first_unpassed_step(client: TestClient) -> None:
    """Урок открывается на первом непройденном шаге."""
    response = client.get(f'/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}', follow_redirects=False)

    assert response.status_code == 303
    assert response.headers['location'] == f'/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}/step/2'


def test_unknown_lesson_and_step_return_404(client: TestClient) -> None:
    """Неизвестные урок и шаг — 404."""
    lesson_response = client.get(f'/course/{COURSE}/lesson/1', follow_redirects=False)
    step_response = client.get(f'/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}/step/99')

    assert lesson_response.status_code == 404
    assert step_response.status_code == 404


def test_step_page_has_navigation_formulas_and_stepik_link(client: TestClient) -> None:
    """На странице шага есть навигация, формулы и ссылка на Stepik."""
    response = client.get(STEP_PAGE)

    assert f'data-next="/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}/step/2"' in response.text
    assert 'class="math-tex"' in response.text
    assert f'https://stepik.org/lesson/{archive.LESSON_ONE_ID}/step/1' in response.text
    assert 'Ноутбук урока' in response.text


def test_last_step_of_lesson_links_to_next_lesson(client: TestClient) -> None:
    """Последний шаг урока ведёт в следующий урок."""
    step = client.get(f'/api/steps/{archive.CHOICE_STEP_ID}').json()

    assert step['next_url'] == f'/course/{COURSE}/lesson/{archive.LESSON_TWO_ID}/step/1'


def test_video_step_has_local_video_subtitles_and_speed(client: TestClient) -> None:
    """У видеошага есть локальное видео, субтитры и выбор скорости."""
    response = client.get(f'/course/{COURSE}/lesson/{archive.LESSON_ONE_ID}/step/2')

    assert f'src="/media/{COURSE}/{archive.VIDEO_PATH}"' in response.text
    assert f'<track kind="subtitles" src="/subtitles/{COURSE}/{archive.SUBTITLE_PATH}" srclang="ru"' in response.text
    assert 'value="0.5"' in response.text
    assert 'value="2"' in response.text


def test_closed_step_shows_unavailable_reason(client: TestClient) -> None:
    """Закрытый шаг показывает причину недоступности."""
    response = client.get(f'/course/{COURSE}/lesson/{archive.LESSON_TWO_ID}/step/2')

    assert 'Содержимое недоступно' in response.text
    assert 'платный или закрытый контент' in response.text


def test_step_html_is_sanitized(client: TestClient) -> None:
    """Опасный HTML удаляется из текста шага."""
    step_html = client.get(f'/api/steps/{archive.TEXT_STEP_ID}').json()['html']

    assert '<script' not in step_html
    assert 'onerror' not in step_html
    assert 'javascript:' not in step_html
    assert f'/media/{COURSE}/{archive.IMAGE_PATH}' in step_html


def test_choice_marks_option_selected_by_owner(client: TestClient) -> None:
    """В тесте отмечен сохранённый вариант ответа."""
    choice = client.get(f'/api/steps/{archive.CHOICE_STEP_ID}').json()['choice']

    assert [option['is_chosen'] for option in choice['options']] == [False, True]
    assert 'onclick' not in choice['options'][1]['html']


def test_code_step_has_limits_templates_and_submissions(client: TestClient) -> None:
    """У задания с кодом есть ограничения, шаблоны и решения."""
    step = client.get(f'/api/steps/{archive.CODE_STEP_ID}').json()

    assert step['code']['time_limit'] == 5
    assert step['code']['samples'] == [{'input': '1 2', 'output': '3'}]
    assert step['code']['templates'][0]['highlight'] == 'python'
    assert step['submissions'][0]['code'] == 'print(3)'


def test_api_courses_and_course_structure(client: TestClient) -> None:
    """API возвращает список курсов и структуру курса."""
    courses = client.get('/api/courses').json()
    structure = client.get(f'/api/courses/{COURSE}').json()

    assert courses[0]['course_id'] == COURSE
    assert courses[0]['cover_url'] == f'/media/{COURSE}/{archive.COVER_PATH}'
    assert [lesson['lesson_id'] for lesson in structure['sections'][0]['lessons']] == [
        archive.LESSON_ONE_ID,
        archive.LESSON_TWO_ID,
    ]


@pytest.mark.parametrize(
    'url',
    [
        '/api/courses/1',
        f'/api/steps/{archive.MISSING_STEP_ID}',
        '/api/progress/1',
        f'/api/notes/{archive.MISSING_STEP_ID}',
        f'/api/answers/{archive.MISSING_STEP_ID}',
        f'/api/video-position/{archive.MISSING_STEP_ID}',
    ],
)
def test_api_unknown_ids_return_json_404(client: TestClient, url: str) -> None:
    """Неизвестные ID в API — 404 в формате JSON."""
    response = client.get(url)

    assert response.status_code == 404
    assert 'detail' in response.json()


def test_progress_put_marks_step_and_stepik_progress_counts(client: TestClient) -> None:
    """Отметка сохраняется, прогресс Stepik тоже учитывается."""
    put_response = client.put(f'/api/progress/{archive.CODE_STEP_ID}', json={'passed': True}, headers=FETCH_HEADERS)
    progress = client.get(f'/api/progress/{COURSE}').json()

    assert put_response.json()['local_passed'] is True
    assert progress['passed'] == 2
    assert progress['percent'] == 40


def test_unmarking_does_not_remove_stepik_progress(client: TestClient) -> None:
    """Снятие локальной отметки не меняет прогресс Stepik."""
    response = client.put(f'/api/progress/{archive.TEXT_STEP_ID}', json={'passed': False}, headers=FETCH_HEADERS)

    assert response.json() == {
        'step_id': archive.TEXT_STEP_ID,
        'passed': True,
        'local_passed': False,
        'stepik_passed': True,
    }


@pytest.mark.parametrize('kind', ['notes', 'answers'])
def test_note_and_answer_are_saved(client: TestClient, kind: str) -> None:
    """Заметка и ответ сохраняются."""
    url = f'/api/{kind}/{archive.TEXT_STEP_ID}'

    client.put(url, json={'text': 'мой текст'}, headers=FETCH_HEADERS)

    assert client.get(url).json()['text'] == 'мой текст'


def test_note_longer_than_limit_is_rejected(client: TestClient) -> None:
    """Слишком длинная заметка отклоняется."""
    response = client.put(
        f'/api/notes/{archive.TEXT_STEP_ID}',
        json={'text': 'x' * 100_001},
        headers=FETCH_HEADERS,
    )

    assert response.status_code == 422


def test_video_position_is_saved(client: TestClient) -> None:
    """Позиция видео сохраняется."""
    url = f'/api/video-position/{archive.VIDEO_STEP_ID}'

    client.put(url, json={'seconds': 42.5}, headers=FETCH_HEADERS)

    assert client.get(url).json() == {'step_id': archive.VIDEO_STEP_ID, 'seconds': 42.5}


def test_last_viewed_sets_continue_button(client: TestClient) -> None:
    """Последний открытый шаг задаёт кнопку «Продолжить»."""
    response = client.put(f'/api/last-viewed/{COURSE}', json={'step_id': archive.CODE_STEP_ID}, headers=FETCH_HEADERS)
    courses = client.get('/api/courses').json()

    assert response.status_code == 200
    assert courses[0]['continue_url'] == f'/course/{COURSE}/lesson/{archive.LESSON_TWO_ID}/step/1'


def test_last_viewed_with_step_of_other_course_returns_404(client: TestClient) -> None:
    """Последний шаг из другого курса — 404."""
    response = client.put(
        f'/api/last-viewed/{COURSE}', json={'step_id': archive.MISSING_STEP_ID}, headers=FETCH_HEADERS
    )

    assert response.status_code == 404


def test_put_without_fetch_header_is_rejected(client: TestClient) -> None:
    """PUT без заголовка X-Requested-With отклоняется."""
    response = client.put(f'/api/notes/{archive.TEXT_STEP_ID}', json={'text': 'чужая форма'})

    assert response.status_code == 403
    assert client.get(f'/api/notes/{archive.TEXT_STEP_ID}').json()['text'] == ''


def test_search_finds_step_with_marked_snippet(client: TestClient) -> None:
    """Поиск находит шаг и выделяет совпадение."""
    hits = client.get('/api/search', params={'q': 'квазиупорядоч', 'limit': 20}).json()

    assert hits[0]['step_id'] == archive.TEXT_STEP_ID
    assert '<mark>' in hits[0]['snippet']
    assert hits[0]['url'] == STEP_PAGE


def test_search_page_shows_results(client: TestClient) -> None:
    """Страница поиска показывает результаты."""
    response = client.get('/search', params={'q': archive.SEARCH_WORD})

    assert 'Введение — шаг 1' in response.text


def test_search_works_without_fts5(site_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Поиск работает без FTS5."""
    monkeypatch.setattr('web.search.FTS_MODULE', 'no_such_fts_module')
    fallback_client = TestClient(create_app(site_root / 'courses', site_root / 'other_data', site_root))

    hits = fallback_client.get('/api/search', params={'q': 'КВАЗИУПОРЯДОЧЕННОСТЬ'}).json()

    assert [hit['step_id'] for hit in hits] == [archive.TEXT_STEP_ID]
    assert '<mark>' in hits[0]['snippet']


def test_csp_header_is_set_on_pages(client: TestClient) -> None:
    """У страниц есть заголовок CSP."""
    response = client.get('/')

    assert response.headers['Content-Security-Policy'] == CONTENT_SECURITY_POLICY
    assert "script-src 'self'" in CONTENT_SECURITY_POLICY


@pytest.mark.parametrize('url', ['/docs', '/redoc', '/openapi.json'])
def test_swagger_is_disabled_without_dev(client: TestClient, url: str) -> None:
    """Без --dev Swagger недоступен."""
    response = client.get(url)

    assert response.status_code == 404


def test_swagger_is_available_in_dev_mode(site_root: Path) -> None:
    """С --dev Swagger доступен."""
    dev_client = TestClient(create_app(site_root / 'courses', site_root / 'data', site_root, dev=True))

    response = dev_client.get('/openapi.json')

    assert response.status_code == 200


def test_media_file_is_served(client: TestClient) -> None:
    """Медиафайл курса отдаётся сайтом."""
    response = client.get(f'/media/{COURSE}/{archive.VIDEO_PATH}')

    assert response.status_code == 200
    assert response.content == archive.VIDEO_BYTES


def test_media_range_request_returns_206(client: TestClient) -> None:
    """Запрос части файла (Range) — 206."""
    response = client.get(f'/media/{COURSE}/{archive.VIDEO_PATH}', headers={'Range': 'bytes=10-19'})

    assert response.status_code == 206
    assert response.content == archive.VIDEO_BYTES[10:20]
    assert response.headers['content-range'] == f'bytes 10-19/{len(archive.VIDEO_BYTES)}'


@pytest.mark.parametrize(
    'path',
    [
        f'images/../../../{archive.SECRET_FILE_NAME}',
        f'images/%2e%2e/%2e%2e/%2e%2e/{archive.SECRET_FILE_NAME}',
        f'images%2f..%2f..%2f..%2f{archive.SECRET_FILE_NAME}',
        'manifest.json',
        f'{archive.LESSON_ONE_FOLDER}/steps/step_01_{archive.TEXT_STEP_ID}.json',
    ],
)
def test_media_outside_media_folders_returns_404(client: TestClient, path: str) -> None:
    """Файл вне папок с медиа — 404."""
    response = client.get(f'/media/{COURSE}/{path}')

    assert response.status_code == 404


def test_media_absolute_path_returns_404(client: TestClient, site_root: Path) -> None:
    """Абсолютный путь к файлу — 404."""
    absolute_path = (site_root / archive.SECRET_FILE_NAME).resolve().as_posix()

    response = client.get(f'/media/{COURSE}/{absolute_path}')

    assert response.status_code == 404


def test_subtitles_are_served_as_webvtt(client: TestClient) -> None:
    """Субтитры отдаются в формате WebVTT."""
    response = client.get(f'/subtitles/{COURSE}/{archive.SUBTITLE_PATH}')

    assert response.headers['content-type'].startswith('text/vtt')
    assert response.text.startswith('WEBVTT')
    assert '00:00:01.000 --> 00:00:02.500' in response.text


def test_notebook_viewer_renders_cells_without_executing(client: TestClient) -> None:
    """Ноутбук показывается без выполнения кода."""
    response = client.get(NOTEBOOK_PAGE)

    assert '<h1>Заголовок ноутбука</h1>' in response.text
    assert '<strong>жирный</strong>' in response.text
    assert '<script>alert' not in response.text
    assert 'onclick' not in response.text
    assert 'data:image/png;base64,iVBORw0KGgo=' in response.text
    assert 'Вывод типа application/vnd.custom+json не отображается' in response.text
    assert f'href="/media/{COURSE}/{archive.NOTEBOOK_PATH}"' in response.text


def test_notebook_viewer_rejects_non_notebook_file(client: TestClient) -> None:
    """Файл, который не является ноутбуком, отклоняется."""
    response = client.get(f'/course/{COURSE}/notebook/{archive.IMAGE_PATH}')

    assert response.status_code == 404


def test_html_404_page_for_browser(client: TestClient) -> None:
    """Для браузера ошибка 404 — HTML-страница."""
    response = client.get('/course/1', headers=HTML_HEADERS)

    assert response.status_code == 404
    assert 'text/html' in response.headers['content-type']


def test_step_html_keeps_only_safe_styles() -> None:
    """Из style остаются выравнивание и обтекание; позиционирование и внешние адреса удаляются."""
    html = sanitize_html('<h2 style="text-align:center; position:fixed; background:url(https://x.test/a)">Т</h2>')
    assert 'text-align:center' in html
    assert 'position' not in html and 'url(' not in html
