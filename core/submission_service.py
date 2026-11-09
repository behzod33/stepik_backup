"""Попытки и решения владельца — только чтение GET-запросами (раздел 8 ТЗ).

Новые попытки не создаются и решения не отправляются (раздел 18): здесь нет ни одного POST/PUT/PATCH/DELETE.
"""

import logging
from typing import Any

from api_client import ApiClient, ApiError

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_STEP = 20
NO_SUBMISSION_TYPES = frozenset(['text', 'video'])
PROGRESS_FIELDS = ('is_passed', 'score', 'n_steps_passed', 'n_steps_attempted')


def fetch_step_submissions(client: ApiClient, step_id: int, user_id: int) -> dict[str, list[dict[str, Any]]]:
    """Существующие попытки и решения владельца по шагу (не больше 20 последних каждого вида)."""
    try:
        attempts = _first_items(client, 'attempts', {'step': step_id, 'user': user_id})
        submissions = _first_items(client, 'submissions', {'step': step_id, 'user': user_id, 'order': 'desc'})
    except ApiError as error:
        logger.info('Решения шага %s недоступны: %s', step_id, error)
        return {'attempts': [], 'submissions': []}
    return {'attempts': attempts, 'submissions': submissions}


def build_progress_snapshot(progress: dict[str, Any] | None) -> dict[str, Any]:
    """Сжатый снимок прогресса шага для сравнения между синхронизациями."""
    if not progress:
        return {}
    return {name: progress.get(name) for name in PROGRESS_FIELDS}


def should_fetch_submissions(step: dict[str, Any], previous: dict[str, Any] | None, snapshot: dict[str, Any]) -> bool:
    """Решения перезапрашиваются только для новых шагов или шагов с изменившимся прогрессом."""
    block = step.get('block') or {}
    if not block or block.get('name') in NO_SUBMISSION_TYPES:
        return False
    if not previous or not previous.get('submissions_saved'):
        return True
    return previous.get('progress_snapshot') != snapshot


def _first_items(client: ApiClient, resource: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in client.paginate(resource, params):
        items.append(item)
        if len(items) >= MAX_ITEMS_PER_STEP:
            break
    return items
