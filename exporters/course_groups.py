"""Группы курсов: «Архив», «Пройдены», «Не начаты», «Прохожу» (раздел 7.1 ТЗ)."""

from typing import Any

GROUP_ARCHIVED = 'archived'
GROUP_PASSED = 'passed'
GROUP_NOT_STARTED = 'not_started'
GROUP_IN_PROGRESS = 'in_progress'
# порядок ключей — порядок групп в консоли и в каталоге
GROUP_TITLES = {
    GROUP_ARCHIVED: 'Архив',
    GROUP_PASSED: 'Пройдены',
    GROUP_NOT_STARTED: 'Не начаты',
    GROUP_IN_PROGRESS: 'Прохожу',
}
GROUP_ORDER = list(GROUP_TITLES)


def get_course_group(row: dict[str, Any]) -> str:
    """Группа курса по строке каталога: признак архива, затем число пройденных шагов."""
    progress = row.get('progress') or {}
    n_steps = int(progress.get('n_steps') or 0)
    n_passed = int(progress.get('n_steps_passed') or 0)
    if row.get('is_archived'):
        return GROUP_ARCHIVED
    if n_passed == 0:
        return GROUP_NOT_STARTED
    if n_passed >= n_steps:
        return GROUP_PASSED
    return GROUP_IN_PROGRESS


def get_group_sort_key(row: dict[str, Any]) -> tuple[int, int, int]:
    """Порядок: группа, затем ID записи на курс по возрастанию (новые записи — внизу группы).

    Дату записи API не отдаёт. Курсы без ID записи (например, только преподавание) — в начале группы.
    """
    return GROUP_ORDER.index(get_course_group(row)), int(row.get('enrollment_id') or 0), int(row['id'])


def split_by_group(rows: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """Делит строки на непустые группы, порядок строк внутри группы не меняется."""
    groups: dict[str, list[dict[str, Any]]] = {group: [] for group in GROUP_ORDER}
    for row in rows:
        groups[get_course_group(row)].append(row)
    return [(group, group_rows) for group, group_rows in groups.items() if group_rows]
