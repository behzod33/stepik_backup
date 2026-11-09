"""Tests for Markdown rendering and media extraction."""

from __future__ import annotations

from exporters import StepContext, extract_media, fence, html_to_markdown, render_step

BASE = "https://stepik.org"


def test_extract_media_finds_images_and_attachments():
    html = (
        '<img src="/media/a.png"><img src="data:image/png;base64,xx">'
        '<a href="https://stepik.org/media/attachments/lesson/1/file.py">f</a>'
        '<a href="https://example.com/page">ext</a>'
    )
    links = extract_media(html, BASE)
    assert links.images == ["https://stepik.org/media/a.png"]
    assert links.files == ["https://stepik.org/media/attachments/lesson/1/file.py"]


def test_html_to_markdown_rewrites_local_media():
    md = html_to_markdown('<h2>Title</h2><p>x_y <img src="/media/a.png"></p>', BASE, {"https://stepik.org/media/a.png": "../images/a.png"})
    assert "## Title" in md
    assert "](../images/a.png)" in md
    assert "x_y" in md  # underscores not escaped (LaTeX-friendly)


def test_render_code_step_contains_samples_and_templates():
    step = {
        "id": 1, "lesson": 2, "position": 3, "update_date": "d",
        "block": {"name": "code", "text": "<p>Task</p>", "options": {
            "samples": [["1 2", "3"]], "code_templates": {"python3": "print()"}, "execution_time_limit": 5,
            "execution_memory_limit": 256}},
    }
    md = render_step(step, StepContext(BASE))
    assert "Задача на программирование" in md
    assert "https://stepik.org/lesson/2/step/3" in md
    assert "```python\nprint()\n```" in md
    assert "1 2" in md and "Время: 5 с" in md


def test_render_choice_marks_my_answer():
    step = {"id": 1, "lesson": 2, "position": 1, "block": {"name": "choice", "text": "Q?", "options": None}}
    ctx = StepContext(
        BASE,
        attempts=[{"id": 9, "dataset": {"is_multiple_choice": False, "options": ["A", "B"]}}],
        submissions=[{"attempt": 9, "status": "correct", "reply": {"choices": [False, True]}, "time": "t"}],
    )
    md = render_step(step, ctx)
    assert "- [ ] A" in md and "- [x] B" in md
    assert "Мои решения" in md


def test_render_choice_without_attempts_is_explicit():
    step = {"id": 1, "lesson": 2, "position": 1, "block": {"name": "choice", "text": "Q?", "options": None}}
    assert "в архив не попали" in render_step(step, StepContext(BASE))


def test_unknown_block_type_falls_back_to_json():
    step = {"id": 1, "lesson": 2, "position": 1, "block": {"name": "brand-new", "text": "<p>Hi</p>", "options": {"x": 1}}}
    md = render_step(step, StepContext(BASE))
    assert "brand-new" in md and '"x": 1' in md and "Hi" in md


def test_video_links_kept():
    step = {"id": 1, "lesson": 2, "position": 1, "block": {"name": "video", "text": "", "video": {
        "thumbnail": "https://cdn/t.jpg", "urls": [{"quality": "720", "url": "https://cdn/v.mp4"}]}}}
    md = render_step(step, StepContext(BASE, url_map={"https://cdn/t.jpg": "../images/t.jpg"}))
    assert "https://cdn/v.mp4" in md and "../images/t.jpg" in md


def test_submission_code_rendered_as_code():
    step = {"id": 1, "lesson": 2, "position": 1, "block": {"name": "code", "text": "", "options": {}}}
    ctx = StepContext(BASE, submissions=[{"status": "wrong", "reply": {"language": "python3", "code": "print(1)"}}])
    assert "```python\nprint(1)\n```" in render_step(step, ctx)


def test_fence_survives_backticks():
    out = fence("a ``` b")
    assert out.startswith("````") and out.endswith("````")


def test_external_document_links_are_attachments():
    html = '<a href="https://example.com/files/notes.pdf">pdf</a><a href="https://docs.python.org/3/index.html">docs</a>'
    links = extract_media(html, BASE)
    assert links.files == ["https://example.com/files/notes.pdf"]
