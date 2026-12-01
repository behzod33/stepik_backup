"""Карточки и счётчики страницы «Каталог» из catalog.json (раздел 7 ТЗ)."""

import html
from dataclasses import dataclass
from typing import Any

from exporters.course_groups import GROUP_TITLES, get_course_group
from web.formatting import format_size, format_time
from web.schemas import CourseSummaryOut
from web.views import ACCESS_LABELS, BACKUP_STATUS_LABELS, find_teaching_ids

NEEDS_UPDATE_STATUSES = frozenset(['incomplete', 'outdated'])
STATUS_NONE = 'none'
STATUS_ON_SITE = 'on_site'
STATUS_LABELS = {**BACKUP_STATUS_LABELS, STATUS_ON_SITE: 'есть на сайте'}
ACCESS_REASONS = {
    'closed_lessons': 'Часть уроков закрыта',
    'not_enrolled': 'Вы не записаны на курс',
}
WEB_SCHEMES = ('https://', 'http://')
TONES_COUNT = 6


@dataclass(frozen=True)
class CatalogCard:
    """Курс каталога, подготовленный для страницы."""

    course_id: int
    title: str
    authors: str
    summary: str
    group: str
    group_title: str
    access: str
    access_title: str
    access_reason: str
    status: str
    status_title: str
    lessons: int
    steps: int
    passed: int
    percent: int
    size: int
    size_text: str
    updated_at: str
    updated_sort: str
    synced_at: str
    stepik_url: str
    local: CourseSummaryOut | None
    is_stepik_favorite: bool
    is_wished: bool
    is_teaching: bool
    tone: int

    @property
    def needs_update(self) -> bool:
        """True, если копия неполная или на Stepik есть изменения."""
        return self.status in NEEDS_UPDATE_STATUSES

    @property
    def letter(self) -> str:
        """Первая буква или цифра названия для обложки: оно может начинаться с кавычки или скобки."""
        return next((char.upper() for char in self.title if char.isalnum()), '?')

    @property
    def search_text(self) -> str:
        """Текст для поиска по названию, авторам и ID."""
        return f'{self.title} {self.authors} {self.course_id}'.lower()


def build_catalog_cards(
    catalog: dict[str, Any], summaries: list[CourseSummaryOut], wished_ids: set[int]
) -> list[CatalogCard]:
    """Карточки курсов в порядке каталога; строки без числового ID пропускаются."""
    local_courses = {summary.course_id: summary for summary in summaries}
    teaching_ids = find_teaching_ids(catalog)
    cards = []
    for row in catalog.get('courses') or []:
        if isinstance(row, dict) and isinstance(row.get('id'), int):
            card = _build_card(row, local_courses.get(row['id']), wished_ids, teaching_ids)
            cards.append(card)
    return cards


def build_catalog_stats(cards: list[CatalogCard]) -> dict[str, Any]:
    """Счётчики вверху страницы."""
    return {
        'total': len(cards),
        'downloaded': sum(1 for card in cards if card.local is not None),
        'in_progress': sum(1 for card in cards if card.group == 'in_progress'),
        'teaching': sum(1 for card in cards if card.is_teaching),
        'needs_update': sum(1 for card in cards if card.needs_update),
        'size': format_size(sum(card.size for card in cards)),
    }


def _build_card(
    row: dict[str, Any], local: CourseSummaryOut | None, wished_ids: set[int], teaching_ids: set[int]
) -> CatalogCard:
    progress = row.get('progress') or {}
    group = get_course_group(row)
    access = str(row.get('access') or '')
    status = _find_status(row, local)
    size = int(row.get('size_bytes') or 0)
    return CatalogCard(
        course_id=row['id'],
        title=str(row.get('title') or f'Курс {row["id"]}'),
        authors=', '.join(str(author) for author in row.get('authors') or []),
        summary=html.unescape(str(row.get('summary') or '')),
        group=group,
        group_title=GROUP_TITLES[group],
        access=access,
        access_title=ACCESS_LABELS.get(access, access),
        access_reason=ACCESS_REASONS.get(str(row.get('access_reason') or ''), ''),
        status=status,
        status_title=STATUS_LABELS.get(status, status),
        lessons=int(row.get('n_lessons') or 0),
        steps=int(row.get('n_steps') or 0),
        passed=int(progress.get('n_steps_passed') or 0),
        percent=int(progress.get('percent') or 0),
        size=size,
        size_text=format_size(size) if size else '',
        updated_at=format_time(str(row.get('course_update_date') or '')),
        updated_sort=str(row.get('course_update_date') or ''),
        synced_at=format_time(str(row.get('last_sync') or '')),
        stepik_url=_find_web_url(row),
        local=local,
        is_stepik_favorite=bool(row.get('is_favorite')),
        is_wished=row['id'] in wished_ids,
        is_teaching=row['id'] in teaching_ids,
        tone=row['id'] % TONES_COUNT,
    )


def _find_status(row: dict[str, Any], local: CourseSummaryOut | None) -> str:
    """Состояние копии. Если каталог старый и не знает о копии, её полнота неизвестна."""
    status = str(row.get('backup_status') or STATUS_NONE)
    return STATUS_ON_SITE if status == STATUS_NONE and local is not None else status


def _find_web_url(row: dict[str, Any]) -> str:
    """Адрес курса; ссылки не на веб-страницы (например, javascript:) не показываются."""
    url = str(row.get('url') or '')
    return url if url.startswith(WEB_SCHEMES) else ''
