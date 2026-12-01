"""Тесты статистики занятий: дни, серии, прогноз и сроки (раздел 9.9 ТЗ)."""

from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from web import store
from web.activity import build_activity, describe_deadline, forecast_finish
from web.db import open_db

TODAY = date(2026, 12, 2)  # среда


def local_time(day: date, hour: int = 12) -> str:
    """Время по часам компьютера в формате базы (UTC)."""
    return datetime(day.year, day.month, day.day, hour).astimezone().isoformat()


def days_ago(*offsets: int) -> list[str]:
    """Время прохождения шагов столько дней назад."""
    return [local_time(TODAY - timedelta(days=offset)) for offset in offsets]


def test_activity_counts_days_week_and_streaks() -> None:
    """Неделя начинается с понедельника; рекорд считается отдельно от текущей серии."""
    times = days_ago(0, 0, 1, 2, 3, 10, 11, 12, 13, 14)

    activity = build_activity([(1, time_text) for time_text in times], TODAY)

    assert (activity.today, activity.week, activity.total) == (2, 4, 10)
    assert (activity.streak, activity.best_streak) == (4, 5)
    assert activity.weeks[-1][-1].day == TODAY
    assert all(week[0].day.weekday() == 0 for week in activity.weeks)
    assert len(activity.weeks) == 53


@pytest.mark.parametrize(('offsets', 'streak'), [((1, 2), 2), ((2, 3), 0), ((), 0)])
def test_streak_is_kept_until_end_of_today(offsets: tuple[int, ...], streak: int) -> None:
    """Серия не обнуляется, пока не закончился сегодняшний день."""
    activity = build_activity([(1, time_text) for time_text in days_ago(*offsets)], TODAY)

    assert activity.streak == streak


def test_wrong_and_future_dates_are_ignored() -> None:
    """Неверная или будущая дата не ломает статистику."""
    times = ['не дата', '', local_time(TODAY + timedelta(days=1)), local_time(TODAY)]

    assert build_activity([(1, time_text) for time_text in times], TODAY).total == 1


@pytest.mark.parametrize(
    ('offsets', 'remaining', 'days'),
    [((13, 5, 1, 0), 2, 7), ((1, 0), 4, 4), ((0, 0), 1, 1), ((20,), 5, None), ((0,), 0, None), ((0,), 9999, None)],
)
def test_forecast_uses_recent_pace(offsets: tuple[int, ...], remaining: int, days: int | None) -> None:
    """Прогноз — по темпу 14 дней или с начала занятий; без темпа и для слишком долгого срока его нет."""
    expected = None if days is None else TODAY + timedelta(days=days)

    assert forecast_finish(days_ago(*offsets), remaining, TODAY) == expected


@pytest.mark.parametrize(
    ('offset', 'is_finished', 'text'),
    [(3, False, 'до срока 3 дн.'), (0, False, 'срок сегодня'), (-2, False, 'срок прошёл 2 дн. назад'), (3, True, None)],
)
def test_deadline_text(offset: int, is_finished: bool, text: str | None) -> None:
    """Текст о сроке; у пройденного курса его нет."""
    assert describe_deadline(TODAY + timedelta(days=offset), is_finished, TODAY) == text


def test_repeated_mark_keeps_first_pass_day(tmp_path: Path) -> None:
    """Повторная отметка «Пройдено» не переносит шаг на другой день."""
    with closing(open_db(tmp_path / 'learning.db')) as connection:
        store.save_step_passed(connection, 1, 1, is_passed=True)
        with connection:
            connection.execute("UPDATE step_progress SET updated_at = '2025-01-01T00:00:00Z'")

        store.save_step_passed(connection, 1, 1, is_passed=True)
        row = connection.execute('SELECT updated_at FROM step_progress').fetchone()

    assert row['updated_at'] == '2025-01-01T00:00:00Z'
