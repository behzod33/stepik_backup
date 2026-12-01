"""Тесты функций медиа: путь внутри папки курса и преобразование субтитров."""

from pathlib import Path

import pytest

from tests import web_fixtures as archive
from web.routes.media import convert_srt_to_vtt, resolve_media_path


@pytest.fixture
def site_root(tmp_path: Path) -> Path:
    """Папка с синтетическим архивом."""
    archive.build_archive(tmp_path)
    return tmp_path


def test_resolve_media_path_rejects_traversal_and_absolute_paths(site_root: Path) -> None:
    """Выход из папки курса и абсолютные пути отклоняются."""
    course_dir = site_root / 'courses' / archive.COURSE_DIR_NAME
    secret = (site_root / archive.SECRET_FILE_NAME).resolve()

    assert resolve_media_path(course_dir, f'images/../../../{archive.SECRET_FILE_NAME}') is None
    assert resolve_media_path(course_dir, str(secret)) is None
    assert resolve_media_path(course_dir, archive.IMAGE_PATH) is not None


def test_srt_conversion_keeps_vtt_unchanged() -> None:
    """Текст в формате WebVTT при преобразовании не меняется."""
    vtt_text = 'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nтекст\n'

    assert convert_srt_to_vtt(vtt_text) == vtt_text
