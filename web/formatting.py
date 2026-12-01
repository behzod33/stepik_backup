"""Время, длительность и размер понятным текстом для страниц сайта."""

from datetime import datetime

TIME_FORMAT = '%d.%m.%Y %H:%M'
SECONDS_IN_MINUTE = 60
MINUTES_IN_HOUR = 60
BYTES_IN_MB = 1024**2
BYTES_IN_GB = 1024**3


def format_time(time_text: str) -> str:
    """Время ISO 8601 по часам этого компьютера; неверное время возвращается без изменений."""
    try:
        return datetime.fromisoformat(time_text).astimezone().strftime(TIME_FORMAT)
    except (ValueError, OverflowError, OSError):
        return time_text


def format_duration(seconds: float) -> str:
    """Длительность: «5 с», «2 мин 5 с» или «1 ч 3 мин»."""
    minutes, rest = divmod(max(int(seconds), 0), SECONDS_IN_MINUTE)
    hours, minutes_left = divmod(minutes, MINUTES_IN_HOUR)
    if hours:
        return f'{hours} ч {minutes_left} мин'
    return f'{minutes} мин {rest} с' if minutes else f'{rest} с'


def format_size(size: int) -> str:
    """Размер в МБ или ГБ."""
    if size >= BYTES_IN_GB:
        return f'{size / BYTES_IN_GB:.1f} ГБ'
    return f'{size / BYTES_IN_MB:.1f} МБ'
