"""Git safety: .gitignore covers course data, check_secrets blocks secrets/course files; safe file names."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tools import check_secrets
from utils import safe_segment, slugify, translit_slug

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, check=False, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "Test")  # local to the temp repo only
    git(tmp_path, "config", "user.email", "test@example.invalid")
    shutil.copy2(ROOT / ".gitignore", tmp_path / ".gitignore")
    return tmp_path


def test_default_paths_are_ignored(repo: Path) -> None:
    paths = [
        "courses/10_kurs/lessons/001_urok/steps/step_001.json", "courses/10_kurs/videos/1_720.mp4", "data/learning.db",
        "data/api_samples/steps.json", "logs/stepik_backup.log", "backups/progress_1.json", "COURSES.md", "COURSES.html",
        "catalog.json", ".env", ".secrets/token.json", "video.mp4", "sub.srt", "x.part",
    ]
    for rel in paths:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")
    result = git(repo, "check-ignore", *paths)
    assert sorted(result.stdout.split()) == sorted(paths)
    assert git(repo, "check-ignore", ".env.example").returncode == 1


def _stage(repo: Path, rel: str, content: str, force: bool = False) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(repo, "add", *(["-f"] if force else []), rel)


def test_check_secrets_blocks_secret(repo: Path) -> None:
    fake = "z" * 12 + "9" * 12  # built at runtime so this test file itself is not a "secret"
    _stage(repo, "config_local.py", f'client_secret = "{fake}"\n')
    assert check_secrets.main(["--root", str(repo)]) == 1
    git(repo, "rm", "-q", "--cached", "config_local.py")
    _stage(repo, "settings.ini", f"STEPIK_CLIENT_SECRET={fake}\n")
    assert check_secrets.main(["--root", str(repo)]) == 1


def test_check_secrets_blocks_course_files(repo: Path) -> None:
    _stage(repo, "courses/10_kurs/course.json", '{"id": 10}', force=True)
    assert check_secrets.main(["--root", str(repo)]) == 1


def test_check_secrets_blocks_stepik_json_outside_fixtures(repo: Path) -> None:
    payload = '{"steps": [{"id": 123, "block": {"name": "text"}}]}'
    _stage(repo, "samples/steps.json", payload)
    assert check_secrets.main(["--root", str(repo)]) == 1
    git(repo, "rm", "-q", "--cached", "samples/steps.json")
    _stage(repo, "tests/fixtures/steps.json", payload)
    assert check_secrets.main(["--root", str(repo)]) == 0


def test_check_secrets_passes_clean_commit(repo: Path) -> None:
    _stage(repo, "app.py", 'headers = {"Authorization": f"Bearer {token}"}\nrefresh_token = data["refresh_token"]\n')
    assert check_secrets.main(["--root", str(repo)]) == 0


def test_history_scan_finds_committed_course_file(repo: Path) -> None:
    _stage(repo, "courses/1_a/course.json", "{}", force=True)
    git(repo, "commit", "-q", "--no-verify", "-m", "oops")
    assert check_secrets.main(["--root", str(repo), "--history"]) == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("CON", "CON_"), ("nul.txt", "nul_.txt"), ("com1", "com1_"), ("name. ", "name"), ('a<b>c:"d|e?f*', "a_b_c__d_e_f_"), ("", "file")],
)
def test_safe_segment(raw: str, expected: str) -> None:
    assert safe_segment(raw) == expected


def test_safe_names_are_bounded_and_portable() -> None:
    long = "Очень длинное название урока " * 20
    assert len(safe_segment(long + ".pdf")) <= 80 and safe_segment(long + ".pdf").endswith(".pdf")
    assert translit_slug("Основы Git: ветки / слияние") == "osnovy-git-vetki-sliyanie"
    assert translit_slug("CON") == "con_"
    assert len(slugify("x" * 500)) <= 40
    for name in (translit_slug("Тест?"), slugify("a:b*c")):
        assert not any(ch in name for ch in '<>:"/\\|?*')


def test_runtime_guard_detects_unignored_data_dir(repo: Path) -> None:
    from dataclasses import replace

    from config import Settings
    from core.git_guard import tracked_data_files, unignored_data_dirs

    base = replace(Settings(), backup_dir=repo / "courses", data_dir=repo / "data", log_dir=repo / "logs",
                   backups_dir=repo / "backups", catalog_dir=repo)
    assert unignored_data_dirs(base, repo) == []
    custom = replace(base, backup_dir=repo / "my_archive")
    assert unignored_data_dirs(custom, repo) == ["my_archive/"]
    (repo / "courses" / "1_a").mkdir(parents=True)
    (repo / "courses" / "1_a" / "course.json").write_text("{}", encoding="utf-8")
    git(repo, "add", "-f", "courses/1_a/course.json")
    assert tracked_data_files(base, repo) == ["courses/1_a/course.json"]
