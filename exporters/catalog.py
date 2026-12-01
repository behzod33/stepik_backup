"""Каталог всех доступных курсов: COURSES.md, catalog.json, COURSES.html (раздел 7 ТЗ)."""

import html
import time
import warnings
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

import exporters
from api_client import ApiClient
from core.archive_writer import SYLLABUS_NAME, find_course_dir
from core.course_service import (
    ACCESS_AVAILABLE,
    CourseInfo,
    check_remote_access,
    classify_access,
    fetch_author_names,
    fetch_available_courses,
    fetch_progresses,
)
from core.media_links import KIND_VIDEO
from exporters.course_groups import GROUP_ORDER, GROUP_TITLES, get_course_group, get_group_sort_key, split_by_group
from storage.manifest import NEEDS_DOWNLOAD, FileStatus, get_file_status, load_manifest
from utils import read_json, relative_posix, write_json_atomic, write_text_atomic

# короткие ответы вида «file.py» BeautifulSoup принимает за путь и предупреждает — это ложное срабатывание
warnings.filterwarnings('ignore', category=MarkupResemblesLocatorWarning)

DEFAULT_SORT = 'group'
SORT_KEYS = ('group', 'id', 'title', 'category', 'progress', 'access', 'size', 'last_sync')
SUMMARY_MAX_LENGTH = 300
ACCESS_ORDER = {'available': 0, 'partial': 1, 'unavailable': 2}
UNKNOWN_ACCESS_ORDER = 9
REASON_NOT_ENROLLED = 'not_enrolled'
DATE_TIME_LENGTH = 16
BYTES_PER_MB = 1024 * 1024
CATALOG_JSON = 'catalog.json'
CATALOG_MD = 'COURSES.md'
CATALOG_HTML = 'COURSES.html'


def build_catalog_rows(client: ApiClient, scope: str, courses_dir: Path, catalog_dir: Path) -> list[dict[str, Any]]:
    """Строки каталога по всем курсам выбранной категории (поля раздела 7.2)."""
    infos = fetch_available_courses(client, scope)
    progresses = fetch_progresses(client, [str(info.course.get('progress') or '') for info in infos])
    author_ids: set[int] = set()
    for info in infos:
        author_ids.update(info.course.get('authors') or [])
    authors = fetch_author_names(client, sorted(author_ids))
    rows = []
    for info in infos:
        progress = progresses.get(str(info.course.get('progress') or ''), {})
        row = build_row(info, progress, authors)
        apply_local_state(row, courses_dir, catalog_dir)
        if row['backup_status'] == 'none':
            row['access'], row['access_reason'] = check_remote_access(client, info.course)
        rows.append(row)
    rows.extend(build_not_enrolled_rows(rows, courses_dir, catalog_dir))
    return rows


def build_row(info: CourseInfo, progress: dict[str, Any], authors: dict[int, str]) -> dict[str, Any]:
    """Строка каталога из данных API (без локального состояния)."""
    course = info.course
    n_steps = int(progress.get('n_steps') or 0)
    n_passed = int(progress.get('n_steps_passed') or 0)
    row = {
        'id': course.get('id'),
        'title': (course.get('title') or '').strip(),
        'url': f'https://stepik.org/course/{course.get("id")}',
        'category': info.category,
        'is_favorite': info.is_favorite,
        'is_pinned': info.is_pinned,
        'is_archived': info.is_archived,
        'enrollment_id': info.enrollment_id,
        'authors': [authors[author] for author in course.get('authors') or [] if author in authors],
        'language': course.get('language'),
        'summary': to_plain_text(course.get('summary')),
        'n_sections': len(course.get('sections') or []),
        'n_lessons': int(course.get('lessons_count') or 0),
        'n_steps': n_steps,
        'n_videos': None,
        'progress': {
            'n_steps_passed': n_passed,
            'n_steps': n_steps,
            'percent': round(100 * n_passed / n_steps) if n_steps else 0,
        },
        'access': None,
        'access_reason': None,
        'course_update_date': course.get('update_date'),
        'backup_status': 'none',
        'last_sync': None,
        'size_bytes': 0,
        'local_readme': None,
    }
    row['group'] = get_course_group(row)
    return row


