"""Catalog of all available courses: COURSES.md, COURSES.html (sortable) and catalog.json."""

from __future__ import annotations

import html
import logging
import time
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from core.access_service import STATUS_ICON, STATUS_NONE, STATUS_ORDER, AccessService
from core.course_service import CourseService
from core.sync_service import dir_size, find_local_courses
from utils import atomic_write_json, atomic_write_text, read_json, rel_posix

logger = logging.getLogger(__name__)

STATE_NONE, STATE_OK, STATE_SYNC = "не скачан", "скачан", "требует синхронизации"
STATE_ORDER = {STATE_OK: 0, STATE_SYNC: 1, STATE_NONE: 2}
SORT_KEYS = ("title", "id", "access", "progress", "lessons", "steps", "updated", "backup", "size", "authors")
PROBLEM_STATUSES = ("partial", "outdated", "missing", "corrupted")


def _plain(text: str | None, limit: int = 200) -> str:
    if not text:
        return ""
    plain = " ".join(BeautifulSoup(text, "html.parser").get_text(" ").split())
    return plain if len(plain) <= limit else plain[: limit - 1].rstrip() + "…"


def build_catalog(service: CourseService, scope: str = "all", check_access: bool = True, verbose: bool = True) -> list[dict[str, Any]]:
    """Collect API data for every course in the scope (read-only)."""
    user_courses = service.user_courses() if scope in ("enrolled", "all") else {}
    teaching: set[int] = set()
    if scope in ("teaching", "all"):
        try:
            teaching = set(service.teaching_course_ids())
        except Exception as exc:  # noqa: BLE001 - category is informational
            logger.warning("Курсы преподавателя не получены: %s", exc)
    courses = service.list_courses(scope)
    progresses = service.get_progresses([c.get("progress") for c in courses])
    authors = service.get_users(sorted({a for c in courses for a in (c.get("authors") or [])}))
    access = AccessService(service.client)
    rows = []
    for i, c in enumerate(courses, 1):
        if verbose:
            print(f"  [{i}/{len(courses)}] {c.get('title')}", flush=True)
        prog = progresses.get(c.get("progress") or "") or {}
        uc = user_courses.get(c["id"]) or {}
        acc = access.check_course(c).to_dict() if check_access else {}
        rows.append(
            {
                "id": c["id"],
                "title": (c.get("title") or "").strip(),
                "url": c.get("canonical_url") or f"https://stepik.org/course/{c['id']}/",
                "authors": [authors[a].get("full_name") or str(a) for a in (c.get("authors") or []) if a in authors],
                "language": c.get("language"),
                "summary": _plain(c.get("summary")),
                "cover": c.get("cover"),
                "sections": len(c.get("sections") or []),
                "lessons": c.get("lessons_count") or acc.get("lessons_total") or 0,
                "steps": prog.get("n_steps"),
                "videos_duration": c.get("videos_duration") or 0,
                "is_paid": bool(c.get("is_paid")),
                "enrolled": c["id"] in user_courses,
                "archived": bool(uc.get("is_archived")),
                "favorite": bool(uc.get("is_favorite")),
                "pinned": bool(uc.get("is_pinned")),
                "category": [name for name, on in (("записан", c["id"] in user_courses), ("преподаю", c["id"] in teaching)) if on],
                "course_update_date": c.get("update_date"),
                "progress": {
                    "passed": prog.get("n_steps_passed"),
                    "total": prog.get("n_steps"),
                    "score": prog.get("score"),
                    "cost": prog.get("cost"),
                    "pct": round(100 * prog["n_steps_passed"] / prog["n_steps"]) if prog.get("n_steps") else None,
                },
                "access": acc,
            }
        )
    return rows


