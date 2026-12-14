"""Реализация команд CLI (раздел 13 ТЗ). Каждая функция возвращает код выхода из раздела 13.4."""

import argparse
import logging
import shutil
from pathlib import Path
from typing import Any

import uvicorn

import config
from api_client import ApiClient, ApiError
from auth import login, make_token_source
from core.archive_writer import find_course_dir
from core.course_service import fetch_available_courses, fetch_progresses
from core.git_guard import find_tracked_paths, find_unignored_paths
from core.options import BackupOptions
from core.plan_service import save_course_plan
from core.structure_service import DataError, fetch_course
from core.sync_service import (
    CoursePlan,
    build_course_report,
    execute_plan,
    files_to_download,
    is_course_up_to_date,
    prepare_course,
)
from core.verify_service import fix_course, rebuild_manifest, verify_course
from exporters.catalog import (
    apply_local_state,
    build_catalog_rows,
    build_row,
    refresh_catalog_locally,
    sort_rows,
    write_catalog,
)
from exporters.course_groups import GROUP_TITLES, split_by_group
from reports import add_course_result, add_error, finish_report, new_run_report, print_backup_summary, print_course_line
from storage.manifest import count_file_statuses, is_plan_only_dir, load_manifest, save_manifest
from utils import make_stamp, read_json, say
from web.app import create_app
from web.authoring import OWN_COURSES_FOLDER
from web.course_import import create_imported_course, has_course_with_title, read_course_folder
from web.db import backup_database
from web.own_backup import backup_own_courses

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_PARTIAL = 1
EXIT_USAGE = 2
EXIT_DISK = 4
EXIT_CONFIRM = 5
BYTES_PER_GB = 1024**3
BYTES_PER_MB = 1024**2
MAX_LISTED_PROBLEMS = 20


def make_client() -> ApiClient:
    """Клиент API с токеном из TOKEN_FILE."""
    return ApiClient(make_token_source(config.TOKEN_FILE))


def cmd_auth(args: argparse.Namespace) -> int:
    """Авторизация: автоопределение grant или выбранный явно."""
    token = login(config.TOKEN_FILE, args.grant)
    say(f'Токен получен (grant: {token["grant_type"]}) и сохранён в {config.TOKEN_FILE.name}')
    return EXIT_OK


def cmd_courses(args: argparse.Namespace) -> int:
    """Курсы в консоли по группам: ID, категория, прогресс, статус копии, название; --sort задаёт порядок в группе."""
    client = make_client()
    infos = fetch_available_courses(client, args.scope)
    progresses = fetch_progresses(client, [str(info.course.get('progress') or '') for info in infos])
    rows = []
    for info in infos:
        row = build_row(info, progresses.get(str(info.course.get('progress') or ''), {}), {})
        apply_local_state(row, config.COURSES_DIR, config.CATALOG_DIR)
        rows.append(row)
    say(f'Курсов: {len(rows)} (категория: {args.scope})')
    for group, group_rows in split_by_group(sort_rows(rows, args.sort, args.desc)):
        say(f'\n{GROUP_TITLES[group]} ({len(group_rows)})')
        for row in group_rows:
            say(
                f'{row["id"]:>8}  {row["category"]:<9} {row["progress"]["percent"]:>3}%  {row["backup_status"]:<10} '
                f'{row["title"]}'
            )
    return EXIT_OK


def cmd_catalog(args: argparse.Namespace) -> int:
    """COURSES.md, catalog.json, COURSES.html по всем курсам выбранной категории."""
    report = new_run_report('catalog', {'scope': args.scope, 'sort': args.sort, 'descending': args.desc})
    rows = build_catalog_rows(make_client(), args.scope, config.COURSES_DIR, config.CATALOG_DIR)
    for path in write_catalog(rows, config.CATALOG_DIR, args.sort, args.desc):
        say(f'Создан: {path.name}')
    by_access: dict[str, int] = {}
    for row in rows:
        by_access[str(row['access'])] = by_access.get(str(row['access']), 0) + 1
    say(f'Курсов: {len(rows)}; доступ: {by_access}')
    finish_report(report, EXIT_OK, config.LOGS_DIR)
    return EXIT_OK


