"""Активность, отметки курсов, сертификат и черновики кода (разделы 9.8–9.10 ТЗ)."""

from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from web import learning_store, store
from web.activity import build_activity, describe_deadline, forecast_finish, to_local_date
from web.archive import find_course
from web.deps import NOT_FOUND, TEMPLATES, ConnectionDep, PathsDep, SitePaths, require_course, require_step
from web.schemas import CourseMarks, CourseMarksIn, CourseSummaryOut, DailyGoalIn, TextIn, TextOut
from web.views import build_course_summary, list_course_summaries, read_catalog

router = APIRouter()

CODE_TABLE = 'code_drafts'


@router.get('/activity', response_class=HTMLResponse)
def activity_page(request: Request, paths: PathsDep, connection: ConnectionDep) -> Response:
    """Календарь, серия, цель на день и прогноз по курсам."""
    today = date.today()
    pass_times = learning_store.list_pass_times(connection)
    summaries = list_course_summaries(connection, paths.course_roots, paths.catalog_dir)
    started = [summary for summary in summaries if 0 < summary.passed < summary.steps]
    context = {
        'activity': build_activity(pass_times, today),
        'goal': learning_store.get_daily_goal(connection),
        'courses': [_build_forecast(summary, pass_times, today) for summary in started],
    }
    return TEMPLATES.TemplateResponse(request, 'activity.html', context)


@router.get('/course/{course_id}/certificate', response_class=HTMLResponse)
def certificate_page(request: Request, course_id: int, paths: PathsDep, connection: ConnectionDep) -> Response:
    """Личный сертификат для печати. На нём указано, что его выдал не Stepik; имя сайт не сохраняет."""
    course = require_course(paths, course_id)
    summary = build_course_summary(connection, course, access=None)
    if not summary.can_get_certificate:
        raise HTTPException(NOT_FOUND, 'Сертификат появится, когда вы пройдёте все шаги всех уроков курса')
    times = [time_text for item_id, time_text in learning_store.list_pass_times(connection) if item_id == course_id]
    days = [day for day in map(to_local_date, times) if day is not None]
    context = {'summary': summary, 'finished_on': max(days, default=None)}
    return TEMPLATES.TemplateResponse(request, 'certificate.html', context)


@router.put('/api/courses/{course_id}/marks')
def put_marks(course_id: int, data: CourseMarksIn, paths: PathsDep, connection: ConnectionDep) -> CourseMarks:
    """Меняет переданные отметки курса, в том числе нескачанного курса из каталога."""
    _require_known_course(paths, course_id)
    return learning_store.save_marks(connection, course_id, data.model_dump(exclude_unset=True))


@router.put('/api/settings/daily-goal')
def put_daily_goal(data: DailyGoalIn, connection: ConnectionDep) -> DailyGoalIn:
    """Сохраняет цель на день."""
    learning_store.save_daily_goal(connection, data.steps)
    return data


@router.put('/api/code/{step_id}')
def put_code(step_id: int, data: TextIn, paths: PathsDep, connection: ConnectionDep) -> TextOut:
    """Сохраняет черновик кода. Сервер этот код никогда не выполняет."""
    course, _lesson, _step = require_step(paths, step_id)
    updated_at = store.save_step_text(connection, CODE_TABLE, step_id, course.course_id, data.text)
    return TextOut(step_id=step_id, text=data.text, updated_at=updated_at)


def _build_forecast(summary: CourseSummaryOut, pass_times: list[tuple[int, str]], today: date) -> dict[str, Any]:
    """Курс, прогноз окончания и срок; is_late — с таким темпом к сроку не успеть."""
    times = [time_text for course_id, time_text in pass_times if course_id == summary.course_id]
    finish = forecast_finish(times, summary.steps - summary.passed, today)
    deadline = summary.marks.deadline
    return {
        'summary': summary,
        'finish': finish,
        'deadline_text': describe_deadline(deadline, is_finished=False, today=today),
        'is_late': finish is not None and deadline is not None and finish > deadline,
    }


def _require_known_course(paths: SitePaths, course_id: int) -> None:
    """Курс должен быть на сайте или в каталоге, иначе 404."""
    if find_course(paths.course_roots, course_id) is not None:
        return
    catalog_ids = {row.get('id') for row in read_catalog(paths.catalog_dir).get('courses') or []}
    if course_id not in catalog_ids:
        raise HTTPException(NOT_FOUND, f'Курс {course_id} не найден')