def apply_local(rows: list[dict[str, Any]], backup_dir: Path, catalog_dir: Path) -> list[dict[str, Any]]:
    """Fill local backup fields (status, last sync, size, link) — no network."""
    from backup_manager import EXPORT_VERSION

    local = {c.course_id: c for c in find_local_courses(backup_dir)}
    for row in rows:
        lc = local.get(row["id"])
        if not lc:
            row["backup"] = {"state": STATE_NONE}
            continue
        m = lc.manifest
        counts = m.count_by_status()
        problems = sum(counts.get(s, 0) for s in PROBLEM_STATUSES)
        outdated = (
            m.data.get("course_update_date") != row.get("course_update_date")
            or m.data.get("export_version") != EXPORT_VERSION
            or problems > 0
        )
        readme = lc.path / "README.md"
        row["backup"] = {
            "state": STATE_SYNC if outdated else STATE_OK,
            "last_sync": m.data.get("last_backup"),
            "size_mb": round(dir_size(lc.path) / 1024 / 1024, 1),
            "readme": rel_posix(readme, catalog_dir) if readme.is_file() else None,
            "dir": lc.path.name,
            "videos": sum(1 for rel, e in m.files.items() if rel.startswith("videos/") and rel.endswith(".mp4") and e.get("status") == "downloaded"),
            "steps": sum(1 for k in m.data["objects"] if k.startswith("step:")),
            "problems": problems,
            "unavailable": counts.get("unavailable", 0),
        }
        if row.get("steps") is None:
            row["steps"] = row["backup"]["steps"]
    return rows


def _sort_value(row: dict[str, Any], key: str) -> Any:
    title = row["title"].lower()
    access = row.get("access") or {}
    backup = row.get("backup") or {}
    return {
        "title": title,
        "id": row["id"],
        "access": (STATUS_ORDER.get(access.get("status", ""), 9), title),
        "progress": ((row.get("progress") or {}).get("pct") or 0, title),
        "lessons": row.get("lessons") or 0,
        "steps": row.get("steps") or 0,
        "updated": row.get("course_update_date") or "",
        "backup": (STATE_ORDER.get(backup.get("state", ""), 9), title),
        "size": backup.get("size_mb") or 0,
        "authors": (", ".join(row.get("authors") or []).lower(), title),
    }[key]


def sort_rows(rows: list[dict[str, Any]], key: str = "title", desc: bool = False) -> list[dict[str, Any]]:
    """Sort by one of :data:`SORT_KEYS`."""
    if key not in SORT_KEYS:
        raise ValueError(f"Неизвестное поле сортировки {key!r}; допустимо: {', '.join(SORT_KEYS)}")
    return sorted(rows, key=lambda r: _sort_value(r, key), reverse=desc)


