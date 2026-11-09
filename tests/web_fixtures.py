"""Синтетический архив курса для тестов сайта: структура разделов 5.1, 5.3 и 10.3 ТЗ, без сети и без реальных курсов."""

import json
from pathlib import Path
from typing import Any

COURSE_ID = 101
COURSE_DIR_NAME = f'{COURSE_ID}_testovyy-kurs'
SECTION_ID = 11
LESSON_ONE_ID = 201
LESSON_TWO_ID = 202
TEXT_STEP_ID = 301
VIDEO_STEP_ID = 302
CHOICE_STEP_ID = 303
CODE_STEP_ID = 304
CLOSED_STEP_ID = 305
MISSING_STEP_ID = 999_999
LESSON_ONE_FOLDER = f'lessons/001_{LESSON_ONE_ID}_vvedenie'
LESSON_TWO_FOLDER = f'lessons/002_{LESSON_TWO_ID}_zadachi'
IMAGE_PATH = 'images/aaaaaaaaaaaa_picture.png'
COVER_PATH = 'images/bbbbbbbbbbbb_cover.png'
VIDEO_PATH = f'videos/{VIDEO_STEP_ID}_720p.mp4'
THUMB_PATH = f'videos/{VIDEO_STEP_ID}_thumb.jpg'
SUBTITLE_PATH = f'videos/{VIDEO_STEP_ID}_ru.srt'
NOTEBOOK_PATH = 'attachments/cccccccccccc_demo.ipynb'
VIDEO_BYTES = bytes(range(256)) * 8
SECRET_FILE_NAME = 'secret.txt'
SEARCH_WORD = 'Квазиупорядоченность'
SRT_TEXT = '1\n00:00:01,000 --> 00:00:02,500\nПривет\n'

TEXT_STEP_HTML = (
    f'<p>{SEARCH_WORD} — главная тема шага.</p>'
    '<p><span class="math-tex">\\(x^2 + y^2\\)</span></p>'
    '<p><img src="/media/picture.png" alt="Картинка"></p>'
    '<p><img src="https://example.com/remote.png" onerror="alert(1)"></p>'
    '<script>alert("xss")</script>'
    '<p><a href="javascript:alert(2)">опасная ссылка</a></p>'
    '<p><a href="https://stepik.org/media/attachments/demo.ipynb">Ноутбук урока</a></p>'
    '<pre><code>print("hello")</code></pre>'
)


def build_archive(root: Path) -> Path:
    """Создаёт в root папку courses с одним курсом, catalog.json и файл вне архива. Возвращает папку курсов."""
    courses_dir = root / 'courses'
    course_dir = courses_dir / COURSE_DIR_NAME
    _write_json(course_dir / 'course.json', _build_course())
    _write_json(course_dir / 'syllabus.json', _build_syllabus())
    _write_json(course_dir / 'manifest.json', _build_manifest())
    _write_steps(course_dir)
    _write_media(course_dir)
    _write_json(root / 'catalog.json', _build_catalog())
    (root / SECRET_FILE_NAME).write_text('секрет', encoding='utf-8')
    (courses_dir / '777_old.bak').mkdir()
    return courses_dir


def build_notebook() -> dict[str, Any]:
    """Ноутбук nbformat 4: Markdown со скриптом, код и выводы разных типов."""
    return {
        'nbformat': 4,
        'metadata': {'language_info': {'name': 'python'}},
        'cells': [
            {
                'cell_type': 'markdown',
                'source': ['# Заголовок ноутбука\n', '<script>alert(1)</script>\n', '\n', '**жирный**'],
            },
            {
                'cell_type': 'code',
                'execution_count': 1,
                'source': 'import os\nos.system("rm -rf /")',
                'outputs': [
                    {'output_type': 'stream', 'name': 'stdout', 'text': ['результат печати\n']},
                    {'output_type': 'execute_result', 'data': {'text/plain': ['42']}},
                    {'output_type': 'display_data', 'data': {'image/png': 'iVBORw0KGgo='}},
                    {'output_type': 'display_data', 'data': {'text/html': '<b onclick="x()">таблица</b>'}},
                    {'output_type': 'display_data', 'data': {'application/vnd.custom+json': {}}},
                ],
            },
        ],
    }


