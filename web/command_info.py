"""Описания команд для страницы «Команды»: группы, пояснения, подписи и результат (раздел 9.6 ТЗ).

Какие команды и параметры разрешены, решает только web/command_builder.py.
"""

from dataclasses import dataclass

GROUP_COURSES = 'Курсы'
GROUP_CHECK = 'Проверка'
GROUP_PROGRESS = 'Прогресс'
GROUP_SEARCH = 'Поиск на Stepik'
GROUP_ACCOUNT = 'Аккаунт'
GROUPS = (GROUP_COURSES, GROUP_CHECK, GROUP_PROGRESS, GROUP_SEARCH, GROUP_ACCOUNT)


@dataclass(frozen=True)
class CommandInfo:
    """Пояснения к команде.

    effect — что она меняет (пустая строка — только показывает); confirm_flags — флаги, с которыми нужно
    подтверждение; result_url — где посмотреть результат.
    """

    group: str
    description: str
    is_online: bool = True
    effect: str = ''
    is_local_only: bool = False
    confirm_flags: tuple[str, ...] = ()
    result_url: str = ''


COMMAND_INFO = {
    'catalog': CommandInfo(
        GROUP_COURSES,
        'Обновляет список ваших курсов, прогресс и доступ. Сами курсы не скачивает.',
        effect='обновляет каталог',
        result_url='/catalog',
    ),
    'backup': CommandInfo(
        GROUP_COURSES,
        'Скачивает выбранные курсы. Уже скачанные файлы второй раз не загружает.',
        effect='скачивает файлы',
        result_url='/',
    ),
    'sync': CommandInfo(
        GROUP_COURSES,
        'Находит изменения в скачанных курсах и загружает только их.',
        effect='скачивает файлы',
        is_local_only=True,
        result_url='/',
    ),
    'backup-all': CommandInfo(
        GROUP_COURSES,
        'Скачивает все доступные курсы. Сначала оцените объём: их может быть очень много.',
        effect='скачивает файлы',
        result_url='/',
    ),
    'courses': CommandInfo(GROUP_COURSES, 'Показывает ваши курсы, прогресс и состояние копий.'),
    'status': CommandInfo(
        GROUP_CHECK,
        'Показывает, какие копии полные и есть ли проблемы с файлами.',
        is_online=False,
        is_local_only=True,
    ),
    'verify': CommandInfo(
        GROUP_CHECK,
        'Проверяет целостность скачанных файлов. Интернет нужен, только чтобы загрузить повреждённые файлы заново.',
        is_online=False,
        is_local_only=True,
        confirm_flags=('fix', 'rebuild_manifest'),
    ),
    'info': CommandInfo(GROUP_CHECK, 'Показывает данные курсов на Stepik и состояние их копий.'),
    'export-progress': CommandInfo(
        GROUP_PROGRESS,
        'Сохраняет отметки, заметки, ответы и баллы в папку копий. Сами свои уроки туда не входят.',
        is_online=False,
        effect='создаёт файл',
    ),
    'import-progress': CommandInfo(
        GROUP_PROGRESS,
        'Добавляет прогресс из сохранённого файла. Более новые записи на сайте остаются.',
        is_online=False,
        effect='меняет прогресс',
        result_url='/activity',
    ),
    'push-progress': CommandInfo(
        GROUP_PROGRESS,
        'Отмечает на Stepik просмотр теории и видео. Ответы на задания не отправляет. Отменить отправку нельзя.',
        effect='меняет данные на Stepik',
        is_local_only=True,
    ),
    'search': CommandInfo(GROUP_SEARCH, 'Ищет курсы на Stepik по словам.'),
    'card': CommandInfo(GROUP_SEARCH, 'Показывает описание и данные одного курса.'),
    'plan': CommandInfo(
        GROUP_SEARCH, 'Показывает модули и уроки курса. Открытые уроки загружаются, только если отметить оба флажка.'
    ),
    'auth': CommandInfo(
        GROUP_ACCOUNT, 'Получает новый ключ доступа к Stepik. Может открыться браузер.', effect='обновляет ключ'
    ),
}

# Параметры, которые нужны редко: они спрятаны в «Дополнительно»
ADVANCED_PARAMS = frozenset(
    ['format', 'submissions', 'retry_unavailable', 'force', 'yes', 'sort', 'desc', 'rebuild_manifest'],
)
PARAM_HINTS = {
    'plan_only': 'Модули и названия уроков, без содержимого. С другими параметрами загрузки не сочетается',
    'force': 'Обычно не нужно: загрузка займёт больше времени и трафика',
    'yes': 'Нужно, если объём больше лимита CONFIRM_DOWNLOAD_GB',
    'video_quality': 'Например, 720. Пусто — качество из настроек',
    'rebuild_manifest': 'Только если файл manifest.json повреждён',
}
CHOICE_LABELS = {
    'scope': {'enrolled': 'прохожу', 'teaching': 'преподаю', 'all': 'все'},
    'format': {'json': 'только JSON', 'markdown': 'только Markdown', 'both': 'JSON и Markdown'},
    'sort': {
        'group': 'по группе',
        'id': 'по ID',
        'title': 'по названию',
        'category': 'по категории',
        'progress': 'по прогрессу',
        'access': 'по доступу',
        'size': 'по размеру',
        'last_sync': 'по дате обновления копии',
    },
}

STATE_RUNNING = 'running'
STATE_OK = 'ok'
STATE_WARNING = 'warning'
STATE_ERROR = 'error'
STATE_STOPPED = 'stopped'
# Код выхода → состояние и пояснение (раздел 13.4 ТЗ)
EXIT_RESULTS = {
    0: (STATE_OK, 'Готово, ошибок нет'),
    1: (STATE_WARNING, 'Завершено с ошибками, подробности в выводе'),
    2: (STATE_ERROR, 'Неверные параметры или настройки .env'),
    3: (STATE_ERROR, 'Нужно заново войти: запустите «Войти в Stepik»'),
    4: (STATE_ERROR, 'Не хватает места на диске'),
    5: (STATE_WARNING, 'Большой объём: отметьте «Подтверждаю большой объём» и запустите снова'),
    130: (STATE_STOPPED, 'Остановлено'),
}


def describe_result(exit_code: int | None, is_stopped: bool) -> tuple[str, str]:
    """Состояние и понятный результат завершённой или текущей команды."""
    if exit_code is None:
        return STATE_RUNNING, 'Выполняется'
    if is_stopped:
        return STATE_STOPPED, 'Остановлено'
    return EXIT_RESULTS.get(exit_code, (STATE_ERROR, f'Команда завершилась неожиданно, код {exit_code}'))