def _duration(seconds: int) -> str:
    if not seconds:
        return "—"
    h, m = divmod(int(seconds) // 60, 60)
    return f"{h} ч {m:02d} мин" if h else f"{m} мин"


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    downloaded = [r for r in rows if (r.get("backup") or {}).get("state") in (STATE_OK, STATE_SYNC)]
    return {
        "total": len(rows),
        "downloaded": len(downloaded),
        "needs_sync": sum(1 for r in rows if (r.get("backup") or {}).get("state") == STATE_SYNC),
        "size_mb": round(sum((r.get("backup") or {}).get("size_mb") or 0 for r in downloaded), 1),
        "access": {s: sum(1 for r in rows if (r.get("access") or {}).get("status") == s) for s in STATUS_ORDER},
        "videos_duration": sum(r.get("videos_duration") or 0 for r in rows),
    }


def _progress_text(row: dict[str, Any]) -> str:
    p = row.get("progress") or {}
    if not p.get("total"):
        return "—"
    return f"{p.get('passed') or 0}/{p['total']} ({p.get('pct') or 0}%)"


def _access_text(row: dict[str, Any]) -> str:
    a = row.get("access") or {}
    if not a.get("status"):
        return "—"
    return f"{STATUS_ICON.get(a['status'], '')} {a['status']}"


def render_markdown(rows: list[dict[str, Any]], sort_key: str, desc: bool) -> str:
    """COURSES.md: summary + table + per-course details."""
    s = _summary(rows)
    acc = " · ".join(f"{STATUS_ICON[k]} {k}: {v}" for k, v in s["access"].items())
    lines = [
        "# Мои курсы Stepik",
        "",
        f"Обновлено: {time.strftime('%Y-%m-%d %H:%M')}",
        "",
        f"- Всего курсов: **{s['total']}**; скачано: **{s['downloaded']}** (требуют синхронизации: {s['needs_sync']})",
        f"- Объём архива: **{s['size_mb']} МБ**; суммарная длительность видео во всех курсах: {_duration(s['videos_duration'])}",
        f"- Доступ: {acc}",
        "",
        f"Сортировка: `{sort_key}`{' (по убыванию)' if desc else ''}. Другая: "
        f"`python main.py catalog --sort {'|'.join(SORT_KEYS)} [--desc]`; интерактивная сортировка и фильтр — `COURSES.html`.",
        "",
        "| # | Курс | ID | Авторы | Модулей | Уроков | Шагов | Видео | Прогресс | Доступ | Копия | Синхронизация | Размер |",
        "|---:|---|---:|---|---:|---:|---:|---|---|---|---|---|---:|",
    ]
    for i, r in enumerate(rows, 1):
        b = r.get("backup") or {}
        title = r["title"].replace("|", "\\|")
        local = f" · [локально]({b['readme']})" if b.get("readme") else ""
        lines.append(
            f"| {i} | [{title}]({r['url']}){local} | {r['id']} | {', '.join(r.get('authors') or []).replace('|', '/') or '—'} | "
            f"{r.get('sections') or 0} | {r.get('lessons') or 0} | {r.get('steps') or '—'} | {_duration(r.get('videos_duration') or 0)}"
            f"{' · ' + str(b['videos']) + ' файлов' if b.get('videos') else ''} | {_progress_text(r)} | {_access_text(r)} | "
            f"{b.get('state', STATE_NONE)} | {(b.get('last_sync') or '—')[:16].replace('T', ' ')} | {b.get('size_mb') or '—'} |"
        )
    lines += ["", "## Подробно", ""]
    for r in rows:
        a = r.get("access") or {}
        lines += [
            f"### {r['title']} (`{r['id']}`)",
            "",
            f"- Ссылка: {r['url']}",
            f"- Авторы: {', '.join(r.get('authors') or []) or '—'}; язык: {r.get('language') or '—'}"
            f"{'; платный' if r.get('is_paid') else ''}{'; в архиве Stepik' if r.get('archived') else ''}"
            f"{'; в избранном' if r.get('favorite') else ''}{'; закреплён' if r.get('pinned') else ''}",
            f"- Категория: {', '.join(r.get('category') or []) or '—'}",
        ]
        if r.get("summary"):
            lines.append(f"- Описание: {r['summary']}")
        if a.get("note"):
            lines.append(f"- Доступ: {a.get('status')} — {a['note']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Мои курсы Stepik</title>
<style>
:root{--bg:#fff;--fg:#1f2328;--muted:#656d76;--line:#d0d7de;--head:#f6f8fa;--hover:#eef3ff;--accent:#0969da}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#8d96a0;--line:#30363d;--head:#161b22;--hover:#1c2433;--accent:#4493f8}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
h1{font-size:20px;margin:0 0 4px}.meta{color:var(--muted);margin-bottom:12px}
input{padding:6px 10px;width:min(420px,100%);border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);margin-bottom:12px}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{background:var(--head);position:sticky;top:0;cursor:pointer;user-select:none;white-space:nowrap}
th[aria-sort=ascending]::after{content:" ▲"}th[aria-sort=descending]::after{content:" ▼"}
td.n{text-align:right;font-variant-numeric:tabular-nums}tr:hover td{background:var(--hover)}a{color:var(--accent)}
small{color:var(--muted)}
</style></head><body>
<h1>Мои курсы Stepik</h1>
<div class="meta">__META__</div>
<input id="q" type="search" placeholder="Фильтр: название, автор, статус…">
<div class="wrap"><table id="t"><thead><tr>
<th data-type="n">ID</th><th>Курс</th><th>Авторы</th><th data-type="n">Уроков</th><th data-type="n">Шагов</th>
<th data-type="n">Видео, мин</th><th data-type="n">Прогресс, %</th><th data-type="n">Доступ</th><th data-type="n">Копия</th>
<th>Синхронизация</th><th data-type="n">Размер, МБ</th>
</tr></thead><tbody>
__ROWS__
</tbody></table></div>
<script>
const t=document.getElementById('t'),tb=t.tBodies[0];
t.querySelectorAll('th').forEach((th,i)=>th.addEventListener('click',()=>{
 const asc=th.getAttribute('aria-sort')!=='ascending';
 t.querySelectorAll('th').forEach(h=>h.removeAttribute('aria-sort'));th.setAttribute('aria-sort',asc?'ascending':'descending');
 const num=th.dataset.type==='n',v=r=>{const c=r.cells[i];return c.dataset.v??c.textContent.trim()};
 [...tb.rows].sort((a,b)=>{let x=v(a),y=v(b);if(num){x=+x||0;y=+y||0;return asc?x-y:y-x}
  return asc?x.localeCompare(y,'ru'):y.localeCompare(x,'ru')}).forEach(r=>tb.appendChild(r));
}));
document.getElementById('q').addEventListener('input',e=>{const q=e.target.value.toLowerCase();
 [...tb.rows].forEach(r=>r.hidden=q&&!r.textContent.toLowerCase().includes(q))});
</script></body></html>
"""


def render_html(rows: list[dict[str, Any]]) -> str:
    """Standalone sortable/filterable HTML table (offline)."""
    e = html.escape
    s = _summary(rows)
    meta = (
        f"Обновлено {time.strftime('%Y-%m-%d %H:%M')} · курсов: {s['total']} · скачано: {s['downloaded']} · "
        f"архив: {s['size_mb']} МБ · " + " · ".join(f"{STATUS_ICON[k]} {k}: {v}" for k, v in s["access"].items())
    )
    body = []
    for r in rows:
        a, b, p = r.get("access") or {}, r.get("backup") or {}, r.get("progress") or {}
        local = f' · <a href="{e(b["readme"])}">локально</a>' if b.get("readme") else ""
        body.append(
            "<tr>"
            f'<td class="n">{r["id"]}</td>'
            f'<td><a href="{e(r["url"])}">{e(r["title"])}</a>{local}<br><small>{e(r.get("summary") or "")}</small></td>'
            f"<td>{e(', '.join(r.get('authors') or []))}</td>"
            f'<td class="n">{r.get("lessons") or 0}</td><td class="n">{r.get("steps") or ""}</td>'
            f'<td class="n">{round((r.get("videos_duration") or 0) / 60)}</td>'
            f'<td class="n" data-v="{p.get("pct") or 0}">{e(_progress_text(r))}</td>'
            f'<td data-v="{STATUS_ORDER.get(a.get("status", ""), 9)}" title="{e(a.get("note") or "")}">{e(_access_text(r))}</td>'
            f'<td data-v="{STATE_ORDER.get(b.get("state", STATE_NONE), 9)}">{e(b.get("state", STATE_NONE))}</td>'
            f"<td>{e((b.get('last_sync') or '—')[:16].replace('T', ' '))}</td>"
            f'<td class="n">{b.get("size_mb") or ""}</td>'
            "</tr>"
        )
    return _HTML.replace("__META__", e(meta)).replace("__ROWS__", "\n".join(body))


def write_catalog(rows: list[dict[str, Any]], catalog_dir: Path, sort_key: str = "title", desc: bool = False) -> dict[str, Path]:
    """Write COURSES.md, COURSES.html and catalog.json."""
    rows = sort_rows(rows, sort_key, desc)
    paths = {"md": catalog_dir / "COURSES.md", "html": catalog_dir / "COURSES.html", "json": catalog_dir / "catalog.json"}
    atomic_write_text(paths["md"], render_markdown(rows, sort_key, desc))
    atomic_write_text(paths["html"], render_html(rows))
    atomic_write_json(paths["json"], {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "sort": [sort_key, desc], "summary": _summary(rows), "courses": rows})
    return paths


def refresh_local_catalog(backup_dir: Path, catalog_dir: Path) -> bool:
    """After backup/sync: update local fields of an existing catalog without API calls."""
    data = read_json(catalog_dir / "catalog.json", default=None)
    if not isinstance(data, dict) or not data.get("courses"):
        return False
    rows = apply_local(data["courses"], backup_dir, catalog_dir)
    key, desc = (data.get("sort") or ["title", False])[:2]
    write_catalog(rows, catalog_dir, key if key in SORT_KEYS else "title", bool(desc))
    return True


__all__ = ["SORT_KEYS", "STATUS_NONE", "apply_local", "build_catalog", "refresh_local_catalog", "render_html", "render_markdown", "sort_rows", "write_catalog"]
