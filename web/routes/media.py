"""Медиафайлы курса и субтитры (раздел 9.4 ТЗ): только файлы внутри папки курса, Range для перемотки видео."""

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

from web.deps import NOT_FOUND, PathsDep, require_course

router = APIRouter()

# Отдаются только папки с загруженными файлами: JSON шагов и манифест сайту наружу не нужны
MEDIA_FOLDERS = frozenset(['images', 'attachments', 'videos'])
HIDDEN_SUFFIXES = frozenset(['.part', '.tmp'])
SUBTITLE_SUFFIXES = frozenset(['.srt', '.vtt'])
SRT_SUFFIX = '.srt'
VTT_MEDIA_TYPE = 'text/vtt; charset=utf-8'
VTT_HEADER = 'WEBVTT'
# Запятая перед миллисекундами в отметке времени SRT (00:00:01,000); в WebVTT там точка
SRT_MILLISECONDS_COMMA = re.compile(r'(?<=\d{2}:\d{2}:\d{2}),(?=\d{3})')
PDF_SUFFIX = '.pdf'
# Общий CSP сайта с object-src 'none' может помешать просмотру PDF, встроенному в браузер
PDF_POLICY = "default-src 'none'; object-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'self'"
CACHE_HEADERS = {'Cache-Control': 'private, max-age=3600'}


@router.get('/media/{course_id}/{path:path}')
def get_media(course_id: int, path: str, paths: PathsDep) -> FileResponse:
    """Файл курса; FileResponse поддерживает Range и отвечает 206 на запрос части файла."""
    course = require_course(paths, course_id)
    target = resolve_media_path(course.course_dir, path)
    if target is None:
        raise HTTPException(NOT_FOUND, 'Файл не найден')
    is_pdf = target.suffix.lower() == PDF_SUFFIX
    headers = {**CACHE_HEADERS, 'Content-Security-Policy': PDF_POLICY} if is_pdf else CACHE_HEADERS
    return FileResponse(target, headers=headers)


@router.get('/subtitles/{course_id}/{path:path}')
def get_subtitles(course_id: int, path: str, paths: PathsDep) -> Response:
    """Субтитры в формате WebVTT: <track> в браузере понимает только VTT, SRT преобразуется на лету."""
    course = require_course(paths, course_id)
    target = resolve_media_path(course.course_dir, path)
    if target is None or target.suffix.lower() not in SUBTITLE_SUFFIXES:
        raise HTTPException(NOT_FOUND, 'Субтитры не найдены')
    text = target.read_text(encoding='utf-8-sig', errors='replace').replace('\r\n', '\n')
    if target.suffix.lower() == SRT_SUFFIX:
        text = convert_srt_to_vtt(text)
    return Response(text, media_type=VTT_MEDIA_TYPE)


def resolve_media_path(course_dir: Path, path: str) -> Path | None:
    """Абсолютный путь медиафайла внутри папки курса или None (выход за папку, нет файла, служебный файл)."""
    root = course_dir.resolve()
    target = (course_dir / path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    relative_parts = target.relative_to(root).parts
    is_media_folder = len(relative_parts) > 1 and relative_parts[0] in MEDIA_FOLDERS
    if not is_media_folder or target.suffix.lower() in HIDDEN_SUFFIXES:
        return None
    return target


def convert_srt_to_vtt(text: str) -> str:
    """SRT → WebVTT: заголовок WEBVTT и точка вместо запятой в отметках времени."""
    if text.lstrip().startswith(VTT_HEADER):
        return text
    vtt_body = SRT_MILLISECONDS_COMMA.sub('.', text)
    return f'{VTT_HEADER}\n\n{vtt_body}'
