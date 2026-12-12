"""Обозреватель Stepik: мои курсы, поиск, карточка, план курса и загрузка его открытых уроков.

Запуск без команды в терминале открывает меню. К Stepik отправляются только запросы на чтение.
"""

import argparse
import sys
from typing import Any

import config
import main as backup_cli
from commands import EXIT_OK, EXIT_USAGE, cmd_courses, make_client
from core.course_service import SCOPES, fetch_author_names
from core.explore_service import CourseOutline, fetch_outline, search_courses
from core.structure_service import fetch_course
from exporters.catalog import DEFAULT_SORT, SORT_KEYS, to_plain_text
from utils import is_interactive, say, say_error

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
SECONDS_PER_HOUR = 3600
MENU_TEXT = """
Обозреватель Stepik
  1 — мои курсы
  2 — поиск курсов
  3 — карточка курса
  4 — план курса
  0 — выход"""


def build_parser() -> argparse.ArgumentParser:
    """Парсер команд обозревателя."""
    parser = argparse.ArgumentParser(prog='stepik_explorer.py', description='Обозреватель курсов Stepik')
    commands = parser.add_subparsers(dest='command')
    my_courses = commands.add_parser('my', help='Мои курсы по группам')
    my_courses.add_argument('--scope', choices=SCOPES, default='all')
    my_courses.add_argument('--sort', choices=SORT_KEYS, default=DEFAULT_SORT, help='Порядок внутри групп')
    my_courses.add_argument('--desc', action='store_true')
    search = commands.add_parser('search', help='Поиск публичных курсов')
    search.add_argument('query')
    search.add_argument('--limit', type=int, default=DEFAULT_LIMIT, help=f'От 1 до {MAX_LIMIT}')
    info = commands.add_parser('info', help='Карточка курса')
    info.add_argument('--course-id', type=int, required=True)
    plan = commands.add_parser('plan', help='План курса с отметками открытых уроков')
    plan.add_argument('--course-id', type=int, required=True)
    plan.add_argument('--with-lessons', action='store_true', help='Оценить загрузку открытых уроков')
    plan.add_argument('--yes', action='store_true', help='Вместе с --with-lessons: загрузить открытые уроки')
    return parser


def cmd_search(args: argparse.Namespace) -> int:
    """Поиск публичных курсов."""
    if not 1 <= args.limit <= MAX_LIMIT:
        say_error(f'--limit: нужно число от 1 до {MAX_LIMIT}')
        return EXIT_USAGE
    courses = search_courses(make_client(), args.query, args.limit)
    say(f'Найдено (показано не больше {args.limit}): {len(courses)}')
    for course in courses:
        say(f'{course.get("id"):>8}  {format_price(course):<16} {course.get("title")}')
    return EXIT_OK


def cmd_info(args: argparse.Namespace) -> int:
    """Карточка курса: авторы, объём, цена, запись и описание."""
    client = make_client()
    course = fetch_course(client, args.course_id)
    authors = fetch_author_names(client, list(course.get('authors') or []))
    hours = int(course.get('time_to_complete') or 0) / SECONDS_PER_HOUR
    say(f'{course.get("id")}: {course.get("title")}')
    say(f'  Ссылка: {config.STEPIK_API_BASE}/course/{course.get("id")}')
    say(f'  Авторы: {", ".join(authors.values()) or "—"}')
    say(f'  Модулей: {len(course.get("sections") or [])}, уроков: {course.get("lessons_count") or 0}')
    say(f'  Время прохождения по данным Stepik: {hours:.1f} ч; язык: {course.get("language") or "—"}')
    say(f'  Цена: {format_price(course)}; запись на курс: {"есть" if course.get("enrollment") else "нет"}')
    say(f'  {to_plain_text(course.get("summary")) or "Описания нет"}')
    return EXIT_OK


def cmd_plan(args: argparse.Namespace) -> int:
    """План курса; с --with-lessons — оценка, с --yes — загрузка открытых уроков в архив."""
    if args.yes and not args.with_lessons:
        say_error('--yes используется только вместе с --with-lessons')
        return EXIT_USAGE
    outline = fetch_outline(make_client(), args.course_id)
    print_outline(outline)
    if not args.with_lessons:
        return EXIT_OK
    if not outline.open_lessons:
        say('Открытых уроков нет, загружать нечего')
        return EXIT_OK
    backup_args = ['backup', '--course-id', str(args.course_id)]
    if args.yes:
        return backup_cli.main([*backup_args, '--yes'])
    exit_code = backup_cli.main([*backup_args, '--dry-run'])
    say('Чтобы загрузить открытые уроки, добавьте --yes')
    return exit_code


def print_outline(outline: CourseOutline) -> None:
    """Печатает модули и уроки; открытые уроки отмечены знаком «+»."""
    structure = outline.structure
    open_ids = {entry.lesson.get('id') for entry in outline.open_lessons}
    say(f'{structure.course.get("id")}: {structure.course.get("title")}')
    for section in structure.sections:
        say(f'\n{section.get("position")}. {section.get("title")}')
        for entry in structure.lessons:
            if entry.section.get('id') == section.get('id'):
                mark = '+' if entry.lesson.get('id') in open_ids else '-'
                say(f'  {mark} {entry.number:>3}. {entry.lesson.get("title")}')
    say(
        f'\nМодулей: {len(structure.sections)}, уроков: {len(structure.lessons)}, '
        f'открытых (+): {len(outline.open_lessons)}, API не вернул уроков: {len(structure.missing_lesson_ids)}'
    )


def format_price(course: dict[str, Any]) -> str:
    """Цена из ответа API или «бесплатно»."""
    if not course.get('is_paid'):
        return 'бесплатно'
    return f'{course.get("price") or "?"} {course.get("currency_code") or ""}'.strip()


def run_command(args: argparse.Namespace) -> int:
    """Запускает выбранную команду."""
    handlers = {'my': cmd_courses, 'search': cmd_search, 'info': cmd_info, 'plan': cmd_plan}
    return handlers[args.command](args)


def run_menu() -> int:
    """Меню: спрашивает команду и её параметры, пока не выбран выход."""
    while True:
        say(MENU_TEXT)
        choice = input('Выберите пункт: ').strip()
        if choice == '0':
            return EXIT_OK
        arguments = read_menu_arguments(choice)
        if arguments is None:
            say_error('Неверный пункт или значение')
            continue
        backup_cli.run_safely(build_parser().parse_args(arguments), run_command)


def read_menu_arguments(choice: str) -> list[str] | None:
    """Аргументы команды для пункта меню; None — неверный пункт или значение."""
    if choice == '1':
        return ['my']
    if choice == '2':
        query = input('Что искать: ').strip()
        # «--» нужно, чтобы запрос с дефиса не считался опцией
        return ['search', '--', query] if query else None
    if choice in ('3', '4'):
        course_id = input('ID курса: ').strip()
        command = 'info' if choice == '3' else 'plan'
        return [command, '--course-id', course_id] if course_id.isdecimal() else None
    return None


def main(argv: list[str] | None = None) -> int:
    """Точка входа обозревателя."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not backup_cli.prepare_run():
        return EXIT_USAGE
    if args.command:
        return backup_cli.run_safely(args, run_command)
    if not is_interactive():
        parser.print_help()
        return EXIT_USAGE
    try:
        return run_menu()
    except (EOFError, KeyboardInterrupt):
        say()
        return backup_cli.EXIT_INTERRUPTED


if __name__ == '__main__':
    sys.exit(main())