def cmd_info(args: argparse.Namespace) -> int:
    """Данные курса из API и состояние локальной копии."""
    client = make_client()
    for course_id in args.course_id:
        course = fetch_course(client, course_id)
        say(f'{course.get("id")}: {course.get("title")}')
        say(
            f'  Stepik: https://stepik.org/course/{course.get("id")}, уроков {course.get("lessons_count")}, '
            f'обновлён {course.get("update_date")}'
        )
        course_dir = find_course_dir(config.COURSES_DIR, course_id)
        manifest = load_manifest(course_dir) if course_dir else None
        if course_dir is None or manifest is None:
            say('  Локальной копии нет')
            continue
        size = sum(path.stat().st_size for path in course_dir.rglob('*') if path.is_file())
        say(f'  Копия: {course_dir.name}, {size / BYTES_PER_MB:.1f} МБ, синхронизация {manifest.get("last_sync")}')
        say(f'  Файлы по статусам: {count_file_statuses(manifest, course_dir)}')
    return EXIT_OK


def cmd_backup(args: argparse.Namespace, command: str, options: BackupOptions) -> int:
    """backup, backup-all и sync: план → проверка объёма → выполнение → отчёт."""
    if not args.dry_run and not check_writable_dirs_ignored():
        return EXIT_USAGE
    client = make_client()
    report = new_run_report(command, {**options.manifest_options, 'dry_run': args.dry_run})
    targets = select_target_courses(client, args, command)
    plans = plan_courses(client, targets, options, report)
    if args.dry_run:
        print_dry_run(plans)
        finish_report(report, EXIT_OK, config.LOGS_DIR)
        return EXIT_OK
    volume_code = check_volume(plans, args.yes)
    if volume_code != EXIT_OK:
        finish_report(report, volume_code, config.LOGS_DIR)
        return volume_code
    user_id = client.get_current_user_id() if options.submissions else None
    for plan in plans:
        run_plan(client, plan, options, user_id, report)
    exit_code = EXIT_PARTIAL if report['errors'] else EXIT_OK
    path = finish_report(report, exit_code, config.LOGS_DIR)
    print_backup_summary(report)
    say(f'Отчёт: {path}')
    if refresh_catalog_locally(config.CATALOG_DIR, config.COURSES_DIR):
        say('Каталог обновлён: COURSES.md, COURSES.html, catalog.json')
    return exit_code


def cmd_backup_plan(args: argparse.Namespace) -> int:
    """backup --plan-only: модули и названия уроков без содержимого; ошибка курса не останавливает остальные."""
    if not args.dry_run and not check_writable_dirs_ignored():
        return EXIT_USAGE
    client = make_client()
    report = new_run_report('backup', {'plan_only': True, 'dry_run': args.dry_run})
    for course_id in dict.fromkeys(args.course_id):
        try:
            result = save_course_plan(client, course_id, config.COURSES_DIR, args.dry_run)
        except (ApiError, DataError, OSError) as error:
            logger.exception('План курса %s не сохранён', course_id)
            add_error(report, course_id, 'course', str(error))
            say(f'Курс {course_id}: ошибка — {error}. Курс пропущен.')
            continue
        if result.outline is None:
            report['courses'].append({'course_id': course_id, 'plan_saved': False})
            say(f'Курс {course_id}: уже есть копия {result.course_dir.name}, план в ней. Ничего не изменено.')
            continue
        structure = result.outline.structure
        counts = {
            'sections': len(structure.sections),
            'lessons': len(structure.lessons),
            'open_lessons': len(result.outline.open_lessons),
            'missing_lessons': len(structure.missing_lesson_ids),
        }
        title = structure.course.get('title')
        report['courses'].append({'course_id': course_id, 'title': title, 'plan_saved': not args.dry_run, **counts})
        state = 'план не записан (--dry-run)' if args.dry_run else f'план сохранён в {result.course_dir.name}'
        say(
            f'Курс {course_id}: {title} — {state}; модулей {counts["sections"]}, уроков {counts["lessons"]}, '
            f'открытых {counts["open_lessons"]}, API не вернул уроков: {counts["missing_lessons"]}'
        )
    exit_code = EXIT_PARTIAL if report['errors'] else EXIT_OK
    say(f'Отчёт: {finish_report(report, exit_code, config.LOGS_DIR)}')
    return exit_code


