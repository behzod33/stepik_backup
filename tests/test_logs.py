"""Тесты маскирования секретов в логах (раздел 14.2)."""

import logging
from pathlib import Path

from utils import mask_secrets, setup_logging


def test_mask_secrets_hides_all_values() -> None:
    """Bearer, токены и секреты в JSON и query, code/state/password и значение client secret."""
    text = (
        'Authorization: Bearer abc.DEF-123 {"access_token": "AT1", "refresh_token": "RT1", "client_secret": "CS1"} '
        'https://x/callback?code=C1&state=S1&password=P1 значение very-secret-value'
    )

    masked = mask_secrets(text, ['very-secret-value'])

    for secret in ('abc.DEF-123', 'AT1', 'RT1', 'CS1', 'C1', 'S1', 'P1', 'very-secret-value'):
        assert secret not in masked


def test_log_file_contains_no_secrets(tmp_path: Path) -> None:
    """В файл лога попадает текст с ***, а не значения секретов."""
    setup_logging(tmp_path, 'INFO', ['client-secret-123'])

    logging.getLogger('test').info('запрос с access_token=TOKEN42 и секретом client-secret-123')
    for handler in logging.getLogger().handlers:
        handler.flush()

    content = (tmp_path / 'stepik_backup.log').read_text(encoding='utf-8')
    assert 'TOKEN42' not in content and 'client-secret-123' not in content and '***' in content
