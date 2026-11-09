"""Lightweight read-only Jupyter notebook (.ipynb) viewer: no kernel, cell code is never executed."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import markdown as md
import nh3

from web.render import ALLOWED_ATTRS, ALLOWED_TAGS

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_B64 = re.compile(r"^[A-Za-z0-9+/=\s]+$")
MAX_NOTEBOOK_BYTES = 50 * 1024 * 1024


def _text(value: Any) -> str:
    return "".join(value) if isinstance(value, list) else str(value or "")


def _clean(html: str) -> str:
    return nh3.clean(html, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRS, url_schemes={"http", "https", "mailto"}, link_rel="noopener noreferrer")


def _output(out: dict[str, Any]) -> dict[str, str] | None:
    kind = out.get("output_type")
    if kind == "stream":
        return {"kind": "text", "text": _ANSI.sub("", _text(out.get("text")))}
    if kind == "error":
        trace = "\n".join(_ANSI.sub("", line) for line in out.get("traceback") or [])
        return {"kind": "error", "text": trace or f"{out.get('ename')}: {out.get('evalue')}"}
    data = out.get("data") or {}
    for mime in ("image/png", "image/jpeg", "image/gif"):
        payload = _text(data.get(mime))
        if payload and _B64.match(payload):
            return {"kind": "image", "src": f"data:{mime};base64,{''.join(payload.split())}"}
    if data.get("image/svg+xml"):
        return {"kind": "text", "text": "[SVG-изображение не показывается из соображений безопасности]"}
    if data.get("text/html"):
        return {"kind": "html", "html": _clean(_text(data["text/html"]))}
    if data.get("text/markdown"):
        return {"kind": "html", "html": _clean(md.markdown(_text(data["text/markdown"]), extensions=["fenced_code", "tables"]))}
    if data.get("text/plain"):
        return {"kind": "text", "text": _text(data["text/plain"])}
    return None


def render_notebook(path: Path) -> dict[str, Any]:
    """Parse a notebook into template-ready cells (all HTML sanitized)."""
    if path.stat().st_size > MAX_NOTEBOOK_BYTES:
        raise ValueError("Ноутбук слишком большой для просмотра")
    nb = json.loads(path.read_text(encoding="utf-8"))
    meta = nb.get("metadata") or {}
    language = ((meta.get("language_info") or {}).get("name") or (meta.get("kernelspec") or {}).get("language") or "python").lower()
    cells: list[dict[str, Any]] = []
    for cell in nb.get("cells") or []:
        kind = cell.get("cell_type")
        source = _text(cell.get("source"))
        if kind == "markdown":
            cells.append({"kind": "markdown", "html": _clean(md.markdown(source, extensions=["fenced_code", "tables"]))})
        elif kind == "code":
            outputs = [o for o in (_output(x) for x in cell.get("outputs") or []) if o]
            cells.append({"kind": "code", "source": source, "count": cell.get("execution_count"), "outputs": outputs})
        elif source.strip():
            cells.append({"kind": "raw", "source": source})
    return {"language": language, "cells": cells, "nbformat": nb.get("nbformat")}