def select_target_courses(
    client: ApiClient, args: argparse.Namespace, command: str
) -> list[tuple[int, dict[str, Any] | None]]:
    """Курсы для обработки: из --course-id, все доступные (backup-all) или все загруженные (sync)."""
    if command == 'backup':
        return [(course_id, None) for course_id in dict.fromkeys(args.course_id)]
    if command == 'backup-all':
        return [(int(info.course['id']), info.course) for info in fetch_available_courses(client, args.scope)]
    local_ids = []
    for course_json in sorted(config.COURSES_DIR.glob('*/course.json')):
        course = read_json(course_json, default={}) or {}
        if course.get('id') and '.bak' not in course_json.parent.name:
            local_ids.append(int(course['id']))
    if args.course_id:
        local_ids = [course_id for course_id in local_ids if course_id in args.course_id]
    return [(course_id, None) for course_id in local_ids]


def plan_courses(
    client: ApiClient,
    targets: list[tuple[int, dict[str, Any] | None]],
    options: BackupOptions,
    report: dict[str, Any],
) -> list[CoursePlan]:
    """План каждого курса; актуальные (backup-all, раздел 10.7) пропускаются, ошибки идут в отчёт."""
    plans = []
    for course_id, course in targets:
        is_up_to_date = course is not None and is_course_up_to_date(course, config.COURSES_DIR, options)
        if is_up_to_date:
            skipped = {'course_id': course_id, 'title': (course or {}).get('title'), 'skipped_up_to_date': True}
            report['courses'].append(skipped)
            say(f'Курс {course_id} актуален, пропущен')
            continue
        say(f'Курс {course_id}: получение структуры и шагов…')
        try:
            plans.append(prepare_course(client, course_id, options, config.COURSES_DIR))
        except (ApiError, DataError) as error:
            logger.exception('План курса %s не построен', course_id)
            add_error(report, course_id, 'course', str(error))
            say(f'Курс {course_id}: ошибка — {error}. Курс пропущен.')
    return plans


def check_volume(plans: list[CoursePlan], is_confirmed: bool) -> int:
    """Свободное место (код 4) и порог подтверждения объёма S3 (код 5)."""
    total_bytes = sum(plan.estimate.total_bytes for plan in plans)
    config.COURSES_DIR.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(config.COURSES_DIR).free
    reserve_bytes = config.DISK_RESERVE_GB * BYTES_PER_GB
    if free_bytes - total_bytes < reserve_bytes:
        say(
            f'Недостаточно места: нужно {total_bytes / BYTES_PER_GB:.2f} ГБ, свободно '
            f'{free_bytes / BYTES_PER_GB:.2f} ГБ, '
            f'должно остаться {config.DISK_RESERVE_GB} ГБ. Загрузка не начата.',
        )
        return EXIT_DISK
    is_large = total_bytes > config.CONFIRM_DOWNLOAD_GB * BYTES_PER_GB
    if is_large and not is_confirmed:
        say(
            f'Объём загрузки {total_bytes / BYTES_PER_GB:.2f} ГБ больше порога {config.CONFIRM_DOWNLOAD_GB} ГБ. '
            'Проверьте оценку (--dry-run) и запустите снова с --yes, понизьте --video-quality или выберите курсы.',
        )
        return EXIT_CONFIRM
    return EXIT_OK


def run_plan(
    client: ApiClient, plan: CoursePlan, options: BackupOptions, user_id: int | None, report: dict[str, Any]
) -> None:
    """Выполняет план курса; ошибка курса записывается в отчёт и не останавливает остальные."""
    course_id = plan.course.get('id')
    try:
        course_report = execute_plan(client, plan, options, user_id)
    except (ApiError, DataError, OSError) as error:
        logger.exception('Курс %s не сохранён полностью', course_id)
        add_error(report, course_id, 'course', str(error))
        course_report = build_course_report(plan, None)
    add_course_result(report, course_report, plan.issues)
    print_course_line(course_report)


def print_dry_run(plans: list[CoursePlan]) -> None:
    """Таблица оценки: что будет загружено и объём (видео отдельно)."""
    say('Оценка (--dry-run, ничего не загружено и не записано):')
    total = 0
    for plan in plans:
        tasks = files_to_download(plan)
        videos = [task for task in tasks if task.kind == 'video']
        changed = sum(1 for change in plan.step_changes.values() if change != 'unchanged')
        mark = ' (часть — оценка по битрейту)' if plan.estimate.estimated_bytes else ''
        say(
            f'{plan.course.get("id"):>8}  шагов {len(plan.steps):>5} (новых/изменённых {changed:>5}), файлов '
            f'{len(tasks):>5}, '
            f'видео {len(videos):>4}, объём {plan.estimate.total_bytes / BYTES_PER_GB:7.2f} ГБ{mark}  '
            f'{plan.course.get("title")}',
        )
        total += plan.estimate.total_bytes
    free_bytes = shutil.disk_usage(config.COURSES_DIR if config.COURSES_DIR.exists() else config.PROJECT_ROOT).free
    say(
        f'Итого: {total / BYTES_PER_GB:.2f} ГБ; свободно {free_bytes / BYTES_PER_GB:.2f} ГБ; порог подтверждения '
        f'{config.CONFIRM_DOWNLOAD_GB} ГБ'
    )