def _build_course() -> dict[str, Any]:
    """Объект курса Stepik."""
    return {
        'id': COURSE_ID,
        'title': 'Тестовый курс',
        'summary': 'Кратко',
        'cover': '/media/cover.png',
        'canonical_url': f'https://stepik.org/course/{COURSE_ID}/promo',
    }


def _build_syllabus() -> dict[str, Any]:
    """syllabus.json по разделу 5.3."""
    return {
        'course_id': COURSE_ID,
        'title': 'Тестовый курс',
        'sections': [
            {
                'section_id': SECTION_ID,
                'position': 1,
                'title': 'Модуль',
                'lessons': [
                    {
                        'lesson_id': LESSON_ONE_ID,
                        'unit_id': 1,
                        'number': 1,
                        'title': 'Введение',
                        'folder': LESSON_ONE_FOLDER,
                        'steps': [
                            _syllabus_step(TEXT_STEP_ID, 1, 'text'),
                            _syllabus_step(VIDEO_STEP_ID, 2, 'video'),
                            _syllabus_step(CHOICE_STEP_ID, 3, 'choice'),
                        ],
                    },
                    {
                        'lesson_id': LESSON_TWO_ID,
                        'unit_id': 2,
                        'number': 2,
                        'title': 'Задачи',
                        'folder': LESSON_TWO_FOLDER,
                        'steps': [
                            _syllabus_step(CODE_STEP_ID, 1, 'code'),
                            _syllabus_step(CLOSED_STEP_ID, 2, 'text'),
                        ],
                    },
                ],
            },
        ],
    }


def _syllabus_step(step_id: int, position: int, step_type: str) -> dict[str, Any]:
    """Шаг в syllabus.json."""
    return {'step_id': step_id, 'position': position, 'type': step_type, 'file': f'step_{position:02d}_{step_id}'}


def _build_manifest() -> dict[str, Any]:
    """manifest.json по разделу 10.3 с медиафайлами и прогрессом Stepik."""
    return {
        'manifest_version': 1,
        'course_id': COURSE_ID,
        'steps': {
            str(TEXT_STEP_ID): {'lesson_id': LESSON_ONE_ID, 'progress_snapshot': {'is_passed': True, 'score': 1}},
            str(VIDEO_STEP_ID): {'lesson_id': LESSON_ONE_ID, 'progress_snapshot': {'is_passed': False}},
            str(CLOSED_STEP_ID): {'lesson_id': LESSON_TWO_ID, 'status': 'unavailable', 'reason': 'closed_step'},
        },
        'files': {
            IMAGE_PATH: _file_record('image', [TEXT_STEP_ID], 'https://stepik.org/media/picture.png'),
            COVER_PATH: _file_record('image', [], 'https://stepik.org/media/cover.png'),
            VIDEO_PATH: _file_record('video', [VIDEO_STEP_ID], 'https://cdn.example.org/302.mp4'),
            THUMB_PATH: _file_record('thumbnail', [VIDEO_STEP_ID], 'https://cdn.example.org/302.jpg'),
            SUBTITLE_PATH: _file_record('subtitle', [VIDEO_STEP_ID], 'https://cdn.example.org/302_ru.srt'),
            NOTEBOOK_PATH: _file_record(
                'attachment', [TEXT_STEP_ID], 'https://stepik.org/media/attachments/demo.ipynb'
            ),
        },
    }


def _file_record(kind: str, step_ids: list[int], url: str) -> dict[str, Any]:
    """Запись о загруженном файле."""
    return {'kind': kind, 'step_ids': step_ids, 'normalized_url': url, 'status': 'downloaded', 'is_current': True}


