"""Активность по шагам, отмеченным пройденными на сайте: календарь, серия, прогноз (раздел 9.9 ТЗ).

Когда пройдены шаги на самом Stepik, архив не знает, поэтому в статистику они не входят.
"""

import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta

CALENDAR_WEEKS = 53
DAYS_IN_WEEK = 7
PACE_DAYS = 14
MAX_FORECAST_DAYS = 3650
# Сколько шагов в день нужно для каждого следующего оттенка календаря
LEVEL_LIMITS = (1, 3, 6, 10)


@dataclass(frozen=True)
class CalendarDay:
    """День календаря; level — насыщенность цвета от 0 до 4."""

    day: date
    count: int
    level: int


@dataclass(frozen=True)
class Activity:
    """Сводка активности."""

    today: int
    week: int
    total: int
    streak: int
    best_streak: int
    weeks: list[list[CalendarDay]]


def to_local_date(time_text: str) -> date | None:
    """День по часам этого компьютера; None — если время записано неверно."""
    try:
        return datetime.fromisoformat(time_text).astimezone().date()
    except (ValueError, OverflowError, OSError):
        return None


def build_activity(pass_times: list[tuple[int, str]], today: date) -> Activity:
    """Сводка по времени прохождения шагов всех курсов."""
    counts = count_days([time_text for _course_id, time_text in pass_times], today)
    monday = today - timedelta(days=today.weekday())
    return Activity(
        today=counts[today],
        week=sum(count for day, count in counts.items() if day >= monday),
        total=sum(counts.values()),
        streak=_find_current_streak(counts, today),
        best_streak=_find_best_streak(counts),
        weeks=_build_calendar(counts, today),
    )


def count_days(times: list[str], today: date) -> Counter[date]:
    """Число шагов по дням; неверные и будущие даты (например, из-за сбитых часов) пропускаются."""
    days = [to_local_date(time_text) for time_text in times]
    return Counter(day for day in days if day is not None and day <= today)


def forecast_finish(times: list[str], remaining: int, today: date) -> date | None:
    """Дата окончания при темпе последних 14 дней; None — если шагов за это время не было.

    Если курс начат позже, темп считается с первого дня занятий, иначе прогноз был бы слишком далёким.
    """
    counts = count_days(times, today)
    window_start = today - timedelta(days=PACE_DAYS - 1)
    recent = sum(count for day, count in counts.items() if day >= window_start)
    if not recent or remaining <= 0:
        return None
    first_day = max(min(counts), window_start)
    days = (today - first_day).days + 1
    forecast_days = math.ceil(remaining * days / recent)
    return today + timedelta(days=forecast_days) if forecast_days <= MAX_FORECAST_DAYS else None


def describe_deadline(deadline: date | None, is_finished: bool, today: date) -> str | None:
    """Сколько осталось до срока; None — если срока нет или курс уже пройден."""
    if deadline is None or is_finished:
        return None
    days = (deadline - today).days
    if days < 0:
        return f'срок прошёл {-days} дн. назад'
    return 'срок сегодня' if days == 0 else f'до срока {days} дн.'


def _find_current_streak(counts: Counter[date], today: date) -> int:
    """Дней подряд до сегодня. Пока сегодня шагов нет, серия считается до вчера и не обнуляется."""
    day = today if counts[today] else today - timedelta(days=1)
    streak = 0
    while counts[day]:
        streak += 1
        day -= timedelta(days=1)
    return streak


def _find_best_streak(counts: Counter[date]) -> int:
    best = current = 0
    previous: date | None = None
    for day in sorted(day for day, count in counts.items() if count):
        is_next = previous is not None and day - previous == timedelta(days=1)
        current = current + 1 if is_next else 1
        best = max(best, current)
        previous = day
    return best


def _build_calendar(counts: Counter[date], today: date) -> list[list[CalendarDay]]:
    """Недели с понедельника за последний год; будущих дней в последней неделе нет."""
    start = today - timedelta(days=today.weekday() + DAYS_IN_WEEK * (CALENDAR_WEEKS - 1))
    days = [start + timedelta(days=offset) for offset in range((today - start).days + 1)]
    cells = [CalendarDay(day, counts[day], _find_level(counts[day])) for day in days]
    return [cells[index : index + DAYS_IN_WEEK] for index in range(0, len(cells), DAYS_IN_WEEK)]


def _find_level(count: int) -> int:
    return sum(1 for limit in LEVEL_LIMITS if count >= limit)