def check_writable_dirs_ignored() -> bool:
    """Папки, куда пишет программа, игнорируются Git (раздел 16.3, п. 1); иначе — сообщение и код 2."""
    paths = [config.COURSES_DIR, config.DATA_DIR, config.LOGS_DIR, config.BACKUPS_DIR]
    problems = find_unignored_paths(config.PROJECT_ROOT, paths)
    if not problems:
        return True
    say('Эти папки внутри репозитория не игнорируются Git — материалы курсов могли бы попасть в коммит:')
    for relative in problems:
        say(f'  {relative}')
    say('Добавьте в .gitignore строки: ' + ', '.join(f'{relative}/' for relative in problems))
    return False


def cmd_status(args: argparse.Namespace) -> int:
    """Состояние локальных копий и проверка Git."""
    tracked = find_tracked_paths(config.PROJECT_ROOT, _catalog_and_data_paths())
    if tracked:
        say(f'ВНИМАНИЕ: Git отслеживает {len(tracked)} файл(ов) курсов или локального состояния, например {tracked[0]}')
        say('Убрать из индекса без удаления с диска: git rm -r --cached <путь>')
    for course_dir in find_course_folders(args.course_id):
        if is_plan_only_dir(course_dir):
            say(f'{course_dir.name}: сохранён только план (backup --plan-only)')
            continue
        manifest = load_manifest(course_dir)
        if manifest is None:
            say(f'{course_dir.name}: манифест отсутствует или повреждён (python main.py verify --rebuild-manifest)')
            continue
        size = sum(path.stat().st_size for path in course_dir.rglob('*') if path.is_file())
        counts = count_file_statuses(manifest, course_dir)
        say(
            f'{course_dir.name}: {size / BYTES_PER_MB:.1f} МБ, синхронизация {manifest.get("last_sync")}, проверка '
            f'{manifest.get("last_verify")}'
        )
        say(f'  файлы: {counts}')
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    """Проверка файлов (наличие, размер, SHA-256); --rebuild-manifest, --fix."""
    report = new_run_report('verify', {'fix': args.fix, 'rebuild_manifest': args.rebuild_manifest})
    client = make_client() if args.fix else None
    problems = 0
    for course_dir in find_local_course_dirs(args.course_id):
        course_id = int(course_dir.name.split('_', 1)[0])
        if args.rebuild_manifest:
            _rebuild_with_backup(course_dir, course_id)
        result = verify_course(course_dir)
        has_problems = bool(result['missing'] or result['corrupted'] or result['partial'])
        if client is not None and has_problems:
            summary = fix_course(client, course_dir)
            say(f'{course_dir.name}: перезагружено {summary.downloaded}, ошибок {summary.errors}')
            result = verify_course(course_dir)
        bad = len(result['missing']) + len(result['corrupted']) + len(result['partial'])
        problems += bad
        say(
            f'{course_dir.name}: OK {len(result["ok"])}, отсутствует {len(result["missing"])}, повреждено '
            f'{len(result["corrupted"])}, недокачано {len(result["partial"])}'
        )
        report['courses'].append({'course_id': course_id, 'verify': {key: len(value) for key, value in result.items()}})
    exit_code = EXIT_PARTIAL if problems else EXIT_OK
    finish_report(report, exit_code, config.LOGS_DIR)
    return exit_code


