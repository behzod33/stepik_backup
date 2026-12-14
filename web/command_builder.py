"""Команды страницы «Команды»: список разрешённых команд, проверка параметров, сборка аргументов."""

import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

import config
from core.course_service import SCOPES
from exporters.catalog import SORT_KEYS

KIND_FLAG = 'flag'
KIND_CHOICE = 'choice'
KIND_IDS = 'ids'
KIND_TEXT = 'text'
KIND_QUALITY = 'quality'
KIND_PROGRESS_FILE = 'progress_file'
MAIN_SCRIPT = 'main.py'
EXPLORER_SCRIPT = 'stepik_explorer.py'
MAX_TEXT_LENGTH = 200
MAX_ID_LENGTH = 12
PROGRESS_FILE_PATTERN = 'progress_*.json'

ParamValues = dict[str, str | bool]


class CommandError(ValueError):
    """Неизвестная команда или неверное значение параметра."""


@dataclass(frozen=True)
class CommandParam:
    """Параметр команды. Пустая option означает позиционный аргумент."""

    name: str
    label: str
    kind: str
    option: str = ''
    choices: tuple[str, ...] = ()
    is_required: bool = False
    is_single: bool = False
    is_checked: bool = False


@dataclass(frozen=True)
class CommandSpec:
    """Команда, которую можно запустить со страницы."""

    key: str
    title: str
    script: str
    arguments: tuple[str, ...]
    params: tuple[CommandParam, ...] = field(default_factory=tuple)
    confirm: str = ''


SCOPE = CommandParam('scope', 'Категория', KIND_CHOICE, '--scope', SCOPES)
SORT = CommandParam('sort', 'Сортировка', KIND_CHOICE, '--sort', SORT_KEYS)
DESCENDING = CommandParam('desc', 'По убыванию', KIND_FLAG, '--desc')
COURSE_IDS = CommandParam('course_ids', 'ID курсов через пробел (пусто — все)', KIND_IDS, '--course-id')
REQUIRED_IDS = CommandParam('course_ids', 'ID курсов через пробел', KIND_IDS, '--course-id', is_required=True)
ONE_ID = CommandParam('course_ids', 'ID курса', KIND_IDS, '--course-id', is_required=True, is_single=True)
DRY_RUN = CommandParam('dry_run', 'Только показать, ничего не менять', KIND_FLAG, '--dry-run', is_checked=True)
DOWNLOAD_PARAMS = (
    CommandParam('format', 'Формат', KIND_CHOICE, '--format', ('json', 'markdown', 'both')),
    CommandParam('video_quality', 'Качество видео: число, best или worst', KIND_QUALITY, '--video-quality'),
    CommandParam('no_media', 'Без медиафайлов', KIND_FLAG, '--no-media'),
    CommandParam('no_video', 'Без видео', KIND_FLAG, '--no-video'),
    CommandParam('video_only', 'Только видео', KIND_FLAG, '--video-only'),
    CommandParam('submissions', 'Сохранить мои решения', KIND_FLAG, '--submissions'),
    CommandParam('retry_unavailable', 'Повторить недоступное', KIND_FLAG, '--retry-unavailable'),
    CommandParam('force', 'Загрузить всё заново', KIND_FLAG, '--force'),
    CommandParam('yes', 'Подтверждаю большой объём', KIND_FLAG, '--yes'),
    DRY_RUN,
)
PLAN_ONLY = CommandParam('plan_only', 'Только план курса', KIND_FLAG, '--plan-only')
CONFIRM_DOWNLOAD = 'Запустить загрузку? Она может занять много времени и места на диске.'
CONFIRM_PUSH = 'Отправить на Stepik отметки просмотра? Отменить отправку нельзя.'
CONFIRM_IMPORT = 'Импортировать прогресс? Более старые записи на сайте будут заменены.'