def apply_local_state(row: dict[str, Any], courses_dir: Path, catalog_dir: Path) -> None:
    """Статус копии, размер, дата синхронизации, ссылка и доступ загруженного курса — по манифесту (без сети)."""
    course_dir = find_course_dir(courses_dir, int(row['id']))
    manifest = load_manifest(course_dir) if course_dir else None
    if course_dir is None or manifest is None:
        return
    files = manifest['files'].values()
    readme = course_dir / 'README.md'
    row['backup_status'] = get_backup_status(manifest, row.get('course_update_date'))
    row['last_sync'] = manifest.get('last_sync')
    row['size_bytes'] = sum(path.stat().st_size for path in course_dir.rglob('*') if path.is_file())
    row['local_readme'] = relative_posix(readme, catalog_dir) if readme.is_file() else None
    videos = [record for record in files if record.get('kind') == KIND_VIDEO]
    row['n_videos'] = sum(1 for record in videos if record.get('is_current'))
    steps = manifest['steps'].values()
    open_steps = sum(1 for step in steps if step.get('status') == FileStatus.DOWNLOADED)
    closed_lessons = _count_closed_lessons(course_dir)
    row['access'], row['access_reason'] = classify_access(open_steps, len(manifest['steps']), closed_lessons)


def get_backup_status(manifest: dict[str, Any], course_update_date: str | None) -> str:
    """complete / incomplete (недокачанные файлы) / outdated (курс изменился или старый формат)."""
    has_bad_files = any(get_file_status(record) in NEEDS_DOWNLOAD for record in manifest['files'].values())
    if has_bad_files:
        return 'incomplete'
    is_outdated = (
        manifest.get('course_update_date') != course_update_date
        or manifest.get('export_version') != exporters.EXPORT_VERSION
    )
    return 'outdated' if is_outdated else 'complete'


def build_not_enrolled_rows(rows: list[dict[str, Any]], courses_dir: Path, catalog_dir: Path) -> list[dict[str, Any]]:
    """Загруженные курсы, которых больше нет среди доступных (владелец отписан) — раздел 11."""
    known_ids = {row['id'] for row in rows}
    extra_rows = []
    for course_json in sorted(courses_dir.glob('*/course.json')):
        is_backup = '.bak' in course_json.parent.name
        course = read_json(course_json, default={}) or {}
        is_known = not course.get('id') or course['id'] in known_ids
        if is_backup or is_known:
            continue
        info = CourseInfo(course, 'enrolled', False, False, False)
        row = build_row(info, {}, {})
        apply_local_state(row, courses_dir, catalog_dir)
        _mark_not_enrolled(row)
        extra_rows.append(row)
    return extra_rows


def sort_rows(rows: list[dict[str, Any]], key: str, descending: bool) -> list[dict[str, Any]]:
    """Сортировка каталога по полю из SORT_KEYS."""
    sort_values = {
        'group': get_group_sort_key,
        'id': lambda row: row['id'],
        'title': lambda row: row['title'].lower(),
        'category': lambda row: (row['category'], row['title'].lower()),
        'progress': lambda row: (row['progress']['percent'], row['title'].lower()),
        'access': lambda row: (ACCESS_ORDER.get(row['access'] or '', UNKNOWN_ACCESS_ORDER), row['title'].lower()),
        'size': lambda row: row['size_bytes'],
        'last_sync': lambda row: row['last_sync'] or '',
    }
    return sorted(rows, key=sort_values[key], reverse=descending)