def cmd_import_course(args: argparse.Namespace) -> int:
    """import-course: свой курс из папки с файлами, без запросов к Stepik."""
    if not args.dry_run and not check_writable_dirs_ignored():
        return EXIT_USAGE
    own_courses_dir = config.DATA_DIR / OWN_COURSES_FOLDER
    try:
        source = read_course_folder(Path(args.folder), args.title)
    except ValueError as error:
        say(str(error))
        return EXIT_USAGE
    say(f'Курс «{source.title}»')
    for title, lessons in source.sections:
        say(f'  {title}: уроков {len(lessons)}')
        for lesson in lessons:
            say(f'    {lesson.title} (шагов {len(lesson.steps)})')
    if has_course_with_title(own_courses_dir, source.title):
        say('Свой курс с таким названием уже есть. Задайте другое название: --title "..."')
        return EXIT_USAGE
    if not args.dry_run:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        reserve_bytes = config.DISK_RESERVE_GB * BYTES_PER_GB
        if shutil.disk_usage(config.DATA_DIR).free - source.media_bytes < reserve_bytes:
            say(f'Недостаточно места для файлов курса: нужно {source.media_bytes / BYTES_PER_GB:.2f} ГБ')
            return EXIT_DISK
        course_id = create_imported_course(source, own_courses_dir)
        say(f'Курс создан. Запустите python main.py serve и откройте /course/{course_id}')
    if source.problems:
        say(f'Не перенесено: {len(source.problems)}')
        for problem in source.problems[:MAX_LISTED_PROBLEMS]:
            say(f'  {problem}')
        return EXIT_PARTIAL
    return EXIT_OK


def cmd_serve(args: argparse.Namespace) -> int:
    """Локальный сайт: копии learning.db и своих курсов, запуск uvicorn."""
    copy = backup_database(config.DATA_DIR / 'learning.db', config.BACKUPS_DIR, config.DB_BACKUPS_KEEP)
    if copy:
        say(f'Копия базы сайта: {copy.name}')
    _backup_own_courses()
    if args.host not in ('127.0.0.1', 'localhost', '::1'):
        say('ВНИМАНИЕ: сайт доступен всем устройствам в сети; авторизации нет.')
    app = create_app(
        config.COURSES_DIR,
        config.DATA_DIR,
        config.CATALOG_DIR,
        dev=args.dev,
        backups_dir=config.BACKUPS_DIR,
    )
    shown_host = '127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host
    say(f'Сайт: http://{shown_host}:{args.port}/ (Ctrl+C — остановить)')
    uvicorn.run(app, host=args.host, port=args.port, log_level='warning')
    return EXIT_OK


def find_local_course_dirs(course_ids: list[int] | None) -> list[Path]:
    """Папки загруженных курсов (все или с указанными ID); папки, где есть только план, пропускаются."""
    return [path for path in find_course_folders(course_ids) if not is_plan_only_dir(path)]


def find_course_folders(course_ids: list[int] | None) -> list[Path]:
    """Папки курсов в архиве, включая те, где есть только план."""
    if not config.COURSES_DIR.is_dir():
        return []
    result = []
    for path in sorted(config.COURSES_DIR.iterdir()):
        id_text = path.name.split('_', 1)[0]
        is_course = path.is_dir() and '.bak' not in path.name and id_text.isdigit()
        is_selected = is_course and (not course_ids or int(id_text) in course_ids)
        if is_selected:
            result.append(path)
    return result


def _backup_own_courses() -> None:
    """Копия своих курсов; если она не удалась, сайт всё равно запускается."""
    try:
        archive = backup_own_courses(config.DATA_DIR / OWN_COURSES_FOLDER, config.BACKUPS_DIR, config.DB_BACKUPS_KEEP)
    except OSError as error:
        logger.warning('Копия своих курсов не создана: %s', error)
        say('ВНИМАНИЕ: копия своих курсов не создана, подробности — в логе.')
        return
    if archive:
        say(f'Копия своих курсов: {archive.name}')


def _rebuild_with_backup(course_dir: Path, course_id: int) -> None:
    manifest_path = course_dir / 'manifest.json'
    if manifest_path.is_file():
        manifest_path.replace(course_dir / f'manifest.json.broken-{make_stamp()}')
    rebuilt = rebuild_manifest(course_dir, course_id)
    save_manifest(course_dir, rebuilt)
    say(
        f'{course_dir.name}: манифест восстановлен по файлам ({len(rebuilt["files"])} медиафайлов, '
        f'{len(rebuilt["steps"])} шагов)'
    )


def _catalog_and_data_paths() -> list[Path]:
    catalog_files = [config.CATALOG_DIR / name for name in ('COURSES.md', 'COURSES.html', 'catalog.json')]
    return [config.COURSES_DIR, config.DATA_DIR, config.LOGS_DIR, config.BACKUPS_DIR, *catalog_files]
