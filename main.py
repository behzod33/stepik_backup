"""Stepik Backup Manager — command line interface."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import shutil
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from api_client import ApiError, NotAuthorizedError, StepikClient
from auth import GRANT_CHOICES, AuthError, StepikAuth
from backup_manager import FORMATS, BackupManager, BackupOptions
from config import ConfigError, Settings, load_settings, parse_video_quality
from core.course_service import SCOPES, CourseService
from core.git_guard import tracked_data_files, unignored_data_dirs
from core.sync_service import SyncService, find_local_courses
from exporters.catalog import SORT_KEYS, apply_local, build_catalog, refresh_local_catalog, write_catalog
from storage.manifest import SyncReport
from utils import atomic_write_json, read_json, setup_logging
from web.store import Store, backup_database, export_progress, import_progress

logger = logging.getLogger("stepik_backup")


def _video_quality_arg(value: str) -> int | str:
    try:
        return parse_video_quality(value)
    except ConfigError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_backup_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--format", dest="fmt", choices=FORMATS, default="both", help="Что сохранять (по умолчанию both)")
    parser.add_argument("--force", action="store_true", help="Перекачать и перезаписать всё, игнорируя манифест")
    parser.add_argument("--retry-unavailable", action="store_true", help="Повторить файлы со статусом unavailable")
    parser.add_argument("--no-media", action="store_true", help="Без изображений, вложений и видео")
    video = parser.add_mutually_exclusive_group()
    video.add_argument("--no-video", action="store_true", help="Не скачивать видео")
    video.add_argument("--video-only", action="store_true", help="Скачивать только видео (и превью)")
    parser.add_argument(
        "--video-quality",
        type=_video_quality_arg,
        default=None,
        metavar="{360|540|720|1080|best|worst|N}",
        help="Качество видео: ближайшее не выше заданного; best/worst. По умолчанию VIDEO_QUALITY из .env или 720",
    )
    parser.add_argument("--submissions", action="store_true", help="Сохранить мои попытки и решения (только чтение)")
    parser.add_argument("--dry-run", action="store_true", help="Показать, что будет скачано, и оценку объёма, без загрузки")


def build_parser() -> argparse.ArgumentParser:
    """Argument parser with all subcommands."""
    parser = argparse.ArgumentParser(prog="main.py", description="Резервное копирование курсов Stepik и локальный учебный сайт")
    parser.add_argument("-v", "--verbose", action="store_true", help="Подробный вывод")
    sub = parser.add_subparsers(dest="command", required=True)

    auth = sub.add_parser("auth", help="Авторизация OAuth2")
    auth.add_argument("--no-browser", action="store_true", help="Не открывать браузер автоматически")
    auth.add_argument("--grant", choices=GRANT_CHOICES, default="auto", help="Тип grant (auto — по настройкам приложения)")

    courses = sub.add_parser("courses", help="Список доступных курсов")
    courses.add_argument("--scope", choices=SCOPES, default="all", help="enrolled / teaching / all")
    courses.add_argument("--json", action="store_true", help="Вывод в JSON")
    courses.add_argument("--sort", choices=("id", "title", "lessons", "updated"), default=None)
    courses.add_argument("--desc", action="store_true")

    for name, help_text in (("catalog", "Каталог всех курсов → COURSES.md, COURSES.html, catalog.json"), ("check", "То же, что catalog (проверка доступа включена)")):
        cat = sub.add_parser(name, help=help_text)
        cat.add_argument("--scope", choices=SCOPES, default="all")
        cat.add_argument("--sort", choices=SORT_KEYS, default="title", help="Поле сортировки таблицы")
        cat.add_argument("--desc", action="store_true", help="По убыванию")
        cat.add_argument("--no-access-check", action="store_true", help="Без проверки доступа (быстрее)")

    info = sub.add_parser("info", help="Информация о курсе")
    info.add_argument("--course-id", type=int, action="append", required=True)

    backup = sub.add_parser("backup", help="Резервная копия курса(ов); для скачанного курса — синхронизация")
    backup.add_argument("--course-id", type=int, action="append", required=True, help="Можно указать несколько раз")
    _add_backup_flags(backup)

    backup_all = sub.add_parser("backup-all", help="Резервная копия всех курсов (актуальные пропускаются)")
    backup_all.add_argument("--scope", choices=SCOPES, default="all", help="enrolled / teaching / all")
    _add_backup_flags(backup_all)

    sync = sub.add_parser("sync", help="Синхронизация ранее скачанных курсов")
    sync.add_argument("--course-id", type=int, action="append", default=None)
    _add_backup_flags(sync)

    sub.add_parser("status", help="Статус локальных копий")

    verify = sub.add_parser("verify", help="Проверка целостности (наличие, размер, SHA-256)")
    verify.add_argument("--course-id", type=int, action="append", default=None)
    verify.add_argument("--fix", action="store_true", help="Перекачать только проблемные файлы")
    verify.add_argument("--rebuild-manifest", action="store_true", help="Восстановить manifest.json по файлам на диске")

    serve = sub.add_parser("serve", help="Локальный учебный сайт")
    serve.add_argument("--host", default="127.0.0.1", help="По умолчанию только этот компьютер; 0.0.0.0 — доступ из сети")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--dev", action="store_true", help="Включить Swagger UI (/docs) — грузит JS с CDN")

    export_p = sub.add_parser("export-progress", help="Экспорт прогресса и заметок сайта в JSON")
    export_p.add_argument("--out", default=None, help="Файл (по умолчанию backups/progress_<время>.json)")
    import_p = sub.add_parser("import-progress", help="Импорт прогресса и заметок (объединение, побеждает более новая запись)")
    import_p.add_argument("file")
    return parser


def _auth(settings: Settings) -> StepikAuth:
    auth = StepikAuth(settings)
    if not auth.has_token():
        raise AuthError("Вы не авторизованы. Выполните: python main.py auth")
    return auth


def _client(settings: Settings) -> StepikClient:
    auth = _auth(settings)
    return StepikClient(settings, token_provider=lambda force: auth.get_access_token(force_refresh=force))


def _options(args: argparse.Namespace, settings: Settings) -> BackupOptions:
    return BackupOptions(
        fmt=args.fmt,
        force=args.force,
        media=not args.no_media,
        submissions=args.submissions,
        video=not args.no_video,
        video_only=args.video_only,
        video_quality=args.video_quality if args.video_quality is not None else settings.video_quality,
        retry_unavailable=args.retry_unavailable,
        dry_run=args.dry_run,
    )


def _print_report(title: str, report: SyncReport) -> None:
    s = report.summary()
    if s["course_skipped"]:
        print(f"{title}: курс актуален, пропущен")
        return
    print(
        f"{title}: скачано файлов {s['files_downloaded']} ({s['mb_downloaded']} МБ: изображений {s['images']}, "
        f"вложений {s['attachments']}, видео {s['videos']}) | шагов изменено {s['steps_changed']}, записано {s['steps']} | "
        f"файлы: добавлено {s['added']}, обновлено {s['updated']}, пропущено {s['skipped']} | "
        f"ошибок {s['failed']}, недоступно {s['unavailable']}, внешних ссылок {s['external_links']}"
        + (f", исчезло из API {s['removed_upstream']}" if s["removed_upstream"] else "")
    )
    for item in report.unavailable[:10]:
        print(f"   недоступно: {item}")
    if len(report.unavailable) > 10:
        print(f"   … ещё {len(report.unavailable) - 10} (см. отчёт)")
    for item in report.failed[:10]:
        print(f"   ошибка: {item}")
    if report.unknown_types:
        print(f"   неизвестные типы шагов: {', '.join(report.unknown_types)}")


def _gb(n: float) -> str:
    return f"{n / 1024**3:.2f} ГБ" if n >= 1024**3 else f"{n / 1024**2:.0f} МБ"


def _print_dry_run(reports: dict[int, SyncReport], settings: Settings) -> None:
    rows = [r.dry_run for r in reports.values() if r.dry_run]
    if not rows:
        return
    print("\nОценка (dry-run, ничего не скачано):")
    print(f"{'ID':>8}  {'уроков':>6} {'шагов':>6} {'нов/изм':>7} {'файлов':>6} {'видео':>5} {'видео, ч':>8} {'объём видео':>11}  курс")
    for r in rows:
        print(
            f"{r['course_id']:>8}  {r['lessons']:>6} {r['steps']:>6} {r['steps_new_or_changed']:>7} {r['files_to_download']:>6} "
            f"{r['videos_to_download']:>5} {r['video_seconds'] / 3600:>8.1f} {_gb(r['video_bytes_estimate']):>11}  {r['title']}"
        )
    total_video = sum(r["video_bytes_estimate"] for r in rows)
    print(
        f"ИТОГО: курсов {len(rows)}, уроков {sum(r['lessons'] for r in rows)}, шагов {sum(r['steps'] for r in rows)}, "
        f"файлов к загрузке {sum(r['files_to_download'] for r in rows)} (изображений {sum(r['images_to_download'] for r in rows)}, "
        f"вложений {sum(r['attachments_to_download'] for r in rows)}, видео {sum(r['videos_to_download'] for r in rows)}, "
        f"{sum(r['video_seconds'] for r in rows) / 3600:.1f} ч)"
    )
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(settings.backup_dir).free
    measured = sum(1 for r in rows if r.get("bitrate_measured"))
    print(
        f"Оценка объёма видео: ≈{_gb(total_video)} (битрейт измерен HEAD-запросами в {measured} из {len(rows)} курсов). "
        f"Свободно на диске: {_gb(free)}"
        + (" — НЕ ХВАТИТ МЕСТА" if total_video > free - settings.min_free_space_mb * 1024 * 1024 else "")
    )


def _save_run_report(settings: Settings, command: str, reports: dict[int, SyncReport]) -> None:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = settings.log_dir / f"report_{command}_{stamp}.json"
    atomic_write_json(path, {str(cid): r.to_dict() for cid, r in reports.items()})
    print(f"Отчёт: {path}")


def _after_changes(settings: Settings) -> None:
    """Refresh COURSES.md (local fields only) and the site search index."""
    try:
        if refresh_local_catalog(settings.backup_dir, settings.catalog_dir):
            print(f"Каталог обновлён: {settings.catalog_dir / 'COURSES.md'}")
    except Exception as exc:  # noqa: BLE001 - non-critical
        logger.warning("Каталог не обновлён: %s", exc)
    try:
        from web.store import Store

        indexed = Store(settings.data_dir / "learning.db").update_index(settings.backup_dir)
        if indexed:
            print(f"Поисковый индекс сайта обновлён: курсов {indexed}")
    except Exception as exc:  # noqa: BLE001 - non-critical
        logger.warning("Индекс сайта не обновлён: %s", exc)


def _run_backups(settings: Settings, args: argparse.Namespace, courses: Sequence[dict[str, Any] | int], command: str, skip_current: bool = False) -> int:
    client = _client(settings)
    manager = BackupManager(settings, client)
    options = _options(args, settings)
    reports: dict[int, SyncReport] = {}
    total = SyncReport()
    exit_code = 0
    progresses: dict[str, Any] = {}
    if skip_current:
        progresses = manager.courses.get_progresses([c.get("progress") for c in courses if isinstance(c, dict)])
    def process(item: dict[str, Any] | int) -> tuple[int, SyncReport, bool]:
        course = item if isinstance(item, dict) else None
        course_id = int(item["id"]) if isinstance(item, dict) else int(item)
        try:
            if course and skip_current and manager.is_course_current(course, options, progresses.get(course.get("progress") or "")):
                return course_id, SyncReport(course_skipped=True), True
            return course_id, manager.backup_course(course_id, options, mode=command, course=course), True
        except NotAuthorizedError:
            raise
        except ApiError as exc:
            print(f"Курс {course_id}: не удалось обработать ({exc})")
            report = SyncReport()
            report.failed.append(f"course:{course_id} ({exc})")
            return course_id, report, False

    if options.dry_run and len(courses) > 1:
        # read-only estimate: a few courses in parallel (shared rate limiter) — API latency dominates
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(process, courses))
    else:
        results = []
        for item in courses:
            results.append(process(item))
            course_id, report, _ = results[-1]
            _print_report(f"Курс {course_id}", report)
    for course_id, report, ok in results:
        reports[course_id] = report
        total.merge(report)
        exit_code = exit_code if ok else 1
    if options.dry_run:
        _print_dry_run(reports, settings)
        return exit_code
    if len(courses) > 1:
        _print_report("ИТОГО", total)
    _save_run_report(settings, command, reports)
    _after_changes(settings)
    return exit_code


def cmd_auth(settings: Settings, args: argparse.Namespace) -> int:
    """Interactive OAuth login."""
    auth = StepikAuth(settings)
    auth.login(open_browser=not args.no_browser, grant=args.grant)
    client = StepikClient(settings, token_provider=lambda force: auth.get_access_token(force_refresh=force))
    user = client.current_user()
    print(f"Успешно: вход выполнен (user id {user['id']}). Токен сохранён в {settings.token_file}")
    return 0


def cmd_courses(settings: Settings, args: argparse.Namespace) -> int:
    """List available courses."""
    courses = CourseService(_client(settings)).list_courses(args.scope)
    if args.sort:
        keys = {
            "id": lambda c: c["id"],
            "title": lambda c: (c.get("title") or "").lower(),
            "lessons": lambda c: c.get("lessons_count") or 0,
            "updated": lambda c: c.get("update_date") or "",
        }
        courses.sort(key=keys[args.sort], reverse=args.desc)
    if args.json:
        print(json.dumps([{k: c.get(k) for k in ("id", "title", "lessons_count", "update_date", "canonical_url", "is_paid", "language")} for c in courses], ensure_ascii=False, indent=2))
        return 0
    print(f"Найдено курсов: {len(courses)} (категория: {args.scope})")
    for c in courses:
        print(f"  {c['id']:>8}  {c.get('title')}  [уроков: {c.get('lessons_count') or '?'}]")
    return 0


def cmd_catalog(settings: Settings, args: argparse.Namespace) -> int:
    """Build the catalog of all courses."""
    service = CourseService(_client(settings))
    print(f"Сбор каталога (категория: {args.scope}{', с проверкой доступа' if not args.no_access_check else ''})…")
    rows = apply_local(build_catalog(service, args.scope, check_access=not args.no_access_check), settings.backup_dir, settings.catalog_dir)
    paths = write_catalog(rows, settings.catalog_dir, args.sort, args.desc)
    downloaded = sum(1 for r in rows if r["backup"]["state"] != "не скачан")
    print(f"Курсов: {len(rows)}, скачано: {downloaded}")
    if not args.no_access_check:
        for status in ("доступен", "частично", "недоступен"):
            print(f"  {status}: {sum(1 for r in rows if (r.get('access') or {}).get('status') == status)}")
    print(f"Каталог: {paths['md']}\nСортируемая таблица: {paths['html']}\nДанные для сайта: {paths['json']}")
    return 0


def cmd_info(settings: Settings, args: argparse.Namespace) -> int:
    """Show course info from the API and the local archive status."""
    service = CourseService(_client(settings))
    local = {c.course_id: c for c in find_local_courses(settings.backup_dir)}
    for course_id in args.course_id:
        course = service.get_course(course_id)
        for key in ("id", "title", "canonical_url", "language", "lessons_count", "update_date", "is_paid", "videos_duration"):
            print(f"{key:>15}: {course.get(key)}")
        print(f"{'sections':>15}: {len(course.get('sections') or [])}")
        lc = local.get(course_id)
        print(f"{'local':>15}: " + (f"{lc.path} (последняя синхронизация {lc.manifest.data.get('last_backup')})" if lc else "нет локальной копии"))
        print()
    return 0


def _git_guard(settings: Settings) -> bool:
    """Refuse to download into a folder that Git would track (course content must stay out of Git)."""
    problems = unignored_data_dirs(settings)
    if problems:
        print("ОСТАНОВЛЕНО: эти папки/файлы внутри репозитория не игнорируются Git, курсы могли бы попасть в коммит:")
        for rel in problems:
            print(f"  {rel}")
        print("Добавьте в .gitignore строки:\n  " + "\n  ".join(problems))
        return False
    return True


def cmd_status(settings: Settings, args: argparse.Namespace) -> int:
    """Show local archive status."""
    tracked = tracked_data_files(settings)
    if tracked:
        print(f"ВНИМАНИЕ: Git отслеживает {len(tracked)} файл(ов) курсов/локального состояния, например: {tracked[0]}")
        print("Исключить из индекса без удаления с диска: git rm -r --cached " + " ".join(sorted({t.split('/')[0] for t in tracked})))
    rows = SyncService(BackupManager(settings, StepikClient(settings))).status()
    if not rows:
        print(f"Локальных копий нет в {settings.backup_dir}")
        return 0
    for r in rows:
        st = r["statuses"]
        print(
            f"{r['course_id']:>8}  {r['title']}\n"
            f"          синхронизация: {r['last_backup'] or '—'}, проверка: {r['last_verified'] or '—'}\n"
            f"          уроков {r['lessons']}, шагов {r['steps']}, изображений {r['images']}, вложений {r['attachments']}, "
            f"видео {r['videos']}, {r['size_mb']} МБ\n"
            f"          файлы: скачано {st['downloaded']}, недокачано {st['partial']}, устарело {st['outdated']}, "
            f"отсутствует {st['missing']}, повреждено {st['corrupted']}, недоступно {st['unavailable']}, "
            f"исчезло из API {st['removed_upstream']}\n          {r['path']}"
        )
    return 0


def cmd_verify(settings: Settings, args: argparse.Namespace) -> int:
    """Verify file hashes; optionally fix or rebuild manifests."""
    needs_api = args.fix
    client = _client(settings) if needs_api else StepikClient(settings)
    service = SyncService(BackupManager(settings, client))
    if args.rebuild_manifest:
        for course_id, n in service.rebuild_manifests(args.course_id).items():
            print(f"Курс {course_id}: манифест восстановлен по файлам на диске ({n} файлов; старый — manifest.json.bak)")
    results = service.verify(args.course_id, fix=args.fix)
    if not results:
        print("Нечего проверять — локальных копий нет")
        return 0
    bad = 0
    for course_id, res in results.items():
        print(
            f"Курс {course_id}: OK {len(res['ok'])}, отсутствует {len(res['missing'])}, повреждено {len(res['corrupted'])}, "
            f"недокачано {len(res['partial'])}, недоступно {len(res['unavailable'])}"
        )
        for key, label in (("missing", "отсутствует"), ("corrupted", "повреждён"), ("partial", "недокачан")):
            for rel in res[key][:20]:
                print(f"   {label}: {rel}")
        if "fixed" in res:
            print(f"   исправлено: {len(res['fixed'])}, не удалось: {len(res['fix_failed'])}")
            for rel in res["fix_failed"][:20]:
                print(f"   не исправлено: {rel}")
            bad += len(res["fix_failed"])
        else:
            bad += len(res["missing"]) + len(res["corrupted"]) + len(res["partial"])
    if bad and not args.fix:
        print("Исправить: python main.py verify --fix")
    return 1 if bad else 0


def cmd_serve(settings: Settings, args: argparse.Namespace) -> int:
    """Run the local learning site."""
    import uvicorn

    from web.app import create_app

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"ВНИМАНИЕ: сайт будет доступен всем устройствам вашей сети ({args.host}:{args.port}). "
            "Авторизации нет — используйте только в доверенной домашней сети."
        )
    copy = backup_database(settings.data_dir / "learning.db", settings.backups_dir)
    if copy:
        print(f"Копия базы сайта: {copy} (хранятся последние 10)")
    if args.dev:
        print("Режим разработки: Swagger UI на /docs (загружает JS/CSS с CDN).")
    print(f"Сайт: http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}/  (Ctrl+C — остановить)")
    uvicorn.run(create_app(settings, dev=args.dev), host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_export_progress(settings: Settings, args: argparse.Namespace) -> int:
    """Export site progress, notes and positions to JSON."""
    out = Path(args.out) if args.out else settings.backups_dir / f"progress_{time.strftime('%Y%m%d_%H%M%S')}.json"
    data = export_progress(Store(settings.data_dir / "learning.db"))
    atomic_write_json(out, data)
    print(f"Экспортировано: шагов {len(data['progress'])}, заметок {len(data['notes'])}, позиций видео {len(data['video_positions'])} → {out}")
    return 0


def cmd_import_progress(settings: Settings, args: argparse.Namespace) -> int:
    """Merge an exported progress file into the site database."""
    data = read_json(Path(args.file), default=None)
    if not isinstance(data, dict):
        raise ConfigError(f"Не удалось прочитать JSON: {args.file}")
    counts = import_progress(Store(settings.data_dir / "learning.db"), data)
    print("Импортировано (новые или более свежие записи): " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. ``sync`` without a terminal (cron / Task Scheduler) writes only to the log."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    if args.command == "sync" and not sys.stdout.isatty():
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = _main(args)
        logging.getLogger("stepik_backup.sync").info("Результат sync (без терминала), код %s:\n%s", code, buffer.getvalue().strip())
        return code
    return _main(args)


def _main(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
        setup_logging(settings.log_dir, settings.log_level, verbose=args.verbose)
        logger.info("Команда: %s", args.command)
        if args.command == "auth":
            return cmd_auth(settings, args)
        if args.command == "courses":
            return cmd_courses(settings, args)
        if args.command in ("catalog", "check"):
            return cmd_catalog(settings, args)
        if args.command in ("backup", "backup-all", "sync") and not getattr(args, "dry_run", False) and not _git_guard(settings):
            return 2
        if args.command == "backup":
            return _run_backups(settings, args, list(dict.fromkeys(args.course_id)), "backup")
        if args.command == "backup-all":
            courses = CourseService(_client(settings)).list_courses(args.scope)
            print(f"Курсов: {len(courses)} (категория: {args.scope})")
            return _run_backups(settings, args, courses, "backup-all", skip_current=True)
        if args.command == "sync":
            ids = [c.course_id for c in find_local_courses(settings.backup_dir)]
            if args.course_id:
                ids = [i for i in ids if i in args.course_id]
            if not ids:
                print("Нет ранее сохранённых курсов. Используйте backup или backup-all.")
                return 0
            return _run_backups(settings, args, ids, "sync")
        if args.command == "status":
            return cmd_status(settings, args)
        if args.command == "verify":
            return cmd_verify(settings, args)
        if args.command == "info":
            return cmd_info(settings, args)
        if args.command == "serve":
            return cmd_serve(settings, args)
        if args.command == "export-progress":
            return cmd_export_progress(settings, args)
        if args.command == "import-progress":
            return cmd_import_progress(settings, args)
    except (ConfigError, AuthError, NotAuthorizedError) as exc:
        logger.error("Ошибка (%s): %s", args.command, exc)
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    except ApiError as exc:
        logger.error("Ошибка API (%s): %s", args.command, exc)
        print(f"Ошибка API: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nПрервано. Скачанные файлы и манифест сохранены; недокачанные (*.part) будут докачаны при следующем запуске.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
