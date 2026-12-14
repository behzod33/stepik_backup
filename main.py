"""CLI Stepik Backup Manager: разбор аргументов, запуск команды, коды выхода (раздел 13 ТЗ)."""

import argparse
import contextlib
import io
import logging
import sys
from collections.abc import Callable

import config
from api_client import ApiError
from auth import AuthError
from commands import (
    EXIT_OK,
    EXIT_USAGE,
    cmd_auth,
    cmd_backup,
    cmd_backup_plan,
    cmd_catalog,
    cmd_courses,
    cmd_import_course,
    cmd_info,
    cmd_serve,
    cmd_status,
    cmd_verify,
)
from core.course_service import SCOPES
from core.options import BackupOptions
from exporters.catalog import DEFAULT_SORT, SORT_KEYS
from progress_commands import cmd_export_progress, cmd_import_progress, cmd_push_progress
from utils import is_interactive, say_error, setup_logging

logger = logging.getLogger('stepik_backup')

EXIT_AUTH = 3
EXIT_INTERRUPTED = 130
FORMATS = ('json', 'markdown', 'both')
GRANT_CHOICES = ('authorization-code', 'client-credentials')


def build_parser() -> argparse.ArgumentParser:
    """Парсер всех команд раздела 13.1."""
    parser = argparse.ArgumentParser(
        prog='main.py', description='Резервная копия курсов Stepik и локальный учебный сайт'
    )
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('auth', help='Авторизация').add_argument('--grant', choices=GRANT_CHOICES)
    courses = commands.add_parser('courses', help='Список курсов в консоли')
    courses.add_argument('--scope', choices=SCOPES, default='all')
    courses.add_argument('--sort', choices=SORT_KEYS, default=DEFAULT_SORT, help='Порядок внутри групп')
    courses.add_argument('--desc', action='store_true')
    for name in ('catalog', 'check'):
        catalog = commands.add_parser(name, help='Каталог COURSES.md, catalog.json, COURSES.html')
        catalog.add_argument('--scope', choices=SCOPES, default='all')
        catalog.add_argument('--sort', choices=SORT_KEYS, default=DEFAULT_SORT)
        catalog.add_argument('--desc', action='store_true')
    commands.add_parser('info', help='Данные курса и копии').add_argument(
        '--course-id', type=int, action='append', required=True
    )
    backup = commands.add_parser('backup', help='Резервная копия курсов')
    backup.add_argument('--course-id', type=int, action='append', required=True)
    backup.add_argument('--plan-only', action='store_true', help='Сохранить только план курса, без уроков и файлов')
    add_download_options(backup)
    backup_all = commands.add_parser('backup-all', help='Резервная копия всех курсов')
    backup_all.add_argument('--scope', choices=SCOPES, default='all')
    add_download_options(backup_all)
    sync = commands.add_parser('sync', help='Синхронизация загруженных курсов')
    sync.add_argument('--course-id', type=int, action='append')
    sync.add_argument('--show-output', action='store_true', help='Показывать вывод и без терминала')
    add_download_options(sync)
    add_local_commands(commands)
    return parser


def add_local_commands(commands: 'argparse._SubParsersAction[argparse.ArgumentParser]') -> None:
    """Команды проверки копий, сайта и прогресса."""
    status = commands.add_parser('status', help='Статус локальных копий')
    status.add_argument('--course-id', type=int, action='append')
    verify = commands.add_parser('verify', help='Проверка целостности')
    verify.add_argument('--course-id', type=int, action='append')
    verify.add_argument('--fix', action='store_true')
    verify.add_argument('--rebuild-manifest', action='store_true')
    serve = commands.add_parser('serve', help='Локальный учебный сайт')
    serve.add_argument('--host', default=config.WEB_HOST)
    serve.add_argument('--port', type=int, default=config.WEB_PORT)
    serve.add_argument('--dev', action='store_true', help='Включить Swagger UI')
    commands.add_parser('export-progress', help='Экспорт прогресса').add_argument('--out')
    push = commands.add_parser('push-progress', help='Отметить на Stepik теорию, пройденную офлайн')
    push.add_argument('--course-id', type=int, action='append')
    push.add_argument('--dry-run', action='store_true', help='Только показать, что будет отправлено')
    import_course = commands.add_parser('import-course', help='Свой курс из папки с файлами, без Stepik')
    import_course.add_argument('folder', help='Папки станут модулями, файлы и папки внутри них — уроками')
    import_course.add_argument('--title', help='Название курса; по умолчанию — имя папки')
    import_course.add_argument('--dry-run', action='store_true', help='Только показать модули и уроки')
    commands.add_parser('import-progress', help='Импорт прогресса').add_argument('file')