COMMANDS = (
    CommandSpec('auth', 'Войти в Stepik', MAIN_SCRIPT, ('auth',)),
    CommandSpec('courses', 'Мои курсы', MAIN_SCRIPT, ('courses',), (SCOPE, SORT, DESCENDING)),
    CommandSpec(
        'catalog',
        'Обновить каталог',
        MAIN_SCRIPT,
        ('catalog',),
        (SCOPE, SORT, DESCENDING),
    ),
    CommandSpec('info', 'Курс и его копия', MAIN_SCRIPT, ('info',), (REQUIRED_IDS,)),
    CommandSpec(
        'backup',
        'Скачать курсы',
        MAIN_SCRIPT,
        ('backup',),
        (REQUIRED_IDS, PLAN_ONLY, *DOWNLOAD_PARAMS),
        CONFIRM_DOWNLOAD,
    ),
    CommandSpec(
        'backup-all', 'Скачать все курсы', MAIN_SCRIPT, ('backup-all',), (SCOPE, *DOWNLOAD_PARAMS), CONFIRM_DOWNLOAD
    ),
    CommandSpec(
        'sync',
        'Обновить скачанные курсы',
        MAIN_SCRIPT,
        ('sync', '--show-output'),
        (COURSE_IDS, *DOWNLOAD_PARAMS),
        CONFIRM_DOWNLOAD,
    ),
    CommandSpec('status', 'Состояние копий', MAIN_SCRIPT, ('status',), (COURSE_IDS,)),
    CommandSpec(
        'verify',
        'Проверить файлы',
        MAIN_SCRIPT,
        ('verify',),
        (
            COURSE_IDS,
            CommandParam('fix', 'Загрузить повреждённое заново', KIND_FLAG, '--fix'),
            CommandParam('rebuild_manifest', 'Восстановить манифест', KIND_FLAG, '--rebuild-manifest'),
        ),
    ),
    CommandSpec('export-progress', 'Сохранить прогресс сайта', MAIN_SCRIPT, ('export-progress',)),
    CommandSpec(
        'import-progress',
        'Восстановить прогресс сайта',
        MAIN_SCRIPT,
        ('import-progress',),
        (CommandParam('file', 'Файл из папки копий', KIND_PROGRESS_FILE, is_required=True),),
        CONFIRM_IMPORT,
    ),
    CommandSpec(
        'push-progress',
        'Отправить просмотры на Stepik',
        MAIN_SCRIPT,
        ('push-progress',),
        (COURSE_IDS, DRY_RUN),
        CONFIRM_PUSH,
    ),
    CommandSpec(
        'search',
        'Найти курс на Stepik',
        EXPLORER_SCRIPT,
        ('search',),
        (CommandParam('query', 'Что искать', KIND_TEXT, is_required=True),),
    ),
    CommandSpec('card', 'Карточка курса', EXPLORER_SCRIPT, ('info',), (ONE_ID,)),
    CommandSpec(
        'plan',
        'План курса',
        EXPLORER_SCRIPT,
        ('plan',),
        (
            ONE_ID,
            CommandParam('with_lessons', 'Оценить загрузку открытых уроков', KIND_FLAG, '--with-lessons'),
            CommandParam('yes', 'Загрузить открытые уроки', KIND_FLAG, '--yes'),
        ),
    ),
)


def build_command(key: str, values: ParamValues, backups_dir: Path) -> list[str]:
    """Список аргументов процесса для команды из COMMANDS; при ошибке — CommandError."""
    spec = next((item for item in COMMANDS if item.key == key), None)
    if spec is None:
        raise CommandError('Неизвестная команда')
    unknown_names = set(values) - {param.name for param in spec.params}
    if unknown_names:
        raise CommandError(f'Неизвестные параметры: {", ".join(sorted(unknown_names))}')
    script_path = config.PROJECT_ROOT / spec.script
    command = [sys.executable, '-X', 'utf8', '-u', str(script_path), *spec.arguments]
    for param in spec.params:
        command.extend(_build_param(param, values.get(param.name, ''), backups_dir))
    return command


def describe_command(command: list[str]) -> str:
    """Команда для показа и запуска в терминале: без служебных опций и полного пути к проекту."""
    script_index = next(index for index, part in enumerate(command) if part.endswith('.py'))
    parts = []
    for part in command[script_index:]:
        path = Path(part)
        is_project_path = path.is_absolute() and path.is_relative_to(config.PROJECT_ROOT)
        parts.append(path.relative_to(config.PROJECT_ROOT).as_posix() if is_project_path else part)
    return shlex.join(['python', *parts])


def find_progress_files(backups_dir: Path) -> list[str]:
    """Имена файлов экспорта прогресса, новые — первыми."""
    return sorted((path.name for path in backups_dir.glob(PROGRESS_FILE_PATTERN) if path.is_file()), reverse=True)


def _build_param(param: CommandParam, value: str | bool, backups_dir: Path) -> list[str]:
    if param.kind == KIND_FLAG:
        if not isinstance(value, bool) and value != '':
            raise CommandError(f'{param.label}: нужно да или нет')
        return [param.option] if value else []
    if not isinstance(value, str):
        raise CommandError(f'{param.label}: нужен текст')
    text = value.strip()
    if not text:
        if param.is_required:
            raise CommandError(f'{param.label}: заполните поле')
        return []
    if param.kind == KIND_IDS:
        return _build_ids(param, text)
    return _build_text(param, text, backups_dir)


def _build_ids(param: CommandParam, text: str) -> list[str]:
    course_ids = text.replace(',', ' ').split()
    for course_id in course_ids:
        is_valid_id = course_id.isascii() and course_id.isdecimal() and len(course_id) <= MAX_ID_LENGTH
        if not is_valid_id:
            raise CommandError(f'{param.label}: нужны только числа')
    if param.is_single and len(course_ids) != 1:
        raise CommandError(f'{param.label}: нужно одно число')
    return [f'{param.option}={course_id}' for course_id in course_ids]


def _build_text(param: CommandParam, text: str, backups_dir: Path) -> list[str]:
    is_allowed = len(text) <= MAX_TEXT_LENGTH and text.isprintable()
    if param.kind == KIND_CHOICE:
        is_allowed = text in param.choices
    elif param.kind == KIND_QUALITY:
        is_allowed = text in ('best', 'worst') or (text.isascii() and text.removesuffix('p').isdecimal())
    elif param.kind == KIND_PROGRESS_FILE:
        is_allowed = text in find_progress_files(backups_dir)
    if not is_allowed:
        raise CommandError(f'{param.label}: недопустимое значение')
    if param.kind == KIND_PROGRESS_FILE:
        return ['--', str(backups_dir / text)]
    # после «--» текст с дефиса не может стать опцией
    return [f'{param.option}={text}'] if param.option else ['--', text]