def _write_steps(course_dir: Path) -> None:
    """JSON шагов и файл попыток теста."""
    lesson_one = course_dir / LESSON_ONE_FOLDER / 'steps'
    lesson_two = course_dir / LESSON_TWO_FOLDER / 'steps'
    _write_json(lesson_one / f'step_01_{TEXT_STEP_ID}.json', _step(TEXT_STEP_ID, LESSON_ONE_ID, 1, _block('text')))
    video_block = _block('video', '<p>Видео урока</p>')
    video_block['video'] = {
        'id': 1,
        'duration': 125,
        'urls': [{'quality': '720', 'url': 'https://cdn.example.org/302.mp4'}],
    }
    _write_json(lesson_one / f'step_02_{VIDEO_STEP_ID}.json', _step(VIDEO_STEP_ID, LESSON_ONE_ID, 2, video_block))
    _write_json(
        lesson_one / f'step_03_{CHOICE_STEP_ID}.json',
        _step(CHOICE_STEP_ID, LESSON_ONE_ID, 3, _block('choice', '<p>Выберите вариант</p>')),
    )
    _write_json(lesson_one / f'step_03_{CHOICE_STEP_ID}.progress.json', _build_choice_progress())
    code_block = _block('code', '<p>Сложите два числа</p>')
    code_block['options'] = {
        'code_templates': {'python3': 'a, b = map(int, input().split())'},
        'samples': [['1 2', '3']],
        'execution_time_limit': 5,
        'execution_memory_limit': 256,
    }
    _write_json(lesson_two / f'step_01_{CODE_STEP_ID}.json', _step(CODE_STEP_ID, LESSON_TWO_ID, 1, code_block))
    _write_json(
        lesson_two / f'step_01_{CODE_STEP_ID}.progress.json',
        {
            'attempts': [],
            'submissions': [
                {
                    'attempt': 1,
                    'status': 'correct',
                    'time': '2025-01-02T10:00:00Z',
                    'reply': {'code': 'print(3)', 'language': 'python3'},
                },
            ],
        },
    )
    _write_json(lesson_two / f'step_02_{CLOSED_STEP_ID}.json', _step(CLOSED_STEP_ID, LESSON_TWO_ID, 2, None))


def _build_choice_progress() -> dict[str, Any]:
    """Попытка с вариантами и решение владельца, где выбран второй вариант."""
    return {
        'attempts': [
            {
                'id': 7,
                'dataset': {'options': ['Первый', 'Второй <b onclick="x()">вариант</b>'], 'is_multiple_choice': False},
            }
        ],
        'submissions': [
            {'attempt': 7, 'status': 'correct', 'time': '2025-01-01T10:00:00Z', 'reply': {'choices': [False, True]}}
        ],
    }


def _step(step_id: int, lesson_id: int, position: int, block: dict[str, Any] | None) -> dict[str, Any]:
    """Объект шага Stepik."""
    return {
        'id': step_id,
        'lesson': lesson_id,
        'position': position,
        'update_date': '2025-01-01T00:00:00Z',
        'block': block,
    }


def _block(name: str, text: str = TEXT_STEP_HTML) -> dict[str, Any]:
    """Блок шага Stepik."""
    return {'name': name, 'text': text, 'video': None, 'options': {}}


def _write_media(course_dir: Path) -> None:
    """Медиафайлы курса."""
    for relative_path in (IMAGE_PATH, COVER_PATH, THUMB_PATH):
        _write_bytes(course_dir / relative_path, b'\x89PNG fake image')
    _write_bytes(course_dir / VIDEO_PATH, VIDEO_BYTES)
    _write_bytes(course_dir / SUBTITLE_PATH, SRT_TEXT.encode('utf-8'))
    _write_json(course_dir / NOTEBOOK_PATH, build_notebook())


def _build_catalog() -> dict[str, Any]:
    """catalog.json по разделу 7.2: загруженный и незагруженный курс."""
    return {
        'summary': {
            'total': 2,
            'downloaded': 1,
            'available': 2,
            'size_bytes': 2048,
            'generated_at': '2026-01-01T00:00:00Z',
        },
        'sort': {'key': 'title', 'descending': False},
        'courses': [
            _catalog_entry(COURSE_ID, 'Тестовый курс', 'complete'),
            _catalog_entry(102, 'Незагруженный курс', 'none'),
        ],
    }


def _catalog_entry(course_id: int, title: str, backup_status: str) -> dict[str, Any]:
    """Курс в catalog.json."""
    return {
        'id': course_id,
        'title': title,
        'url': f'https://stepik.org/course/{course_id}',
        'authors': ['Автор'],
        'n_lessons': 2,
        'n_steps': 5,
        'progress': {'n_steps_passed': 1, 'n_steps': 5, 'percent': 20},
        'access': 'available',
        'access_reason': None,
        'backup_status': backup_status,
        'size_bytes': 2048,
    }


def _write_json(path: Path, data: Any) -> None:
    """Пишет JSON, создавая папки."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def _write_bytes(path: Path, data: bytes) -> None:
    """Пишет двоичный файл, создавая папки."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