def add_download_options(parser: argparse.ArgumentParser) -> None:
    """Опции загрузки раздела 13.2."""
    parser.add_argument('--format', choices=FORMATS, default='both')
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--retry-unavailable', action='store_true')
    parser.add_argument('--no-media', action='store_true')
    parser.add_argument('--no-video', action='store_true')
    parser.add_argument('--video-only', action='store_true')
    parser.add_argument('--video-quality', default=None, help='<N>[p], best или worst')
    parser.add_argument('--submissions', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--yes', action='store_true', help='Не останавливаться на подтверждении объёма')


def has_download_options(args: argparse.Namespace) -> bool:
    """Заданы опции загрузки, которые не имеют смысла вместе с --plan-only."""
    flags = (args.force, args.retry_unavailable, args.no_media, args.no_video, args.video_only, args.submissions)
    return any(flags) or args.video_quality is not None or args.format != 'both'


def build_options(args: argparse.Namespace) -> BackupOptions | None:
    """Опции из аргументов; None — несовместимые сочетания или неверное качество видео (код 2)."""
    is_conflict = (args.no_media and (args.video_only or args.no_video)) or (args.no_video and args.video_only)
    if is_conflict:
        say_error('Несовместимые опции: --no-media с --video-only/--no-video или --no-video с --video-only')
        return None
    quality = (args.video_quality or config.VIDEO_QUALITY).lower()
    is_valid_quality = quality in ('best', 'worst') or quality.removesuffix('p').isdigit()
    if not is_valid_quality:
        say_error(f'--video-quality {quality!r}: нужно число (720, 720p), best или worst')
        return None
    return BackupOptions(
        format=args.format,
        is_forced=args.force,
        retry_unavailable=args.retry_unavailable,
        media=not args.no_media,
        video=not args.no_video,
        video_only=args.video_only,
        video_quality=quality,
        submissions=args.submissions,
    )


def run_command(args: argparse.Namespace) -> int:
    """Запускает выбранную команду и возвращает её код выхода."""
    simple_commands = {
        'auth': cmd_auth,
        'courses': cmd_courses,
        'catalog': cmd_catalog,
        'check': cmd_catalog,
        'info': cmd_info,
        'status': cmd_status,
        'verify': cmd_verify,
        'serve': cmd_serve,
        'export-progress': cmd_export_progress,
        'import-course': cmd_import_course,
        'import-progress': cmd_import_progress,
        'push-progress': cmd_push_progress,
    }
    if args.command in simple_commands:
        return simple_commands[args.command](args)
    if args.command == 'backup' and args.plan_only:
        if has_download_options(args):
            say_error('--plan-only сочетается только с --course-id, --dry-run и --yes')
            return EXIT_USAGE
        return cmd_backup_plan(args)
    options = build_options(args)
    if options is None:
        return EXIT_USAGE
    return cmd_backup(args, args.command, options)


def run_safely(args: argparse.Namespace, handler: Callable[[argparse.Namespace], int] = run_command) -> int:
    """Команда с обработкой ошибок верхнего уровня: понятное сообщение в консоль, трассировка — в лог."""
    try:
        return handler(args)
    except AuthError as error:
        logger.exception('Ошибка авторизации')
        say_error(f'Ошибка авторизации: {error}')
        return EXIT_AUTH
    except ApiError as error:
        logger.exception('Ошибка API')
        say_error(f'Ошибка API: {error}')
        return 1
    except KeyboardInterrupt:
        say_error(
            'Прервано. Загруженные файлы и манифест сохранены; недокачанные (*.part) будут докачаны при следующем '
            'запуске.'
        )
        return EXIT_INTERRUPTED
    except Exception as error:  # верхний уровень команды CLI (раздел 15.5.3): трассировка — в лог
        logger.exception('Непредвиденная ошибка')
        say_error(f'Непредвиденная ошибка: {error}. Подробности — в {config.LOGS_DIR.name}/stepik_backup.log')
        return 1


def prepare_run() -> bool:
    """Готовит вывод в UTF-8 и лог; False — в .env есть ошибки (код 2)."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    setup_logging(config.LOGS_DIR, config.LOG_LEVEL, [config.STEPIK_CLIENT_SECRET])
    if config.CONFIG_ERRORS:
        say_error('Ошибки в .env:\n  ' + '\n  '.join(config.CONFIG_ERRORS))
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    """Точка входа. sync без терминала и без --show-output пишет результат только в лог и отчёт."""
    args = build_parser().parse_args(argv)
    if not prepare_run():
        return EXIT_USAGE
    logger.info('Команда: %s', args.command)
    is_background_sync = args.command == 'sync' and not args.show_output and not is_interactive()
    if not is_background_sync:
        return run_safely(args)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = run_safely(args)
    logger.info('Результат sync без терминала (код %s):\n%s', exit_code, output.getvalue().strip())
    return exit_code


if __name__ == '__main__':
    sys.exit(main() or EXIT_OK)
