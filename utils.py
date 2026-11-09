"""Shared helpers: atomic file writes, hashing, naming, logging setup."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import unicodedata
from collections.abc import Iterable, Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")

_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE),
    re.compile(r"((?:access_token|refresh_token|client_secret)[\"']?\s*[:=]\s*[\"']?)[^\s&\"',]+", re.IGNORECASE),
    re.compile(r"([?&](?:code|state)=)[^\s&]+"),
]


class SecretRedactingFilter(logging.Filter):
    """Masks tokens and secrets in log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = redact(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def redact(text: str) -> str:
    """Replace secret-looking substrings with ``***``."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(r"\1***", text)
    return text


def setup_logging(log_dir: Path, level: str = "INFO", verbose: bool = False) -> None:
    """Configure console + rotating file logging with secret redaction."""
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    redactor = SecretRedactingFilter()

    file_handler = RotatingFileHandler(
        log_dir / "stepik_backup.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(getattr(logging, level, logging.INFO) if not verbose else logging.DEBUG)
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    file_handler.addFilter(redactor)

    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.WARNING)
    console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    console.addFilter(redactor)

    root.addHandler(file_handler)
    root.addHandler(console)
    for noisy in ("urllib3", "requests"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 of bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Return hex SHA-256 of a file's content."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    """Write bytes atomically: temp file in the same dir, fsync, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class SizeLimitExceeded(Exception):
    """Streamed content exceeded the allowed size."""


def atomic_stream_to_file(path: Path, chunks: Iterable[bytes], max_bytes: int | None = None) -> tuple[str, int]:
    """Stream chunks into ``path`` atomically without holding them in memory.

    Returns ``(sha256, size)``. On any error (incl. size limit) the target stays untouched.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".part", dir=path.parent)
    tmp = Path(tmp_name)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as fh:
            for chunk in chunks:
                if not chunk:
                    continue
                size += len(chunk)
                if max_bytes and size > max_bytes:
                    raise SizeLimitExceeded(path.name)
                digest.update(chunk)
                fh.write(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return digest.hexdigest(), size


def atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    """Write UTF-8 text atomically."""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def dumps_json(data: Any) -> str:
    """Stable, human-readable JSON serialization."""
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def atomic_write_json(path: Path, data: Any, mode: int | None = None) -> None:
    """Serialize ``data`` to JSON and write atomically."""
    atomic_write_text(path, dumps_json(data), mode=mode)


def read_json(path: Path, default: Any = None) -> Any:
    """Read JSON file, returning ``default`` if missing or corrupted."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError):
        logging.getLogger(__name__).warning("Повреждённый JSON: %s", path)
        return default


WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
MAX_SEGMENT = 80  # length of one path segment, far below every OS limit (Windows MAX_PATH is 260 for the whole path)


def safe_segment(name: str, max_length: int = MAX_SEGMENT) -> str:
    """Make one path segment valid on Windows, Linux and macOS.

    Replaces ``<>:"/\\|?*`` and control characters, strips trailing dots/spaces, avoids reserved
    Windows names (``CON``, ``NUL``, ``COM1``...) and limits the length while keeping the extension.
    """
    name = unicodedata.normalize("NFKC", name or "")
    name = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "_", name).strip().rstrip(". ")
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext) > 10:
        stem, ext = name, ""
    stem = stem.rstrip(". ") or "file"
    if stem.split(".")[0].upper() in WINDOWS_RESERVED:
        stem = f"{stem}_"
    budget = max(1, max_length - (len(ext) + 1 if ext else 0))
    stem = stem[:budget].rstrip(". ") or "file"
    return f"{stem}.{ext}" if ext else stem


def slugify(text: str, max_length: int = 40) -> str:
    """Make a filesystem-safe name (keeps Cyrillic, strips forbidden chars)."""
    text = unicodedata.normalize("NFKC", text or "").strip()
    text = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", " ", text)
    text = re.sub(r"[\s.]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return safe_segment(text[:max_length].rstrip("_") or "untitled", max_length)


def chunked(items: Iterable[T], size: int) -> Iterator[list[T]]:
    """Yield lists of at most ``size`` elements."""
    batch: list[T] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def rel_posix(path: Path, start: Path) -> str:
    """Relative path with forward slashes (for Markdown links)."""
    return Path(os.path.relpath(path, start)).as_posix()


_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya", "қ": "q", "ғ": "g", "ҳ": "h", "ӯ": "u", "ӣ": "i", "ҷ": "j", "ў": "u",
}


def translit_slug(text: str, max_length: int = 40) -> str:
    """ASCII slug: Cyrillic transliterated, only ``[a-z0-9-]`` kept (portable across OS/filesystems)."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    out = "".join(_TRANSLIT.get(ch, ch) for ch in text)
    out = unicodedata.normalize("NFKD", out).encode("ascii", "ignore").decode("ascii")
    out = re.sub(r"[^a-z0-9]+", "-", out).strip("-")
    out = out[:max_length].rstrip("-")
    return safe_segment(out or "untitled", max_length)


_SIGNATURE_PARAMS = {"expires", "signature", "key-pair-id", "token", "policy", "sig", "se", "sp", "sv", "sr"}


def normalize_url(url: str) -> str:
    """URL without temporary signature parameters (used to compare media sources across runs)."""
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    parsed = urlparse(url)
    if not parsed.query:
        return url
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in _SIGNATURE_PARAMS and not k.lower().startswith("x-amz-")
    ]
    return urlunparse(parsed._replace(query=urlencode(kept)))
