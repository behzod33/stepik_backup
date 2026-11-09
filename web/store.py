"""SQLite storage of the local site: progress, notes, positions, full-text search index."""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from utils import read_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS progress (
    step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL, lesson_id INTEGER NOT NULL,
    done INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS progress_course ON progress(course_id);
CREATE TABLE IF NOT EXISTS notes (
    step_id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL, text TEXT NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    course_id INTEGER PRIMARY KEY, lesson_id INTEGER NOT NULL, step_pos INTEGER NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS video_positions (step_id INTEGER PRIMARY KEY, seconds REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS index_state (course_id INTEGER PRIMARY KEY, stamp TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS steps_fts USING fts5(
    body, step_title, lesson_title, course_title,
    course_id UNINDEXED, lesson_id UNINDEXED, position UNINDEXED, step_id UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


def html_text(html: str | None) -> str:
    """Plain text of an HTML fragment."""
    if not html:
        return ""
    return " ".join(BeautifulSoup(html, "html.parser").get_text(" ").split())


class Store:
    """Thin wrapper around a SQLite file (new connection per operation — safe for threaded servers)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # --- progress -------------------------------------------------------------------
    def set_done(self, course_id: int, lesson_id: int, step_id: int, done: bool) -> None:
        """Mark a step as done / not done."""
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO progress(step_id, course_id, lesson_id, done, updated) VALUES (?,?,?,?,?) "
                "ON CONFLICT(step_id) DO UPDATE SET done=excluded.done, updated=excluded.updated",
                (step_id, course_id, lesson_id, int(done), time.time()),
            )

    def done_steps(self, course_id: int) -> set[int]:
        """Ids of steps marked done in a course."""
        with self._conn() as conn:
            return {r[0] for r in conn.execute("SELECT step_id FROM progress WHERE course_id=? AND done=1", (course_id,))}

    # --- notes ----------------------------------------------------------------------
    def set_note(self, course_id: int, step_id: int, text: str) -> None:
        """Save (or clear) a personal note / answer for a step."""
        with self._conn() as conn:
            if text.strip():
                conn.execute(
                    "INSERT INTO notes(step_id, course_id, text, updated) VALUES (?,?,?,?) "
                    "ON CONFLICT(step_id) DO UPDATE SET text=excluded.text, updated=excluded.updated",
                    (step_id, course_id, text, time.time()),
                )
            else:
                conn.execute("DELETE FROM notes WHERE step_id=?", (step_id,))

    def get_note(self, step_id: int) -> str:
        """Note text for a step."""
        with self._conn() as conn:
            row = conn.execute("SELECT text FROM notes WHERE step_id=?", (step_id,)).fetchone()
            return row[0] if row else ""

    def noted_steps(self, course_id: int) -> set[int]:
        """Steps with notes."""
        with self._conn() as conn:
            return {r[0] for r in conn.execute("SELECT step_id FROM notes WHERE course_id=?", (course_id,))}

    # --- positions --------------------------------------------------------------------
    def set_position(self, course_id: int, lesson_id: int, step_pos: int) -> None:
        """Remember where the learner is in a course."""
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO positions(course_id, lesson_id, step_pos, updated) VALUES (?,?,?,?) "
                "ON CONFLICT(course_id) DO UPDATE SET lesson_id=excluded.lesson_id, step_pos=excluded.step_pos, updated=excluded.updated",
                (course_id, lesson_id, step_pos, time.time()),
            )

    def get_position(self, course_id: int) -> tuple[int, int] | None:
        """Last (lesson_id, step_pos) of a course."""
        with self._conn() as conn:
            row = conn.execute("SELECT lesson_id, step_pos FROM positions WHERE course_id=?", (course_id,)).fetchone()
            return (row[0], row[1]) if row else None

    def set_video_position(self, step_id: int, seconds: float) -> None:
        """Remember playback position of a video step."""
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO video_positions(step_id, seconds, updated) VALUES (?,?,?) "
                "ON CONFLICT(step_id) DO UPDATE SET seconds=excluded.seconds, updated=excluded.updated",
                (step_id, max(0.0, float(seconds)), time.time()),
            )

    def get_video_position(self, step_id: int) -> float:
        """Saved playback position (seconds)."""
        with self._conn() as conn:
            row = conn.execute("SELECT seconds FROM video_positions WHERE step_id=?", (step_id,)).fetchone()
            return float(row[0]) if row else 0.0

    # --- search -----------------------------------------------------------------------
    def update_index(self, backup_dir: Path) -> int:
        """(Re)index courses whose backup changed since the last indexing. Returns number reindexed."""
        from core.sync_service import find_local_courses

        reindexed = 0
        with self._conn() as conn:
            state = {r[0]: r[1] for r in conn.execute("SELECT course_id, stamp FROM index_state")}
            for local in find_local_courses(backup_dir):
                stamp = str(local.manifest.data.get("last_backup") or local.manifest.path.stat().st_mtime if local.manifest.path.is_file() else "")
                if state.get(local.course_id) == stamp:
                    continue
                conn.execute("DELETE FROM steps_fts WHERE course_id=?", (local.course_id,))
                course_title = local.title
                for lesson_json in sorted(local.path.glob("lessons/*/lesson.json")):
                    lesson = (read_json(lesson_json, default={}) or {}).get("lesson") or {}
                    for step_json in sorted((lesson_json.parent / "steps").glob("step_[0-9][0-9][0-9].json")):
                        step = read_json(step_json, default={}) or {}
                        block = step.get("block") or {}
                        parts = [html_text(block.get("text"))]
                        options = block.get("options") or {}
                        for code in (options.get("code_templates") or {}).values():
                            parts.append(code or "")
                        if not any(parts):
                            continue
                        conn.execute(
                            "INSERT INTO steps_fts(body, step_title, lesson_title, course_title, course_id, lesson_id, position, step_id) "
                            "VALUES (?,?,?,?,?,?,?,?)",
                            (" ".join(parts), block.get("name") or "", lesson.get("title") or "", course_title,
                             local.course_id, lesson.get("id"), step.get("position"), step.get("id")),
                        )
                conn.execute("INSERT OR REPLACE INTO index_state(course_id, stamp) VALUES (?,?)", (local.course_id, stamp))
                reindexed += 1
        return reindexed

    def search(self, query: str, limit: int = 50) -> list[dict[str, Any]]:
        """Full-text search over all downloaded steps (prefix match per word)."""
        words = re.findall(r"\w+", query, flags=re.UNICODE)
        if not words:
            return []
        fts_query = " ".join(f'"{w}"*' for w in words)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT course_id, lesson_id, position, step_id, lesson_title, course_title, "
                "snippet(steps_fts, 0, '[[', ']]', ' … ', 18) AS snip FROM steps_fts WHERE steps_fts MATCH ? "
                "ORDER BY rank LIMIT ?",
                (fts_query, limit),
            ).fetchall()
        return [dict(r) for r in rows]