def build_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Сводка в начале каталога: всего, загружено, полностью доступно, объём, дата."""
    return {
        'total': len(rows),
        'downloaded': sum(1 for row in rows if row['backup_status'] != 'none'),
        'available': sum(1 for row in rows if row['access'] == ACCESS_AVAILABLE),
        'size_bytes': sum(row['size_bytes'] for row in rows),
        'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }


def write_catalog(rows: list[dict[str, Any]], catalog_dir: Path, sort_key: str, descending: bool) -> list[Path]:
    """Пишет COURSES.md, catalog.json и COURSES.html."""
    ordered = sort_rows(rows, sort_key, descending)
    summary = build_summary(ordered)
    data = {'summary': summary, 'sort': {'key': sort_key, 'descending': descending}, 'courses': ordered}
    write_json_atomic(catalog_dir / CATALOG_JSON, data)
    write_text_atomic(catalog_dir / CATALOG_MD, render_markdown(ordered, summary))
    write_text_atomic(catalog_dir / CATALOG_HTML, render_html(ordered, summary))
    return [catalog_dir / CATALOG_MD, catalog_dir / CATALOG_JSON, catalog_dir / CATALOG_HTML]


def refresh_catalog_locally(catalog_dir: Path, courses_dir: Path) -> bool:
    """После sync: пересчитать локальные поля каталога без запросов к API (раздел 11)."""
    data = read_json(catalog_dir / CATALOG_JSON, default=None)
    if not isinstance(data, dict) or not data.get('courses'):
        return False
    is_current_format = all(isinstance(row, dict) and 'backup_status' in row for row in data['courses'])
    if not is_current_format:
        return False
    for row in data['courses']:
        # в каталоге, созданном до появления групп, поля group нет
        row['group'] = get_course_group(row)
        # без запросов к API запись на курс не проверить: пометка остаётся до следующей команды catalog
        is_not_enrolled = row.get('access_reason') == REASON_NOT_ENROLLED
        apply_local_state(row, courses_dir, catalog_dir)
        if is_not_enrolled:
            _mark_not_enrolled(row)
    # каталог прежнего формата (до ТЗ) хранил sort списком — тогда сортировка по умолчанию
    raw_sort = data.get('sort')
    sort: dict[str, Any] = raw_sort if isinstance(raw_sort, dict) else {}
    sort_key = str(sort.get('key')) if sort.get('key') in SORT_KEYS else DEFAULT_SORT
    write_catalog(data['courses'], catalog_dir, sort_key, bool(sort.get('descending')))
    return True


def render_markdown(rows: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    """COURSES.md: сводка и отдельная таблица для каждой группы курсов."""
    lines = [
        '# Курсы Stepik',
        '',
        f'- Всего курсов: {summary["total"]}; загружено: {summary["downloaded"]}; полностью доступно: '
        f'{summary["available"]}',
        f'- Объём архива: {summary["size_bytes"] / BYTES_PER_MB:.1f} МБ; сформировано: {summary["generated_at"]}',
    ]
    for group, group_rows in split_by_group(rows):
        lines.extend(['', f'## {GROUP_TITLES[group]} ({len(group_rows)})', ''])
        lines.extend(_markdown_table(group_rows))
    return '\n'.join(lines) + '\n'


def render_html(rows: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    """COURSES.html: один файл без внешних ссылок, сортировка по клику на заголовок и фильтр."""
    body_rows = '\n'.join(_html_row(row) for row in rows)
    header = (
        f'Всего курсов: {summary["total"]} · загружено: {summary["downloaded"]} · полностью доступно: '
        f'{summary["available"]} · объём: {summary["size_bytes"] / BYTES_PER_MB:.1f} МБ · {summary["generated_at"]}'
    )
    return HTML_TEMPLATE.replace('__SUMMARY__', html.escape(header)).replace('__ROWS__', body_rows)


def to_plain_text(value: Any) -> str:
    """Текст без HTML в одну строку, не длиннее SUMMARY_MAX_LENGTH."""
    text = ' '.join(BeautifulSoup(str(value or ''), 'html.parser').get_text(' ').split())
    if len(text) <= SUMMARY_MAX_LENGTH:
        return text
    return text[: SUMMARY_MAX_LENGTH - 1].rstrip() + '…'


def _mark_not_enrolled(row: dict[str, Any]) -> None:
    row['backup_status'] = 'outdated'
    row['access_reason'] = REASON_NOT_ENROLLED


def _count_closed_lessons(course_dir: Path) -> int:
    # у закрытого урока API возвращает пустой список шагов (docs/DECISIONS.md, 2026-12-01)
    syllabus = read_json(course_dir / SYLLABUS_NAME, default={}) or {}
    closed_lessons = 0
    for section in syllabus.get('sections', []):
        closed_lessons += sum(1 for lesson in section.get('lessons', []) if not lesson.get('steps'))
    return closed_lessons


def _markdown_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        '| ID | Курс | Категория | Авторы | Уроков | Шагов | Видео | Прогресс | Доступ | Копия | Синхронизация | МБ |',
        '|---:|---|---|---|---:|---:|---:|---:|---|---|---|---:|',
    ]
    for row in rows:
        title = _escape_md(row['title'])
        local = f' · [локально]({row["local_readme"]})' if row['local_readme'] else ''
        last_sync = (row['last_sync'] or '—')[:DATE_TIME_LENGTH]
        lines.append(
            f'| {row["id"]} | [{title}]({row["url"]}){local} | {row["category"]} | '
            f'{_escape_md(", ".join(row["authors"]))} '
            f'| {row["n_lessons"]} | {row["n_steps"]} | {row["n_videos"] if row["n_videos"] is not None else "—"} '
            f'| {row["progress"]["percent"]}% | {row["access"] or "—"} {row["access_reason"] or ""} '
            f'| {row["backup_status"]} | {last_sync} | {row["size_bytes"] / BYTES_PER_MB:.1f} |',
        )
    return lines


def _html_row(row: dict[str, Any]) -> str:
    escape = html.escape
    group = get_course_group(row)
    access_order = ACCESS_ORDER.get(row['access'] or '', UNKNOWN_ACCESS_ORDER)
    local = f' · <a href="{escape(row["local_readme"])}">локально</a>' if row['local_readme'] else ''
    cells = [
        f'<td class="n">{row["id"]}</td>',
        f'<td><a '
        f'href="{escape(row["url"])}">{escape(row["title"])}</a>{local}<br><small>{escape(row["summary"])}</small></td>',
        f'<td data-v="{GROUP_ORDER.index(group)}">{GROUP_TITLES[group]}</td>',
        f'<td>{escape(row["category"])}</td>',
        f'<td>{escape(", ".join(row["authors"]))}</td>',
        f'<td class="n">{row["n_lessons"]}</td>',
        f'<td class="n">{row["n_steps"]}</td>',
        f'<td class="n" data-v="{row["progress"]["percent"]}">{row["progress"]["percent"]}%</td>',
        f'<td data-v="{access_order}">{escape(row["access"] or "—")}</td>',
        f'<td>{escape(row["backup_status"])}</td>',
        f'<td>{escape((row["last_sync"] or "—")[:DATE_TIME_LENGTH])}</td>',
        f'<td class="n" data-v="{row["size_bytes"]}">{row["size_bytes"] / BYTES_PER_MB:.1f}</td>',
    ]
    return f'<tr>{"".join(cells)}</tr>'


def _escape_md(text: str) -> str:
    return text.replace('|', '\\|')


HTML_TEMPLATE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Курсы Stepik</title>
<style>
:root{--bg:#fff;--fg:#1f2328;--muted:#656d76;--line:#d0d7de;--head:#f6f8fa;--hover:#eef3ff;--accent:#0969da}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#8d96a0;--line:#30363d;--head:#161b22;
--hover:#1c2433;--accent:#4493f8}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif}
h1{font-size:20px;margin:0 0 4px}.meta{color:var(--muted);margin-bottom:12px}small{color:var(--muted)}
input{padding:6px 10px;width:min(420px,100%);border:1px solid var(--line);border-radius:6px;background:var(--bg);
color:var(--fg);margin-bottom:12px}.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{background:var(--head);position:sticky;top:0;cursor:pointer;user-select:none;white-space:nowrap}
th[aria-sort=ascending]::after{content:" ▲"}th[aria-sort=descending]::after{content:" ▼"}
td.n{text-align:right;font-variant-numeric:tabular-nums}tr:hover td{background:var(--hover)}a{color:var(--accent)}
</style></head><body>
<h1>Курсы Stepik</h1><div class="meta">__SUMMARY__</div>
<input id="q" type="search" placeholder="Фильтр: название, автор, статус…">
<div class="wrap"><table id="t"><thead><tr>
<th data-type="n">ID</th><th>Курс</th><th data-type="n">Группа</th><th>Категория</th><th>Авторы</th>
<th data-type="n">Уроков</th><th data-type="n">Шагов</th><th data-type="n">Прогресс</th><th data-type="n">Доступ</th>
<th>Копия</th><th>Синхронизация</th><th data-type="n">МБ</th></tr></thead><tbody>
__ROWS__
</tbody></table></div>
<script>
const t=document.getElementById('t'),tb=t.tBodies[0];
t.querySelectorAll('th').forEach((th,i)=>th.addEventListener('click',()=>{
 const asc=th.getAttribute('aria-sort')!=='ascending';
 t.querySelectorAll('th').forEach(h=>h.removeAttribute('aria-sort'));th.setAttribute('aria-sort',asc?'ascending':'descending');
 const num=th.dataset.type==='n',v=r=>{const c=r.cells[i];return c.dataset.v??c.textContent.trim()};
 [...tb.rows].sort((a,b)=>{let x=v(a),y=v(b);if(num){x=parseFloat(x)||0;y=parseFloat(y)||0;return asc?x-y:y-x}
  return asc?x.localeCompare(y,'ru'):y.localeCompare(x,'ru')}).forEach(r=>tb.appendChild(r));
}));
document.getElementById('q').addEventListener('input',e=>{const q=e.target.value.toLowerCase();
 [...tb.rows].forEach(r=>r.hidden=q&&!r.textContent.toLowerCase().includes(q))});
</script></body></html>
"""
