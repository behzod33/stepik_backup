"""Safe rendering of Stepik step content for the local site."""

from __future__ import annotations

import json
from typing import Any

import nh3
from bs4 import BeautifulSoup

from exporters.markdown import BLOCK_LABELS, LANG_HINTS, absolutize, attr
from web.archive import CourseData

ALLOWED_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "code", "col", "colgroup", "dd", "del", "details", "div", "dl", "dt",
    "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "kbd", "li", "mark", "ol",
    "p", "pre", "q", "s", "samp", "small", "span", "strike", "strong", "sub", "summary", "sup", "table", "tbody", "td",
    "tfoot", "th", "thead", "tr", "u", "ul", "var", "math", "mi", "mn", "mo", "mrow", "msup", "msub", "mfrac", "msqrt",
    "mtext", "mspace", "mtable", "mtr", "mtd", "semantics", "annotation",
}
ALLOWED_ATTRS = {
    "*": {"class", "title", "lang", "dir"},
    "a": {"href"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan", "align"},
    "th": {"colspan", "rowspan", "align", "scope"},
    "ol": {"start", "type"},
    "code": {"class"},
    "pre": {"class"},
    "span": {"class"},
}


def sanitize(html: str | None, course: CourseData, base_url: str = "https://stepik.org") -> str:
    """Rewrite media links to local copies, turn embeds into links, strip scripts/styles/handlers."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for frame in soup.find_all(["iframe", "embed", "object"]):
        src = attr(frame, "src") or attr(frame, "data")
        link = soup.new_tag("a", href=absolutize(src, base_url) if src else "#")
        link.string = f"Внешний материал: {src}" if src else "Внешний материал"
        p = soup.new_tag("p")
        p.append(link)
        frame.replace_with(p)
    for tag, attr_name in (("img", "src"), ("a", "href")):
        for node in soup.find_all(tag):
            value = attr(node, attr_name)
            if not value or value.startswith(("data:", "#", "mailto:")):
                continue
            absolute = absolutize(value, base_url)
            node[attr_name] = course.media_url(absolute) or absolute
    cleaned = nh3.clean(
        str(soup),
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRS,
        url_schemes={"http", "https", "mailto"},
        link_rel="noopener noreferrer",
        strip_comments=True,
    )
    return cleaned


def notebooks_in(html: str | None, course: CourseData, base_url: str = "https://stepik.org") -> list[dict[str, str]]:
    """Downloaded ``.ipynb`` files linked from a step: viewer and download URLs."""
    if not html:
        return []
    found: dict[str, dict[str, str]] = {}
    for node in BeautifulSoup(html, "html.parser").find_all("a"):
        url = absolutize(attr(node, "href"), base_url)
        rel = course.media.get(url)
        if rel and rel.lower().endswith(".ipynb") and rel not in found:
            found[rel] = {"name": node.get_text(" ", strip=True) or rel.rsplit("/", 1)[-1], "view": f"/course/{course.id}/notebook/{rel}", "download": f"/media/{course.id}/{rel}"}
    return list(found.values())


def _clean_inline(text: Any, course: CourseData) -> str:
    return sanitize(str(text), course)


def _choice_view(step: dict[str, Any], course: CourseData) -> dict[str, Any] | None:
    attempts, submissions = step["_attempts"], step["_submissions"]
    datasets = {a.get("id"): a.get("dataset") for a in attempts if a.get("dataset")}
    ranked = sorted(submissions, key=lambda s: s.get("status") != "correct")
    for sub in ranked:
        choices = (sub.get("reply") or {}).get("choices")
        ds = datasets.get(sub.get("attempt"))
        if isinstance(choices, list) and isinstance(ds, dict) and len(ds.get("options") or []) == len(choices):
            return {
                "multiple": ds.get("is_multiple_choice"),
                "options": [{"html": _clean_inline(o, course), "chosen": c} for o, c in zip(ds["options"], choices, strict=False)],
                "status": sub.get("status"),
            }
    ds = next((d for d in datasets.values() if isinstance(d, dict) and d.get("options")), None)
    if ds:
        return {"multiple": ds.get("is_multiple_choice"), "options": [{"html": _clean_inline(o, course), "chosen": False} for o in ds["options"]], "status": None}
    return None


def step_view(step: dict[str, Any], course: CourseData, base_url: str = "https://stepik.org") -> dict[str, Any]:
    """Template-ready representation of a step (all HTML sanitized)."""
    block = step.get("block") or {}
    name = block.get("name") or ""
    options = block.get("options") or {}
    view: dict[str, Any] = {
        "id": step.get("id"),
        "position": step.get("position"),
        "type": name,
        "label": BLOCK_LABELS.get(name, f"Тип «{name}»") if block else "Содержимое недоступно",
        "locked": not block,
        "html": sanitize(block.get("text"), course, base_url),
        "stepik_url": f"{base_url}/lesson/{step.get('lesson')}/step/{step.get('position')}",
        "update_date": step.get("update_date"),
    }
    video = block.get("video") or {}
    if video:
        sid = step.get("id")
        view["video"] = {
            "src": course.media_url(f"step-video:{sid}") or next((course.media_url(u.get("url")) for u in video.get("urls") or [] if course.media_url(u.get("url"))), None),
            "poster": course.media_url(f"step-thumb:{sid}") or course.media_url(video.get("thumbnail")),
            "duration": video.get("duration"),
            "remote": [{"quality": u.get("quality"), "url": u.get("url")} for u in video.get("urls") or []],
            "tracks": [
                {"lang": key.rsplit(":", 1)[-1], "src": f"/subtitles/{course.id}/{rel}"}
                for key, rel in sorted(course.media.items())
                if key.startswith(f"step-sub:{sid}:")
            ],
        }
    if name == "code" or options.get("code_templates") or options.get("samples"):
        view["code"] = {
            "samples": [[*list(s), "", ""][:2] for s in options.get("samples") or []],
            "templates": [{"lang": lang, "hl": LANG_HINTS.get(lang, ""), "code": code or ""} for lang, code in (options.get("code_templates") or {}).items()],
            "limits": {k: options.get(k) for k in ("execution_time_limit", "execution_memory_limit") if options.get(k)},
        }
    if name == "choice":
        view["choice"] = _choice_view(step, course)
    view["notebooks"] = notebooks_in(block.get("text"), course, base_url)
    datasets = [a.get("dataset") for a in step["_attempts"] if a.get("dataset")]
    if name == "matching" and datasets and isinstance(datasets[0], dict):
        view["pairs"] = [{"first": _clean_inline(p.get("first", ""), course), "second": _clean_inline(p.get("second", ""), course)} for p in datasets[0].get("pairs") or []]
    if name == "sorting" and datasets and isinstance(datasets[0], dict):
        view["sorting"] = [_clean_inline(o, course) for o in datasets[0].get("options") or []]
    if name not in ("text", "video", "code", "choice") and block and (options or datasets):
        view["raw"] = json.dumps({"options": options, "dataset": datasets[0] if datasets else None}, ensure_ascii=False, indent=2)
    subs = []
    for sub in step["_submissions"][:10]:
        reply = sub.get("reply") or {}
        subs.append(
            {
                "time": (sub.get("time") or "")[:16].replace("T", " "),
                "status": sub.get("status"),
                "code": reply.get("code") if isinstance(reply, dict) else None,
                "lang": LANG_HINTS.get(reply.get("language", ""), "") if isinstance(reply, dict) else "",
                "reply": None if isinstance(reply, dict) and "code" in reply else json.dumps(reply, ensure_ascii=False, indent=2),
            }
        )
    view["submissions"] = subs
    return view
