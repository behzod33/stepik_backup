"""Export / import of site progress and learning.db backups."""

from __future__ import annotations

import time

import pytest

from web.store import Store, backup_database, export_progress, import_progress


def test_export_import_merge_keeps_newer(tmp_path):
    a = Store(tmp_path / "a.db")
    a.set_done(10, 500, 5000, True)
    a.set_note(10, 5000, "старая заметка")
    a.set_video_position(5002, 12.0)
    a.set_position(10, 500, 2)
    exported = export_progress(a)
    assert exported["format"].startswith("stepik-backup-progress") and len(exported["notes"]) == 1

    b = Store(tmp_path / "b.db")
    time.sleep(0.01)
    b.set_note(10, 5000, "новая заметка")  # newer locally → must survive the import
    b.set_done(10, 500, 5001, True)
    counts = import_progress(b, exported)
    assert b.get_note(5000) == "новая заметка"
    assert b.done_steps(10) == {5000, 5001}
    assert b.get_video_position(5002) == 12.0 and b.get_position(10) == (500, 2)
    assert counts["notes"] == 0 and counts["progress"] == 1

    exported["notes"][0]["updated"] = time.time() + 100  # imported record is newer → replaces
    import_progress(b, exported)
    assert b.get_note(5000) == "старая заметка"


def test_import_rejects_unknown_format(tmp_path):
    with pytest.raises(ValueError):
        import_progress(Store(tmp_path / "x.db"), {"format": "something-else"})


def test_backup_database_keeps_last_10(tmp_path):
    db = tmp_path / "learning.db"
    Store(db).set_note(1, 1, "x")
    backups = tmp_path / "backups"
    for i in range(12):
        (backups / f"learning_20000101_0000{i:02d}.db").parent.mkdir(exist_ok=True)
        (backups / f"learning_20000101_0000{i:02d}.db").write_bytes(b"old")
    copy = backup_database(db, backups)
    assert copy is not None and Store(copy).get_note(1) == "x"
    assert len(list(backups.glob("learning_*.db"))) == 10
    assert copy in list(backups.glob("learning_*.db"))
