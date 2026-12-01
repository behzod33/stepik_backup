"""Тесты загрузки файла: сжатие, слишком большой .part, веб-страница вместо файла и ошибки в отчёте (раздел 6.4 ТЗ)."""

import json
from pathlib import Path
from typing import Any

import pytest

import commands
import config
import main
from api_client import ApiClient
from core.media_links import KIND_ATTACHMENT, KIND_IMAGE, MediaTask
from core.media_service import DownloadSummary, download_tasks
from storage.manifest import FileStatus, Reason, new_manifest
from tests.conftest import VIDEO_720_URL, FakeResponse, FakeSession, FakeStepik

BODY = b'<svg>' + b'a' * 500 + b'</svg>'
ERROR_BODY = b'range error'
IMAGE_URL = 'https://files.example.org/picture.svg'


class FileServer:
    """Сервер одного файла: отвечает заданными ответами и запоминает заголовки запросов."""

    def __init__(self, *responses: FakeResponse) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, str]] = []

    def handle(self, call: dict[str, Any]) -> FakeResponse:
        """Следующий ответ сервера."""
        self.requests.append(call['headers'])
        return self.responses.pop(0)


def download(
    server: FileServer, course_dir: Path, url: str = IMAGE_URL, kind: str = KIND_IMAGE
) -> tuple[DownloadSummary, dict[str, Any]]:
    """Загружает один файл; возвращает итог и запись манифеста."""
    client = ApiClient(None, session_factory=lambda: FakeSession(server.handle), sleep=lambda _seconds: None)
    manifest = new_manifest(1)
    course_dir.mkdir(exist_ok=True)
    task = MediaTask(url=url, kind=kind, relative_path='images/file.bin', step_ids=[7])
    summary = download_tasks(client, [task], course_dir, manifest)
    return summary, manifest['files']['images/file.bin']


def write_part(course_dir: Path, data: bytes) -> None:
    """Файл, оставшийся от прошлой загрузки."""
    (course_dir / 'images').mkdir(parents=True)
    (course_dir / 'images' / 'file.bin.part').write_bytes(data)


def test_download_asks_for_uncompressed_file(tmp_path: Path) -> None:
    """Файл запрашивается без сжатия: тогда его размер можно сравнить с Content-Length."""
    server = FileServer(FakeResponse(200, body=BODY, headers={'Content-Length': str(len(BODY))}))

    summary, _record = download(server, tmp_path)

    assert server.requests[0]['Accept-Encoding'] == 'identity'
    assert summary.downloaded == 1


def test_compressed_response_is_not_compared_with_content_length(tmp_path: Path) -> None:
    """Если сервер всё равно сжал файл, Content-Length — размер сжатых данных, его не сравнивают с файлом."""
    headers = {'Content-Length': '26', 'Content-Encoding': 'gzip'}

    summary, record = download(FileServer(FakeResponse(200, body=BODY, headers=headers)), tmp_path)

    assert (summary.downloaded, summary.errors) == (1, 0)
    assert record['size'] == len(BODY)


def test_oversized_part_is_downloaded_again_without_range(tmp_path: Path) -> None:
    """На ответ 416 файл загружается заново, текст ошибки не сохраняется вместо файла."""
    write_part(tmp_path, b'x' * 2000)
    server = FileServer(
        FakeResponse(416, body=ERROR_BODY, headers={'Content-Length': str(len(ERROR_BODY))}),
        FakeResponse(200, body=BODY, headers={'Content-Length': str(len(BODY))}),
    )

    summary, _record = download(server, tmp_path)

    assert summary.downloaded == 1
    assert (tmp_path / 'images' / 'file.bin').read_bytes() == BODY
    assert ['Range' in headers for headers in server.requests] == [True, False]


def test_compressed_part_is_not_appended(tmp_path: Path) -> None:
    """Сжатую часть нельзя дописать к обычному файлу, поэтому он загружается заново."""
    write_part(tmp_path, BODY[:100])
    part_headers = {'Content-Encoding': 'gzip', 'Content-Range': f'bytes 100-{len(BODY) - 1}/{len(BODY)}'}
    server = FileServer(
        FakeResponse(206, body=BODY[100:], headers=part_headers),
        FakeResponse(200, body=BODY, headers={'Content-Length': str(len(BODY))}),
    )

    download(server, tmp_path)

    assert (tmp_path / 'images' / 'file.bin').read_bytes() == BODY
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    ('url', 'kind'),
    [
        ('https://commons.wikimedia.org/wiki/File:Caesar3.svg', KIND_IMAGE),
        ('https://files.example.org/book.pdf', KIND_ATTACHMENT),
    ],
)
def test_web_page_is_not_saved_as_file(tmp_path: Path, url: str, kind: str) -> None:
    """Веб-страница вместо картинки или PDF не сохраняется и считается внешней ссылкой, а не ошибкой."""
    response = FakeResponse(200, body=b'<html>', headers={'Content-Type': 'Text/HTML; charset=UTF-8'})

    summary, record = download(FileServer(response), tmp_path, url, kind)

    assert (record['status'], record['reason']) == (FileStatus.UNAVAILABLE, Reason.EXTERNAL)
    assert (summary.unavailable, summary.errors, summary.failures) == (1, 0, [])
    assert not (tmp_path / 'images' / 'file.bin').exists()


@pytest.mark.parametrize('url', ['https://stepik.org/media/attachments/1/abc', 'https://files.example.org/page.html'])
def test_html_attachment_is_saved(tmp_path: Path, url: str) -> None:
    """Вложение, которое и должно быть HTML или не имеет расширения, сохраняется."""
    response = FakeResponse(200, body=b'<html>', headers={'Content-Type': 'text/html', 'Content-Length': '6'})

    summary, _record = download(FileServer(response), tmp_path, url, KIND_ATTACHMENT)

    assert summary.downloaded == 1


def test_wrong_size_is_reported_as_error(tmp_path: Path) -> None:
    """Неполный файл остаётся в .part, ошибка попадает в список для отчёта."""
    response = FakeResponse(200, body=BODY, headers={'Content-Length': str(len(BODY) + 1)})

    summary, record = download(FileServer(response), tmp_path)

    assert record['status'] == FileStatus.PARTIAL
    assert (summary.errors, summary.problems) == (1, [])
    assert summary.failures[0]['object'] == 'images/file.bin'
    assert str(len(BODY) + 1) in summary.failures[0]['message']
    assert (tmp_path / 'images' / 'file.bin.part').is_file()


def test_failed_file_is_in_report_and_exit_code(
    client: ApiClient, fake_stepik: FakeStepik, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Если файл не загрузился, ошибка есть в отчёте, а команда завершается с кодом 1."""
    for name in ('COURSES_DIR', 'DATA_DIR', 'LOGS_DIR', 'BACKUPS_DIR', 'CATALOG_DIR'):
        monkeypatch.setattr(config, name, tmp_path / name.lower())
    monkeypatch.setattr(commands, 'make_client', lambda: client)
    fake_stepik.truncate_once[VIDEO_720_URL] = 6000

    arguments = ['backup', '--course-id', '10', '--video-quality', '720', '--yes']
    exit_code = main.run_command(main.build_parser().parse_args(arguments))
    report_path = next((tmp_path / 'logs_dir').glob('report_backup_*.json'))
    report = json.loads(report_path.read_text(encoding='utf-8'))

    # обрыв действительно произошёл: ответ с неполным видео использован
    assert fake_stepik.truncate_once == {}
    assert (exit_code, report['exit_code']) == (1, 1)
    assert [error['course_id'] for error in report['errors']] == [10]
    assert '6000' in report['errors'][0]['message']
