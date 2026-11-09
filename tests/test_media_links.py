"""Тесты выбора видео, распознавания ссылок, нормализации URL и безопасных имён (раздел 15.10)."""

import pytest

from core.media_links import find_step_links, is_protected_stream, select_video, to_direct_url
from utils import normalize_url, safe_name

VIDEO = {
    'urls': [
        {'quality': '1080', 'url': 'https://cdn.stepik.net/v/1080.mp4'},
        {'quality': '720', 'url': 'https://cdn.stepik.net/v/720.mp4'},
        {'quality': '360', 'url': 'https://cdn.stepik.net/v/360.mp4'},
        {'quality': 'hd', 'url': 'https://cdn.stepik.net/v/hd.mp4'},
    ],
}
EXTENSIONS = frozenset(['pdf', 'csv', 'ipynb', 'png'])
BASE = 'https://stepik.org'


@pytest.mark.parametrize(
    ('quality', 'expected'),
    [('720', 720), ('720p', 720), ('540', 360), ('best', 1080), ('worst', 360)],
)
def test_select_video_quality(quality: str, expected: int) -> None:
    """Ближайшее качество не выше заданного; best/worst; нечисловое качество игнорируется."""
    selected = select_video(VIDEO, quality)

    assert selected is not None and selected[1] == expected


def test_select_video_when_all_qualities_are_higher_takes_smallest() -> None:
    """Все качества выше запрошенного — берётся наименьшее из них."""
    assert select_video(VIDEO, '240') == ('https://cdn.stepik.net/v/360.mp4', 360)


def test_stream_only_video_is_protected() -> None:
    """Только HLS — видео не загружается (protected_stream)."""
    video = {'urls': [{'quality': '720', 'url': 'https://cdn.stepik.net/v/index.m3u8'}]}

    assert select_video(video, '720') is None
    assert is_protected_stream(video)


def test_links_are_classified_by_extension() -> None:
    """Файлы — по DOWNLOAD_EXTENSIONS и вложения Stepik; страницы и YouTube — внешние ссылки."""
    html = (
        '<img src="/media/a.png"><a href="https://example.com/doc.pdf">pdf</a>'
        '<a href="/media/attachments/lesson/1/data">вложение</a><a href="https://example.com/page">страница</a>'
        '<iframe src="https://www.youtube.com/embed/x"></iframe>'
    )

    links = find_step_links(html, BASE, EXTENSIONS)

    assert links.images == ['https://stepik.org/media/a.png']
    assert links.files == ['https://example.com/doc.pdf', 'https://stepik.org/media/attachments/lesson/1/data']
    assert links.external == ['https://example.com/page', 'https://www.youtube.com/embed/x']


def test_local_network_links_are_not_downloaded() -> None:
    """Ссылки на localhost и частные сети не загружаются и не попадают в список файлов."""
    html = (
        '<a href="http://127.0.0.1/a.pdf">1</a><a href="http://10.1.2.3/b.pdf">2</a><img src="http://localhost/c.png">'
    )

    links = find_step_links(html, BASE, EXTENSIONS)

    assert links.files == [] and links.images == [] and links.external == []


def test_github_blob_is_converted_to_raw() -> None:
    """github.com/.../blob/... → raw.githubusercontent.com."""
    url = 'https://github.com/owner/repo/blob/main/src/a.py'

    assert to_direct_url(url) == 'https://raw.githubusercontent.com/owner/repo/main/src/a.py'
    assert to_direct_url('https://example.com/a.pdf') == 'https://example.com/a.pdf'


def test_normalize_url_drops_signature_and_fragment() -> None:
    """Параметры подписи CDN и фрагмент не влияют на сравнение URL."""
    url = 'HTTPS://CDN.Stepik.net/v/a.mp4?Expires=1&Signature=s&X-Amz-Date=d&width=180#t=5'

    assert normalize_url(url) == 'https://cdn.stepik.net/v/a.mp4?width=180'


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('Основы Git: ветки / слияние', 'osnovy-git-vetki-sliyanie'),
        ('a<b>c:"d|e?f*', 'a-b-c-d-e-f'),
        ('CON', 'con-x'),
        ('com1', 'com1-x'),
        ('', 'untitled'),
        ('...', 'untitled'),
    ],
)
def test_safe_name(text: str, expected: str) -> None:
    """Транслитерация, запрещённые символы, зарезервированные имена Windows, пустая строка."""
    assert safe_name(text) == expected


def test_safe_name_respects_length() -> None:
    """Длина имени не больше max_len."""
    assert len(safe_name('очень длинное название ' * 20, 40)) <= 40
