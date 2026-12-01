"""Команды прогресса сайта: экспорт, импорт и отправка просмотров на Stepik (разделы 12.1 и 13 ТЗ)."""

import argparse
from dataclasses import asdict
from pathlib import Path

import config
from commands import EXIT_OK, EXIT_PARTIAL, EXIT_USAGE, find_local_course_dirs, make_client
from core.push_service import PushResult, fetch_locally_passed, push_course_progress
from reports import add_error, finish_report, new_run_report
from utils import make_stamp, read_json, say, write_json_atomic
from web.db import export_progress, import_progress


def cmd_export_progress(args: argparse.Namespace) -> int:
    """Экспорт прогресса, заметок, ответов и позиций сайта в JSON."""
    out_path = Path(args.out) if args.out else config.BACKUPS_DIR / f'progress_{make_stamp()}.json'
    write_json_atomic(out_path, export_progress(config.DATA_DIR / 'learning.db'))
    say(f'Прогресс сохранён: {out_path}')
    return EXIT_OK


def cmd_import_progress(args: argparse.Namespace) -> int:
    """Импорт прогресса с объединением по updated_at."""
    data = read_json(Path(args.file), default=None)
    if not isinstance(data, dict):
        say(f'Не удалось прочитать JSON: {args.file}')
        return EXIT_USAGE
    counts = import_progress(config.DATA_DIR / 'learning.db', data)
    say(f'Добавлено {counts["added"]}, обновлено {counts["updated"]}, пропущено {counts["skipped"]}')
    return EXIT_OK


def cmd_push_progress(args: argparse.Namespace) -> int:
    """Отправляет на Stepik просмотры теории, пройденной офлайн; задания выводит списком."""
    locally_passed = fetch_locally_passed(config.DATA_DIR / 'learning.db')
    client = None if args.dry_run else make_client()
    report = new_run_report('push-progress', {'dry_run': args.dry_run})
    for course_dir in find_local_course_dirs(args.course_id):
        result = push_course_progress(client, course_dir, locally_passed)
        report['courses'].append(asdict(result))
        _print_push_result(result, args.dry_run)
        for error in result.errors:
            add_error(report, result.course_id, 'push-progress', error)
    exit_code = EXIT_PARTIAL if report['errors'] else EXIT_OK
    finish_report(report, exit_code, config.LOGS_DIR)
    say(f'Обработано курсов: {len(report["courses"])}; отмечено «Пройдено» на сайте шагов: {len(locally_passed)}')
    return exit_code


def _print_push_result(result: PushResult, is_dry_run: bool) -> None:
    has_work = result.sent or result.planned or result.tasks or result.errors
    if not has_work:
        return
    action = 'будет отмечено просмотренными' if is_dry_run else 'отмечено просмотренными'
    say(f'Курс {result.course_id}: {action} шагов теории и видео: {len(result.planned or result.sent)}')
    for task in result.tasks:
        say(f'  задание {task["type"]} решите на Stepik (ответы не отправляются): {task["url"]}')
    for error in result.errors:
        say(f'  ошибка: {error}')
