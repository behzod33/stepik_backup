"""Тесты import-course: свой курс из папки с файлами (раздел 9.7 ТЗ)."""

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import commands
import config
import main
from web.app import create_app
from web.archive import CourseArchive, list_courses


@pytest.fixture(autouse=True)
def isolated_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Данные и логи — во временной папке."""
    monkeypatch.setattr(config, 'LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path / 'data')
    monkeypatch.setattr(config, 'DISK_RESERVE_GB', 0)
    monkeypatch.setattr(commands, 'check_writable_dirs_ignored', lambda: True)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Папка курса: урок в корне, модуль с текстом, ноутбуком и видео, лишние файлы."""
    root = tmp_path / 'Мой курс'
    module = root / '1. Основы'
    (module / 'img').mkdir(parents=True)
    (root / '.git').mkdir()
    (root / '.git' / 'notes.md').write_text('скрытый файл', encoding='utf-8')
    (root / 'requirements.txt').write_text('numpy', encoding='utf-8')
    (root / 'Введение.md').write_text('Привет', encoding='utf-8')
    (module / 'img' / 'схема 1.png').write_bytes(b'PNG')
    (module / '2. Списки.md').write_text(
        '# Списки\n\n![схема](img/схема%201.png) [сайт](https://example.com/a.png)\n\n## Практика\n\n`a[0]`',
        encoding='utf-8',
    )
    cells = [{'cell_type': 'markdown', 'source': '# Ноутбук'}, {'cell_type': 'code', 'source': 'print(1)'}]
    (module / '10. Ноутбук.ipynb').write_text(json.dumps({'cells': cells}), encoding='utf-8')
    (module / '11. Запись.mp4').write_bytes(b'VIDEO')
    return root


def read_courses(tmp_path: Path) -> list[CourseArchive]:
    """Свои курсы во временной папке."""
    return list_courses((tmp_path / 'data' / 'my_courses',))


def test_folder_becomes_course_on_site(folder: Path, tmp_path: Path) -> None:
    """Модули и порядок уроков верны, страницы, картинка и видео открываются на сайте."""
    assert main.main(['import-course', str(folder)]) == 0

    (course,) = read_courses(tmp_path)
    lessons = [(lesson['section_title'], lesson['title'], len(lesson['steps'])) for lesson in course.lessons]
    assert course.title == 'Мой курс'
    assert lessons == [
        ('Уроки', 'Введение', 1),
        ('1. Основы', 'Списки', 2),
        ('1. Основы', 'Ноутбук', 1),
        ('1. Основы', '11. Запись', 1),
    ]
    site = TestClient(create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path))
    assert site.get(f'/course/{course.course_id}').status_code == 200
    for kind, body in (('images', b'PNG'), ('videos', b'VIDEO')):
        (file,) = (course.course_dir / kind).iterdir()
        url = f'/media/{course.course_id}/{kind}/{file.name}'
        pages = [
            site.get(f'/course/{course.course_id}/lesson/{lesson["lesson_id"]}/step/1').text
            for lesson in course.lessons
        ]
        assert any(url in page for page in pages)
        assert site.get(url).content == body


def test_dry_run_and_repeat_create_nothing(folder: Path, tmp_path: Path) -> None:
    """--dry-run ничего не пишет; второй импорт с тем же названием — код 2, с другим — новый курс."""
    assert main.main(['import-course', str(folder), '--dry-run']) == 0
    assert not (tmp_path / 'data').exists()
    assert main.main(['import-course', str(folder)]) == 0
    assert main.main(['import-course', str(folder)]) == 2
    assert main.main(['import-course', str(folder), '--title', 'Другой']) == 0
    assert sorted(course.title for course in read_courses(tmp_path)) == ['Другой', 'Мой курс']


def test_outside_and_missing_files_are_reported(
    folder: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Файл вне папки не копируется, нечитаемый урок не мешает остальным; код 1 и список проблем."""
    (tmp_path / 'secret.png').write_bytes(b'SECRET')
    (folder / 'Ссылки.md').write_text('![a](../secret.png) ![b](нет.png)', encoding='utf-8')
    (folder / 'Битый.ipynb').write_text('{', encoding='utf-8')

    assert main.main(['import-course', str(folder)]) == 1

    output = capsys.readouterr().out
    assert '../secret.png' in output and 'нет.png' in output and 'Битый.ipynb' in output
    (course,) = read_courses(tmp_path)
    assert [path.read_bytes() for path in (course.course_dir / 'images').iterdir()] == [b'PNG']


def test_failed_import_leaves_no_course(folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ошибка записи: недописанный курс не остаётся."""

    def fail_copy(source: Path, target: Path) -> None:
        raise OSError('диск недоступен')

    monkeypatch.setattr(shutil, 'copyfile', fail_copy)

    assert main.main(['import-course', str(folder)]) == 1
    assert list((tmp_path / 'data' / 'my_courses').iterdir()) == []


def test_wrong_folder_exits_2(tmp_path: Path) -> None:
    """Папки нет или в ней нет уроков — код 2."""
    (tmp_path / 'пусто').mkdir()
    assert main.main(['import-course', str(tmp_path / 'нет')]) == 2
    assert main.main(['import-course', str(tmp_path / 'пусто')]) == 2


def test_folder_inside_module_is_lesson_with_pdf_steps(tmp_path: Path) -> None:
    """Папка в модуле — урок, файлы — шаги по порядку; PDF виден на странице, остальное — в последнем шаге."""
    lesson_dir = tmp_path / 'Курс PDF' / '1 Модуль' / '1.1 Урок'
    lesson_dir.mkdir(parents=True)
    for name in ('Шаг 10.pdf', 'Шаг 2 [a].pdf'):
        (lesson_dir / name).write_bytes(b'%PDF-1.4')
    (lesson_dir / 'Шаг 3.txt').write_text('Текст', encoding='utf-8')
    (lesson_dir / 'Задача.zip').write_bytes(b'ZIP')

    assert main.main(['import-course', str(tmp_path / 'Курс PDF')]) == 0

    (course,) = read_courses(tmp_path)
    (lesson,) = course.lessons
    assert (lesson['section_title'], lesson['title'], len(lesson['steps'])) == ('1 Модуль', '1.1 Урок', 4)
    site = TestClient(create_app(tmp_path / 'courses', tmp_path / 'data', tmp_path))
    base = f'/course/{course.course_id}/lesson/{lesson["lesson_id"]}/step'
    pages = [site.get(f'{base}/{position}').text for position in range(1, 5)]
    assert ['class="pdf-frame"' in page for page in pages] == [True, False, True, False]
    assert 'title="Шаг 2 [a].pdf"' in pages[0] and 'title="Шаг 10.pdf"' in pages[2]
    assert 'Задача.zip' in pages[3]
    pdf = next((course.course_dir / 'attachments').glob('*.pdf'))
    response = site.get(f'/media/{course.course_id}/attachments/{pdf.name}')
    assert response.headers['content-type'] == 'application/pdf'
    assert "object-src 'self'" in response.headers['content-security-policy']
